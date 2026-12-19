"""Kodi-free picking of random VGM tracks, shared by ``VgmPlayer`` and the frontend.

A candidate is a set (``{'id', 'name', 'gamename'}``, plus ``member`` for a
favourite); the track of its zip is chosen by the mode of the playback.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from random import choice, randint
from typing import Any, Callable
from zipfile import ZipFile

from umsa_core.game_repository import random_vgm_batch
from umsa_core.vgm_favorites import load_vgm_favorites
from umsa_core.vgm_header import is_short_vgm

VGM_RANDOM_BATCH_SIZE = 100
# Modes of the random playback: every track, no short tracks without loop
# (jingles, ``vgm_header.is_short_vgm``), only the favourite tracks.
VGM_MODE_ALL = 'all'
VGM_MODE_SKIP_SHORT = 'skip_short'
VGM_MODE_FAVORITES = 'favorites'
VGM_MODES = (VGM_MODE_ALL, VGM_MODE_SKIP_SHORT, VGM_MODE_FAVORITES)


@dataclass
class VgmPickState:
    """What one random playback remembers between two picks.

    Attributes:
        candidates: The rest of the last batch of random sets.
        last_favorite: ``(set id, member)`` of the last favourite that was picked.
    """

    candidates: deque = field(default_factory=deque)
    last_favorite: tuple | None = None


def pick_vgm_candidate(db_path: str, mode: str, state: VgmPickState,
                       has_archive: Callable[[dict], bool] | None = None,
                       ) -> dict[str, Any] | None:
    """Return the next candidate set of the random playback, ``None`` when there is none.

    Favourites mode: a random favourite, not the last one when there are
    others; the list is read for every pick, so a favourite removed meanwhile
    is not picked again (the playlist drops it from its queue). Other modes:
    the next set of a batch of random sets from umsa.db, which is read again
    when it is used up; with ``has_archive(set)`` only the sets whose zip is
    there are kept, so a collection with few zips does not end the picking.
    ``None`` also when a whole batch has no zip.
    """

    if mode == VGM_MODE_FAVORITES:
        favorites = load_vgm_favorites(db_path)
        others = [fav for fav in favorites
                  if (fav['id'], fav['member']) != state.last_favorite]
        pool = others or favorites
        if not pool:
            return None
        picked = choice(pool)
        state.last_favorite = (picked['id'], picked['member'])
        return picked
    if not state.candidates:
        batch = random_vgm_batch(db_path, VGM_RANDOM_BATCH_SIZE)
        if has_archive is not None:
            batch = [row for row in batch if has_archive(row)]
        state.candidates.extend(batch)
    return state.candidates.popleft() if state.candidates else None


def choose_vgm_track(archive_path: str, members: Sequence[str], mode: str,
                     candidate: dict[str, Any]) -> int | None:
    """Return the 1-based track of ``candidate`` to play, or ``None``.

    ``members`` are the zip members of ``archive_path`` in zip order. All
    tracks: a random one. Without short tracks: a random one of the others
    (``None`` when all are short). Favourites: the position of the saved
    member (``None`` when the zip no longer has it).

    Raises:
        BadZipFile, OSError: Without short tracks the zip cannot be opened.
    """

    if not members:
        return None
    if mode == VGM_MODE_FAVORITES:
        member = candidate['member']
        return members.index(member) + 1 if member in members else None
    if mode == VGM_MODE_SKIP_SHORT:
        with ZipFile(archive_path) as archive:
            tracks = [index + 1 for index, member in enumerate(members)
                      if not is_short_vgm(archive, member)]
        return choice(tracks) if tracks else None
    return randint(1, len(members))
