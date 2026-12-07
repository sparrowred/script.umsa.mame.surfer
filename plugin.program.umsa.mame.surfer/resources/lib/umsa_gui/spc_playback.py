"""SPC track list of the frontend: unpack a set behind the progress dialog, show, play and mark its tracks.

The set and the unpacking live in ``umsa_core.music.spc``; Kodi's ``vfs.rar``
comes in as ``umsa_core_kodi.KodiRarReader``. The music service plays the
tracks (``music_client``).
"""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core import ShutdownRequested, log
from umsa_core.background_call import CallCancelled
from umsa_core.music.playlist import KIND_SPC
from umsa_core.music.sid import format_minutes
from umsa_core.music.spc import prepare_spc_set
from umsa_core_kodi import KodiRarReader

from . import error_notify, music_client, progress_call
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import ENTRY_ALBUM, ENTRY_SPC_TRACK, KIND_SPC_TRACKS
from .strings import tr


@dataclass
class SpcPlaybackCtx:
    """Services, settings and lists the SPC workflows use.

    Attributes:
        software: State block with the SPC sets of the shown software.
        gamelist: Context of the game list the tracks are shown in.
    """

    services: object = None
    settings: object = None
    software: object = None
    gamelist: object = None


def open_spc(ctx, set_name):
    """Unpack the SPC set ``set_name`` behind the progress dialog and show its tracks.

    A failure is reported with one notification; a cancel and a Kodi shutdown
    stay silent.
    """

    set_info = {
        'id': ctx.software.spc_ids.get(set_name), 'name': set_name,
        'gamename': ctx.software.spc_titles.get(set_name) or set_name}
    settings = ctx.settings
    cache = ctx.services.archive_cache
    wait = ctx.services.abort_wait
    try:
        spc = progress_call.call_with_progress(
            ctx.services, S.CHOOSE_MEDIA, S.LOADING,
            lambda: prepare_spc_set(set_info, settings, cache, wait, KodiRarReader()))
    except CallCancelled:
        log('UMSA gui: SPC unpacking cancelled', level='debug')
        return
    except ShutdownRequested:
        log('UMSA gui: SPC unpacking stopped by Kodi shutdown')
        return
    except LookupError as error:
        log(f"UMSA gui: SPC set {set_name} failed: {error}", level='error')
        error_notify.notify_error(
            ctx.services.dialog, S.SPC_FAILED, reason_id=S.REASON_SPC_NO_ARCHIVER, error=error)
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: SPC set {set_name} failed: {error}", level='error')
        error_notify.notify_error(ctx.services.dialog, S.SPC_FAILED, error=error)
        return
    ctx.gamelist.listing.spc_set = spc
    show_spc_tracks(ctx)


def _track_label(spc, number, favorite):
    """Return the list label of a track: number, title, length, favourites in red."""

    tag = spc.tags[number - 1]
    label = f"{number}. {tag.title or tr(S.SPC_TRACK, number)}"
    length = spc.length_of(number)
    if length:
        label = tr(S.VGM_TRACK_LENGTH, label, format_minutes(length))
    return f"[COLOR red]{label}[/COLOR]" if favorite else label


def show_spc_tracks(ctx, pos=0):
    """Show the tracks of the remembered SPC set in the game list.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    spc = ctx.gamelist.listing.spc_set
    favorites = ctx.services.ggdb.status.get_spc_favorite_members(spc.set_id)
    rows = [{'id': f"{ENTRY_SPC_TRACK}::{number}",
             'name': _track_label(spc, number, member in favorites),
             'year': '', 'maker': ''}
            for number, member in enumerate(spc.members, start=1)]
    rows.append({'id': f"{ENTRY_ALBUM}::1", 'name': tr(S.LIST_PLAY_ALBUM), 'year': '', 'maker': ''})
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_SPC_TRACKS, spc.gamename),
        pos=pos, kind=KIND_SPC_TRACKS)


def play_spc_track(ctx, number, album=False):
    """Ask the music service to play the 1-based track ``number`` of the remembered SPC set.

    Only that track plays, with ``album`` all tracks from it on; the start
    replaces whatever music plays.
    """

    spc = ctx.gamelist.listing.spc_set
    music_client.play_tunes(
        KIND_SPC, spc.set_id, number, name=spc.set_name, gamename=spc.gamename,
        member=spc.members[number - 1], album=album)


def toggle_spc_track_favorite(ctx, number):
    """Ask the music service to toggle the favourite of the 1-based track ``number`` of the shown SPC set.

    The service answers with ``UMSA.Music.Event.favorite_changed``; the
    window then shows the list again with the new colour.
    """

    spc = ctx.gamelist.listing.spc_set
    music_client.toggle_favorite(
        KIND_SPC, spc.set_id, member=spc.members[number - 1], title=spc.gamename)
