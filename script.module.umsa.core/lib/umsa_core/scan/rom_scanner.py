"""ROM scan: which sets of umsa.db have their files, by file name only.

Every rompath folder is listed once, plus one listing per software-list folder
in it and per CHD folder of a set. No size or checksum is read; only the kind
of the sets (merged, split, non-merged) needs the file lists of a few zips.
eXoDOS, GameBase64, WHDLoad and SPC sets count when their folder is configured.
The found sets replace the stored ones in one transaction; a folder that had
sets and is gone, empty or unreadable aborts the scan before any change. Every
run that acquires the scan lock writes ``romscan.log``.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

from ..dat_repository import ROM_SOURCE_GB64, DatRepository, create_dat_tables
from ..launch.emurun import EmuRun
from ..launch.rom_export import merged_check
from ..launch.rom_finder import whdload_name
from ..logging import log
from ..mame_xml import MameIndexCancelled, read_set_roms, required_devices, required_disks, scan_machine_index
from ..music.rsn_archive import RSN_EXTENSIONS
from ..music_lists import SPCSETS_LIST
from ..sqlite import connect_sqlite, connect_sqlite_readonly
from ..swl_xml import find_hash_file, load_list_files
from .coordinator import try_scan_lock
from .fs_retry import ListingCancelled, list_dir_with_retry
from .inventory import wait_unless_cancelled
from .log import ScanLog
from .rom_kind import KIND_MERGED, KIND_SPLIT, KIND_UNKNOWN, detect_kind, zip_crcs
from .run import ScanRunBase

MAME = 'mame'
EXODOS = 'exodos'
GB64_PREFIX = 'gb64_'
WHDLOAD_PREFIX = 'whdload_'
CHD = '.chd'

FOLDERS_PROGRESS_END = 5
INDEX_PROGRESS_END = 25
MAME_PROGRESS_END = 45
LISTS_PROGRESS_RANGE = (45, 90)
DETAIL_LIMIT = 12


def _new_summary(busy=False):
    """Return a fresh scan summary with every key at its neutral value."""

    return {
        'busy': busy,
        'aborted': False,
        'errors': 0,
        'cancelled': False,
        'found': 0,
        'log': None,
    }


@dataclass(frozen=True)
class RomSources:
    """Where the ROM scan looks.

    Attributes:
        rom_paths: The rompath folders of MAME.
        hash_paths: Folders of the software-list XML files.
        mame_exe: MAME executable for the machine index; may be empty.
        working_dir: Working directory of ``mame_exe``.
        nonmame: Roots by ``'exodos'``, ``'gb64'`` and ``'whdload'``.
        spcsets_dir: Folder of the ``.rsn`` files.
    """

    rom_paths: Sequence[str] = ()
    hash_paths: Sequence[str] = ()
    mame_exe: str = ''
    working_dir: str = ''
    nonmame: dict = field(default_factory=dict)
    spcsets_dir: str = ''


@dataclass(frozen=True)
class SetFiles:
    """The files one set needs, by name.

    Attributes:
        has_roms: The set has ROMs.
        own_roms: Some of them are in no zip of a parent.
        parent: Set that holds the shared ROMs, ``''`` without one.
        clone: ``parent`` is the parent of a clone, not only a BIOS.
        disks: Per CHD its possible places ``((set folder, CHD name), ...)``.
    """

    has_roms: bool
    own_roms: bool
    parent: str
    clone: bool
    disks: tuple


@dataclass
class _Folder:
    """The listing of one folder with ROM sets: a rompath folder or a software list in it."""

    root: str
    path: str
    zips: set
    dirs: set
    kind: str = KIND_UNKNOWN
    chds: dict = field(default_factory=dict)


def _outside_rompath(swl) -> bool:
    """Return whether the sets of the list ``swl`` are in a folder of their own, not in the rompath."""

    return (swl in (EXODOS, ROM_SOURCE_GB64, SPCSETS_LIST)
            or swl.startswith((GB64_PREFIX, WHDLOAD_PREFIX)))


class _Unavailable(Exception):
    """A folder with stored sets cannot be read or holds nothing any more."""


class _Cancelled(Exception):
    """The host asked the scan to stop."""


class RomScanner:
    """Check by file name which ROM sets exist and store them in dat.db.

    Args:
        db_paths: Resolved Core data paths (needs ``umsa_db``, ``dat_db`` and
            ``scan_log``).
        initialize_dat: Optional callable taking the DAT DB cursor; default
            :func:`umsa_core.dat_repository.create_dat_tables`.
        progress: Optional ``progress(percent, what)`` callback; ``None`` for
            either value keeps it.
        is_cancelled: Optional predicate returning ``True`` when the host wants
            the scan to stop; a predicate that raises stops the scan.
    """

    def __init__(self, db_paths, initialize_dat=None, progress=None, is_cancelled=None):
        self._db_paths = db_paths
        self._initialize_dat = initialize_dat
        self._progress = progress
        self._is_cancelled = is_cancelled or (lambda: False)

    def scan(self, sources: RomSources, cancel_event=None) -> dict:
        """Scan ``sources`` under the shared scan lock; return the summary.

        When another scan holds the lock, return at once with ``busy`` set. An
        aborted or cancelled scan leaves the stored sets as they are.

        Returns:
            Summary with ``busy``, ``aborted``, ``errors``, ``cancelled``,
            ``found`` (number of sets) and ``log`` (path of ``romscan.log`` or
            ``None``).
        """

        with try_scan_lock() as locked:
            if not locked:
                log("UMSA rom scan: rejected, another scan is already running", level='warning')
                return _new_summary(busy=True)
            return _ScanRun(self, sources, cancel_event).execute()


class _MachineIndex:
    """The machine index in memory, for :func:`umsa_core.mame_xml.required_disks`."""

    def __init__(self, repo):
        self.machines = repo.get_mame_machines()
        self._disks = repo.get_all_mame_disks()

    def get_mame_machine(self, name):
        return self.machines.get(name)

    def get_mame_disks(self, name):
        return self._disks.get(name, [])

    def set_files(self, name) -> SetFiles | None:
        """Return the files of a machine, ``None`` when the index does not know it."""

        row = self.machines.get(name)
        if row is None:
            return None
        parent = row['cloneof'] or row['romof'] or ''
        return SetFiles(
            has_roms=bool(row['has_roms']),
            own_roms=row['own_roms'] != 0,
            parent=parent,
            clone=bool(row['cloneof']),
            disks=tuple(tuple(dict.fromkeys((folder, disk) for folder in (holder, name, parent) if folder))
                        for holder, disk in required_disks(self, name)))


def _software_files(files, name) -> SetFiles | None:
    """Return the files of a software-list set, ``None`` when its hash file does not know it."""

    software = files.get(name)
    if software is None:
        return None
    parent = software.cloneof or ''
    shared = files[parent].crcs if parent in files else frozenset()
    return SetFiles(
        has_roms=bool(software.crcs),
        own_roms=bool(software.crcs - shared),
        parent=parent,
        clone=bool(parent),
        disks=tuple(tuple((folder, disk) for folder in (name, parent) if folder)
                    for disk in software.disks))


class _ScanRun(ScanRunBase):
    """State and steps of one scan while the caller holds the scan lock."""

    LABEL = "UMSA rom scan"

    def __init__(self, scanner, sources, cancel_event):
        super().__init__(scanner, cancel_event, _new_summary())
        self._sources = sources
        self._sets = {}
        self._folders = []
        self._stored = Counter()
        self._found = set()
        self._rows = []
        self._skipped = []
        self._missing = []
        self._index_line = 'Machine index: not read'
        self._reason = ''

    def execute(self):
        """Run the scan steps in order and return the summary."""

        try:
            self._run()
            self._finished_normally = True
        except _Cancelled:
            self._cancel()
        except _Unavailable as exc:
            self._reason = str(exc)
            log(f"UMSA rom scan: {exc}; aborting without changes", level='error')
            self._abort()
        finally:
            self._count_unexpected_end()
            self._finish()
        return self.summary

    def _run(self):
        self._check_stop()
        with self._dat_connection():
            self._load_sets()
            for row in self._dat_repo.get_rom_sources():
                self._stored[row['folder'], row['swl']] += row['found']
            self._list_rompath()
            self._update_index()
            self._scan_mame()
            self._scan_lists()
            self._scan_collections()
            self._store()

    # -- helpers ---------------------------------------------------------

    def _check_stop(self):
        if self._stop_requested("during the scan"):
            raise _Cancelled()

    @contextmanager
    def _dat_connection(self):
        """Open dat.db with its schema for the steps; close it at the end."""

        conn = connect_sqlite(self._scanner._db_paths.dat_db, row_factory=sqlite3.Row)
        try:
            self._init_schema(conn, self._scanner._initialize_dat, create_dat_tables)
            self._dat_repo = DatRepository(conn)
            yield
        finally:
            conn.close()

    def _stored_hits(self, folder, lists):
        """Return how many sets of ``lists`` (none: of the whole rompath) the last scan found in ``folder``."""

        return sum(found for (stored, swl), found in self._stored.items()
                   if stored == folder and (swl in lists if lists else not _outside_rompath(swl)))

    def _list(self, path, folder, *lists):
        """Return the entries of ``path``, a folder with sets of ``lists`` below the source ``folder``.

        ``None`` when it cannot be read.

        Raises:
            _Unavailable: When the last scan found sets there.
        """

        self._check_stop()

        def stop():
            return self._stop_requested("while listing")

        try:
            return list_dir_with_retry(
                path, lambda seconds: wait_unless_cancelled(seconds, stop),
                what="ROM folder", log_prefix=self.LABEL)
        except ListingCancelled:
            raise _Cancelled() from None
        except OSError as exc:
            if self._stored_hits(folder, lists):
                raise _Unavailable(f"cannot read '{path}', which had ROM sets ({exc})") from exc
            self._skipped.append(f"{path}: {exc.strerror or exc}")
            if not isinstance(exc, FileNotFoundError):
                log(f"UMSA rom scan: cannot read '{path}': {exc}", level='warning')
                self.summary['errors'] += 1
            return None

    def _require(self, relevant, folder, *lists):
        """Abort when ``folder`` had sets of ``lists`` and holds nothing ``relevant`` any more."""

        if not relevant and self._stored_hits(folder, lists):
            raise _Unavailable(f"'{folder}' had ROM sets and holds none now")

    def _folder(self, root, path, *lists):
        """Return the ``_Folder`` of ``path``, ``None`` when it cannot be read."""

        entries = self._list(path, root, *lists)
        if entries is None:
            return None
        zips, dirs = set(), set()
        for entry in entries:
            if entry.name.endswith('.zip'):
                zips.add(entry.name[:-4])
            elif self._is_dir(entry):
                dirs.add(entry.name)
        return _Folder(root, path, zips, dirs)

    @staticmethod
    def _is_dir(entry):
        try:
            return entry.is_dir()
        except OSError:
            return False

    def _add_row(self, folder, swl, kind, found, total):
        self._rows.append({
            'folder': folder, 'swl': swl, 'kind': kind, 'found': found, 'total': total,
            'scanned_at': datetime.now().isoformat(timespec='seconds')})

    # -- steps -----------------------------------------------------------

    def _load_sets(self):
        """Load ``{list: [(set id, name, description), ...]}`` from umsa.db.

        Raises:
            _Unavailable: When umsa.db cannot be read or has no sets.
        """

        self._report(0, 'reading the sets...')
        try:
            conn = connect_sqlite_readonly(self._scanner._db_paths.umsa_db)
            try:
                rows = conn.execute(
                    "SELECT swl.name, sets.id, sets.name, sets.gamename "
                    "FROM sets JOIN swl ON sets.swllink_id = swl.id").fetchall()
            finally:
                conn.close()
        except (OSError, sqlite3.Error) as exc:
            raise _Unavailable(f"cannot read the sets of umsa.db ({exc})") from exc
        for swl, set_id, name, gamename in rows:
            if name:
                self._sets.setdefault(swl, []).append((set_id, name, gamename))
        if not self._sets:
            raise _Unavailable("umsa.db has no sets")

    def _list_rompath(self):
        """List every rompath folder; one that never had sets may be missing.

        Raises:
            _Unavailable: When nothing is left to scan.
        """

        self._report(1, 'reading the ROM folders...')
        known = set(self._sets) | {name for _id, name, _text in self._sets.get(MAME, ())}
        for path in dict.fromkeys(os.path.normpath(path) for path in self._sources.rom_paths if path):
            folder = self._folder(path, path)
            if folder is not None:
                self._require(folder.zips or folder.dirs & known, path)
                self._folders.append(folder)
        if not (self._folders or any(self._sources.nonmame.values()) or self._sources.spcsets_dir):
            raise _Unavailable("no ROM folder can be read")
        self._report(FOLDERS_PROGRESS_END, None)

    def _update_index(self):
        """Read the machine index again when its source changed."""

        sources = self._sources
        self._index_line = scan_machine_index(
            self._dat_repo, sources.hash_paths, sources.mame_exe, sources.working_dir,
            self._report, lambda: self._stop_requested("while reading the machine index"))
        self._check_stop()
        self._report(INDEX_PROGRESS_END, None)

    def _scan_mame(self):
        """Find the MAME sets."""

        if not self._folders:
            return
        index = _MachineIndex(self._dat_repo)
        for folder in self._folders:
            self._report(None, f'MAME: {folder.path}')
            folder.kind = self._mame_kind(index, folder)
        self._find_sets(MAME, self._folders, index.set_files)
        self._report(MAME_PROGRESS_END, None)

    def _mame_kind(self, index, folder):
        """Return the kind of the MAME sets in ``folder``."""

        with_zip, without_zip = [], []
        for name, row in index.machines.items():
            if not (row['cloneof'] in folder.zips and row['has_roms']):
                continue
            if name in folder.zips:
                with_zip.append((os.path.join(folder.path, name + '.zip'),
                                 os.path.join(folder.path, row['cloneof'] + '.zip')))
            elif row['own_roms']:
                without_zip.append(name)
        sources = self._sources

        def read_roms(name):
            self._check_stop()
            return read_set_roms(
                name, sources.hash_paths, sources.mame_exe, sources.working_dir,
                required_devices(self._dat_repo, name),
                lambda: self._stop_requested("while reading a machine"))

        try:
            return detect_kind(
                with_zip, without_zip, merged_check(self._dat_repo, [folder.path], read_roms))
        except MameIndexCancelled:
            raise _Cancelled() from None

    def _scan_lists(self):
        """Find the sets of every software list that has a folder in the rompath."""

        names = sorted({name for folder in self._folders for name in folder.dirs}
                       & {name for name in self._sets
                          if name != MAME and not _outside_rompath(name)})
        report = self._range_reporter(*LISTS_PROGRESS_RANGE)
        for number, swl in enumerate(names):
            report(100 * number // len(names), f'software list {swl}')
            folders = [self._folder(folder.path, os.path.join(folder.path, swl), swl)
                       for folder in self._folders if swl in folder.dirs]
            folders = [folder for folder in folders if folder is not None]
            if not folders:
                continue
            files = self._list_files(swl)
            for folder in folders:
                folder.kind = self._list_kind(files, folder)
            self._find_sets(swl, folders, lambda name, files=files: _software_files(files, name))

    def _list_files(self, swl):
        """Return the files of the list ``swl`` from its hash file, ``{}`` without one."""

        hash_file = find_hash_file(self._sources.hash_paths, swl)
        files = load_list_files(
            hash_file, lambda: self._stop_requested("while reading a hash file")) if hash_file else None
        self._check_stop()
        return files or {}

    @staticmethod
    def _list_kind(files, folder):
        """Return the kind of the sets of one software list in ``folder``."""

        with_zip, without_zip = [], []
        for name, software in files.items():
            parent = files.get(software.cloneof)
            if parent is None or software.cloneof not in folder.zips:
                continue
            if name in folder.zips:
                if software.crcs & parent.crcs:
                    with_zip.append((os.path.join(folder.path, name + '.zip'),
                                     os.path.join(folder.path, software.cloneof + '.zip')))
            elif software.crcs - parent.crcs:
                without_zip.append(name)

        def in_parent(name):
            parent = files[name].cloneof
            return files[name].crcs - files[parent].crcs <= zip_crcs(
                os.path.join(folder.path, parent + '.zip'))

        return detect_kind(with_zip, without_zip, in_parent)

    def _find_sets(self, swl, folders, set_files):
        """Add the found sets of one list and a row per folder.

        A set counts for the first folder that holds a part of it; sets that
        need no file are found and count nowhere.
        """

        counts = Counter()
        total = 0
        for set_id, name, _gamename in self._sets.get(swl, ()):
            self._check_stop()
            files = set_files(name)
            if files is not None and not files.has_roms and not files.disks:
                self._found.add(set_id)
                continue
            total += 1
            folder = self._locate(name, files, folders, swl)
            if folder is None:
                self._missing.append(f'{swl}/{name}')
            else:
                self._found.add(set_id)
                counts[folder.path] += 1
        for folder in folders:
            self._add_row(folder.root, swl, folder.kind, counts[folder.path], total)

    def _locate(self, name, files, folders, swl):
        """Return the folder that holds the set, ``None`` when a file is missing."""

        if files is None:
            for folder in folders:
                if name in folder.zips or (swl != MAME and self._chds(folder, name, swl)):
                    return folder
            return None
        place = None
        if files.has_roms:
            place = self._zip_folder(name, files, folders)
            if place is None:
                return None
        for places in files.disks:
            holder = next((folder for folder in folders for directory, disk in places
                           if disk in self._chds(folder, directory, swl)), None)
            if holder is None:
                return None
            place = place or holder
        return place

    @staticmethod
    def _zip_folder(name, files, folders):
        """Return the folder with the zip of the set, or with the zip of a parent that holds its ROMs."""

        for folder in folders:
            if name in folder.zips:
                return folder
        for folder in folders:
            if files.parent in folder.zips and (
                    (files.clone and folder.kind == KIND_MERGED)
                    or (not files.own_roms and folder.kind in (KIND_MERGED, KIND_SPLIT))):
                return folder
        return None

    def _chds(self, folder, name, swl):
        """Return the names of the CHDs in the folder of the set ``name``; it is listed once."""

        if name not in folder.dirs:
            return ()
        if name not in folder.chds:
            entries = self._list(os.path.join(folder.path, name), folder.root, swl)
            folder.chds[name] = {entry.name[:-len(CHD)] for entry in entries or ()
                                 if entry.name.endswith(CHD)}
        return folder.chds[name]

    # -- lists outside the rompath -----------------------------------------

    def _scan_collections(self):
        """Find the sets of the collections whose folder is configured."""

        self._report(LISTS_PROGRESS_RANGE[1], 'other collections')
        roots = self._sources.nonmame
        if roots.get('exodos'):
            self._scan_exodos(roots['exodos'])
        if roots.get('gb64'):
            self._count_gb64(roots['gb64'])
        if roots.get('whdload'):
            self._scan_whdload(roots['whdload'])
        if self._sources.spcsets_dir:
            self._scan_spcsets(self._sources.spcsets_dir)

    def _find_files(self, root, swl, names, present):
        """Add the sets of ``swl`` whose file ``names[set id]`` is in ``present``, and their row."""

        found = {set_id for set_id, _name, _gamename in self._sets.get(swl, ())
                 if names.get(set_id) in present}
        self._found |= found
        self._add_row(root, swl, '', len(found), len(self._sets.get(swl, ())))

    def _scan_exodos(self, root):
        """Compare the archives of eXoDOS with the names its own scan stored."""

        entries = self._list(os.path.join(root, 'eXo', 'eXoDOS'), root, EXODOS)
        if entries is None:
            return
        present = {entry.name for entry in entries if entry.name.endswith('.zip')}
        self._require(present, root, EXODOS)
        self._find_files(root, EXODOS, self._dat_repo.get_exodos_zips(), present)

    def _count_gb64(self, root):
        """Add the row of GameBase64; its sets are the ones the GB64 scan stored."""

        ids = {set_id for swl, sets in self._sets.items() if swl.startswith(GB64_PREFIX)
               for set_id, _name, _gamename in sets}
        found = len(ids & set(self._dat_repo.get_gb64_games()))
        self._add_row(root, ROM_SOURCE_GB64, '', found, len(ids))

    def _scan_whdload(self, root):
        """Compare the ``.lha`` files below ``games`` and ``demos`` with the names a launch uses."""

        publishers = self._publishers()
        names, present = {}, set()
        lists = sorted(swl for swl in self._sets if swl.startswith(WHDLOAD_PREFIX))
        for swl in lists:
            base = swl[len(WHDLOAD_PREFIX):]
            for set_id, _name, gamename in self._sets[swl]:
                names[set_id] = whdload_name(EmuRun(
                    swl_name=swl, description=gamename, publisher=publishers.get(set_id)))
            for folder in self._list(os.path.join(root, base), root, swl) or ():
                if self._is_dir(folder):
                    present.update(
                        f'{base}/{folder.name}/{entry.name}'
                        for entry in self._list(folder.path, root, swl) or ()
                        if entry.name.endswith('.lha'))
        self._require(present, root, *lists)
        for swl in lists:
            self._find_files(root, swl, names, present)

    def _publishers(self):
        """Return ``{set id: publisher}`` of the WHDLoad sets."""

        conn = connect_sqlite_readonly(self._scanner._db_paths.umsa_db)
        try:
            return dict(conn.execute(
                "SELECT sets.id, company.name FROM sets JOIN swl ON sets.swllink_id = swl.id "
                "JOIN company ON sets.publisher_id = company.id WHERE swl.name LIKE ?",
                (WHDLOAD_PREFIX + '%',)))
        finally:
            conn.close()

    def _scan_spcsets(self, root):
        """Look for the ``.rsn`` file of every SPC set."""

        entries = self._list(root, root, SPCSETS_LIST)
        if entries is None:
            return
        present = {entry.name[:-4] for entry in entries if entry.name.endswith(RSN_EXTENSIONS)}
        self._require(present, root, SPCSETS_LIST)
        names = {set_id: name for set_id, name, _gamename in self._sets.get(SPCSETS_LIST, ())}
        self._find_files(root, SPCSETS_LIST, names, present)

    # -- result ----------------------------------------------------------

    def _store(self):
        """Replace the stored sets, unless the scan was stopped."""

        self._check_stop()
        self._dat_repo.replace_rom_sets(self._found, self._rows)
        self.summary['found'] = len(self._found)

    def _finish(self):
        """Write ``romscan.log`` and one summary line."""

        summary = self.summary
        path = self._scanner._db_paths.scan_log('rom')
        scan_log = ScanLog(path, 'UMSA rom scan', started_at=self._started_at)
        status = ('cancelled' if summary['cancelled'] else
                  'aborted' if summary['aborted'] else 'completed')
        scan_log.line(f"Status: {status}")
        if self._reason:
            scan_log.line(f"Reason: {self._reason}")
        if summary['aborted']:
            scan_log.line("The stored sets were not changed")
        scan_log.line(self._index_line)
        scan_log.line(f"Found sets: {summary['found']}")
        scan_log.section('folders (list, kind, found/total)', [
            f"{row['folder']}: {row['swl']}, {row['kind'] or '-'}, {row['found']}/{row['total']}"
            for row in self._rows])
        for heading, lines in (('skipped folders', self._skipped), ('missing sets', self._missing)):
            if lines:
                scan_log.section(heading, lines, limit=DETAIL_LIMIT)
        if scan_log.write():
            summary['log'] = path
        log(f"UMSA rom scan: {status}, {summary['found']} sets found, {summary['errors']} errors")
        self._complete_progress()
