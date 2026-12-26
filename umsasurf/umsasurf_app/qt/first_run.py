"""What the window needs before it can show and start games: the database, MAME and its machine index."""

from __future__ import annotations

import os
import sqlite3
import sys

from PySide6.QtWidgets import QFileDialog, QMessageBox
from umsa_core.library import ProfileError, open_profile
from umsa_core.logging import log
from umsa_core.umsa_db_download import download_and_update_umsa_db

from ..errors import UsageError
from ..home import PORTABLE
from ..library.scans import DATS, missing_sources
from .launch import mame_exe

TITLE = 'UMSA MAME Surfer'


class FirstRun:
    """The steps of the first start, each one only when it is needed.

    Only the own data (``PORTABLE``) are changed, never those of a Kodi. The
    long steps run in the background, so the methods return before they are done.
    """

    def __init__(self, window, host, kind: str, strip, updates) -> None:
        """Prepare the steps.

        Args:
            window: Parent of the messages.
            kind: ``Home.kind`` of the data.
            strip: ``ProgressStrip`` that loads the database.
            updates: ``Updates`` that reads the machine index.
        """

        self._window, self._host, self._kind = window, host, kind
        self._strip, self._updates = strip, updates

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
        except (OSError, ValueError, UsageError, sqlite3.Error) as error:
            self._mame_failed(error)
            return
        self._tell('MAME was not found. Choose its program file in the next window.\n\n'
                   'Without MAME the window only shows the games.')
        pattern = 'MAME (mame*.exe);;Programs (*.exe)' if sys.platform == 'win32' else ''
        path, _filter = QFileDialog.getOpenFileName(self._window, 'Program file of MAME', '', pattern)
        if not path:
            return
        try:
            self._host.change_setting('mame_exe', os.path.normpath(path))
            self._read_machine_index()
        except (OSError, ValueError, UsageError, sqlite3.Error) as error:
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
        if not missing_sources(self._host, DATS):
            self._updates.scan([DATS], self._offer_folders)

    def _offer_folders(self) -> None:
        """Ask for the folders of pictures and texts, without which the window shows none."""

        settings = self._host.settings()
        if settings.progettosnaps_dir or settings.own_artwork_dir or settings.support_files_dir:
            return
        if self._agrees('The window shows pictures and texts of the games when it knows the folders of '
                        'Progetto-SNAPS and of the support files of MAME.\n\nSet them now? '
                        'The menu "Options" does it later.'):
            self._window.show_settings('progettosnaps_dir')

    def _mame_failed(self, error) -> None:
        log(f'UMSA window: MAME cannot be used: {error!r}', level='error')
        self._tell(f'MAME cannot be used: {error}')

    def _tell(self, text: str) -> None:
        QMessageBox.information(self._window, TITLE, text)

    def _agrees(self, question: str) -> bool:
        return QMessageBox.question(
            self._window, TITLE, question) == QMessageBox.StandardButton.Yes
