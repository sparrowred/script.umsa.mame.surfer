"""The texts of the music: what the info line of Core says and what its notices mean."""

from __future__ import annotations

import re
from dataclasses import dataclass

from umsa_core.music.controller import NOTICE_PLAY_FAILED
from umsa_core.music.playlist import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_FAILED,
    NOTICE_FAVORITE_REMOVED,
    NOTICE_NO_FAVORITES,
    NOTICE_NOTHING_FOUND,
)

NOTICES = {
    NOTICE_FAVORITE_ADDED: 'favourite saved',
    NOTICE_FAVORITE_EXISTS: 'is a favourite already',
    NOTICE_FAVORITE_REMOVED: 'favourite removed',
    NOTICE_FAVORITE_FAILED: 'the favourite could not be changed',
    NOTICE_NO_FAVORITES: 'there are no favourites',
    NOTICE_NOTHING_FOUND: 'nothing was found that can play',
    NOTICE_PLAY_FAILED: 'the title could not be played',
}
# the music did not end because the user or the last track ended it
FAILURES = (NOTICE_NOTHING_FOUND, NOTICE_NO_FAVORITES, NOTICE_PLAY_FAILED)
ONLY_VGM_VOLUME = 'only the volume of a VGM can be changed here'

# the end of the info line: Song "Stage" from "Game" -02:41 (+1.5 dB auto)
_COUNTDOWN = re.compile(r' -(\d+):(\d\d)(?: \(([^)]*)\))?$')
_TITLE = re.compile(r'Song "(.*)" from "(.*)"', re.DOTALL)


@dataclass(frozen=True)
class TitleInfo:
    """The parts of the info line of a ``MusicState``.

    Attributes:
        title: The line without the time left.
        song: Name of the title, the whole ``title`` when it has another form.
        game: Name of the game, ``''`` when ``title`` has another form.
        left: Seconds left, ``None`` when the line does not tell them.
        level: Volume change of a VGM (``+1.5 dB auto``), else ``''``.
    """

    title: str = ''
    song: str = ''
    game: str = ''
    left: int | None = None
    level: str = ''


def minutes(seconds: int) -> str:
    """Return ``seconds`` as ``mm:ss``."""
    return '{:02d}:{:02d}'.format(*divmod(seconds, 60))


def read_info(info: str) -> TitleInfo:
    """Take the info line apart."""

    title, left, level = info, None, ''
    end = _COUNTDOWN.search(info)
    if end is not None:
        title = info[:end.start()]
        left, level = int(end[1]) * 60 + int(end[2]), end[3] or ''
    parts = _TITLE.fullmatch(title)
    song, game = parts.groups() if parts else (title, '')
    return TitleInfo(title, song, game, left, level)
