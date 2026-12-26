"""Start a set: the way from the settings to the result, and its questions as lists."""

from __future__ import annotations

import time

from umsa_core.abort import time_wait
from umsa_core.launch import workflow
from umsa_core.launch.emulation import Emulation
from umsa_core.launch.rom_cache import CacheCopyCancelled

from .rom_files import Downloads
from .settings import emulation_paths


class AskingUi(workflow.LaunchUi):
    """The questions of a launch, each one a choice from a list, and the download of missing archives.

    A program shows the lists with :meth:`_ask` and the download with
    :meth:`wait_download` and :meth:`loading`.

    Attributes:
        emulation: The ``Emulation`` of the launch, set by :func:`launch_set`.
        downloads: The ``rom_files.Downloads`` that offers archives; ``None`` offers nothing.
        not_loaded: Names of the archives a download did not bring.
    """

    emulation = None
    downloads: Downloads | None = None
    not_loaded: tuple = ()

    def _ask(self, title: str, entries: list[str]) -> int | None:
        """Return the index of the chosen entry, ``None`` when the user cancelled."""
        raise NotImplementedError

    def choose_disc(self, names):
        return self._ask('Disc to start', names)

    def choose_file(self, names):
        return self._ask('File to start', names)

    def choose_savestate(self, states):
        return self._ask('Save state', ['start without a save state'] + [
            f'{state.slot}  {time.strftime("%Y-%m-%d %H:%M", time.localtime(state.mtime))}'
            for state in states])

    def choose_system(self, systems) -> str:
        """Choose the Batocera system folder a set gets in the ROM cache.

        Raises:
            CacheCopyCancelled: The question was cancelled.
        """

        index = self._ask('Folder of the ROM cache', systems)
        if index is None:
            raise CacheCopyCancelled('selection of the ROM cache folder cancelled')
        return systems[index]

    # --- download -------------------------------------------------------------------------

    def offer_download(self, machine, set_found):
        plan = self.downloads.plan(machine) if self.downloads is not None else []
        if not plan:
            return False
        index = self._ask(f"Missing: {', '.join(entry.name for entry in plan)}",
                          ['download', 'start without a download'])
        # a cancelled question ends the start, a failed download does not
        return index is None or (index == 0 and self.load(plan))

    def load(self, plan) -> bool:
        """Load the archives of ``plan`` with :attr:`downloads`; return whether the launch ends here."""

        arrived = self.downloads.run(plan, self)
        self.not_loaded = tuple(self.downloads.failed)
        return arrived

    def wait_download(self, milliseconds: int) -> bool:
        """Wait during a download (``umsa_core.abort.Wait``); ``True`` cancels it."""
        raise NotImplementedError

    def loading(self, number: int, count: int, name: str, done: int, total: int | None) -> None:
        """Show that archive ``number`` of ``count`` has ``done`` of ``total`` bytes, ``None``: unknown."""
        raise NotImplementedError

    def loaded(self, name: str, arrived: bool) -> None:
        """Show that the download of the archive ``name`` ended."""


def launch_set(host, settings, profile, actset, emulator, ui, wait=time_wait) -> workflow.LaunchResult:
    """Start ``actset`` with ``emulator`` and wait for its end; after a download it starts again.

    Args:
        host: The ``PythonHost`` of the data.
        profile: The open profile, with ``write_status``: the run is counted.
        emulator: As ``LaunchJob.emu_infos``.
        ui: The :class:`AskingUi` of the program.
        wait: Abort-aware wait of ``umsa_core.abort``; an abort leaves the emulator running.
    """

    paths = emulation_paths(settings)
    ui.emulation = Emulation.from_settings(
        settings, paths, str(host.paths.dat_db), ui.choose_system)
    ui.downloads = downloads = Downloads(ui.emulation, host.paths.romlinks_file)
    job = workflow.LaunchJob(
        emulation=ui.emulation, db=profile, actset=actset, emu_infos=emulator,
        mame_dir=paths.mame_working_dir, emulation_start=settings.emulation_start, wait=wait)
    result = workflow.launch(job, ui)
    if result.state == workflow.DOWNLOAD and downloads.arrived:
        ui.downloads = None
        result = workflow.launch(job, ui)
    return result
