"""The menu "Update": the scans and a new game database, in the background."""

from __future__ import annotations

from PySide6.QtWidgets import QMessageBox
from umsa_core.library import open_profile
from umsa_core.logging import log
from umsa_core.umsa_db_download import download_and_update_umsa_db

from ..errors import UsageError
from ..library import scans

DATABASE = 'Game database'
SCANS = {
    scans.DATS: 'MAME and support files',
    scans.ARTWORK: 'Pictures',
    scans.GB64: 'GameBase64',
    scans.EXODOS: 'eXoDOS',
    scans.ROMS: 'ROMs that are there',
}
# the scans that read what a setting names
_SCANS_OF = {
    'mame_exe': (scans.DATS, scans.ROMS),
    'mame_ini': (scans.DATS, scans.ROMS),
    'support_files_dir': (scans.DATS,),
    'progettosnaps_dir': (scans.ARTWORK,),
    'own_artwork_dir': (scans.ARTWORK,),
    'gb64_dir': (scans.GB64, scans.ROMS),
    'exodos_dir': (scans.EXODOS, scans.ROMS),
    'whdload_dir': (scans.ROMS,),
    'spcsets_dir': (scans.ROMS,),
}
# seconds the reading threads get before the database is replaced
_IDLE_SECONDS = 10.0


class Updates:
    """Runs scans one after the other, or loads the game database; one at a time and never with a game.

    Attributes:
        writing: Whether a scan writes now: whoever reads the databases may
            have to wait for seconds, so the thread of the window must not.
    """

    def __init__(self, window, host, strip, wait) -> None:
        """Prepare the work; nothing is read.

        Args:
            window: The ``MainWindow``: its ``release``, ``open_again``,
                ``show_settings`` and ``tell`` are called.
            strip: ``ProgressStrip`` that runs the work.
            wait: Abort-aware wait of ``umsa_core.abort`` that reports the end
                of the window.
        """

        self._window, self._host = window, host
        self._strip, self._wait = strip, wait
        self.writing = False

    def choose_scan(self, kind: str) -> None:
        """Run the scan ``kind``; without its folder show the settings."""

        if self._strip.busy:
            self._window.tell('Only one thing at a time: something runs already')
            return
        try:
            missing = scans.missing_sources(self._host, kind)
        except UsageError as error:
            self._warn(str(error))
            return
        if missing:
            self._window.show_settings(missing[0], f'{SCANS[kind]}: set the folder first.')
        elif self._may_write():
            self.scan([kind])

    def scan(self, kinds, then=lambda: None) -> None:
        """Run the scans ``kinds`` in this order, show the games again and call ``then()``.

        "Cancel" ends the running scan and drops the others.
        """

        self.writing = True
        self._next(list(kinds), [], [], then)

    def offer(self, settings) -> None:
        """Offer the scans that the changed ``settings`` lead to; another MAME is read without a question."""

        kinds = [kind for kind in SCANS
                 if any(kind in _SCANS_OF.get(name, ()) for name in settings)
                 and not scans.missing_sources(self._host, kind)]
        # without a ROM scan every set counts as found: that is not changed unasked
        if scans.ROMS in kinds and not self._knows_roms():
            kinds.remove(scans.ROMS)
        needed = [scans.DATS] if 'mame_exe' in settings and scans.DATS in kinds else []
        others = [SCANS[kind] for kind in kinds if kind not in needed]
        if others and not self._agrees(
                f"Read what belongs to the changed folders now?\n\n{', '.join(others)}\n\n"
                'The menu "Update" does it later.'):
            kinds = needed
        if kinds:
            self.scan(kinds)

    def load_database(self) -> None:
        """Replace the game database when umsa.info has another one."""

        if self._strip.busy:
            self._window.tell('Only one thing at a time: something runs already')
            return
        if not self._may_write():
            return
        # Windows does not replace a file that is open
        idle = self._window.release()

        def work(progress, _is_cancelled) -> bool:
            for event in idle:
                event.wait(_IDLE_SECONDS)
            # ends here when it was cancelled in the meantime
            progress(0, '', '')
            installed = download_and_update_umsa_db(self._host.paths.data_dir, progress)
            self._host.create_databases()
            return installed

        def done(installed) -> None:
            self._window.open_again()
            self._window.tell(
                'Cancelled, the game database is unchanged' if installed is None else
                'A new game database is there. Read the pictures and support files again, '
                'for the games that are new' if installed else 'The game database is current')

        def failed(error) -> None:
            log(f'UMSA window: the game database was not updated: {error!r}', level='error')
            self._window.open_again()
            hint = ('\n\nClose Kodi and try again.'
                    if isinstance(error, PermissionError) and not self._host.settings_writable else '')
            self._warn(f'The game database could not be updated: {error}{hint}')

        self._strip.run('Loading the game database', work, done, failed)

    def _next(self, kinds: list, read: list, problems: list, then) -> None:
        """Run the first of ``kinds``, then the others; at the end tell ``read`` and ``problems``."""

        if not kinds:
            self._end(read, problems, then)
            return
        kind, *others = kinds

        # progress would end the work with an exception and leave the scan running
        def work(_progress, is_cancelled):
            return scans.run_scan(
                self._host, kind, lambda percent, _title, what: self._strip.report(percent, what),
                self._wait, is_cancelled)

        def done(report) -> None:
            if report.cancelled:
                read.append(f'{SCANS[kind]}: cancelled')
                others.clear()
            elif report.failed:
                problems.append(
                    f'{SCANS[kind]}: the scan failed, the stored data is kept.'
                    + (' Games of software lists do not start before it worked once.'
                       if kind == scans.DATS else '') + _details(report.log))
            else:
                read.append(f"{SCANS[kind]}: {', '.join(filter(None, report.read)) or 'nothing new'}")
                if report.errors:
                    problems.append(
                        f'{SCANS[kind]}: {report.errors} files could not be read.{_details(report.log)}')
            self._next(others, read, problems, then)

        def failed(error) -> None:
            log(f'UMSA window: the scan {kind} failed: {error!r}', level='error')
            problems.append(f'{SCANS[kind]}: {error}')
            self._next(others, read, problems, then)

        self._strip.run(f'Reading: {SCANS[kind]}', work, done, failed)

    def _end(self, read: list, problems: list, then) -> None:
        self.writing = False
        self._window.open_again()
        self._window.tell('; '.join(read))
        if problems:
            self._warn('\n\n'.join(problems))
        then()

    def _may_write(self) -> bool:
        """Ask before the data of a Kodi are written."""

        return self._host.settings_writable or self._agrees(
            f'These are the data of Kodi: {self._host.paths.data_dir}\n\nClose Kodi first, '
            'both must not write them at the same time.\n\nGo on?')

    def _knows_roms(self) -> bool:
        with open_profile(self._host.paths) as profile:
            return profile.dats.has_rom_scan()

    def _agrees(self, question: str) -> bool:
        return QMessageBox.question(
            self._window, self._window.windowTitle(), question) == QMessageBox.StandardButton.Yes

    def _warn(self, text: str) -> None:
        QMessageBox.warning(self._window, self._window.windowTitle(), text)


def _details(log_file: str) -> str:
    return f'\nDetails: {log_file}' if log_file else ''
