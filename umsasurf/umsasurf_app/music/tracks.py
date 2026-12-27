"""The tracks of a game and the favourite titles as lines of text."""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.sid import format_minutes
from umsa_core.music.track_list import LoadedSet, listed_sets, music_sets
from umsa_core.music.vgm_favorites import favorite_tracks
from umsa_core.music_lists import SPCSETS_LIST, VGMPLAY_LIST

_MISSING_PLAYER = {
    KIND_VGM: 'VGM needs MAME: set mame_exe',
    KIND_SID: 'SID needs sidplayfp: install it or set sidplay_exe',
    KIND_SPC: 'SPC needs ffplay or mpv: install one or set spcplay_exe',
}


def why_not(kind, settings) -> str:
    """Return what the format ``kind``, which cannot play, needs; ``settings`` of the ``MusicPlayer``."""

    if kind == KIND_SID and settings.sidplay_exe:
        return 'there are no SIDs: run "umsasurf scan gb64"'
    return _MISSING_PLAYER[kind]


@dataclass(frozen=True)
class Track:
    """A track of a game.

    Attributes:
        number: Number over all music sets of the game, from 1.
        in_set: Number in its set, from 1.
    """

    number: int
    loaded: LoadedSet
    in_set: int


def game_music(game) -> list:
    """Return the ``MusicSet`` of every music set of ``game`` (``library.find.Game``), without reading files."""

    return music_sets(listed_sets(game.machines, VGMPLAY_LIST),
                      listed_sets(game.machines, SPCSETS_LIST), game.machines, True, True)


class GameTracks:
    """The music sets of a game that could be read.

    Attributes:
        loaded: The ``LoadedSet`` of every set.
        missing: The formats the game has but no player is there for.
        failed: ``(title, reason)`` of every set that could not be read.
    """

    def __init__(self, profile, player, game) -> None:
        """Read the sets of ``game`` (``library.find.Game``) with ``player`` (``MusicPlayer``)."""

        kinds = player.available_kinds()
        found = game_music(game)
        self.loaded: list[LoadedSet] = []
        self.failed: list[tuple[str, str]] = []
        self.missing = [kind for kind in (KIND_VGM, KIND_SPC, KIND_SID)
                        if kind not in kinds and any(entry.kind == kind for entry in found)]
        for music_set in found:
            if music_set.kind in self.missing:
                continue
            try:
                self.loaded.append(player.load(music_set, profile.dats.get_sid_tune))
            except FileNotFoundError as error:
                self.failed.append((music_set.title, f'{error.filename or error} is missing'))
            except Exception as error:  # noqa: BLE001 - one broken set must not hide the others
                self.failed.append((music_set.title, str(error) or type(error).__name__))

    @property
    def count(self) -> int:
        """Return the number of tracks of all sets."""

        return sum(loaded.count for loaded in self.loaded)

    def track(self, number: int) -> Track | None:
        """Return the track ``number`` over all sets, ``None`` when there is none."""

        if number < 1:
            return None
        in_set = number
        for loaded in self.loaded:
            if in_set <= loaded.count:
                return Track(number, loaded, in_set)
            in_set -= loaded.count
        return None


def track_lines(loaded, status) -> list[tuple[bool, str]]:
    """Return ``(favourite, text)`` of every track of a ``LoadedSet``.

    ``status`` is the ``StatusRepository`` of the profile.
    """

    data = loaded.data
    if loaded.kind == KIND_VGM:
        favourites = favorite_tracks(
            [member for member, _lengths in data], status.get_vgm_favorite_members(loaded.set_id))
        return [(number in favourites, _vgm_line(member, lengths))
                for number, (member, lengths) in enumerate(data, 1)]
    if loaded.kind == KIND_SPC:
        members = status.get_spc_favorite_members(data.set_id)
        return [(member in members,
                 _with_length(data.tags[number - 1].title or member, data.length_of(number)))
                for number, member in enumerate(data.members, 1)]
    tunes = status.get_sid_favorite_tunes(data.set_id, data.sid_path)
    return [(tune in tunes,
             _with_length(f"Tune {tune}{', start tune' if tune == loaded.start else ''}",
                          data.length_of(tune)))
            for tune in range(1, data.songs + 1)]


def _vgm_line(member, lengths) -> str:
    """``lengths`` is ``(seconds, loop seconds)``, ``None`` for an unreadable header."""

    name = os.path.splitext(member)[0]
    if lengths is None:
        return name
    seconds, loop = lengths
    return f"{name} ({format_minutes(seconds)}{', loops' if loop else ''})"


def _with_length(name, seconds) -> str:
    return f'{name} ({format_minutes(seconds)})' if seconds else name


def favourite_lines(profile) -> list[str]:
    """Return the favourite titles of all formats; those of a missing set are left out."""

    status = profile.status
    titles = [(KIND_VGM, row['set_id'], os.path.splitext(row['member'])[0])
              for row in status.get_vgm_favorites()]
    titles += [(KIND_SPC, row['set_id'], row['member']) for row in status.list_spc_favorites()]
    titles += [(KIND_SID, row['set_id'],
                f"{os.path.splitext(os.path.basename(row['sid_path']))[0]}, tune {row['tune']}")
               for row in status.get_sid_favorites()]
    infos = profile.games.get_set_infos_by_ids({set_id for _kind, set_id, _name in titles})
    lines = [(infos[set_id]['label'], kind, name)
             for kind, set_id, name in titles if set_id in infos]
    return [f'{game}: {name} [{kind.upper()}]'
            for game, kind, name in sorted(lines, key=lambda line: (line[0].lower(), line[1:]))]
