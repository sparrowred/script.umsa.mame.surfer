"""The files of a set: which are there, which are missing, and their download."""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core.launch.emurun import new_emurun
from umsa_core.launch.rom_download import download_file
from umsa_core.launch.rom_finder import NONMAME, find_roms, use_cached_archive
from umsa_core.launch.rom_links import load_rom_links
from umsa_core.mame_xml import required_disks


@dataclass(frozen=True)
class RomFiles:
    """What a search for the files of a set gave.

    Attributes:
        found: Paths of its archive and its CHDs.
        missing: Archives of the set and of the sets it needs, by their name below the collection.
        missing_disks: Names of the CHDs without a file.
    """

    found: list
    missing: list
    missing_disks: list


def find_files(emulation, profile, actset, machine) -> RomFiles:
    """Look for the files of ``actset`` in the ROM folders and the ROM cache; nothing is written.

    ``emulation.emurun`` holds the set afterwards, as ``Emulation.download_plan`` wants it.

    Args:
        emulation: The ``Emulation`` with the settings of the profile.
        machine: MAME machine of a software-list set (``workflow.mame_machine``).
    """

    run = new_emurun(actset, profile.games, 0, '', dats=profile.dats,
                     hash_paths=emulation.mame_ini.get('hashpath', []))
    emulation.emurun = run
    if run.swl_name in NONMAME:
        emulation.find_nonmame_roms()
    else:
        find_roms(run, emulation.rom_paths)
        use_cached_archive(run, emulation.launch_preparer.run_layout(run))
    there = {os.path.basename(path).lower() for path in run.chds}
    disks = ([disk for _set, disk in required_disks(profile.dats, run.set_name)]
             if run.swl_name == 'mame' else [disk['disk'] for disk in run.disks])
    return RomFiles(
        [*run.zips, *run.chds],
        [entry.name for entry in emulation.download_plan(None, machine)],
        [disk for disk in disks if disk and f'{disk}.chd'.lower() not in there])


class Downloads:
    """Loads missing archives into the ROM cache.

    Attributes:
        arrived: Whether :meth:`run` loaded everything.
        failed: Names of the archives it could not load.
    """

    def __init__(self, emulation, links_file) -> None:
        self._emulation = emulation
        self._links_file = links_file
        self.arrived = False
        self.failed: list[str] = []

    def plan(self, machine) -> list:
        """Return the missing archives of ``emulation.emurun`` that ``romlinks.txt`` has a source for.

        Raises:
            CacheCopyCancelled: The user cancelled the choice of the folder.
        """

        links = load_rom_links(self._links_file)
        return self._emulation.download_plan(links, machine) if links else []

    def run(self, plan, ui) -> bool:
        """Load the archives of ``plan``; return whether all arrived.

        ``ui`` is the ``launch.AskingUi`` that shows it and whose
        ``wait_download`` cancels.

        Raises:
            ShutdownRequested: It was cancelled; what is complete stays.
        """

        for number, entry in enumerate(plan, 1):
            def show(done, total, number=number, name=entry.name) -> None:
                ui.loading(number, len(plan), name, done, total)

            show(0, None)
            loaded = download_file(entry, wait=ui.wait_download, progress=show)
            ui.loaded(entry.name, loaded)
            if not loaded:
                self.failed.append(entry.name)
        self.arrived = not self.failed
        return self.arrived
