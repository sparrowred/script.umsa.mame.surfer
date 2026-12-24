"""Run state of one emulator launch (``Emulation.emurun``)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from ..logging import log
from ..swl_xml import find_hash_file, load_software


@dataclass
class EmuRun:
    """Run state of one launch: what to start and what the preparation found.

    Filled by ``new_emurun``, then by ``rom_finder``, ``rom_cache``, the
    extractors, ``LaunchPreparer`` and ``VgmPlayer``; ``Emulation`` starts it.

    Attributes:
        launch_id: Short id that ties the log lines of one launch together.
        emulation_start: 0 normal, 1 watch (output captured), 2 fallback
            (through the terminal command).
        source: MAME driver source file; picks the Batocera system folder of
            arcade sets.
        set_clone: Set name of the parent of a clone, else ``None``.
        disks: ``{'disk': name}`` of every CHD of a software-list set, read from
            its hash file; empty without one.
        disc: Name of the CHD the user chose from ``disks``; empty without a
            choice.
        hash_paths: Directories of the MAME software-list XML files (``hashpath``
            of mame.ini); filled before a ROM zip is extracted.
        zips: Found ROM zips; after a ROM cache copy the cached paths.
        chds: Found CHDs; after a ROM cache copy the cached paths.
        source_zips: The zips before the ROM cache copy.
        source_chds: The CHDs before the ROM cache copy.
        folder: Extraction folder of the set.
        cache_system: Batocera system folder of this launch in the ROM cache;
            empty while it is not decided.
        args: Emulator arguments: a list, or one string (a single file or
            the MAME set name). ``None`` until a preparation sets them.
        state_subdir: Save state folder of the set below MAME's state folder.
        extract_files: File names of the extracted ROM zip; ``None`` when no
            zip was extracted.
        archive_choices: File names in the existing extraction folder offered
            next to the archive when it is started; ``None`` without any.
        extractcd: Absolute path of the launch file of the extracted CHD
            (one-element list); ``None`` when no CHD was extracted.
        env: Environment of the emulator process; ``None`` = inherit.
        hide_console: Start without a console window (Windows).
        chd_directory_symlink: ``(path, st_dev, st_ino)`` of the CHD folder
            link this launch created; only this launch removes it.
        exodos_app_path: ``ApplicationPath`` of the eXoDOS game from the
            stored mapping (``/`` separators, relative to the eXoDOS root);
            empty without a mapping.
        exodos_zip_name: Archive name of the eXoDOS game stored by the
            eXoDOS scan (in ``eXo/eXoDOS/``); empty without a mapping.
        gb64_zip_path: Archive of the GB64 game stored by the GB64 scan
            (relative to the GB64 root); empty without a row.
    """

    launch_id: str = ''
    emulation_start: int = 0
    working_dir: str = ''
    swl_name: str | None = ''
    set_name: str | None = ''
    source: str | None = None
    description: str | None = None
    publisher: str | None = None
    set_clone: str | None = None
    disks: list = field(default_factory=list)
    disc: str = ''
    hash_paths: list = field(default_factory=list)
    zips: list = field(default_factory=list)
    chds: list = field(default_factory=list)
    source_zips: list = field(default_factory=list)
    source_chds: list = field(default_factory=list)
    folder: str = ''
    cache_system: str = ''
    emu_exe: str = ''
    args: Any = None
    state_subdir: str | None = None
    extract_files: list | None = None
    archive_choices: list | None = None
    extractcd: list | None = None
    env: dict | None = None
    hide_console: bool = False
    chd_directory_symlink: tuple | None = None
    exodos_app_path: str = ''
    exodos_zip_name: str = ''
    gb64_zip_path: str = ''


def _software_disks(hash_paths, swl_name, set_name) -> list:
    """Return ``{'disk': name}`` of every CHD of the software-list set, ``[]`` without a hash entry."""

    if not swl_name or swl_name == 'mame':
        return []
    hash_file = find_hash_file(hash_paths, swl_name)
    software = load_software(hash_file, set_name) if hash_file else None
    if software is None:
        return []
    return [{'disk': disk.name} for part in software.parts
            for area in part.diskareas for disk in area.disks]


def new_emurun(
        actset, games, emulation_start, working_dir, launch_id=None, dats=None,
        hash_paths=()) -> EmuRun:
    """Return the run state of a launch of the selected set ``actset``.

    ``games`` is the game repository (``DBMod.games``); without one the
    clone name stays empty. The disks come from the hash file of the set in
    ``hash_paths``. ``dats`` (``DBMod.dats``) supplies the
    eXoDOS script and archive of an eXoDOS set and the stored archive of a
    GB64 set; a missing row or a read error leaves ``exodos_app_path``,
    ``exodos_zip_name`` or ``gb64_zip_path`` empty.
    """

    emurun = EmuRun(
        launch_id=launch_id or uuid4().hex[:8],
        emulation_start=emulation_start,
        working_dir=working_dir,
        swl_name=actset.get('swl_name'),
        set_name=actset.get('name'),
        source=actset.get('source'),
        description=actset.get('gamename'),
        publisher=actset.get('publisher'),
        set_clone=games.get_set_name(actset.get('clone')) if games else None,
        disks=_software_disks(hash_paths, actset.get('swl_name'), actset.get('name')),
    )
    if actset.get('swl_name') == 'exodos' and dats is not None:
        try:
            game = dats.get_exodos_game(actset['id']) or {}
            emurun.exodos_app_path = game.get('app_path') or ''
            emurun.exodos_zip_name = game.get('zip_name') or ''
        except sqlite3.Error as error:
            log(f'UMSA emurun: eXoDOS mapping not readable, using the folder listing: {error}', level='warning')
    elif (actset.get('swl_name') or '').startswith('gb64_') and dats is not None:
        try:
            emurun.gb64_zip_path = (dats.get_gb64_game(actset['id']) or {}).get('zip_path') or ''
        except sqlite3.Error as error:
            log(f'UMSA emurun: GB64 archive not readable, using Games/<set>.zip: {error}', level='warning')
    return emurun
