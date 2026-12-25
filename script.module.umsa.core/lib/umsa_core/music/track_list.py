"""The music of one software: its sets, their tracks and the command that plays a track.

A set is read in two steps: :func:`read_music_files` only touches files and may
run in a worker thread, :func:`load_music_set` reads the database in the thread
that owns it. Labels, dialogs and messages stay with the program.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple

from umsa_core.artwork import local_media_path
from umsa_core.logging import log
from umsa_core.media_files import art_file_name, is_sid
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.sid import load_sid, relative_sid_path
from umsa_core.music.spc import prepare_spc_set
from umsa_core.vgm_header import (
    PlaybackPlan,
    calculate_playback_plan,
    format_vgm_title,
    parse_vgm_header,
    track_member,
    vgm_track_lengths,
)
from umsa_core.window_properties import (
    MUSIC_COMMAND_PLAY_TUNES,
    MUSIC_COMMAND_PLAY_VGM,
    MUSIC_COMMAND_PLAY_VGM_ALBUM,
)


@dataclass
class MusicSet:
    """A music set of a software, before its tracks are read.

    Attributes:
        kind: ``KIND_VGM``, ``KIND_SPC`` or ``KIND_SID``.
        key: VGM set name, SPC set name or the ``art_id`` of the SID row (text).
        set_info: The set: ``id``, ``name`` and ``gamename``; for a SID the set
            its media row belongs to.
        art: Media row of a SID, else ``None``.
    """

    kind: str
    key: str
    title: str
    set_info: Any = None
    art: Any = None


@dataclass
class LoadedSet:
    """The tracks of a music set.

    Attributes:
        data: VGM: list of ``(member, lengths)``; SPC: ``SpcSet``; SID: ``SidTune``.
        start: Start tune of a SID, else ``1``.
        set_id: Set id of a VGM set, ``None`` when it is not known.
    """

    kind: str
    key: str
    title: str
    data: Any
    start: int = 1
    set_id: int | None = None

    @property
    def count(self) -> int:
        """Return the number of tracks."""

        return len(self.data) if self.kind == KIND_VGM else self.data.songs


class VgmTrack(NamedTuple):
    """What a MAME VGM start needs: ``<set>:<track>``, the music info title, the plan, the file in the zip."""

    vgm: str
    info: str
    plan: PlaybackPlan
    member: str


def listed_sets(machines, swl_name) -> dict[str, dict]:
    """Return ``{set name: set info}`` of the sets of the list ``swl_name``.

    ``machines`` are those of ``SoftwareDetails.get_all_for_software``, also
    the hidden ones.
    """

    return {set_info['name']: set_info for machine in machines for set_info in machine
            if set_info['swl_name'] == swl_name}


def music_sets(vgms, spcs, machines, spc_playable, sid_playable) -> list[MusicSet]:
    """Return the music sets of a software: VGM sets and SPC sets by title, then the SIDs.

    GameBase64 releases of one game (tape, disk) often reference the same SID
    file; the first set in list order keeps it.

    Args:
        vgms: ``{set name: set info}`` of the ``vgmplay`` sets (:func:`listed_sets`).
        spcs: The same of the ``snes_spcsets`` sets; left out unless ``spc_playable``.
        machines: The sets whose media rows name the SIDs; left out unless
            ``sid_playable``.
    """

    sets = _by_title(KIND_VGM, vgms)
    if spc_playable:
        sets += _by_title(KIND_SPC, spcs)
    if not sid_playable:
        return sets
    sids: dict[str, MusicSet] = {}
    for machine in machines:
        for set_info in machine:
            for art in set_info.get('media', ()):
                if is_sid(art_file_name(art)):
                    path = relative_sid_path(art)
                    stem = os.path.splitext(os.path.basename(path))[0]
                    sids.setdefault(
                        path, MusicSet(KIND_SID, str(art['art_id']), stem, set_info, art))
    return sets + list(sids.values())


def _by_title(kind, sets) -> list[MusicSet]:
    """Return the ``MusicSet`` of every entry of ``sets``; one without a title shows its name."""

    return sorted(
        (MusicSet(kind, name, set_info['gamename'] or name, set_info)
         for name, set_info in sets.items()),
        key=lambda music_set: music_set.title.lower())


def read_music_files(music_set, settings, find_vgm_archive: Callable[[str], str | None],
                     cache, wait, rar_reader=None):
    """Read the files of a music set; needs no database.

    Args:
        settings: The ``MusicSettings``.
        find_vgm_archive: ``find_vgm_archive(name)`` returns the zip of a VGM set.
        cache: The ``ArchiveCache`` of the unpacked files.
        wait: The abort-aware wait of an unpack.
        rar_reader: The ``RarReader`` of the SPC sets, ``None`` without one.

    Returns:
        What :func:`load_music_set` takes: the track list of a VGM set, the
        ``SpcSet`` of an SPC set or the local path of a SID file.

    Raises:
        FileNotFoundError: The archive of the set is missing.
        Exception: Whatever reading or unpacking raises.
    """

    if music_set.kind == KIND_VGM:
        archive = find_vgm_archive(music_set.key)
        if archive is None:
            raise FileNotFoundError(f"{music_set.key}.zip")
        return vgm_track_lengths(archive)
    if music_set.kind == KIND_SPC:
        return prepare_spc_set(music_set.set_info, settings, cache, wait, rar_reader)
    return local_media_path(
        music_set.art, music_set.set_info, settings.artwork_source_roots(), cache)


def load_music_set(music_set, files, lengths_of) -> LoadedSet:
    """Return the tracks of ``music_set`` from what :func:`read_music_files` returned.

    ``lengths_of(sid_path)`` gives the HVSC lengths of a SID
    (``DatRepository.get_sid_tune``).

    Raises:
        OSError: The SID file cannot be read.
        sqlite3.Error: The lengths cannot be read.
    """

    if music_set.kind == KIND_VGM:
        set_id = music_set.set_info['id'] if music_set.set_info else None
        return LoadedSet(KIND_VGM, music_set.key, music_set.title, files, set_id=set_id)
    if music_set.kind == KIND_SPC:
        return LoadedSet(KIND_SPC, music_set.key, files.gamename, files)
    tune, start, _error = load_sid(music_set.art, music_set.set_info, files, lengths_of)
    return LoadedSet(KIND_SID, music_set.key, f"{tune.name} - {tune.gamename}", tune, start)


def vgm_track(archive, set_name, number, gamename, max_seconds) -> VgmTrack:
    """Return how MAME plays the 1-based track ``number`` of the VGM zip ``archive``.

    Raises:
        IndexError: ``number`` is not a track of the zip.
        BadZipFile, OSError: The zip cannot be read.
    """

    member = track_member(archive, number)
    plan = calculate_playback_plan(
        parse_vgm_header(archive, member, logger=log), max_seconds=max_seconds)
    return VgmTrack(f"{set_name}:{number:03d}", format_vgm_title(member, gamename), plan, member)


def track_command(loaded, number, gamename, find_vgm_archive: Callable[[str], str | None],
                  max_seconds, album=False) -> tuple[str, dict]:
    """Return ``(command, data)`` for the music controller to play a track of ``loaded``.

    Only the 1-based track ``number`` plays, with ``album`` the tracks from it
    on to the last one. VGMs play with MAME.

    Args:
        gamename: The game the title of a VGM names.
        max_seconds: The setting ``vgm_max_duration``.

    Raises:
        FileNotFoundError: The zip of the VGM set is missing.
        IndexError, BadZipFile, OSError: The VGM track cannot be read.
    """

    if loaded.kind != KIND_VGM:
        tunes = loaded.data
        data = {'kind': loaded.kind, 'set_id': tunes.set_id, 'tune': number,
                'gamename': tunes.gamename, 'album': album}
        if loaded.kind == KIND_SID:
            data['path'] = tunes.sid_path
        else:
            data.update(name=tunes.set_name, member=tunes.members[number - 1])
        return MUSIC_COMMAND_PLAY_TUNES, data
    if album:
        return MUSIC_COMMAND_PLAY_VGM_ALBUM, {
            'name': loaded.key, 'gamename': gamename, 'track': number, 'set_id': loaded.set_id}
    archive = find_vgm_archive(loaded.key)
    if archive is None:
        raise FileNotFoundError(f"{loaded.key}.zip")
    track = vgm_track(archive, loaded.key, number, gamename, max_seconds)
    return MUSIC_COMMAND_PLAY_VGM, {**track._asdict(), 'set_id': loaded.set_id}
