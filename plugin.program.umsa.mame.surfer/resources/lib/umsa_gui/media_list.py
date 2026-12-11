"""Media list, VGM track list and recommended games list of the UMSA frontend.

All lists end up in the game list control, so they build the entries and hand
them over to ``popup_gamelist``.
"""

import os
import sqlite3
import traceback
from dataclasses import dataclass
from json import loads
from random import choice

import xbmc
from umsa_core import ShutdownRequested
from umsa_core.artwork import categorize_art_type
from umsa_core.background_call import CallCancelled
from umsa_core.dat_parser import find_recommended
from umsa_core.exodos_artwork import SOURCE as EXODOS_SOURCE
from umsa_core.game_labels import split_gamename
from umsa_core.game_repository import parse_recommended_games
from umsa_core.marp_list import parse_stored
from umsa_core.media_files import (
    MEDIA_KINDS,
    art_file_name,
    is_sid,
    media_kind,
    youtube_video_id,
)
from umsa_core.music.playlist import KIND_VGM
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.vgm_favorites import favorite_tracks
from umsa_core.vgm_header import track_member, vgm_track_lengths

from . import error_notify, music_client, optional_plugins, progress_call, sid_playback, youtube
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import (
    ENTRY_ALBUM,
    ENTRY_MEDIA_FILE,
    ENTRY_SEARCH,
    ENTRY_SID,
    ENTRY_SPC,
    ENTRY_VGM_TRACK,
    KIND_MEDIA,
    KIND_VGM_TRACKS,
    SEARCH_MARP,
    SEARCH_MARP_MORE,
    SEARCH_YOUTUBE,
)
from .strings import tr

# heading rows that start an online search when clicked
YOUTUBE_SEARCH_ID = f"{ENTRY_SEARCH}::{SEARCH_YOUTUBE}"
MARP_SEARCH_ID = f"{ENTRY_SEARCH}::{SEARCH_MARP}"
MARP_MORE_ID = f"{ENTRY_SEARCH}::{SEARCH_MARP_MORE}"


@dataclass
class MediaCtx:
    """Media and recommended games of the shown software.

    Attributes:
        gamelist: Context of the game list the entries are shown in.
    """

    services: object = None
    software: object = None
    gamelist: object = None
    settings: object = None


def _file_label(set_info, art, group):
    """Return the list label of a media row: ``name (system)``.

    eXoDOS rows have many files per set, so ``name`` is the file name without
    its extension; other sources show the game name. The extras group adds the
    file type unless the file is a PDF.
    """

    system = set_info.get('system_abbr') or set_info['swl_name']
    file_name = os.path.basename(art_file_name(art))
    stem, extension = os.path.splitext(file_name)
    name = stem if art.get('source') == EXODOS_SOURCE else set_info['gamename']
    extension = extension[1:].upper()
    if group == 'extra' and extension and extension != 'PDF':
        return f"{name} ({system}, {extension})"
    return f"{name} ({system})"


def has_mame_set(software):
    """Return whether any set of the shown software is an arcade (MAME) set."""

    return any(set_info.get('swl_name') == 'mame'
               for machine in software.info for set_info in machine)


def marp_set(software):
    """Return the set whose MARP replays are shown, or ``None``.

    The active set when it is an arcade (MAME) set, else the first arcade set
    of the software.
    """

    if software.actset.get('swl_name') == 'mame':
        return software.actset
    for machine in software.info:
        for set_info in machine:
            if set_info.get('swl_name') == 'mame':
                return set_info
    return None


def _marp_entries(ctx, set_info):
    """Return the replay rows of ``set_info``: heading, replays, "next 50" row.

    Without a stored list the heading asks for the search.
    """

    media = ctx.services.ggdb.status.get_further_media(set_info['id'])
    if not (media and media['marp']):
        return [{'name': tr(S.MEDIA_REPLAYS_SEARCH), 'id': MARP_SEARCH_ID,
                 'year': '', 'maker': ''}]
    stored = parse_stored(media['marp'])
    if not stored.valid:
        xbmc.log(f"UMSA gui: stored replays of set {set_info['id']} are unreadable",
                 xbmc.LOGWARNING)
    rows = [{'name': tr(S.MEDIA_REPLAYS), 'id': MARP_SEARCH_ID, 'year': '', 'maker': ''}]
    for replay in stored.replays:
        rows.append({
            'name': "{} ({} - {})".format(
                replay['player'], replay['percentage'], replay['points']),
            'id': "{}::{}".format(replay['set_name'], replay['download']),
            'year': replay['rank'], 'maker': replay['version']})
    if stored.more:
        rows.append({'name': tr(S.MEDIA_REPLAYS_MORE), 'id': MARP_MORE_ID,
                     'year': '', 'maker': ''})
    return rows


def _sid_entry(ctx, art):
    """Return the media list entry of a SID row, with its tune count when known."""

    path = sid_playback.relative_sid_path(art)
    stem = os.path.splitext(os.path.basename(path))[0]
    try:
        lengths = ctx.services.ggdb.dats.get_sid_tune(path)
    except sqlite3.Error as error:
        xbmc.log(f"UMSA gui: SID tunes could not be read: {error}", xbmc.LOGWARNING)
        lengths = None
    name = tr(S.SID_ENTRY, stem, len(lengths)) if lengths else tr(S.SID_ENTRY_PLAIN, stem)
    return {'name': name, 'id': f"{ENTRY_SID}::{art['art_id']}", 'year': '', 'maker': ''}


def _add_media_files(ctx, video, manual, music, extras):
    """Append the media rows of every shown set to their groups.

    Only files Kodi can open are listed; the others stay in the database.
    SID files are listed only when a SID player is available.
    """

    groups = {'video': video, 'manual': manual, 'audio': music, 'extra': extras}
    sidplay = optional_plugins.sid_playable(ctx.settings)
    for machine in ctx.software.info:
        for set_info in machine:
            for art in set_info.get('media', ()):
                if is_sid(art_file_name(art)):
                    if sidplay:
                        music.append(_sid_entry(ctx, art))
                    continue
                if media_kind(art_file_name(art)) not in MEDIA_KINDS:
                    continue
                group = categorize_art_type(art['type'])
                groups[group].append(
                    {'name': _file_label(set_info, art, group),
                     'id': f"{ENTRY_MEDIA_FILE}::{art['art_id']}",
                     'year': '', 'maker': ''})


def exodos_youtube_id(services, actset):
    """Return the YouTube id of the LaunchBox ``VideoUrl`` of ``actset``, or ``None``.

    A read error is logged and gives ``None``.
    """

    try:
        game = services.ggdb.dats.get_exodos_game(actset['id'])
    except Exception as error:  # noqa: BLE001 - the media list must still be shown
        xbmc.log(f"UMSA gui: eXoDOS video url could not be read: {error}", xbmc.LOGWARNING)
        return None
    return youtube_video_id(game.get('video_url')) if game else None


def _exodos_youtube_entry(ctx):
    """Return the YouTube entry of the LaunchBox ``VideoUrl`` of the set, or ``None``."""

    video_id = exodos_youtube_id(ctx.services, ctx.software.actset)
    if video_id is None:
        return None
    return {'name': ctx.software.actset['gamename'], 'id': f"yt::{video_id}",
            'year': '', 'maker': ''}


def choose_media(ctx):
    """Dialog to choose media for playing."""

    media_list = []
    video = [{'name': tr(S.MEDIA_VIDEOS), 'id': '0', 'year': '', 'maker': ''}]
    manual = [{'name': tr(S.MEDIA_MANUALS), 'id': '0', 'year': '', 'maker': ''}]
    music = [{'name': tr(S.MEDIA_MUSIC), 'id': '0', 'year': '', 'maker': ''}]
    extras = [{'name': tr(S.MEDIA_EXTRAS), 'id': '0', 'year': '', 'maker': ''}]

    xbmc.log(f"UMSA gui: choose media - {ctx.software.vgms}", xbmc.LOGDEBUG)
    if ctx.software.vgms:
        # show the title, keep the short set name as id for playback
        vgm_titles = ctx.software.vgm_titles or {}
        titled = sorted(
            ((vgm_titles.get(vgmitem) or vgmitem, vgmitem) for vgmitem in ctx.software.vgms),
            key=lambda entry: entry[0].lower())
        for title, vgmitem in titled:
            music.append({'name': title, 'id': "vgm::" + vgmitem, 'year': '', 'maker': ''})
    if ctx.software.spcs and optional_plugins.spc_playable(ctx.settings):
        spc_titles = ctx.software.spc_titles or {}
        titled = sorted(
            ((spc_titles.get(spcitem) or spcitem, spcitem) for spcitem in ctx.software.spcs),
            key=lambda entry: entry[0].lower())
        for title, spcitem in titled:
            music.append({'name': tr(S.SPC_ENTRY, title), 'id': f"{ENTRY_SPC}::{spcitem}",
                        'year': '', 'maker': ''})
    xbmc.log(f"UMSA gui: choose media - vgmlist {music}", xbmc.LOGDEBUG)
    _add_media_files(ctx, video, manual, music, extras)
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

    exodos_video = _exodos_youtube_entry(ctx)
    if exodos_video and yt_list:
        yt_list.insert(1, exodos_video)

    # the artwork group (empty for now) leads; the order of the groups lives here
    artwork = []
    groups = (artwork, music, manual, extras, video)
    pos = 0
    for group in groups:
        if len(group) > 1:
            media_list.extend(group)
            pos = 1
    media_list.extend(yt_list)
    if has_mame_set(ctx.software):
        media_list.extend(_marp_entries(ctx, marp_set(ctx.software)))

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

    archive = emulation.find_roms(VGMPLAY_LIST, set_name)
    if archive is None:
        raise FileNotFoundError(set_name)
    return archive


def show_vgm_tracks(ctx, set_name, pos=0):
    """Show the tracks of the vgmplay set ``set_name`` in the game list.

    Every track shows its length from the header; favourite VGM tracks are
    red. OK plays a track, the context key toggles its favourite; the last
    row plays them all.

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
    rows.append({'id': f"{ENTRY_ALBUM}::1", 'name': tr(S.LIST_PLAY_ALBUM), 'year': '', 'maker': ''})
    ctx.gamelist.listing.vgm_set = set_name
    title = ctx.software.vgm_titles.get(set_name) or set_name
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_VGM_TRACKS, title), pos=pos, kind=KIND_VGM_TRACKS)


def toggle_vgm_track_favorite(ctx, track):
    """Ask the music service to toggle the favourite of track ``track`` of the shown VGM set.

    The service answers with ``UMSA.Music.Event.favorite_changed``; the
    window then shows the list again with the new colour.

    Raises:
        IndexError: ``track`` is not a track of the set.
        FileNotFoundError: The zip of the set is missing.
        BadZipFile, OSError: The zip of the set cannot be read.
    """

    set_name = ctx.gamelist.listing.vgm_set
    set_id = ctx.software.vgm_ids.get(set_name)
    if set_id is None:
        xbmc.log(f"UMSA gui: no set id for VGM set {set_name}", xbmc.LOGWARNING)
        return
    member = track_member(vgm_archive(ctx.services.emulation, set_name), track)
    music_client.toggle_favorite(
        KIND_VGM, set_id, member=member, title=os.path.splitext(member)[0])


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
