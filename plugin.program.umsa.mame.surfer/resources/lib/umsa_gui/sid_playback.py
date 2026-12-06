"""SID tune list of the frontend: open a SID, show, play and mark its tunes.

The tune collection is ``umsa_core.music.sid.SidTune``; the session of
``umsa_core.music`` plays it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from umsa_core import log
from umsa_core.music.sid import SidTune, format_minutes, header_fields, relative_sid_path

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
        songs, start, name, author = header_fields(local_path, stem)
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
    if ((emulation is not None and emulation.playvgm)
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
