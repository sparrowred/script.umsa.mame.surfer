"""SID files as a tune collection: the file of a random row, its header and HVSC lengths.

A SID plays through a command line player (setting ``sidplay_exe``) or
through Kodi's ``audiodecoder.sidplay``, which plays every tune for 4
minutes; the session ends a tune at its HVSC length (capped by
``vgm_max_duration``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core.artwork import local_media_path
from umsa_core.logging import log
from umsa_core.music.db import read_sid_lengths
from umsa_core.sid_tunes import (
    C64MUSIC_DIR,
    format_sid_title,
    read_sid_header,
    tune_of_url,
    tune_url,
)


@dataclass(frozen=True)
class SidTune:
    """One SID file with the data the list and the playback need.

    Implements :class:`umsa_core.music.session.TuneCollection`.

    Attributes:
        sid_path: Path relative to ``C64Music``, as in dat.db ``sid_tune``.
        local_path: The file Kodi opens (a cache copy in media cache mode "always").
        lengths: Seconds per tune; may be shorter than ``songs`` or empty.
        name: Header name, else the file stem.
    """

    set_id: int
    sid_path: str
    local_path: str
    songs: int
    lengths: tuple
    name: str
    author: str
    gamename: str

    kind = 'sid'

    @property
    def artist(self):
        """Return the author of the SID file."""

        return self.author

    @property
    def log_name(self):
        """Return the path used in log lines."""

        return self.sid_path

    def label_of(self, tune):
        """Return the playlist label of the 1-based ``tune``."""

        return f"Tune {tune}"

    def title_of(self, tune):
        """Return the music info title of the 1-based ``tune``."""

        return format_sid_title(self.name, tune, self.songs, self.gamename)

    def kodi_url(self, tune):
        """Return the URL Kodi's player opens for the 1-based ``tune``."""

        return tune_url(self.local_path, tune)

    def tune_of_url(self, url):
        """Return the tune of a playing ``url`` of this file, ``None`` for any other file."""

        if not url.startswith(self.local_path):
            return None
        return tune_of_url(url)

    def process_file(self, tune):
        """Return the file the command line player gets; the tune is passed separately."""

        return self.local_path

    def length_of(self, tune):
        """Return the HVSC length of the 1-based ``tune`` in seconds, ``0`` when unknown."""

        if 0 < tune <= len(self.lengths):
            return self.lengths[tune - 1]
        return 0


def header_fields(local_path, stem):
    """Return ``(songs, start tune, name, author)`` of the SID file at ``local_path``.

    Raises:
        OSError: The file cannot be read.
        ValueError: The header is invalid.
    """

    header = read_sid_header(local_path)
    return max(header.songs, 1), header.start_song, header.name or stem, header.author


def format_minutes(seconds):
    """Return ``seconds`` as ``m:ss``."""

    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def relative_sid_path(art):
    """Return the path of a SID artwork row relative to ``C64Music``."""

    path = art['relative_path']
    prefix = f"{C64MUSIC_DIR}/"
    return path[len(prefix):] if path.startswith(prefix) else path


def load_sid(art, set_info, local_path, lengths_of):
    """Read the SID file of the media row ``art`` and return ``(SidTune, start tune, error)``.

    A file with an invalid header still plays: it counts as one tune named
    like the file, and ``error`` is the (logged) ``ValueError``, else ``None``.

    Args:
        local_path: The file the player opens.
        lengths_of: ``lengths_of(sid_path)`` gives the HVSC lengths, or ``None``
            (``DatRepository.get_sid_tune``).

    Raises:
        OSError: The file cannot be read.
        Exception: Whatever ``lengths_of`` raises.
    """

    sid_path = relative_sid_path(art)
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    problem = None
    try:
        songs, start, name, author = header_fields(local_path, stem)
    except ValueError as error:
        log(f"UMSA music: SID header of {local_path!r} unreadable: {error}", level='warning')
        songs, start, name, author, problem = 1, 1, stem, '', error
    tune = SidTune(
        set_id=set_info['id'], sid_path=sid_path, local_path=local_path, songs=songs,
        lengths=tuple(lengths_of(sid_path) or ()), name=name, author=author,
        gamename=set_info['gamename'])
    return tune, start, problem


def load_random_sid(row, roots, cache, db_path):
    """Return the :class:`SidTune` of a row of ``random_sid_batch``.

    ``roots`` and ``cache`` resolve the file like a media row (a copy is made
    when the media cache mode asks for it). Runs in a thread that may wait.

    Raises:
        LookupError: The file of the row cannot be located.
        OSError, zipfile.BadZipFile: The file cannot be read or copied.
        ValueError: The header is invalid.
    """

    sid_path = relative_sid_path(row)
    set_info = {'id': row['id'], 'name': row['name'], 'gamename': row['gamename']}
    local_path = local_media_path(row, set_info, roots, cache)
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, _start, name, author = header_fields(local_path, stem)
    return SidTune(
        set_id=row['id'], sid_path=sid_path, local_path=local_path, songs=songs,
        lengths=tuple(read_sid_lengths(db_path, sid_path)), name=name, author=author,
        gamename=row['gamename'])
