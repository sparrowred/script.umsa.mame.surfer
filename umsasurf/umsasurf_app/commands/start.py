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
from umsa_core.launch.emulator_choice import (
    BUILTIN_EMULATORS,
    SCOPE_SOURCE,
    default_emulator,
    list_scope,
)
from umsa_core.library import open_profile
from umsa_core.music_lists import visible_machines
from umsa_core.settings import EmulationPaths
from umsa_core_python import CoreLog

from ..arguments import add_profile_option
from ..terminal.interrupt import Interrupt
from ..terminal.launch_ui import TerminalUi
from ..terminal.output import say, usage_error

RETROPLAYER_EXE = BUILTIN_EMULATORS['kodi']['exe']

_FAILURES = {
    workflow.PREPARE_FAILED: 'preparation failed',
    workflow.START_FAILED: 'could not be started',
    workflow.RUN_FAILED: 'error during the run',
}


class StartError(Exception):
    """Raised when the arguments or the profile do not allow the start; nothing was started."""


def add_commands(commands) -> None:
    start = commands.add_parser(
        'start', help='start a game',
        description='Start a game with the settings and the emulators of the profile and wait '
                    'for its end. The play time is recorded as in the frontend.')
    game = start.add_mutually_exclusive_group(required=True)
    game.add_argument('set', nargs='?', metavar='SET',
                      help='name of an arcade set (mslug) or LIST/SET of a software list (nes/smb)')
    game.add_argument('--id', type=int, dest='software_id', metavar='N',
                      help='the ID shown by search and favourites')
    start.add_argument('--emulator', metavar='NAME',
                       help='mame, exodos, exodos_alt or a configured emulator '
                            '(default: as in the frontend)')
    start.add_argument('--verbose', action='store_true', help='show the log of the start')
    add_profile_option(start)
    start.set_defaults(handler=_start)


def _start(args, home) -> int:
    try:
        return _run(args, home, Interrupt())
    except StartError as error:
        return usage_error(str(error))


def _set_by_name(games, text: str) -> dict:
    """Return the info dict of the set ``text`` (``SET`` or ``LIST/SET``) names.

    Raises:
        StartError: There is none, or several and none of them is an arcade set.
    """

    swl_name, slash, set_name = text.partition('/')
    found = []
    if slash and games.get_swl_info(swl_name):
        found = games.find_sets(set_name, swl_name)
    # set names of the GB64 lists contain slashes
    found = found or games.find_sets(text)
    if not found:
        raise StartError(f'there is no set {text!r}')
    if len(found) > 1 and found[0]['swl'] != 'mame':
        names = '\n'.join(f"  {info['swl']}/{text}  {info['label']}" for info in found)
        raise StartError(f'{text!r} is in several software lists, choose one:\n{names}')
    return found[0]


def _find_actset(profile, args, settings) -> dict:
    """Return the set info for the launch; an ID gives the set the frontend would open.

    Raises:
        StartError: The game is unknown or its name is ambiguous.
    """

    if args.software_id is None:
        info = _set_by_name(profile.games, args.set)
        machines, pos_machine, pos_set, *_ = profile.software.get_all_for_software(
            info['software_id'], set_id=info['set_id'])
    else:
        machines, pos_machine, pos_set, *_ = profile.software.get_all_for_software(
            args.software_id)
        if not machines:
            raise StartError(f'there is no game with the ID {args.software_id}')
        machines, pos_machine, pos_set = visible_machines(
            machines, pos_machine, pos_set, settings.vgm_show_machine_list)
    return machines[pos_machine][pos_set]


def _choose_emulator(actset, emulators, name, mame_available: bool) -> dict:
    """Return the emulator called ``name``, without one the default of the set.

    Raises:
        StartError: ``name`` is unknown, or the emulator is RetroPlayer.
    """

    linked = (emulators.get_emulators(source=actset['source'])
              if list_scope(actset) == SCOPE_SOURCE
              else emulators.get_emulators(swl_name=actset['swl_name']))
    builtin = ['mame'] if mame_available else []
    if actset['swl_name'] == 'exodos':
        builtin += ['exodos', 'exodos_alt']
    usable = ', '.join(builtin + [row['name'] for row in linked]) or 'none'
    if name is None:
        emulator, _scope = default_emulator(actset, emulators, mame_available)
    else:
        wanted = name.casefold()
        emulator = BUILTIN_EMULATORS.get(wanted) or next(
            (row for row in linked + emulators.get_emulators()
             if (row['name'] or '').casefold() == wanted), None)
        if emulator is None:
            raise StartError(f'there is no emulator {name!r}, for this set there are: '
                             f'{usable}')
    if emulator['exe'] == RETROPLAYER_EXE:
        raise StartError('RetroPlayer runs only inside Kodi; choose another emulator with '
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
    """Start the game of the command line, wait for its end and return the exit code.

    Raises:
        StartError: The arguments or the settings do not allow the start.
        ProfileError: A database cannot be used.
    """

    host = home.host()
    try:
        settings = host.settings()
    except (OSError, ValueError) as error:
        raise StartError(f'the settings cannot be read: {error}') from error
    paths = EmulationPaths.from_core(settings, sys.platform, str(Path.home()))
    try:
        with CoreLog(say if args.verbose else None) as log, open_profile(
                host.paths, settings.region_preferences, write_status=True) as profile:
            actset = _find_actset(profile, args, settings)
            emulator = _choose_emulator(
                actset, profile.emulators, args.emulator, bool(paths.mame_exe))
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
