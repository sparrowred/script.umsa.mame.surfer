"""What the window needs before it can show and start games: the database, MAME and its machine index."""

from __future__ import annotations

import http.client
import os
import sqlite3
import sys
import threading
import time

from PySide6.QtCore import QEventLoop, QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QMessageBox, QProgressBar, QProgressDialog
from umsa_core.library import ProfileError, open_profile
from umsa_core.logging import log
from umsa_core.scan.progress import run_scan_with_progress
from umsa_core.umsa_db_download import UmsaDbDownloadError, download_and_update_umsa_db

from ..home import PORTABLE
from .launch import mame_exe

TITLE = 'UMSA MAME Surfer'
_KODI_HINT = 'These are the data of Kodi: start the UMSA add-on there once, it updates them.'


class _Cancelled(Exception):
    """The cancel button was pressed."""


class _Progress(QObject):
    """Carries the progress of a worker into the thread of the window."""

    changed = Signal(int, str)
    ended = Signal()

    def __init__(self, dialog, bar) -> None:
        super().__init__()
        self._dialog, self._bar = dialog, bar
        self.changed.connect(self._show)

    @Slot(int, str)
    def _show(self, percent, text) -> None:
        if not self._dialog.wasCanceled():
            # not setValue of the dialog: it processes events, and when the end of the
            # work arrives there, the waiting loop never ends on macOS
            self._bar.setValue(percent)
            if text:
                self._dialog.setLabelText(text)


def run_with_progress(parent, text: str, work):
    """Run ``work(progress, is_cancelled)`` in a thread behind a dialog and return its result.

    ``progress(percent, title, message)`` ends the work with an exception after
    the cancel button; ``is_cancelled()`` only tells it.

    Returns:
        The result, ``None`` when the user cancelled.

    Raises:
        Exception: The one of ``work``.
    """

    dialog = QProgressDialog(text, 'Cancel', 0, 100, parent)
    dialog.setWindowTitle(TITLE)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    bar = QProgressBar()
    bar.setRange(0, 100)
    dialog.setBar(bar)
    dialog.show()
    bridge, cancelled, answer = _Progress(dialog, bar), threading.Event(), {}
    dialog.canceled.connect(cancelled.set)

    def progress(percent, _title, message) -> None:
        if cancelled.is_set():
            raise _Cancelled
        bridge.changed.emit(int(percent), message or '')

    def run() -> None:
        try:
            answer['value'] = work(progress, cancelled.is_set)
        except _Cancelled:
            pass
        except Exception as error:  # noqa: BLE001 - raised again in the thread of the window
            answer['error'] = error
        bridge.ended.emit()

    loop = QEventLoop()
    bridge.ended.connect(loop.quit)
    threading.Thread(target=run, name='umsasurf-first-run', daemon=True).start()
    loop.exec()
    dialog.close()
    if 'error' in answer:
        raise answer['error']
    return answer.get('value')


def prepare_data(parent, host, kind: str) -> bool:
    """Make the databases usable; return ``False`` when the window cannot open.

    Only the own data (``PORTABLE``) are changed, and a download is asked for.

    Args:
        kind: ``Home.kind``.
    """

    try:
        if _is_usable(host):
            return True
        if kind != PORTABLE:
            _tell(parent, f'The databases in {host.paths.data_dir} cannot be used.\n\n{_KODI_HINT}')
            return False
        return _load_database(parent, host)
    except (OSError, ValueError, sqlite3.Error, http.client.HTTPException,
            UmsaDbDownloadError) as error:
        log(f'UMSA window: the databases cannot be used: {error}', level='error')
        _tell(parent, f'The databases cannot be used: {error}')
        return False


def _is_usable(host) -> bool:
    try:
        with open_profile(host.paths):
            return True
    except ProfileError as error:
        log(f'UMSA window: {error}', level='info')
        return False


def _has_games(host) -> bool:
    """Whether only the other databases are missing or too old."""

    try:
        with open_profile(host.paths):
            return True
    except ProfileError as error:
        return error.path != host.paths.umsa_db


def _load_database(parent, host) -> bool:
    if not _has_games(host):
        answer = QMessageBox.question(
            parent, TITLE, 'The game database is not there yet.\n\n'
            f'Load it from umsa.info (about 9 MB) into {host.paths.data_dir}?')
        if answer != QMessageBox.StandardButton.Yes:
            return False

        def load(progress, _is_cancelled) -> bool:
            download_and_update_umsa_db(host.paths.data_dir, progress)
            return True

        if not run_with_progress(parent, 'Loading the game database', load):
            return False
    host.create_databases()
    return _is_usable(host)


def prepare_mame(parent, host, kind: str) -> None:
    """Ask for MAME when none is found, and read its machine index when that was never done.

    The data of a Kodi stay as they are.
    """

    if kind != PORTABLE:
        return
    try:
        if not mame_exe(host.settings()):
            _tell(parent, 'MAME was not found. Choose its program file in the next window.\n\n'
                          'Without MAME the window only shows the games.')
            if not choose_mame(parent, host, kind):
                return
        _read_machine_index(parent, host)
    except (OSError, ValueError, sqlite3.Error) as error:
        log(f'UMSA window: MAME cannot be used: {error}', level='error')
        _tell(parent, f'MAME cannot be used: {error}')


def choose_mame(parent, host, kind: str) -> bool:
    """Let the user choose the program file of MAME; return whether they did.

    Raises:
        ValueError: The settings are no XML.
        OSError: They cannot be written.
    """

    if kind != PORTABLE:
        _tell(parent, 'These are the settings of Kodi: set the MAME executable '
                      'in the UMSA core add-on there.')
        return False
    pattern = 'MAME (mame*.exe);;Programs (*.exe)' if sys.platform == 'win32' else ''
    path, _filter = QFileDialog.getOpenFileName(parent, 'Program file of MAME', '', pattern)
    if not path:
        return False
    host.change_setting('mame_exe', os.path.normpath(path))
    return True


def _read_machine_index(parent, host) -> None:
    """Read the machine index once: games of software lists cannot start without it."""

    with open_profile(host.paths) as profile:
        if profile.dats.get_mame_source() is not None:
            return
    scans = host.scans()
    folder = host.settings().support_files_dir
    if not scans.has_dat_sources(folder):
        return

    def scan(progress, is_cancelled):
        return run_scan_with_progress(
            scans.state, 'dats', lambda: scans.dats(folder),
            lambda percent, title, what: None if is_cancelled() else progress(percent, title, what),
            'Reading the machines of MAME',
            lambda milliseconds: time.sleep(milliseconds / 1000.0),
            is_cancelled=is_cancelled)

    result = run_with_progress(parent, 'Reading the machines of MAME, this takes a minute', scan)
    if result is None or any(result.get(key) for key in ('aborted', 'busy', 'errors')):
        _tell(parent, 'The machines of MAME could not be read; games of software lists do not start.')


def _tell(parent, text: str) -> None:
    QMessageBox.information(parent, TITLE, text)
