"""SID side of the music playback: the tune collection, tune list and favourites.

A SID plays through a command line player (setting ``sidplay_exe``) or
through Kodi's ``audiodecoder.sidplay``, which plays every tune for 4
minutes. :class:`SidTune` is the tune collection the generic session of
``music_session`` plays; it ends a tune at its HVSC length (capped by
``vgm_max_duration``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core import log
from umsa_core.artwork import copies_media, local_media_path, resolve_artwork_path
from umsa_core.dat_repository import read_sid_lengths
from umsa_core.gb64_names import C64MUSIC_DIR
from umsa_core.sid_tunes import format_sid_title, read_sid_header, tune_of_url, tune_url

from . import error_notify, screensaver_vgm
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import KIND_SID_TUNES
from .strings import tr


@dataclass
class SidPlaybackCtx:
    """Services, settings and lists the SID workflows use.

    Attributes:
        gamelist: Context of the game list the tunes are shown in.
        music: Context of the music info (``screensaver_vgm``).
    """

    services: object = None
    settings: object = None
    gamelist: object = None
    music: object = None


@dataclass(frozen=True)
class SidTune:
    """One SID file with the data the list and the playback need.

    Implements the tune collection protocol of ``music_session``.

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

        return tr(S.SID_TUNE, tune)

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


def _header_fields(local_path, stem):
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


def load_random_sid(row, roots, cache, db_path):
    """Return the :class:`SidTune` of a row of ``random_sid_batch``.

    ``roots`` and ``cache`` resolve the file like a media row (a copy is made
    when the media cache mode asks for it). Runs in a thread that may wait.

    Raises:
        LookupError: The file of the row cannot be located.
        OSError: The file cannot be read.
        ValueError: The header is invalid.
    """

    sid_path = relative_sid_path(row)
    set_info = {'id': row['id'], 'name': row['name'], 'gamename': row['gamename']}
    if copies_media(cache, row):
        local_path = local_media_path(row, set_info, roots, cache)
    else:
        local_path = resolve_artwork_path(row, set_info, roots)
    if not local_path:
        raise LookupError(f"file of {sid_path}")
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, _start, name, author = _header_fields(local_path, stem)
    return SidTune(
        set_id=row['id'], sid_path=sid_path, local_path=local_path, songs=songs,
        lengths=tuple(read_sid_lengths(db_path, sid_path)), name=name, author=author,
        gamename=row['gamename'])


def open_sid(ctx, art, set_info, local_path):
    """Read the SID file, remember it and show its tune list.

    ``local_path`` is the file Kodi opens. An unreadable header gives a
    list of one tune and a notification; a file that cannot be read at all
    only the notification.

    Raises:
        Exception: Whatever the dat.db lookup of the lengths raises.
    """

    sid_path = relative_sid_path(art)
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, start, name, author = 1, 1, stem, ''
    try:
        songs, start, name, author = _header_fields(local_path, stem)
    except (OSError, ValueError) as error:
        log(f"UMSA gui: SID header of {local_path!r} unreadable: {error}", level='warning')
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)
        if isinstance(error, OSError):
            return
    lengths = ctx.services.ggdb.dats.get_sid_tune(sid_path) or ()
    listing = ctx.gamelist.listing
    listing.sid_tune = SidTune(
        set_id=set_info['id'], sid_path=sid_path, local_path=local_path,
        songs=songs, lengths=tuple(lengths), name=name, author=author,
        gamename=set_info['gamename'])
    listing.sid_start = start
    show_sid_tunes(ctx)


def _tune_label(sid, tune, start, favorite):
    """Return the list label of a tune: number, length, favourites in red."""

    label = tr(S.SID_TUNE_START, tune) if tune == start else tr(S.SID_TUNE, tune)
    length = sid.length_of(tune)
    if length:
        label = tr(S.VGM_TRACK_LENGTH, label, format_minutes(length))
    return f"[COLOR red]{label}[/COLOR]" if favorite else label


def show_sid_tunes(ctx, pos=0):
    """Show the tunes of the remembered SID in the game list.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    listing = ctx.gamelist.listing
    sid = listing.sid_tune
    favorites = ctx.services.ggdb.status.get_sid_favorite_tunes(sid.set_id, sid.sid_path)
    rows = [{'id': f"sidtune::{tune}",
             'name': _tune_label(sid, tune, listing.sid_start, tune in favorites),
             'year': '', 'maker': ''}
            for tune in range(1, sid.songs + 1)]
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_SID_TUNES, f"{sid.name} - {sid.gamename}"),
        pos=pos, kind=KIND_SID_TUNES)


def play_sid_tune(ctx, tune):
    """Play the 1-based ``tune`` of the remembered SID.

    A VGM that plays or a random music playback refuses the start silently.
    A failure is reported with one notification.
    """

    emulation = ctx.services.emulation
    music = ctx.services.random_music
    if ((emulation is not None and (emulation.playvgm or emulation.playrandomvgm))
            or (music is not None and music.active)):
        log("UMSA gui: SID start refused, music plays", level='debug')
        return
    sid = ctx.gamelist.listing.sid_tune
    try:
        ctx.services.music_session.start(
            sid, tune, ctx.settings.vgm_max_duration,
            on_info=lambda text: screensaver_vgm.show_vgm_info(ctx.music, text),
            on_end=lambda: screensaver_vgm.hide_vgm_info(ctx.music))
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: SID {sid.sid_path} tune {tune} failed: {error}", level='error')
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)


def toggle_sid_tune_favorite(ctx, tune):
    """Add the 1-based ``tune`` of the shown SID to the favourites, or remove it.

    The list is shown again at the same position with the new colour.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    sid = ctx.gamelist.listing.sid_tune
    ctx.services.ggdb.status.toggle_sid_favorite(sid.set_id, sid.sid_path, tune)
    show_sid_tunes(ctx, pos=tune - 1)
