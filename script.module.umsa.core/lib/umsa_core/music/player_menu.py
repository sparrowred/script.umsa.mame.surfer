"""Choices of the music player dialog: control the running music or choose a new playlist."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

CHOICE_NEXT = 'next'
CHOICE_FAVORITE = 'favorite'
CHOICE_STOP = 'stop'
CHOICE_NEW = 'new'
# Offered only while music plays; without music the dialog chooses a new playlist.
RUNNING_CHOICES = (CHOICE_NEXT, CHOICE_FAVORITE, CHOICE_STOP, CHOICE_NEW)

OPTION_JINGLES = 'jingles'
OPTION_FAVORITES = 'favorites'

# A new playlist waits up to START_WAIT_POLLS * START_WAIT_MS for the old music to end.
START_WAIT_POLLS = 20
START_WAIT_MS = 100


@dataclass(frozen=True)
class PlaylistChoice:
    """The playlist the user chose: formats in VGM, SID, SPC order and two switches."""

    kinds: tuple[str, ...]
    jingles: bool
    favorites: bool


def running_choices(playing: bool) -> tuple[str, ...]:
    return RUNNING_CHOICES if playing else ()


def playlist_options(kinds: Sequence[str]) -> tuple[str, ...]:
    """Return the entries of the multiselect: the formats, then jingles and favourites only."""

    return (*kinds, OPTION_JINGLES, OPTION_FAVORITES)


def playlist_preselect(kinds: Sequence[str]) -> list:
    """Return the preselected entries of the multiselect: every format."""

    return list(range(len(kinds)))


def playlist_choice(kinds: Sequence[str], selected: Sequence[int] | None) -> PlaylistChoice | None:
    """Turn the indexes of the multiselect into a playlist; ``None`` for cancel or no format.

    With only one format it counts as chosen, so the user may tick only the
    switches.
    """

    if selected is None:
        return None
    chosen = set(selected)
    if len(kinds) == 1:
        chosen.add(0)
    chosen_kinds = tuple(kind for index, kind in enumerate(kinds) if index in chosen)
    if not chosen_kinds:
        return None
    return PlaylistChoice(chosen_kinds, len(kinds) in chosen, len(kinds) + 1 in chosen)


def wait_until_idle(busy: Callable[[], bool], wait: Callable[[int], bool],
                    polls: int = START_WAIT_POLLS, step_ms: int = START_WAIT_MS) -> bool | None:
    """Wait until ``busy()`` turns false, polling ``polls`` times every ``step_ms`` milliseconds.

    Returns:
        ``True`` when idle, ``False`` when the music still plays after the
        last poll, ``None`` when ``wait`` reported an abort of Kodi.
    """

    for _ in range(polls):
        if not busy():
            return True
        if wait(step_ms):
            return None
    return not busy()
