"""Start a set for the window: the answer is one ``Outcome``. Without Qt."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from umsa_core.game_labels import make_time_nice
from umsa_core.launch import workflow
from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator
from umsa_core.library import open_profile

from ..library.emulators import RETROPLAYER_EXE
from ..library.find import open_game
from ..library.launch import launch_set
from ..library.settings import emulation_paths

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

    return emulation_paths(settings).mame_exe


def start_set(host, software_id: int, set_id: int | None, emulator: dict | None, ui, wait) -> Outcome:
    """Start a set and wait for the end; the run is counted.

    Args:
        host: The ``PythonHost`` of the data.
        set_id: ``None`` starts the set the frontend would open.
        emulator: One of ``start_choices``; ``None``: the default one of the set.
        ui: The ``AskingUi`` that shows the launch.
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
    with open_profile(host.paths, settings.region_preferences, write_status=True) as profile:
        actset = open_game(profile, software_id, set_id, settings.vgm_show_machine_list).actset
        emulator = emulator or _default(actset, profile.emulators, bool(mame_exe(settings)))
        if emulator is None:
            return Outcome(actset['gamename'], 'There is no MAME to start it with.',
                           failed=True, needs_mame=True)
        result = launch_set(host, settings, profile, actset, emulator, ui, wait)
    stopped = ui.progress is not None and ui.progress.iscanceled()
    return _outcome(actset['gamename'], result, ui.not_loaded, stopped)


def _default(actset, emulators, mame_available: bool) -> dict | None:
    """Return the default emulator; MAME stands in for RetroPlayer, which runs only inside Kodi."""

    emulator, _scope = default_emulator(actset, emulators, mame_available)
    if emulator['exe'] != RETROPLAYER_EXE:
        return dict(emulator)
    return dict(BUILTIN_EMULATORS['mame']) if mame_available else None


def _outcome(name: str, result, not_loaded: tuple, stopped: bool) -> Outcome:
    if (result.state in (workflow.CANCELLED, workflow.DOWNLOAD)
            or (stopped and result.state == workflow.START_FAILED)):
        return Outcome(name, 'cancelled')
    missing = f"not loaded: {', '.join(not_loaded)}" if not_loaded else ''
    if result.state != workflow.FINISHED:
        reason = str(result.error) or type(result.error).__name__ if result.error else result.state
        runs = '\nThe emulator still runs.' if result.emulator_runs else ''
        return Outcome(name, f'{_FAILURES.get(result.state, "Not started")}: {reason}{runs}'
                       + (f'\n\n{missing}' if missing else ''), failed=True)
    # an emulator the user stopped ends with an exit code too
    if result.exit_code and not stopped:
        lines = [line for text in (result.out, result.err) for line in text.strip().splitlines()]
        return Outcome(name, '\n'.join([
            f'Ended with exit code {result.exit_code}: {shlex.join(result.command)}', '',
            *lines[-_OUTPUT_LINES:], '', missing]).strip(), failed=True)
    speed = f', speed {result.speed}' if result.speed else ''
    return Outcome(name, f'played {make_time_nice(result.seconds)}{speed}'
                         + (f', {missing}' if missing else ''))
