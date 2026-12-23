"""Scan entry points and the shared state of the one active scan.

``Scans`` runs the DAT, artwork, eXoDOS, GameBase64 and ROM scanners; each opens
its own connections. ``ScanState`` holds the progress (``percent``, ``what``)
and the stop signal every scanner polls (``running``).
"""

from __future__ import annotations

from contextlib import contextmanager

from ..artwork_repository import create_artwork_tables
from ..dat_repository import create_dat_tables
from ..exodos.scanner import ExodosScanner
from ..gb64.scanner import GB64Scanner
from ..mame_xml import find_source, scan_machine_index
from .artwork_scanner import ArtworkScanner
from .coordinator import try_scan_lock
from .dat_scanner import DatScanner
from .rom_scanner import RomScanner, RomSources


class ScanState:
    """Progress and stop signal of the one active scan.

    ``running`` is ``True`` only while the owner of the scan lock runs a scan
    that nobody asked to stop; every scanner polls ``is_cancelled``.
    """

    def __init__(self):
        self.percent = 0
        self.what = 'nothing'
        self.running = False

    def report(self, percent=None, what=None):
        """Progress callback of the scanners; ``None`` keeps a value."""

        if percent is not None:
            self.percent = percent
        if what is not None:
            self.what = what

    def is_cancelled(self):
        return not self.running

    def request_stop(self):
        self.running = False

    @contextmanager
    def own(self, start_what):
        """Own the state fields for one scan; yield whether the scan lock was taken.

        The process-wide scan lock is taken *before* any field is touched.
        When another scan owns it, the context yields ``False`` and leaves the
        fields alone, so a competing call can neither overwrite the active
        scan's progress nor cancel it. ``running`` is cleared on exit. The
        lock is re-entrant per thread.
        """

        with try_scan_lock() as locked:
            if not locked:
                yield False
                return
            self.percent = 0
            self.what = start_what
            self.running = True
            try:
                yield True
            finally:
                self.running = False


class Scans:
    """The scan entry points of the GUI.

    Every method returns the scanner's summary dictionary; a scan that finds
    another one running returns the scanner's ``busy`` summary and leaves
    ``state`` alone.

    Args:
        db_paths: Resolved :class:`~umsa_core.data_paths.CoreDataPaths`.
        nonmame: Getter of the ``{'exodos', 'gb64', 'whdload'}`` roots
            (``SharedSettings.nonmame``); asked on every scan, so changed
            settings apply to the next one.
        mame_source: Getter of ``(hash_paths, mame_exe, working_dir)`` for the
            machine index of the DAT and the ROM scan; ``None`` skips the index.
        rom_folders: Getter of ``(rom_paths, spcsets_dir)`` for the ROM scan.
    """

    def __init__(self, db_paths, nonmame=lambda: None, mame_source=None,
                 rom_folders=lambda: ((), '')):
        self.db_paths = db_paths
        self._nonmame = nonmame
        self._mame_source = mame_source
        self._rom_folders = rom_folders
        self.state = ScanState()

    def _root(self, key):
        """Return the configured root of collection ``key``, or ``''``."""
        roots = self._nonmame() or {}
        return roots.get(key, '')

    def has_dat_sources(self, datdir):
        """Return whether :meth:`dats` has a DAT folder or a source of the machine index to read."""

        if datdir:
            return True
        if self._mame_source is None:
            return False
        hash_paths, mame_exe, _working_dir = self._mame_source()
        return bool(find_source(hash_paths, mame_exe))

    def dats(self, datdir):
        """Read all MAME DAT files of ``datdir`` and the machine index (see :meth:`DatScanner.scan`).

        An empty ``datdir`` reads the machine index only.
        """

        def machine_index(repo, progress, is_cancelled):
            hash_paths, mame_exe, working_dir = self._mame_source()
            return scan_machine_index(
                repo, hash_paths, mame_exe, working_dir, progress, is_cancelled)

        with self.state.own('files'):
            return DatScanner(
                self.db_paths,
                initialize_tables=create_dat_tables,
                progress=self.state.report,
                is_cancelled=self.state.is_cancelled,
                machine_index=machine_index if self._mame_source else None,
            ).scan(datdir)

    def artwork(self, paths, resume=True):
        """Scan artwork folders, resumable (:meth:`ArtworkScanner.scan`)."""

        with self.state.own('discovering'):
            return ArtworkScanner(
                self.db_paths,
                create_artwork_tables,
                progress=self.state.report,
                is_cancelled=self.state.is_cancelled,
            ).scan(paths, resume=resume)

    def exodos(self):
        """Read the eXoDOS metadata and artwork of the configured folder."""

        with self.state.own('reading MS-DOS.xml'):
            return ExodosScanner(
                self.db_paths,
                initialize_dat=create_dat_tables,
                initialize_art=create_artwork_tables,
                progress=self.state.report,
                is_cancelled=self.state.is_cancelled,
            ).scan(self._root('exodos'))

    def gb64(self):
        """Read the GameBase64 metadata and artwork of the configured folder."""

        with self.state.own('reading Games...'):
            return GB64Scanner(
                self.db_paths,
                initialize_dat=create_dat_tables,
                initialize_art=create_artwork_tables,
                progress=self.state.report,
                is_cancelled=self.state.is_cancelled,
            ).scan(self._root('gb64'))

    def roms(self):
        """Look for the files of every ROM set by name (:meth:`RomScanner.scan`)."""

        with self.state.own('reading the ROM folders...'):
            hash_paths, mame_exe, working_dir = (
                self._mame_source() if self._mame_source else ((), '', ''))
            rom_paths, spcsets_dir = self._rom_folders()
            return RomScanner(
                self.db_paths,
                initialize_dat=create_dat_tables,
                progress=self.state.report,
                is_cancelled=self.state.is_cancelled,
            ).scan(RomSources(
                rom_paths=rom_paths, hash_paths=hash_paths, mame_exe=mame_exe,
                working_dir=working_dir, nonmame=self._nonmame() or {}, spcsets_dir=spcsets_dir))
