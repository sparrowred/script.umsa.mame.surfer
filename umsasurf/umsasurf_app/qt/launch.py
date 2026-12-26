"""Start a set for the window: without questions, the answer is one ``Outcome``. Without Qt."""

from __future__ import annotations

import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

from umsa_core.game_labels import make_time_nice
from umsa_core.launch import workflow
from umsa_core.launch.emulation import Emulation
from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator
from umsa_core.library import open_profile
from umsa_core.settings import EmulationPaths

from ..library.emulators import RETROPLAYER_EXE
from ..library.find import open_game

_FAILURES = {
    workflow.PREPARE_FAILED: 'The game could not be prepared',
    workflow.START_FAILED: 'The emulator could not be started',
    workflow.RUN_FAILED: 'Error during the run',
}
# lines of the output of an emulator that are shown
_OUTPUT_LINES = 12


@dataclass(frozen=True)
class Outcome:
    """How a start ended.

    Attributes:
        name: Title of the set.
        text: What to tell the user.
        failed: ``text`` is the reason of a failure.
        needs_mame: Nothing was started: only MAME could, and there is none.
    """

    name: str
    text: str
    failed: bool = False
    needs_mame: bool = False


def mame_exe(settings) -> str:
    """Return the MAME of the settings or of the ``PATH``, ``''`` without one."""

    return _paths(settings).mame_exe


def start_set(host, software_id: int, set_id: int | None, wait) -> Outcome:
    """Start a set with its default emulator and wait for the end; the run is counted.

    Args:
        host: The ``PythonHost`` of the data.
        set_id: ``None`` starts the set the frontend would open.
        wait: Abort-aware wait of ``umsa_core.abort``; an abort leaves the
            emulator running.

    Raises:
        UsageError: There is no such game.
        ProfileError: A database cannot be used.
        ValueError: The settings are no XML.
        OSError: The settings cannot be read.
        sqlite3.Error: A database cannot be read.
    """

    settings = host.settings()
    paths = _paths(settings)
    with open_profile(host.paths, settings.region_preferences, write_status=True) as profile:
        actset = open_game(profile, software_id, set_id, settings.vgm_show_machine_list).actset
        emulator = _emulator(actset, profile.emulators, bool(paths.mame_exe))
        if emulator is None:
            return Outcome(actset['gamename'], 'There is no MAME to start it with.',
                           failed=True, needs_mame=True)
        emulation = Emulation.from_settings(
            settings, paths, str(host.paths.dat_db), lambda systems: systems[0])
        result = workflow.launch(workflow.LaunchJob(
            emulation=emulation, db=profile, actset=actset, emu_infos=emulator,
            mame_dir=paths.mame_working_dir, emulation_start=settings.emulation_start,
            wait=wait), workflow.LaunchUi())
    return _outcome(actset['gamename'], result)


def _paths(settings) -> EmulationPaths:
    return EmulationPaths.from_core(settings, sys.platform, str(Path.home()))


def _emulator(actset, emulators, mame_available: bool) -> dict | None:
    """Return the default emulator; MAME stands in for RetroPlayer, which runs only inside Kodi."""

    emulator, _scope = default_emulator(actset, emulators, mame_available)
    if emulator['exe'] != RETROPLAYER_EXE:
        return dict(emulator)
    return dict(BUILTIN_EMULATORS['mame']) if mame_available else None


def _outcome(name: str, result) -> Outcome:
    if result.state != workflow.FINISHED:
        reason = str(result.error) or type(result.error).__name__ if result.error else result.state
        runs = '\nThe emulator still runs.' if result.emulator_runs else ''
        return Outcome(name, f'{_FAILURES.get(result.state, "Not started")}: {reason}{runs}',
                       failed=True)
    if result.exit_code:
        lines = [line for text in (result.out, result.err) for line in text.strip().splitlines()]
        return Outcome(name, '\n'.join([
            f'Ended with exit code {result.exit_code}: {shlex.join(result.command)}', '',
            *lines[-_OUTPUT_LINES:]]).strip(), failed=True)
    speed = f', speed {result.speed}' if result.speed else ''
    return Outcome(name, f'played {make_time_nice(result.seconds)}{speed}')
