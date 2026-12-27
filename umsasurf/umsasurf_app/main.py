"""Commands and exit codes of the client; Core must be importable (``home.activate``)."""

import argparse
import os
import sqlite3
import sys

from umsa_core.library import ProfileError

from .commands import (
    browse,
    completion,
    config,
    emulators,
    favourites,
    filters,
    games,
    library,
    maintenance,
    music,
    rom_files,
    roms,
    scan,
    start,
    update,
)
from .errors import UsageError
from .home import PORTABLE
from .terminal.output import say, usage_error

_COMMAND_MODULES = (library, browse, games, favourites, filters, start, emulators, music, rom_files, roms,
                    config, update, scan, maintenance, completion)

_PROBLEMS = {
    ProfileError.MISSING:
        '{path} is missing: start the UMSA frontend once, it creates the databases',
    ProfileError.UMSA_UNUSABLE:
        '{path} is empty or too old: start the UMSA frontend once, it downloads the current one',
    ProfileError.STATUS_VERSION:
        '{path} is of another UMSA version: start the current UMSA frontend once, '
        'it updates an older one',
}
_PORTABLE_PROBLEMS = {
    ProfileError.MISSING: '{path} is missing: run "umsasurf update"',
    ProfileError.UMSA_UNUSABLE: '{path} is empty or too old: run "umsasurf update"',
    ProfileError.STATUS_VERSION:
        '{path} is of another UMSA version: "umsasurf update" updates an older one',
}


def build_parser() -> tuple:
    """Return the parser and the names of the commands."""

    # an abbreviation of --portable would only be ignored
    parser = argparse.ArgumentParser(
        prog='umsasurf', allow_abbrev=False,
        description='Works with the UMSA add-ons of an installed Kodi, else with its own data. '
                    'Without a command the UI for the terminal starts.')
    # both are taken out of the arguments before Core is loaded
    parser.add_argument('--portable', action='store_true',
                        help='use the own data also when Kodi has the UMSA add-ons')
    parser.add_argument('--kodi', metavar='DIR', help='folder of the Kodi to use')
    parser.add_argument('--no-live-search', action='store_true',
                        help='UI: search only with Enter, not while typing')
    commands = parser.add_subparsers(dest='command')
    for module in _COMMAND_MODULES:
        module.add_commands(commands)
    return parser, tuple(commands.choices)


def _normalize(argv, commands) -> list:
    """Return ``argv`` with ``search`` in front of the old ``<db> <query>`` form."""

    if argv and argv[0] not in commands and not argv[0].startswith('-'):
        return ['search', *argv]
    return list(argv)


def _start_ui(args, home) -> int:
    # the commands do without curses
    from .ui.app import run_ui
    return run_ui(home, live_search=not args.no_live_search)


def main(argv, home) -> int:
    """Run the command ``argv`` names on the data of ``home``, without one the UI.

    The old form ``umsasurf <umsa.db> <query>`` is ``search``.

    Returns:
        Exit code: ``0`` success, ``1`` nothing found, files missing, a
        game or a title that failed, a cancelled command or a failed download
        or scan, ``2`` usage error or a database that cannot be used.
    """

    parser, commands = build_parser()
    args = parser.parse_args(_normalize(argv, commands))
    if args.command is None:
        if not all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout)):
            parser.error('the following arguments are required: command')
        args.handler = _start_ui
    elif args.no_live_search:
        parser.error('--no-live-search does not go with a command')
    if getattr(args, 'profile', None) is not None:
        home = home.with_profile(args.profile)
    try:
        code = args.handler(args, home)
        # not only at the end of Python, where a closed pipe cannot be handled any more
        sys.stdout.flush()
        return code
    except ProfileError as error:
        problems = _PORTABLE_PROBLEMS if home.kind == PORTABLE else _PROBLEMS
        return usage_error(problems[error.reason].format(path=error.path))
    except UsageError as error:
        return usage_error(str(error))
    except KeyboardInterrupt:
        say('cancelled')
        return 1
    except sqlite3.Error as error:
        return usage_error(f'the databases cannot be read: {error}')
    except BrokenPipeError:
        # the reader has enough, like "head"; Python must not flush into the closed pipe
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
