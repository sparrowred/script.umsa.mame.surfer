"""What the window needs before it can show and start games: the database, MAME and its machine index."""

from __future__ import annotations

import os
import sqlite3
import sys

from PySide6.QtWidgets import QFileDialog, QMessageBox
from umsa_core.library import ProfileError, open_profile
from umsa_core.logging import log
from umsa_core.scan.progress import run_scan_with_progress
from umsa_core.umsa_db_download import download_and_update_umsa_db

from ..home import PORTABLE
from .launch import mame_exe

TITLE = 'UMSA MAME Surfer'


class FirstRun:
    """The steps of the first start, each one only when it is needed.

    Only the own data (``PORTABLE``) are changed, never those of a Kodi. The
    long steps run in the background, so the methods return before they are done.
    """

    def __init__(self, window, host, kind: str, strip, wait) -> None:
        """Prepare the steps.

        Args:
            window: Parent of the messages.
            kind: ``Home.kind`` of the data.
            strip: ``ProgressStrip`` that runs the long steps.
            wait: Abort-aware wait of ``umsa_core.abort`` that reports the end
                of the window.
        """

        self._window, self._host, self._kind = window, host, kind
        self._strip, self._wait = strip, wait

    def prepare_data(self, ready, given_up) -> None:
        """Make the databases usable, then call ``ready()``, or ``given_up()`` after a message.

        A download is asked for.

        Raises:
            sqlite3.Error: A database cannot be read.
        """

        missing = self._unusable_database()
        if missing is None:
            ready()
            return
        folder = self._host.paths.data_dir
        if self._kind != PORTABLE:
            self._tell(f'The databases in {folder} cannot be used.\n\nThese are the data of Kodi: '
                       'start the UMSA add-on there once, it updates them.')
            given_up()
            return
        load = missing == self._host.paths.umsa_db
        if load and not self._agrees('The game database is not there yet.\n\n'
                                     f'Load it from umsa.info (about 9 MB) into {folder}?'):
            given_up()
            return

        def work(progress, _is_cancelled) -> bool:
            if load:
                download_and_update_umsa_db(folder, progress)
            self._host.create_databases()
            return True

        def done(result) -> None:
            if result:
                ready()
            else:
                given_up()

        def failed(error) -> None:
            log(f'UMSA window: the databases cannot be used: {error!r}', level='error')
            self._tell(f'The databases cannot be used: {error}')
            given_up()

        self._strip.run('Loading the game database', work, done, failed)

    def find_mame(self) -> None:
        """Ask for MAME when none is found, and read its machine index when that was never done."""

        if self._kind != PORTABLE:
            return
        try:
            if mame_exe(self._host.settings()):
                self._read_machine_index()
                return
        except (OSError, ValueError, sqlite3.Error) as error:
            self._mame_failed(error)
            return
        self._tell('MAME was not found. Choose its program file in the next window.\n\n'
                   'Without MAME the window only shows the games.')
        self.choose_mame()

    def choose_mame(self) -> None:
        """Let the user choose the program file of MAME and read its machine index."""

        if self._kind != PORTABLE:
            self._tell('These are the settings of Kodi: set the MAME executable '
                       'in the UMSA core add-on there.')
            return
        pattern = 'MAME (mame*.exe);;Programs (*.exe)' if sys.platform == 'win32' else ''
        path, _filter = QFileDialog.getOpenFileName(self._window, 'Program file of MAME', '', pattern)
        if not path:
            return
        try:
            self._host.change_setting('mame_exe', os.path.normpath(path))
            self._read_machine_index()
        except (OSError, ValueError, sqlite3.Error) as error:
            self._mame_failed(error)

    def _unusable_database(self):
        """Return the path of the first database that cannot be used, ``None`` when all can."""

        try:
            with open_profile(self._host.paths):
                return None
        except ProfileError as error:
            log(f'UMSA window: {error}', level='info')
            return error.path

    def _read_machine_index(self) -> None:
        """Read the machine index once: games of software lists cannot start without it."""

        with open_profile(self._host.paths) as profile:
            if profile.dats.get_mame_source() is not None:
                return
        scans = self._host.scans()
        folder = self._host.settings().support_files_dir
        if not scans.has_dat_sources(folder):
            return

        def report(progress, is_cancelled):
            # the scan is stopped by is_cancelled, an exception would leave it running
            return lambda percent, title, what: (
                None if is_cancelled() else progress(percent, title, what))

        def work(progress, is_cancelled):
            return run_scan_with_progress(
                scans.state, 'dats', lambda: scans.dats(folder), report(progress, is_cancelled),
                '', None, wait=self._wait, is_cancelled=is_cancelled)

        def done(result) -> None:
            if result is None or any(result.get(key) for key in ('aborted', 'busy', 'errors')):
                self._tell('The machines of MAME could not be read; '
                           'games of software lists do not start.')

        self._strip.run('Reading the machines of MAME, this takes a minute', work, done,
                        self._mame_failed)

    def _mame_failed(self, error) -> None:
        log(f'UMSA window: MAME cannot be used: {error!r}', level='error')
        self._tell(f'MAME cannot be used: {error}')

    def _tell(self, text: str) -> None:
        QMessageBox.information(self._window, TITLE, text)

    def _agrees(self, question: str) -> bool:
        return QMessageBox.question(
            self._window, TITLE, question) == QMessageBox.StandardButton.Yes
