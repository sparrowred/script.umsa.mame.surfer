"""Fill the ``EmuRun`` of a launch: emulator, arguments, extracted files."""

from __future__ import annotations

import ntpath
import os
import stat
import subprocess
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from umsa_core import log
from umsa_core import process as process_module
from umsa_core.background_call import CallCancelled, run_in_background
from umsa_core.launch import supermodel
from umsa_core.launch.cache_target import bios_folders, cached_system, systems_by_bios
from umsa_core.launch.chd_extractor import extract_chd
from umsa_core.launch.cmdline import get_cmd_line_options
from umsa_core.launch.emurun import EmuRun
from umsa_core.launch.rom_cache import (
    CacheCopyCancelled,
    CacheLayout,
    cache_archives,
    cache_mame_roms,
    downloaded_mame_roots,
    find_in_rompath,
)
from umsa_core.launch.rom_extractor import existing_files, extract_rom, set_needs_build
from umsa_core.launch.rom_finder import (
    NONMAME,
    find_nonmame_roms,
    find_roms,
    gb64_archive,
    use_cached_archive,
)
from umsa_core.launch.rom_links import download_plan
from umsa_core.launch.savestates import state_subdir
from umsa_core.launch.set_builder import build_set, plan_set, software_roms
from umsa_core.mame_xml import (
    ROM_MERGED,
    ROM_OPTIONAL,
    open_index,
    read_set_roms,
    required_devices,
    required_zips,
)
from umsa_core.support import marp_download
from umsa_core.swl_xml import find_hash_file, load_software

DEMUL_LISTROMS_TIMEOUT = 30  # seconds
ROM_LIST_POLL_MS = 50

# EmulatorSetupError.reason: why the emulator cannot be set up (machine-readable).
UNSUPPORTED = 'unsupported'
QUERY_FAILED = 'query_failed'


class RomNotFoundError(Exception):
    """Raised when neither a ZIP nor a CHD of the set was found."""


class EmulatorSetupError(Exception):
    """Raised when the emulator cannot start the files of the set.

    Attributes:
        reason: ``UNSUPPORTED`` (it does not know the set or the kind of
            file) or ``QUERY_FAILED`` (its list of sets could not be read).
    """

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def _demul_section(listroms_text: str, set_name: str) -> str | None:
    """Return the ``-listroms`` section that lists ``set_name``, or ``None``."""

    section = ''
    for line in listroms_text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            section = line.strip()
            log(f"UMSA Emu run_emulator: demul - section {section}", level='debug')
            continue
        if line.split(None, 1)[0] == set_name:
            log(f"UMSA Emu run_emulator: demul - found {line}", level='debug')
            return section
    return None


def _is_junction(info) -> bool:
    """Return whether ``os.lstat`` info is a Windows directory junction."""

    tag = getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', None)
    return tag is not None and getattr(info, 'st_reparse_tag', None) == tag


def _is_directory_link(info) -> bool:
    # os.path.islink is False for a junction before Python 3.12.
    return stat.S_ISLNK(info.st_mode) or _is_junction(info)


def _create_junction(source_dir: str, link_path: str) -> None:
    """Create a directory junction ``link_path`` -> ``source_dir`` (Windows).

    Needs no rights, unlike a symlink, but only points to a local drive
    (``OSError`` for a network path).
    """

    import _winapi  # CPython on Windows only

    _winapi.CreateJunction(source_dir, link_path)  # type: ignore[attr-defined]  # Windows-only API


def _create_directory_link(source_dir, link_path) -> None:
    if process_module.is_windows():
        _create_junction(str(source_dir), str(link_path))
    else:
        os.symlink(source_dir, link_path, target_is_directory=True)


def _remove_directory_link(link_path, info) -> None:
    # rmdir removes a junction itself, never the folder it points to.
    if _is_junction(info):
        os.rmdir(link_path)
    else:
        os.unlink(link_path)


def _remove_owned_symlink(emurun: EmuRun) -> None:
    """Remove this run's temporary link unless its path has been replaced."""

    owned = emurun.chd_directory_symlink
    emurun.chd_directory_symlink = None
    if owned is None:
        return
    launch_id = emurun.launch_id or "unknown"
    link_path, device, inode = owned
    try:
        info = os.lstat(link_path)
    except FileNotFoundError:
        log(
            f"UMSA Emu: launch={launch_id} temporary CHD symlink already "
            f"absent: {link_path}",
            level="debug",
        )
        return
    if (
        not _is_directory_link(info)
        or info.st_dev != device
        or info.st_ino != inode
    ):
        log(
            f"UMSA Emu: launch={launch_id} preserving replaced symlink "
            f"during cleanup: {link_path}",
            level="warning",
        )
        return
    try:
        _remove_directory_link(link_path, info)
    except FileNotFoundError:
        log(
            f"UMSA Emu: launch={launch_id} temporary CHD symlink already "
            f"absent: {link_path}",
            level="debug",
        )
    except OSError as error:
        log(
            f"UMSA Emu: launch={launch_id} could not remove temporary "
            f"symlink {link_path}: {error}",
            level="error",
        )
        raise
    else:
        log(
            f"UMSA Emu: launch={launch_id} removed temporary CHD symlink: "
            f"{link_path}",
            level="debug",
        )


def update_dialog(dialog, percent, msg):
    if dialog:
        dialog.update(percent, msg)


class LaunchPreparer:
    """Prepare the ``EmuRun`` of a launch for MAME, eXoDOS, MARP and other emulators.

    The ``find_*``/``extract_*`` callables can be replaced (tests); ``None``
    uses the Core functions.
    """

    def __init__(  # noqa: PLR0913 - one parameter per collaborator
        self,
        mame_exe,
        mame_dir,
        nonmame,
        mame_ini,
        temp_dir,
        terminal,
        chdman_exe,
        find_roms: Callable | None = None,
        find_nonmame_roms: Callable | None = None,
        extract_rom: Callable | None = None,
        extract_chd: Callable | None = None,
        rom_cache: bool = False,
        cache_layout: CacheLayout | None = None,
        dat_db=None,
        choose_system: Callable[[list], str] | None = None,
    ):
        self.mame_exe = mame_exe
        self.mame_dir = mame_dir
        self.nonmame = nonmame
        self.mame_ini = mame_ini
        self.temp_dir = temp_dir
        self.terminal = terminal
        self.chdman_exe = chdman_exe
        self._find_roms = find_roms
        self._find_nonmame_roms = find_nonmame_roms
        self._extract_rom = extract_rom
        self._extract_chd = extract_chd
        # Setting rom_cache: copy archives that are started directly.
        self.rom_cache = rom_cache
        self._cache_layout = cache_layout
        # dat.db with the machine index; without it MAME starts without the cache.
        self.dat_db = dat_db
        # Asks for the system folder of the Batocera layout when a set can go
        # to several; without it the first one is used.
        self._choose_system = choose_system

    @property
    def cache_layout(self):
        if self._cache_layout is not None:
            return self._cache_layout
        return CacheLayout(self.temp_dir)

    @cache_layout.setter
    def cache_layout(self, layout):
        """Set the ROM cache layout (``None``: flat layout in ``temp_dir``)."""
        self._cache_layout = layout

    def run_layout(self, emurun, write=False):
        """Return the ROM cache layout of this launch.

        In the Batocera layout it is bound to one system folder: the one
        that holds the set already, else the proposal of the mapping. With
        ``write`` (files of the set are about to be put into the cache) the
        user chooses when the set can go to several folders and lies in
        none; ``emurun.cache_system`` keeps the decision.

        Raises:
            CacheCopyCancelled: The user cancelled the choice.
        """

        layout, swl_name = self.cache_layout, emurun.swl_name
        if not layout.batocera or not swl_name:
            return layout
        systems = self._possible_systems(layout, emurun)
        if not emurun.cache_system:
            if len(systems) == 1:
                system = systems[0]
            else:
                system = cached_system(
                    layout, emurun, systems, self.mame_ini.get('rompath', [])) or ''
            if not system and write:
                system = self._choose_system(systems) if self._choose_system else systems[0]
                log(f'UMSA cache: {swl_name}/{emurun.set_name} goes to {system}', level='debug')
            emurun.cache_system = system
        first = emurun.cache_system or systems[0]
        return layout.bound(swl_name, [first, *(name for name in systems if name != first)])

    def _possible_systems(self, layout, emurun):
        """Return the system folders the set can go to, the proposal first."""

        name = emurun.set_name
        systems = layout.systems(emurun.swl_name, emurun.source, name)
        if emurun.swl_name != 'mame' or len(systems) < 2 or not bios_folders(layout, systems):
            return systems
        with self._machine_index() as index:
            return systems_by_bios(layout, systems, index, name)

    def extract_folder(self, emurun, write=False):
        """Return the folder of the extracted set (``write`` as in :meth:`run_layout`)."""

        return self.run_layout(emurun, write).extract_dir(
            emurun.swl_name, emurun.set_name, emurun.source)

    def prepare_exodos_run(self, emurun, emu_infos):
        """Prepare ``emurun`` for eXoDOS (``alt`` launcher if set).

        Linux/macOS: through the terminal (mode 2). Windows: the batch file
        directly from its folder (mode 0, own console window).
        """
        alt = "shell"
        if 'alt' in emu_infos.get('exe', ''):
            alt = "alt"
        find_nonmame = self._find_nonmame_roms
        if find_nonmame is None:
            find_nonmame = find_nonmame_roms
        find_nonmame(emurun, self.nonmame, alt)
        emurun.args = []
        script = emurun.emu_exe
        if process_module.is_windows() and script:
            # cmd may read "/eXoDOS" of a mixed path as a switch; the
            # scripts use paths relative to their own folder.
            script = ntpath.normpath(script)
            emurun.emu_exe = script
            emurun.working_dir = ntpath.dirname(script)
            emurun.emulation_start = 0
        else:
            emurun.emulation_start = 2

    def prepare_marp_run(self, emurun, emu_infos):
        """Prepare ``emurun`` for a MARP replay; downloads the ``.inp`` file.

        The file goes to ``input_directory`` of the MAME options (MAME's
        default ``inp`` below the working folder when mame.ini has none).
        """
        emurun.emu_exe = self.mame_exe
        input_dir = self.mame_ini.get('input_directory', '')
        inp_file = marp_download(emu_infos['marp_dl'], input_dir)
        emurun.args = [
            emu_infos['set_name'], "-playback", inp_file, "-exit_after_playback"]

    def prepare_mame_run(self, emurun, ggdb, actset, dialog=None, wait=None):
        """Set ``emurun.args`` and ``state_subdir`` for MAME and the set ``actset``.

        With ``rom_cache`` and a machine index the sets MAME needs are copied
        into the cache and ``-rompath`` lists them before the original rompath;
        without ``rom_cache`` only the cache folders of downloaded sets are
        added. ``emurun.zips``/``chds`` get the files of the set itself (from
        the rompath, else the cache); both stay empty when none was found.
        Raises like :func:`umsa_core.launch.rom_cache.copy_to_cache`, and
        :class:`umsa_core.launch.cmdline.MissingXmlData` when a software-list set
        finds no machine index or hash file.
        """
        emurun.emu_exe = self.mame_exe
        arcade = actset['swl_name'] == 'mame'
        gb64 = actset['swl_name'].startswith('gb64_')
        index = open_index(self.dat_db) if not gb64 and self.dat_db else None
        try:
            if arcade:
                emurun.args = actset['name']
            elif gb64:
                filename = gb64_archive(
                    self.nonmame['gb64'], actset['name'], emurun.gb64_zip_path)
                emurun.zips = [filename] if os.path.isfile(filename) else []
                emurun.chds = []
                if use_cached_archive(emurun, self.run_layout(emurun)):
                    filename = emurun.zips[0]
                emurun.args = [
                    'c64p', f"-{actset['swl_name'][-4:]}", filename]
            else:
                if dialog is not None:
                    dialog.update(20, 'create swl options...')
                emurun.args = get_cmd_line_options(
                    ggdb.games, index, self.mame_ini.get('hashpath', []),
                    actset['name'], actset['machine_name'], actset['swl_name'])
            emurun.state_subdir = state_subdir(actset, emurun.args)
            if not gb64:
                self._find_mame_set(emurun)
                if self.rom_cache:
                    self._cache_mame_roms(emurun, actset, index, dialog, wait)
                else:
                    self._add_downloaded_roots(emurun, actset, index)
        finally:
            if index is not None:
                index.connection.close()

    def _find_mame_set(self, emurun):
        """Fill ``emurun.zips``/``chds`` with the files of the set (rompath, else ROM cache)."""

        find_roms_func = self._find_roms or find_roms
        find_roms_func(emurun, self.mame_ini.get('rompath', []))
        use_cached_archive(emurun, self.run_layout(emurun))

    @staticmethod
    def _with_rompath(emurun, roots, rom_paths):
        args = [emurun.args] if isinstance(emurun.args, str) else list(emurun.args)
        emurun.args = [*args, '-rompath', ';'.join([*roots, *rom_paths])]

    def _add_downloaded_roots(self, emurun, actset, index):
        """Add ``-rompath`` with the cache folders of downloaded sets, when there are any."""

        arcade = actset['swl_name'] == 'mame'
        roots = downloaded_mame_roots(
            index, actset['name'] if arcade else actset['machine_name'],
            None if arcade else (actset['swl_name'], actset['name']),
            self.run_layout(emurun), self.mame_ini, emurun.source,
            clone=emurun.set_clone if arcade else None)
        if roots:
            self._with_rompath(emurun, roots, self.mame_ini.get('rompath', []))

    @contextmanager
    def _machine_index(self, wanted=True):
        """Yield the machine index, ``None`` without one or when it is not ``wanted``."""

        index = open_index(self.dat_db) if wanted and self.dat_db else None
        try:
            yield index
        finally:
            if index is not None:
                index.connection.close()

    def _set_archives(self, emurun, index, layout):
        """Return the set's own zip (``None`` without one) and the zips of its parent, BIOS and device sets.

        Looks beside the own zip, in the rompath and in the ROM cache ``layout``. The
        ``index`` names the sets of a ``mame`` set; without it, and for a
        software list, only the parent is known.
        """

        swl_name = emurun.swl_name
        subfolder = '' if swl_name == 'mame' else swl_name
        folders = [os.path.join(path, subfolder) for path in self.mame_ini.get('rompath', [])]

        def find(name, folders):
            return (find_in_rompath(f'{name}.zip', folders)
                    or layout.find_archive(swl_name, name, f'{name}.zip', emurun.source))

        name = emurun.set_name
        own = emurun.zips[0] if emurun.zips else find(name, folders)
        if swl_name == 'mame' and index is not None:
            names = required_zips(index, name)[1:]
        else:
            names = [emurun.set_clone] if emurun.set_clone and emurun.set_clone != name else []
        beside = [os.path.dirname(own)] if own else []
        found = (find(other, [*beside, *folders]) for other in names)
        return own, [path for path in found if path is not None]

    def _read_roms(self, emurun, index, dialog=None, wait=None):
        """Return the files of the complete set of ``emurun`` from the MAME XML, ``None`` without a list.

        With ``wait`` the read runs in a worker thread, so a slow
        ``mame.xml`` can be cancelled.
        """

        hash_paths = self.mame_ini.get('hashpath', [])
        name = emurun.set_name
        if emurun.swl_name != 'mame':
            hash_file = find_hash_file(hash_paths, emurun.swl_name)
            software = load_software(hash_file, name) if hash_file else None
            return software_roms(software) if software is not None else None
        devices = required_devices(index, name) if index is not None else ()
        stop = threading.Event()

        def read():
            return read_set_roms(
                name, hash_paths, self.mame_exe, self.mame_dir, devices, stop.is_set)

        if wait is None:
            return read()
        try:
            return run_in_background(
                read, wait, dialog.iscanceled if dialog else None, ROM_LIST_POLL_MS)
        except CallCancelled as error:
            raise CacheCopyCancelled(f'reading the files of {name} cancelled') from error
        finally:
            stop.set()

    def _has_no_roms(self, emurun, index):
        """Return whether MAME knows the set of ``emurun`` and lists no ROM: there is no zip of it."""

        if emurun.swl_name == 'mame':
            row = index.get_mame_machine(emurun.set_name) if index is not None else None
            return row is not None and not row['has_roms']
        hash_file = find_hash_file(self.mame_ini.get('hashpath', []), emurun.swl_name)
        software = load_software(hash_file, emurun.set_name) if hash_file else None
        return software is not None and not software_roms(software)

    def _plan_set(self, emurun, index, own, others, dialog=None, wait=None, game_roms=None):
        """Return the :class:`umsa_core.launch.set_builder.SetPlan` of ``emurun``, ``None`` without a file list.

        ``game_roms`` are the files the emulator itself lists for the set
        (Supermodel): those have to be there, the files MAME lists on top are
        taken when they are found, and nothing else may be in the zip.
        """

        roms = self._read_roms(emurun, index, dialog, wait)
        if game_roms is not None:
            roms = [*game_roms, *(replace(rom, role=ROM_OPTIONAL) for rom in roms or ())]
        if not roms:
            return None
        return plan_set(roms, own, others, exact=game_roms is not None)

    def _build_set(self, emurun, plan, dialog, wait):
        name = emurun.set_name
        return build_set(plan, self.run_layout(emurun, write=True).archive_path(
            emurun.swl_name, name, f'{name}.zip', emurun.source), dialog, wait)

    def find_set(self, emurun, dialog=None, wait=None, game_roms=None):
        """Fill ``emurun.zips``/``chds`` of a set for another emulator (rompath, else ROM cache).

        A clone without a zip of its own (merged sets) is built from its
        parent's zip into the ROM cache, also while the setting ``rom_cache``
        is off: no emulator could start it otherwise. ``game_roms`` as in
        :meth:`_plan_set`. Raises like :func:`umsa_core.launch.set_builder.build_set`.
        """

        (self._find_roms or find_roms)(emurun, self.mame_ini.get('rompath', []))
        clone = emurun.set_clone
        if not emurun.zips and clone and clone != emurun.set_name:
            with self._machine_index(emurun.swl_name == 'mame') as index:
                own, others = self._set_archives(emurun, index, self.run_layout(emurun))
                if any(os.path.basename(path) == f'{clone}.zip' for path in others):
                    plan = self._plan_set(emurun, index, own, others, dialog, wait, game_roms)
                    if plan is not None and plan.startable:
                        emurun.zips = [self._build_set(emurun, plan, dialog, wait)]
        use_cached_archive(emurun, self.run_layout(emurun))

    def download_plan(self, emurun, links, machine=None):
        """Return the downloads that fill the missing files of ``emurun``.

        See :func:`umsa_core.launch.rom_links.download_plan`. A set without
        ROMs (CHDs only, or no files at all) is never missing.

        ``machine`` is the MAME machine of a software-list start with MAME.
        Opens the machine index for the parent, BIOS and device sets. When
        files of the set's own list are missing, the user chooses their
        folder (:meth:`run_layout`).

        Raises:
            CacheCopyCancelled: The user cancelled the choice.
        """

        swl_name = emurun.swl_name or ''
        layout = self.run_layout(emurun)
        with self._machine_index(
                swl_name == 'mame' or (machine and swl_name not in NONMAME)) as index:

            def is_complete(swl, name):
                run = emurun
                if (swl, name) != (emurun.swl_name, emurun.set_name):
                    run = EmuRun(swl_name=swl, set_name=name)
                if self._has_no_roms(run, index):
                    return True
                own, others = self._set_archives(run, index, layout)
                if own is None and not others:
                    return False
                plan = self._plan_set(run, index, own, others)
                return plan is not None and plan.complete

            def plan_for(target_layout):
                return download_plan(
                    emurun, links, target_layout, self.mame_ini.get('rompath', []),
                    index=index, machine=machine, is_complete=is_complete)

            plan = plan_for(layout)
            system = os.path.join(
                layout.temp_dir, layout.system_dir(swl_name, emurun.source), '')
            if any(entry.target.startswith(system) for entry in plan):
                chosen = self.run_layout(emurun, write=True)
                if chosen.system_dir(swl_name) != layout.system_dir(swl_name):
                    return plan_for(chosen)
            return plan

    def cache_archives(self, emurun, dialog=None, wait=None, game_roms=None):
        """Put the archives of ``emurun`` into the ROM cache (:func:`umsa_core.launch.rom_cache.cache_archives`).

        The zip gets every file of the set, taken from its own, parent, BIOS
        and device zips; a zip that has them all is copied. When MAME's file
        list or a file of the set is missing, the zips are copied as they
        are: with the machine index the set and the sets it needs, without
        one (no DAT scan) only its own. ``game_roms`` as in :meth:`_plan_set`.
        Raises like :func:`umsa_core.launch.set_builder.build_set`.
        """

        mame = emurun.swl_name == 'mame'
        layout = self.run_layout(emurun, write=bool(emurun.zips or emurun.chds))
        with self._machine_index(mame) as index:
            complete_zip = ''
            if emurun.zips and emurun.swl_name not in NONMAME:
                own, others = self._set_archives(emurun, index, layout)
                plan = None
                if others or game_roms is not None:
                    plan = self._plan_set(emurun, index, own, others, dialog, wait, game_roms)
                if plan is not None and plan.startable and not plan.misses(ROM_MERGED):
                    complete_zip = self._build_set(emurun, plan, dialog, wait)
            if mame and index is None and not complete_zip:
                log('UMSA Emu: no machine index (DAT scan), the ROM cache copies only '
                    f'{emurun.set_name}.zip', level='info')
            cache_archives(emurun, layout, dialog, wait, index=index,
                           rom_paths=self.mame_ini.get('rompath', []), complete_zip=complete_zip)

    def _cache_mame_roms(self, emurun, actset, index, dialog, wait):
        """Copy the sets of the machine index into the cache and add ``-rompath`` to the arguments."""

        if index is None:
            log('UMSA Emu: no machine index (DAT scan), MAME starts without the ROM cache',
                level='info')
            return
        arcade = actset['swl_name'] == 'mame'
        rom_paths = self.mame_ini.get('rompath', [])
        names = required_zips(index, actset['name']) if arcade else []
        # without a file to copy there is nothing to ask
        write = bool(emurun.zips or emurun.chds or any(
            find_in_rompath(f'{name}.zip', rom_paths) for name in names))
        layout = self.run_layout(emurun, write)
        if dialog is not None:
            dialog.update(30, 'caching roms/chds...')
        roots = cache_mame_roms(
            index, actset['name'] if arcade else actset['machine_name'],
            None if arcade else (actset['swl_name'], actset['name']),
            layout, self.mame_ini, dialog, wait, emurun.source)
        if roots:
            self._with_rompath(emurun, roots, rom_paths)

    def demul(self, emurun):
        """Set the Demul arguments ``-run=[dc,naomi,awave,...] -rom=``.

        Raises:
            EmulatorSetupError: Demul does not list the set, or ``-listroms`` failed.
        """
        params = []
        if emurun.swl_name == 'dc' and emurun.chds:
            params.extend(['-run=dc', f'-image={emurun.chds[0]}'])
        else:
            # The -listroms section of the set is the -run= value.
            try:
                listroms = subprocess.check_output(
                    [emurun.emu_exe, '-listroms'],
                    timeout=DEMUL_LISTROMS_TIMEOUT,
                    encoding='utf-8', errors='replace',
                    **process_module.hidden_console_kwargs())
            except (OSError, subprocess.SubprocessError) as error:
                raise EmulatorSetupError(
                    f'demul -listroms failed: {error}', QUERY_FAILED) from error
            section = _demul_section(listroms, emurun.set_name)
            if section == "Atomiswave":
                section = "awave"
            if section is None:
                raise EmulatorSetupError(
                    f"{emurun.set_name!r} is not in Demul's rom list", UNSUPPORTED)
            params.extend([
                f'-run={section.lower()}',
                f'-rom={emurun.set_name}'
            ])
        emurun.args = params

    @staticmethod
    def _supermodel_roms(emurun):
        """Return the files ``Games.xml`` lists for the set, ``None`` without a readable ``Games.xml``.

        Raises:
            EmulatorSetupError: The installed Supermodel does not know the set.
        """

        path = supermodel.find_games_xml(emurun.emu_exe, emurun.working_dir)
        games = supermodel.load_games(path) if path else None
        if games is None:
            log('UMSA Emu: no Games.xml of Supermodel found, using the files MAME lists',
                level='info')
            return None
        if emurun.set_name not in games:
            raise EmulatorSetupError(f'{emurun.set_name!r} is not in {path}', UNSUPPORTED)
        return games[emurun.set_name]

    def fsuae(self, emurun):
        """Set the FS-UAE arguments.

        args: --floppies_dir=<temp_dir> --floppy_drive_0=disk1 ...
              --floppy_image_0=disk1 --floppy_image_1=disk2 ...
        or    --cdrom-drive-0=path/to/cd-image = cue/iso

        Raises:
            EmulatorSetupError: There is neither a disk image nor a CD.
        """
        params = []
        models = {'amigaaga_flop': "A1200", 'cd32': "CD32", 'cdtv': "CDTV"}
        try:
            params.append(f"--amiga_model={models[emurun.swl_name]}")
        except KeyError:
            params.append('--amiga_model=A500')
        if emurun.chds and emurun.chds[0]:
            params.append(f'--cdrom-drive-0={emurun.chds[0]}')
            emurun.args = params
            return
        params.append(f'--floppies_dir={emurun.folder}')
        files = self._floppy_files(emurun)
        if not files:
            raise EmulatorSetupError(
                'FS-UAE needs disk images or a CD (a WHDLoad .lha starts only '
                'with fs-uae-launcher)', UNSUPPORTED)
        for count, file_name in enumerate(files):
            # All images, so switching disks in fs-uae is available.
            image = os.path.join(emurun.folder, file_name)
            params.append(f'--floppy_image_{count}={image}')
            # FS-UAE has up to 4 floppy drives.
            if count <= 3:
                params.append(f'--floppy_drive_{count}={image}')
        emurun.args = params

    @staticmethod
    def _floppy_files(emurun):
        """Return the disk images of the extracted folder; an m3u stands for the disks it lists."""

        names = []
        for name in emurun.extract_files or []:
            if name.lower().endswith('.m3u'):
                with open(os.path.join(emurun.folder, name), encoding='utf-8', errors='replace') as handle:
                    names.extend(line.strip() for line in handle if line.strip())
            else:
                names.append(name)
        return names

    def _prepare_chd_directory_symlink(self, emurun):
        """Link the CHD folder beside the ROM ZIP if needed; return the link or ``None``.

        The link is a symlink, on Windows a directory junction (local drives
        only). It is recorded in ``emurun`` so only this launch removes it.

        Raises:
            OSError: When a file is missing or another path is in the way.
        """

        launch_id = emurun.launch_id or "unknown"
        chds = emurun.chds or []
        zips = emurun.zips or []
        if emurun.extractcd is not None:
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink skipped: "
                "CHD was extracted",
                level="debug",
            )
            return None
        if not chds or not chds[0]:
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink skipped: "
                "no CHD was discovered",
                level="debug",
            )
            return None
        if not zips or not zips[0]:
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink skipped: "
                "no ROM ZIP was discovered",
                level="debug",
            )
            return None

        chd_file = Path(chds[0]).resolve(strict=True)
        if not chd_file.is_file():
            raise FileNotFoundError(f"CHD file does not exist: {chd_file}")
        zip_file = Path(os.path.abspath(zips[0]))
        if not zip_file.is_file():
            raise FileNotFoundError(f"ROM ZIP does not exist: {zip_file}")

        link_path = zip_file.with_suffix("")
        source_dir = chd_file.parent
        if os.path.realpath(link_path) == str(source_dir):
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink not needed: "
                f"ROM set directory {link_path} already contains CHD "
                f"directory {source_dir}",
                level="debug",
            )
            return None

        if (link_path / chd_file.name).is_file() and not link_path.is_symlink():
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink not needed: "
                f"{link_path} has a copy of {chd_file.name}",
                level="debug",
            )
            return None

        if os.path.lexists(link_path):
            if (_is_directory_link(os.lstat(link_path))
                    and os.path.realpath(link_path) == str(source_dir)):
                log(
                    f"UMSA Emu: launch={launch_id} reusing existing CHD "
                    f"symlink {link_path} -> {source_dir}",
                    level="debug",
                )
                return str(link_path)
            raise FileExistsError(
                f"refusing to replace existing path: {link_path}"
            )

        _create_directory_link(source_dir, link_path)
        info = os.lstat(link_path)
        emurun.chd_directory_symlink = (
            str(link_path), info.st_dev, info.st_ino)
        log(
            f"UMSA Emu: launch={launch_id} created temporary CHD symlink "
            f"{link_path} -> {source_dir}",
            level="debug",
        )
        return str(link_path)

    def cleanup_symlinks(self, emurun):
        """Remove only symlinks owned by this launch operation."""

        _remove_owned_symlink(emurun)

    def other_emulator(self, emurun, emu_infos, dialog=None, sleep=None, wait=None):  # noqa: C901, PLR0912, PLR0915 - one branch per preparation step
        """Prepare ``emurun`` for a non-MAME emulator.

        Finds the files, extracts or caches them and sets the arguments.
        ``dialog`` shows the progress and can cancel; ``wait``
        (:data:`umsa_core.abort.Wait`) stops an extraction or a copy on a
        shutdown request.

        Raises:
            RomNotFoundError: No file of the set was found.
            EmulatorSetupError: The emulator cannot start the files.
            BadZipFile: The ROM ZIP is damaged or empty.
            CHDExtractionError: chdman is missing or failed.
            CHDExtractionCancelled: The user cancelled the CHD extraction.
            CacheCopyCancelled: The user cancelled the ZIP extraction, the
                copy into the ROM cache or the choice of its system folder.
            ShutdownRequested: The host asks to stop.
            OSError: A file, the ROM cache or the CHD folder link could not be
                read or written, or chdman could not be started.
        """
        update_dialog(dialog, 10, 'searching roms/chds...')

        emurun.folder = self.extract_folder(emurun)
        emurun.emu_exe = emu_infos['exe']
        emurun.working_dir = emu_infos['dir']
        if 'mode' in emu_infos:
            emurun.emulation_start = emu_infos['mode']

        launch_id = emurun.launch_id or "unknown"
        log(
            f'UMSA Emu: launch={launch_id} preparing emulator='
            f'{emu_infos.get("name", "")!r} exe={emu_infos.get("exe", "")!r} '
            f'swl={emurun.swl_name!r} set={emurun.set_name!r} '
            f'mode={emurun.emulation_start} '
            f'extract={not emu_infos.get("zip", False)}',
            level='debug',
        )
        log(
            f'UMSA Emu: launch={launch_id} searching for non-MAME source '
            f'{emurun.swl_name!r}',
            level='debug',
        )
        find_nonmame = self._find_nonmame_roms
        if find_nonmame is None:
            find_nonmame = find_nonmame_roms
        exe_lower = emu_infos['exe'].lower()
        supermodel_set = emurun.swl_name == 'mame' and supermodel.is_supermodel(exe_lower)
        game_roms = self._supermodel_roms(emurun) if supermodel_set else None
        if emurun.swl_name in NONMAME:
            find_nonmame(emurun, self.nonmame)
            use_cached_archive(emurun, self.run_layout(emurun))
        else:
            self.find_set(emurun, dialog, wait, game_roms)

        zips = emurun.zips or []
        chds = emurun.chds or []
        log(
            f"UMSA Emu: launch={launch_id} ROM/CHD search complete: "
            f"zips={zips!r} chds={chds!r}",
            level="debug",
        )
        if not zips + chds:
            raise RomNotFoundError(
                f'no ROM/CHD of {emurun.swl_name!r}/{emurun.set_name!r}')
        emurun.hash_paths = self.mame_ini.get('hashpath', [])
        # Supermodel only reads zips.
        start_archive = emu_infos.get('zip', False) or supermodel_set
        # WHDLoad games are .lha archives that only fs-uae-launcher starts, as
        # they are; FS-UAE itself gets every disk of the extracted set as an option.
        whdload = 'whdload' in emurun.swl_name
        fsuae = 'fs-uae' in exe_lower and 'fs-uae-launcher' not in exe_lower
        # A set that is assembled from chips cannot start from its archive.
        build_zip = bool(start_archive and zips and zips[0] and set_needs_build(emurun))
        extract_zip = (not start_archive or build_zip or fsuae) and not whdload
        if whdload:
            start_archive = True
        if extract_zip:
            log(
                f"UMSA Emu: launch={launch_id} extraction requested "
                f"for ZIPs={zips!r} CHDs={chds!r}",
                level="debug",
            )
            if (zips and zips[0]) or (not start_archive and chds and chds[0]):
                emurun.folder = self.extract_folder(emurun, write=True)
            if zips and zips[0]:
                update_dialog(dialog, 20, 'extracting zip...')
                extract_rom_func = self._extract_rom
                if extract_rom_func is None:
                    extract_rom_func = extract_rom
                extract_rom_func(emurun, dialog, wait)
            if not start_archive and chds and chds[0]:
                update_dialog(dialog, 20, 'extracting chd...')
                extract_chd_func = self._extract_chd
                if extract_chd_func is None:
                    extract_chd_func = extract_chd
                extract_chd_func(emurun, self.chdman_exe, sleep, dialog, wait)
            log(
                f"UMSA Emu: launch={launch_id} extraction complete: "
                f"extract_files={emurun.extract_files!r} "
                f"extractcd={emurun.extractcd!r}",
                level="debug",
            )
            if emurun.extract_files:
                emurun.args = os.path.join(
                    emurun.folder, emurun.extract_files[0])
            elif emurun.extractcd is not None:
                emurun.args = emurun.extractcd[0]
        else:
            if self.rom_cache:
                update_dialog(dialog, 20, 'caching roms/chds...')
                self.cache_archives(emurun, dialog, wait, game_roms)
                zips = emurun.zips or []
                chds = emurun.chds or []
            if zips and zips[0]:
                emurun.args = zips[0]
                emurun.archive_choices = existing_files(emurun)
            elif chds and chds[0]:
                emurun.args = chds[0]
            log(
                f"UMSA Emu: launch={launch_id} direct-start selected "
                f"argument={emurun.args!r}",
                level="debug",
            )

        if emurun.swl_name == 'mame' and emu_infos.get('zip', False):
            try:
                self._prepare_chd_directory_symlink(emurun)
            except OSError as error:
                log(
                    f"UMSA Emu: launch={launch_id} CHD symlink preparation "
                    f"failed for swl={emurun.swl_name!r} "
                    f"set={emurun.set_name!r}: {error}",
                    level="error",
                )
                raise
        else:
            reason = (
                "software list is not mame"
                if emurun.swl_name != 'mame'
                else "extraction is enabled"
            )
            log(
                f"UMSA Emu: launch={launch_id} CHD symlink skipped: {reason}",
                level="debug",
            )

        if 'demul' in exe_lower:
            self.demul(emurun)
        elif 'fs-uae-launcher' in exe_lower:
            launcher_zips = emurun.zips or []
            if not launcher_zips:
                raise EmulatorSetupError(
                    'fs-uae-launcher needs a zip, found only CHDs', UNSUPPORTED)
            emurun.emulation_start = 2
            emurun.args = ['--no-gui', '--config:amiga-model=A1200', launcher_zips[0]]
        elif fsuae:
            self.fsuae(emurun)

        log(
            f"UMSA Emu: launch={launch_id} preparation complete: "
            f"emulator={emu_infos.get('name', '')!r} "
            f"exe={emurun.emu_exe!r} "
            f"working_dir={emurun.working_dir!r} "
            f"args={emurun.args!r}",
            level="debug",
        )
