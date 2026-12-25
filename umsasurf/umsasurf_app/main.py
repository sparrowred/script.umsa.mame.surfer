"""Commands and exit codes of the client; Core must be importable (``home.activate``)."""

import argparse
import sqlite3

from umsa_core.library import ProfileError

from .commands import config, library, roms, start, update
from .home import PORTABLE
from .terminal.output import usage_error

_COMMAND_MODULES = (library, start, roms, config, update)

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


def _build_parser() -> tuple:
    """Return the parser and the names of the commands."""

    # an abbreviation of --portable would only be ignored
    parser = argparse.ArgumentParser(
        prog='umsasurf', allow_abbrev=False,
        description='Works with the UMSA add-ons of an installed Kodi, else with its own data.')
    # both are taken out of the arguments before Core is loaded
    parser.add_argument('--portable', action='store_true',
                        help='use the own data also when Kodi has the UMSA add-ons')
    parser.add_argument('--kodi', metavar='DIR', help='folder of the Kodi to use')
    commands = parser.add_subparsers(dest='command', required=True)
    for module in _COMMAND_MODULES:
        module.add_commands(commands)
    return parser, tuple(commands.choices)


def _normalize(argv, commands) -> list:
    """Return ``argv`` with ``search`` in front of the old ``<db> <query>`` form."""

    if argv and argv[0] not in commands and not argv[0].startswith('-'):
        return ['search', *argv]
    return list(argv)


def main(argv, home) -> int:
    """Run the command ``argv`` names on the data of ``home``.

    The old form ``umsasurf <umsa.db> <query>`` is ``search``.

    Returns:
        Exit code: ``0`` success, ``1`` nothing found, files missing, a
        game that failed or was cancelled or a failed download, ``2`` usage
        error or a database that cannot be used.
    """

    parser, commands = _build_parser()
    args = parser.parse_args(_normalize(argv, commands))
    if getattr(args, 'profile', None) is not None:
        home = home.with_profile(args.profile)
    try:
        return args.handler(args, home)
    except ProfileError as error:
        problems = _PORTABLE_PROBLEMS if home.kind == PORTABLE else _PROBLEMS
        return usage_error(problems[error.reason].format(path=error.path))
    except sqlite3.Error as error:
        return usage_error(f'the databases cannot be read: {error}')
