"""``start``: run a game with the settings, emulators and play data of the profile.

The rules of a start are those of ``umsa_core.launch.workflow``; this module
finds the set and the emulator and reports the result.
"""

import shlex
import sys
from pathlib import Path

from umsa_core.game_labels import make_time_nice
from umsa_core.launch import workflow
from umsa_core.launch.emulation import Emulation
from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator
from umsa_core.library import open_profile
from umsa_core.settings import EmulationPaths
from umsa_core_python import CoreLog

from ..arguments import add_game_arguments, add_profile_option
from ..completion import values
from ..library.emulators import usable_emulators
from ..library.find import find_game
from ..library.settings import read_settings
from ..terminal.interrupt import Interrupt
from ..terminal.launch_ui import TerminalUi
from ..terminal.output import UsageError, say

RETROPLAYER_EXE = BUILTIN_EMULATORS['kodi']['exe']

_FAILURES = {
    workflow.PREPARE_FAILED: 'preparation failed',
    workflow.START_FAILED: 'could not be started',
    workflow.RUN_FAILED: 'error during the run',
}


def add_commands(commands) -> None:
    start = commands.add_parser(
        'start', help='start a game',
        description='Start a game with the settings and the emulators of the profile and wait '
                    'for its end. The play time is recorded as in the frontend.')
    add_game_arguments(start)
    start.add_argument('--emulator', metavar='NAME',
                       help='mame, exodos, exodos_alt or a configured emulator '
                            '(default: as in the frontend)').completer = values.emulators
    start.add_argument('--verbose', action='store_true', help='show the log of the start')
    add_profile_option(start)
    start.set_defaults(handler=_start)


def _start(args, home) -> int:
    return _run(args, home, Interrupt())


def _choose_emulator(actset, emulators, name, mame_available: bool) -> dict:
    """Return the emulator called ``name``, without one the default of the set.

    Raises:
        UsageError: ``name`` is unknown, or the emulator is RetroPlayer.
    """

    builtin, linked = usable_emulators(actset, emulators, mame_available)
    usable = ', '.join(builtin + [row['name'] for row in linked]) or 'none'
    if name is None:
        emulator, _scope = default_emulator(actset, emulators, mame_available)
    else:
        wanted = name.casefold()
        emulator = BUILTIN_EMULATORS.get(wanted) or next(
            (row for row in linked + emulators.get_emulators()
             if (row['name'] or '').casefold() == wanted), None)
        if emulator is None:
            raise UsageError(f'there is no emulator {name!r}, for this set there are: '
                             f'{usable}')
    if emulator['exe'] == RETROPLAYER_EXE:
        raise UsageError('RetroPlayer runs only inside Kodi; choose another emulator with '
                         f'--emulator, for this set there are: {usable}')
    return dict(emulator)


def _report(result, name: str, reason: str, interrupted: bool) -> int:
    """Print how the launch ended and return the exit code."""

    if result.state == workflow.CANCELLED:
        say('cancelled')
        return 1
    if result.state != workflow.FINISHED:
        still_runs = ' (the emulator still runs)' if result.emulator_runs else ''
        say(f'{name}: {_FAILURES.get(result.state, result.state)}: {reason}{still_runs}')
        return 1
    print(f'played {make_time_nice(result.seconds)}'
          + (f', speed {result.speed}' if result.speed else ''))
    if interrupted:
        return 1
    if not result.exit_code:
        return 0
    say(f'{name} ended with exit code {result.exit_code}: {shlex.join(result.command)}')
    for text in (result.out, result.err):
        if text.strip():
            say(text.rstrip())
    return 1


def _run(args, home, interrupt) -> int:
    """Start the game of the command line, wait for its end and return the exit code."""

    def choose(profile, settings, mame_available):
        actset = find_game(profile, args, settings.vgm_show_machine_list).actset
        return actset, _choose_emulator(
            actset, profile.emulators, args.emulator, mame_available)

    return run_game(home.host(), choose, interrupt, args.verbose)


def run_game(host, choose, interrupt, verbose: bool = False) -> int:
    """Start a game, wait for its end and return the exit code; everything is told in the terminal.

    Args:
        host: The ``PythonHost`` of the data.
        choose: ``choose(profile, settings, mame_available)`` returns the set
            and the emulator.
        interrupt: The ``Interrupt`` of Ctrl+C.
        verbose: Show the log of the start.

    Raises:
        UsageError: ``choose`` or the settings do not allow the start.
        ProfileError: A database cannot be used.
    """

    settings = read_settings(host)
    paths = EmulationPaths.from_core(settings, sys.platform, str(Path.home()))
    try:
        with CoreLog(say if verbose else None) as log, open_profile(
                host.paths, settings.region_preferences, write_status=True) as profile:
            actset, emulator = choose(profile, settings, bool(paths.mame_exe))
            ui = TerminalUi(interrupt)
            emulation = Emulation.from_settings(
                settings, paths, str(host.paths.dat_db), ui.choose_system)
            say(f"{actset['gamename']} [{actset['swl_name']}/{actset['name']}] "
                f"with {emulator['name']}")
            # the wait never reports Ctrl+C: that would leave the emulator running
            result = workflow.launch(workflow.LaunchJob(
                emulation=emulation, db=profile, actset=actset, emu_infos=emulator,
                mame_dir=paths.mame_working_dir, emulation_start=settings.emulation_start), ui)
            ui.end_progress()
    except KeyboardInterrupt:
        say('cancelled')
        return 1
    reason = str(result.error) or type(result.error).__name__ if result.error else ''
    for warning in log.warnings(reason):
        say(warning)
    return _report(result, emulator['name'], reason, interrupt.pressed())
