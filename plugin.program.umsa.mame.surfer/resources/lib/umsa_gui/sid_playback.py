"""SID tune list of the frontend: open a SID, show, play and mark its tunes.

The tune collection is ``umsa_core.music.sid.SidTune``; the music service
plays it (``music_client``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core import log
from umsa_core.music.kinds import KIND_SID
from umsa_core.music.sid import SidTune, format_minutes, header_fields, relative_sid_path

from . import error_notify, music_client
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import ENTRY_ALBUM, KIND_SID_TUNES
from .strings import tr


@dataclass
class SidPlaybackCtx:
    """Services and lists the SID workflows use.

    Attributes:
        gamelist: Context of the game list the tunes are shown in.
    """

    services: object = None
    gamelist: object = None


def load_sid(services, art, set_info, local_path, notify=True):
    """Read the SID file and return ``(SidTune, start tune)``.

    ``local_path`` is the file Kodi opens. An unreadable header gives a
    one-tune tune and, with ``notify``, a notification; a file that cannot be
    read at all gives ``None`` (also with that notification). Runs in the
    window thread: it reads dat.db.

    Raises:
        Exception: Whatever the dat.db lookup of the lengths raises.
    """

    sid_path = relative_sid_path(art)
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, start, name, author = 1, 1, stem, ''
    try:
        songs, start, name, author = header_fields(local_path, stem)
    except (OSError, ValueError) as error:
        log(f"UMSA gui: SID header of {local_path!r} unreadable: {error}", level='warning')
        if notify:
            error_notify.notify_error(services.dialog, S.VGM_FAILED, error=error)
        if isinstance(error, OSError):
            return None
    lengths = services.ggdb.dats.get_sid_tune(sid_path) or ()
    tune = SidTune(
        set_id=set_info['id'], sid_path=sid_path, local_path=local_path,
        songs=songs, lengths=tuple(lengths), name=name, author=author,
        gamename=set_info['gamename'])
    return tune, start


def open_sid(ctx, art, set_info, local_path):
    """Read the SID file, remember it and show its tune list.

    An unreadable header gives a list of one tune and a notification; a file
    that cannot be read at all only the notification.

    Raises:
        Exception: Whatever the dat.db lookup of the lengths raises.
    """

    loaded = load_sid(ctx.services, art, set_info, local_path)
    if loaded is None:
        return
    listing = ctx.gamelist.listing
    listing.sid_tune, listing.sid_start = loaded
    show_sid_tunes(ctx)


def _tune_label(sid, tune, start, favorite):
    """Return the list label of a tune: number, length, favourites in red."""

    label = tr(S.SID_TUNE_START, tune) if tune == start else tr(S.SID_TUNE, tune)
    length = sid.length_of(tune)
    if length:
        label = tr(S.VGM_TRACK_LENGTH, label, format_minutes(length))
    return f"[COLOR red]{label}[/COLOR]" if favorite else label


def tune_labels(services, sid, start):
    """Return the list labels of the tunes of ``sid``, favourites in red.

    ``start`` is the start tune of the file.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    favorites = services.ggdb.status.get_sid_favorite_tunes(sid.set_id, sid.sid_path)
    return [_tune_label(sid, tune, start, tune in favorites)
            for tune in range(1, sid.songs + 1)]


def show_sid_tunes(ctx, pos=0):
    """Show the tunes of the remembered SID in the game list.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    listing = ctx.gamelist.listing
    sid = listing.sid_tune
    labels = tune_labels(ctx.services, sid, listing.sid_start)
    rows = [{'id': f"sidtune::{tune}", 'name': label, 'year': '', 'company': ''}
            for tune, label in enumerate(labels, start=1)]
    rows.append({'id': f"{ENTRY_ALBUM}::1", 'name': tr(S.LIST_PLAY_ALBUM), 'year': '', 'company': ''})
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_SID_TUNES, f"{sid.name} - {sid.gamename}"),
        pos=pos, kind=KIND_SID_TUNES)


def play_sid_tune(ctx, tune, album=False, sid=None):
    """Ask the music service to play the 1-based ``tune`` of a SID.

    The SID is ``sid`` (a ``SidTune``), by default the remembered one. Only
    that tune plays, with ``album`` all tunes from it on; the start replaces
    whatever music plays.
    """

    if sid is None:
        sid = ctx.gamelist.listing.sid_tune
    music_client.play_tunes(
        KIND_SID, sid.set_id, tune, gamename=sid.gamename, path=sid.sid_path, album=album)


def toggle_sid_tune_favorite(ctx, tune, sid=None):
    """Ask the music service to toggle the favourite of the 1-based ``tune`` of a SID.

    The SID is ``sid`` (a ``SidTune``), by default the shown one.

    The service answers with ``UMSA.Music.Event.favorite_changed``; the
    window then shows the list again with the new colour.
    """

    if sid is None:
        sid = ctx.gamelist.listing.sid_tune
    music_client.toggle_favorite(
        KIND_SID, sid.set_id, tune=tune, path=sid.sid_path, title=sid.name)
