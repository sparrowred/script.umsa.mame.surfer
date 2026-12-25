"""Options several commands share."""

from __future__ import annotations

from pathlib import Path


def absolute_path(text: str) -> Path:
    return Path(text).absolute()


def add_profile_option(parser) -> None:
    """Add ``--profile``; without it the command uses the data of the chosen home."""

    parser.add_argument('--profile', type=absolute_path, metavar='DIR',
                        help='another folder with the databases (default: see "config list")')
