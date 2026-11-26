"""Media list, VGM track list and recommended games list of the UMSA frontend.

All lists end up in the game list control, so they build the entries and hand
them over to ``popup_gamelist``.
"""

import os
import traceback
from dataclasses import dataclass
from json import loads
from random import choice

import xbmc
from umsa_core import ShutdownRequested
from umsa_core.background_call import CallCancelled
from umsa_core.dat_parser import find_recommended
from umsa_core.game_labels import split_gamename
from umsa_core.game_repository import parse_recommended_games
from umsa_core.vgm_favorites import favorite_tracks
from umsa_core.vgm_header import track_member, vgm_track_lengths

from . import error_notify, optional_plugins, progress_call, youtube
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import (
    ENTRY_SEARCH,
    ENTRY_VGM_TRACK,
    KIND_MEDIA,
    KIND_VGM_TRACKS,
    SEARCH_MARP,
    SEARCH_YOUTUBE,
)
from .strings import tr

# heading rows that start an online search when clicked
YOUTUBE_SEARCH_ID = f"{ENTRY_SEARCH}::{SEARCH_YOUTUBE}"
MARP_SEARCH_ID = f"{ENTRY_SEARCH}::{SEARCH_MARP}"


@dataclass
class MediaCtx:
    """Media and recommended games of the shown software.

    Attributes:
        gamelist: Context of the game list the entries are shown in.
    """

    services: object = None
    software: object = None
    gamelist: object = None


def choose_media(ctx):
    """Dialog to choose media for playing."""

    media_list = []
    video = [{'name': tr(S.MEDIA_VIDEOS), 'id': '0', 'year': '', 'maker': ''}]
    manual = [{'name': tr(S.MEDIA_MANUALS), 'id': '0', 'year': '', 'maker': ''}]
    vgm = [{'name': tr(S.MEDIA_MUSIC), 'id': '0', 'year': '', 'maker': ''}]

    xbmc.log(f"UMSA gui: choose media - {ctx.software.vgms}", xbmc.LOGDEBUG)
    if ctx.software.vgms:
        # show the title, keep the short set name as id for playback
        vgm_titles = ctx.software.vgm_titles or {}
        titled = sorted(
            ((vgm_titles.get(vgmitem) or vgmitem, vgmitem) for vgmitem in ctx.software.vgms),
            key=lambda entry: entry[0].lower())
        for title, vgmitem in titled:
            vgm.append({'name': title, 'id': "vgm::" + vgmitem, 'year': '', 'maker': ''})
    xbmc.log(f"UMSA gui: choose media - vgmlist {vgm}", xbmc.LOGDEBUG)
    for j in ctx.software.info:
        for i in j:
            if 'video' in i:
                video.append(
                    {'name': f"{i['gamename']} ({i['swl_name']})",
                     'id': i['video'],
                     'year': '',
                     'maker': ''
                     }
                    )
            if 'manual' in i:
                manual.append(
                    {'name': f"{i['gamename']} ({i['swl_name']})",
                     'id': i['manual'],
                     'year': '',
                     'maker': ''
                     }
                    )
    media = ctx.services.ggdb.status.get_further_media(ctx.software.actset['id'])
    if not optional_plugins.youtube_available():
        yt_list = []
    elif media and media['youtube']:
        yt_list = [{'name': tr(S.MEDIA_YOUTUBE), 'id': YOUTUBE_SEARCH_ID,
                    'year': '', 'maker': ''}]
        for i in loads(media['youtube']):
            yt_list.append(
                {'name': i[1], 'id': f"yt::{i[0]}", 'year': '', 'maker': ''})
    else:
        yt_list = [{'name': tr(S.MEDIA_YOUTUBE_SEARCH),
                    'id': YOUTUBE_SEARCH_ID, 'year': '', 'maker': ''}]
    if media and media['marp']:
        marp_list = [{'name': tr(S.MEDIA_REPLAYS), 'id': MARP_SEARCH_ID,
                      'year': '', 'maker': ''}]
        for i in loads(media['marp']):
            marp_list.append({
                'name': "{} ({} - {})".format(i['player'], i['percentage'], i['points']),
                'id': "{}::{}".format(i['set_name'], i['download']),
                'year': i['rank'], 'maker': i['version']})
    else:
        marp_list = [{'name': tr(S.MEDIA_REPLAYS_SEARCH),
                      'id': MARP_SEARCH_ID, 'year': '', 'maker': ''}]

    pos = 0
    if len(video) > 1:
        media_list.extend(video)
        pos = 1
    if len(manual) > 1:
        media_list.extend(manual)
        pos = 1
    if len(vgm) > 1:
        media_list.extend(vgm)
        pos = 1
    media_list.extend(yt_list)
    media_list.extend(marp_list)

    gamelist_workflows.popup_gamelist(ctx.gamelist, media_list, tr(S.CHOOSE_MEDIA), pos=pos, kind=KIND_MEDIA)


def show_rec(ctx, focus=True):
    """Show the recommended games of mameinfo.dat in the game list."""

    # the active set first, then the first set with a "Recommended Games" section
    text = find_recommended(ctx.software.all_dat.get(ctx.software.actset['id'], {}))
    if not text:
        for set_dats in ctx.software.all_dat.values():
            text = find_recommended(set_dats)
            if text:
                break
    rec_list, pos = parse_recommended_games(text, ctx.services.ggdb.games)
    gamelist_workflows.popup_gamelist(ctx.gamelist, rec_list, tr(S.RECOMMENDED), pos=pos, focus=focus)


def _minutes(seconds):
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def vgm_track_label(member, lengths, favorite):
    """Return the list label of a VGM track: name, length, favourites in red.

    ``lengths`` is ``(total_seconds, loop_seconds)`` or ``None`` (unreadable
    header: no length).
    """

    name = os.path.splitext(member)[0]
    if lengths is not None:
        total, loop = lengths
        if loop:
            name = tr(S.VGM_TRACK_LENGTH_LOOP, name, _minutes(total))
        else:
            name = tr(S.VGM_TRACK_LENGTH, name, _minutes(total))
    if favorite:
        name = f"[COLOR red]{name}[/COLOR]"
    return name


def vgm_archive(emulation, set_name):
    """Return the path of the zip of the vgmplay set ``set_name``.

    Raises:
        FileNotFoundError: The archive is not in the ROM folders.
    """

    archive = emulation.find_roms('vgmplay', set_name)
    if archive is None:
        raise FileNotFoundError(set_name)
    return archive


def show_vgm_tracks(ctx, set_name, pos=0):
    """Show the tracks of the vgmplay set ``set_name`` in the game list.

    Every track shows its length from the header; favourite VGM tracks are
    red. OK plays a track, the context key toggles its favourite.

    Raises:
        FileNotFoundError: The zip of the set is missing.
        BadZipFile, OSError: The zip of the set cannot be read.
    """

    tracks = vgm_track_lengths(vgm_archive(ctx.services.emulation, set_name))
    set_id = ctx.software.vgm_ids.get(set_name)
    favorites = set()
    if set_id is not None:
        favorites = favorite_tracks(
            [member for member, _lengths in tracks],
            ctx.services.ggdb.status.get_vgm_favorite_members(set_id))
    rows = [{'id': f"{ENTRY_VGM_TRACK}::{number}",
             'name': vgm_track_label(member, lengths, number in favorites),
             'year': '', 'maker': ''}
            for number, (member, lengths) in enumerate(tracks, start=1)]
    ctx.gamelist.listing.vgm_set = set_name
    title = ctx.software.vgm_titles.get(set_name) or set_name
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_VGM_TRACKS, title), pos=pos, kind=KIND_VGM_TRACKS)


def toggle_vgm_track_favorite(ctx, track):
    """Add track ``track`` of the shown VGM set to the favourites, or remove it.

    The list is shown again at the same position with the new colour.

    Raises:
        IndexError: ``track`` is not a track of the set.
        FileNotFoundError: The zip of the set is missing.
        BadZipFile, OSError: The zip of the set cannot be read.
        sqlite3.Error: status.db could not be written.
    """

    set_name = ctx.gamelist.listing.vgm_set
    set_id = ctx.software.vgm_ids.get(set_name)
    if set_id is None:
        xbmc.log(f"UMSA gui: no set id for VGM set {set_name}", xbmc.LOGWARNING)
        return
    member = track_member(vgm_archive(ctx.services.emulation, set_name), track)
    ctx.services.ggdb.status.toggle_vgm_favorite(set_id, member)
    show_vgm_tracks(ctx, set_name, pos=track - 1)


def play_random_youtube(ctx):
    """Search YouTube for the shown game and play one hit at random.

    Without the YouTube plugin, without a hit or on an error the user is
    told so; a cancelled search stays silent.

    Returns:
        ``False`` when Kodi shuts down during the search, else ``True``.
    """

    if not optional_plugins.youtube_available():
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_YOUTUBE_MISSING)
        return True
    title = split_gamename(ctx.software.actset['gamename'])[0]
    machine = ctx.software.actset['machine_name']
    try:
        hits = progress_call.call_with_progress(
            ctx.services, S.MEDIA_YOUTUBE, S.PROGRESS_SEARCHING,
            lambda: youtube.search(title, machine))
        if hits:
            ctx.services.player.play(
                optional_plugins.YOUTUBE_PLAY_URL.format(choice(hits)[0]), windowed=True)
            ctx.software.already_playing = False
        else:
            xbmc.log("UMSA gui: youtube search found nothing", xbmc.LOGINFO)
            error_notify.notify_error(
                ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
                reason_id=S.REASON_NOTHING_FOUND)
    except CallCancelled:
        xbmc.log("UMSA gui: youtube search cancelled", xbmc.LOGDEBUG)
    except ShutdownRequested:
        xbmc.log("UMSA gui: youtube search stopped by Kodi shutdown", xbmc.LOGINFO)
        return False
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: youtube video failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED, error=error)
    return True
