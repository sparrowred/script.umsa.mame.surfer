"""Options several commands share."""

from __future__ import annotations

import argparse
from pathlib import Path

from .completion import values
from .terminal.output import UsageError


def absolute_path(text: str) -> Path:
    return Path(text).absolute()


def add_game_arguments(parser) -> None:
    """Add the name of a game: ``set`` or ``software_id`` (``library.find.find_game``)."""

    _add_game(parser.add_mutually_exclusive_group(required=True))


def add_track_arguments(parser) -> None:
    """Add the name of a game and the ``number`` of a track; read them with :func:`track_number`."""

    # argparse gives the number after --id as the set, so the two do not exclude each other here
    _add_game(parser)
    parser.add_argument('number', nargs='?', metavar='N',
                        help='number shown by "music list" (default: 1)')


def track_number(args) -> int:
    """Return the number of :func:`add_track_arguments` and leave only the game in ``args``.

    Raises:
        UsageError: No game, two games or no number.
    """

    text = args.number
    if args.software_id is not None:
        if text is not None:
            raise UsageError('SET and --id do not go together')
        text, args.set = args.set, None
    elif args.set is None:
        raise UsageError('name the game: SET or --id N')
    if text is None:
        return 1
    if not text.isdecimal():
        raise UsageError(f'{text!r} is no track number')
    return int(text)


def _add_game(parser) -> None:
    parser.add_argument('set', nargs='?', metavar='SET',
                        help='name of an arcade set (mslug) or LIST/SET of a software list '
                             '(nes/smb)').completer = values.games
    parser.add_argument('--id', type=int, dest='software_id', metavar='ID',
                        help='the ID shown by search and favourites')


def add_profile_option(parser, inner: bool = False) -> None:
    """Add ``--profile``; without it the command uses the data of the chosen home.

    ``inner``: the command around ``parser`` has the option too, a value given there stays.
    """

    parser.add_argument('--profile', type=absolute_path, metavar='DIR',
                        default=argparse.SUPPRESS if inner else None,
                        help='another folder with the databases (default: see "config list")')
