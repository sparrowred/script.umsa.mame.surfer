"""Batocera system folder of one launch: the possible folders and the one that holds the set already."""

from __future__ import annotations

import glob
import os
import posixpath
from typing import Sequence

from ..mame_xml import required_zips
from .chd_extractor import CHD_FOLDER_SUFFIX
from .emurun import EmuRun
from .rom_cache import FBNEO_SYSTEM, CacheLayout, find_in_rompath
from .rom_finder import relative_name


def bios_folders(layout: CacheLayout, systems: Sequence[str]) -> dict[str, set[str]]:
    """Return ``{system folder: BIOS sets}`` of the ``systems`` that take only sets of these BIOSes."""

    found: dict[str, set[str]] = {}
    for name, folders in layout.batomame.items():
        # driver sources and software lists have an extension, set names do not
        if '.' not in name:
            for folder in set(folders).intersection(systems):
                found.setdefault(folder, set()).add(name)
    return found


def systems_by_bios(layout: CacheLayout, systems: Sequence[str], index, set_name: str) -> list[str]:
    """Return the ``systems`` that fit the BIOS of an arcade set.

    Drivers of several boards list more folders than a set can use; FBNeo's
    folder stays, it does not come from the driver. Without a machine
    ``index`` (:func:`umsa_core.mame_xml.open_index`), or when it does not
    know the set, all ``systems`` stay.
    """

    limited = bios_folders(layout, systems)
    if not limited or index is None or index.get_mame_machine(set_name) is None:
        return list(systems)
    needed = set(required_zips(index, set_name))
    fitting = ({system for system in systems if needed & limited.get(system, set())}
               or set(systems) - set(limited))
    if not fitting - {FBNEO_SYSTEM}:
        return list(systems)
    return [system for system in systems if system in fitting or system == FBNEO_SYSTEM]


def cached_system(layout: CacheLayout, emurun: EmuRun, systems: Sequence[str],
                  rom_paths: Sequence[str] = ()) -> str | None:
    """Return the first of ``systems`` that holds files of the set, ``None`` when none does.

    A clone without a zip of its own in ``rom_paths`` (merged sets) goes to
    the folder of its parent.
    """

    swl_name, set_name = emurun.swl_name or '', emurun.set_name or ''
    relative = relative_name(emurun) or f'{set_name}.zip'
    names = [(set_name, posixpath.basename(relative))]
    clone = emurun.set_clone
    if (clone and clone != set_name
            and find_in_rompath(relative.replace('/', os.sep), rom_paths) is None):
        names.append((clone, f'{clone}.zip'))
    for name, filename in names:
        for system in systems:
            if _holds(layout.bound(swl_name, [system]), swl_name, name, filename):
                return system
    return None


def _holds(layout, swl_name, set_name, filename):
    """Return whether the system folder of ``layout`` has a copy or an extraction of the set."""

    extracted = layout.extract_dir(swl_name, set_name)
    disks = os.path.dirname(layout.archive_path(swl_name, set_name, 'disk.chd', chd=True))
    return (layout.find_archive(swl_name, set_name, filename) is not None
            or os.path.isdir(extracted) or os.path.isdir(extracted + CHD_FOLDER_SUFFIX)
            or bool(glob.glob(os.path.join(glob.escape(disks), '*.chd'))))
