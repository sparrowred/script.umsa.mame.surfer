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
import xbmcgui
from umsa_core import ShutdownRequested, browser
from umsa_core.artwork import (
    categorize_art_type,
    copies_media,
    local_media_path,
    resolve_artwork_path,
)
from umsa_core.background_call import CallCancelled
from umsa_core.dat_parser import find_recommended
from umsa_core.exodos.artwork import SOURCE as EXODOS_SOURCE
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
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.vgm_favorites import favorite_tracks
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.vgm_header import track_member, vgm_track_lengths

from . import (
    artwork_viewer,
    error_notify,
    music_client,
    optional_plugins,
    progress_call,
    sid_playback,
    spc_playback,
    youtube,
)
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import (
    ARTWORK_ALL,
    ARTWORK_COMPARE,
    ARTWORK_COVER,
    ENTRY_ALBUM,
    ENTRY_ALL_TRACK,
    ENTRY_ALL_TRACK_SET,
    ENTRY_ARTWORK,
    ENTRY_GROUP,
    ENTRY_MEDIA_FILE,
    ENTRY_SEARCH,
    ENTRY_SID,
    ENTRY_SPC,
    ENTRY_VGM_TRACK,
    GROUP_ARTWORK,
    GROUP_EXTRA,
    GROUP_MANUAL,
    GROUP_MUSIC,
    GROUP_VIDEO,
    KIND_ALL_TRACKS,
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


@dataclass
class MusicSet:
    """A music set of the shown software, before its tracks are read.

    Attributes:
        kind: ``KIND_VGM``, ``KIND_SPC`` or ``KIND_SID``.
        key: VGM set name, SPC set name or the ``art_id`` of the SID row (text).
        art: Media row of a SID, else ``None``.
        set_info: Set of that media row, else ``None``.
    """

    kind: str
    key: str
    title: str
    art: object = None
    set_info: object = None


@dataclass
class LoadedSet:
    """The tracks of a music set, as the all-tracks list shows and plays them.

    Attributes:
        data: VGM: list of ``(member, lengths)``; SPC: ``SpcSet``; SID: ``SidTune``.
        start: Start tune of a SID, else ``1``.
    """

    kind: str
    key: str
    title: str
    data: object
    start: int = 1

    @property
    def count(self):
        """Return the number of tracks."""

        return len(self.data) if self.kind == KIND_VGM else self.data.songs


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


def media_label(art, set_info):
    """Return the list label of the media row ``art`` of ``set_info``."""

    return _file_label(set_info, art, categorize_art_type(art['type']))


def media_rows(software, category):
    """Return ``(art, set_info)`` of the file rows the media list shows for ``category``.

    ``category`` is ``categorize_art_type`` of the rows (``video``, ``manual``,
    ``extra``, ``audio``), the rows in list order. SIDs are no file rows.
    """

    rows = []
    for machine in software.info:
        for set_info in machine:
            for art in set_info.get('media', ()):
                name = art_file_name(art)
                if (not is_sid(name) and media_kind(name) in MEDIA_KINDS
                        and categorize_art_type(art['type']) == category):
                    rows.append((art, set_info))
    return rows


def sid_local_path(settings, cache, art, set_info):
    """Return the local path of the SID file of a media row.

    When the media cache mode copies the row the file is copied first (this
    blocks: run it behind the progress dialog).

    Raises:
        LookupError: The file of the row cannot be located.
    """

    roots = settings.core.artwork_roots()
    if copies_media(cache, art):
        path = local_media_path(art, set_info, roots, cache)
    else:
        path = resolve_artwork_path(art, set_info, roots)
    if not path:
        raise LookupError(f"file of media row {art['art_id']}")
    return path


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
        return [{'name': _heading_label(S.MEDIA_REPLAYS_SEARCH), 'id': MARP_SEARCH_ID,
                 'year': '', 'maker': ''}]
    stored = parse_stored(media['marp'])
    if not stored.valid:
        xbmc.log(f"UMSA gui: stored replays of set {set_info['id']} are unreadable",
                 xbmc.LOGWARNING)
    rows = [{'name': _heading_label(S.MEDIA_REPLAYS), 'id': MARP_SEARCH_ID, 'year': '', 'maker': ''}]
    for replay in stored.replays:
        rows.append({
            'name': f"{replay['player']} ({replay['percentage']} - {replay['points']})",
            'id': f"{replay['set_name']}::{replay['download']}",
            'year': replay['rank'], 'maker': replay['version']})
    if stored.more:
        rows.append({'name': tr(S.MEDIA_REPLAYS_MORE), 'id': MARP_MORE_ID,
                     'year': '', 'maker': ''})
    return rows


def _sid_rows(software):
    """Return ``(art, set_info)`` of the SID rows of the shown sets, each SID file once.

    GameBase64 releases of one game (tape, disk) often reference the same
    file; the first set in list order keeps it.
    """

    rows = {}
    for machine in software.info:
        for set_info in machine:
            for art in set_info.get('media', ()):
                if is_sid(art_file_name(art)):
                    rows.setdefault(sid_playback.relative_sid_path(art), (art, set_info))
    return list(rows.values())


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


def _sorted_titles(names, titles):
    """Return ``(title, name)`` of ``names`` sorted by title; a set without title shows its name."""

    titles = titles or {}
    return sorted(((titles.get(name) or name, name) for name in names),
                  key=lambda entry: entry[0].lower())


def _add_media_files(ctx, video, manual, music, extras):
    """Append the media rows of every shown set to their groups.

    Only files Kodi can open are listed; the others stay in the database.
    SID files are listed only when a SID player is available, each file once.
    """

    groups = {'video': video, 'manual': manual, 'audio': music, 'extra': extras}
    sidplay = optional_plugins.music_players(ctx.settings.music).sid_playable()
    sids = {id(art) for art, _set_info in _sid_rows(ctx.software)}
    for machine in ctx.software.info:
        for set_info in machine:
            for art in set_info.get('media', ()):
                if is_sid(art_file_name(art)):
                    if sidplay and id(art) in sids:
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


def _heading_label(string_id):
    """Return the bold label of a heading row of the media list."""

    return f"[B]{tr(string_id)}[/B]"


def _heading(string_id, group):
    """Return the heading row of a media group: ``group::<group>``."""

    return {'name': _heading_label(string_id), 'id': f"{ENTRY_GROUP}::{group}",
            'year': '', 'maker': ''}


def _artwork_entries(software):
    """Return the artwork group: heading and the slideshow rows that have pictures.

    "All artwork" is left out when it shows the same pictures as the covers;
    "Snap compare" needs the snaps of at least two systems.
    """

    covers = len(artwork_viewer.cover_pictures(software))
    everything = len(artwork_viewer.all_pictures(software))
    rows = []
    if covers:
        rows.append(_artwork_row(ARTWORK_COVER, tr(S.ARTWORK_COVER_ENTRY, covers)))
    systems = len(artwork_viewer.snap_pictures(software))
    if systems >= artwork_viewer.MIN_COMPARE_SYSTEMS:
        rows.append(_artwork_row(ARTWORK_COMPARE, tr(S.ARTWORK_COMPARE_ENTRY, systems)))
    if everything != covers:
        rows.append(_artwork_row(ARTWORK_ALL, tr(S.ARTWORK_ALL_ENTRY, everything)))
    if not rows:
        return []
    return [_heading(S.MEDIA_ARTWORK, GROUP_ARTWORK), *rows]


def _artwork_row(key, name):
    """Return the slideshow row ``artwork::<key>`` of the artwork group."""

    return {'name': name, 'id': f"{ENTRY_ARTWORK}::{key}", 'year': '', 'maker': ''}


def choose_media(ctx):
    """Dialog to choose media for playing."""

    media_list = []
    video = [_heading(S.MEDIA_VIDEOS, GROUP_VIDEO)]
    manual = [_heading(S.MEDIA_MANUALS, GROUP_MANUAL)]
    music = [_heading(S.MEDIA_MUSIC, GROUP_MUSIC)]
    extras = [_heading(S.MEDIA_EXTRAS, GROUP_EXTRA)]

    xbmc.log(f"UMSA gui: choose media - {ctx.software.vgms}", xbmc.LOGDEBUG)
    if ctx.software.vgms:
        # show the title, keep the short set name as id for playback
        for title, vgmitem in _sorted_titles(ctx.software.vgms, ctx.software.vgm_titles):
            music.append({'name': title, 'id': "vgm::" + vgmitem, 'year': '', 'maker': ''})
    if ctx.software.spcs and optional_plugins.music_players(ctx.settings.music).spc_playable():
        for title, spcitem in _sorted_titles(ctx.software.spcs, ctx.software.spc_titles):
            music.append({'name': tr(S.SPC_ENTRY, title), 'id': f"{ENTRY_SPC}::{spcitem}",
                        'year': '', 'maker': ''})
    xbmc.log(f"UMSA gui: choose media - vgmlist {music}", xbmc.LOGDEBUG)
    _add_media_files(ctx, video, manual, music, extras)
    media = ctx.services.ggdb.status.get_further_media(ctx.software.actset['id'])
    if optional_plugins.youtube_mode() is optional_plugins.YOUTUBE_NONE:
        yt_list = []
    elif media and media['youtube']:
        yt_list = [{'name': _heading_label(S.MEDIA_YOUTUBE), 'id': YOUTUBE_SEARCH_ID,
                    'year': '', 'maker': ''}]
        for i in loads(media['youtube']):
            yt_list.append(
                {'name': i[1], 'id': f"yt::{i[0]}", 'year': '', 'maker': ''})
    else:
        yt_list = [{'name': _heading_label(S.MEDIA_YOUTUBE_SEARCH),
                    'id': YOUTUBE_SEARCH_ID, 'year': '', 'maker': ''}]

    exodos_video = _exodos_youtube_entry(ctx)
    if exodos_video and yt_list:
        yt_list.insert(1, exodos_video)

    # the artwork group leads; the order of the groups lives here
    artwork = _artwork_entries(ctx.software)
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
    """Show the recommended games of mameinfo.dat in the game list; games not in umsa.db in grey.

    The focus starts on the first game.
    """

    # the active set first, then the first set with a "Recommended Games" section
    text = find_recommended(ctx.software.all_dat.get(ctx.software.actset['id'], {}))
    if not text:
        for set_dats in ctx.software.all_dat.values():
            text = find_recommended(set_dats)
            if text:
                break
    rec_list, pos = parse_recommended_games(text, ctx.services.ggdb.games)
    for entry in rec_list:
        # not in umsa.db: shown, but a click does nothing (id 0)
        if entry.get('missing'):
            entry['name'] = f"[COLOR grey]{entry['name']}[/COLOR]"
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


def vgm_track_labels(ctx, set_name, tracks):
    """Return the list labels of ``tracks`` (``(member, lengths)``) of the set ``set_name``.

    Favourite tracks are red.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    set_id = ctx.software.vgm_ids.get(set_name)
    favorites = set()
    if set_id is not None:
        favorites = favorite_tracks(
            [member for member, _lengths in tracks],
            ctx.services.ggdb.status.get_vgm_favorite_members(set_id))
    return [vgm_track_label(member, lengths, number in favorites)
            for number, (member, lengths) in enumerate(tracks, start=1)]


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
    labels = vgm_track_labels(ctx, set_name, tracks)
    rows = [{'id': f"{ENTRY_VGM_TRACK}::{number}", 'name': label, 'year': '', 'maker': ''}
            for number, label in enumerate(labels, start=1)]
    rows.append({'id': f"{ENTRY_ALBUM}::1", 'name': tr(S.LIST_PLAY_ALBUM), 'year': '', 'maker': ''})
    ctx.gamelist.listing.vgm_set = set_name
    title = ctx.software.vgm_titles.get(set_name) or set_name
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_VGM_TRACKS, title), pos=pos, kind=KIND_VGM_TRACKS)


def toggle_vgm_track_favorite(ctx, track, set_name=None):
    """Ask the music service to toggle the favourite of track ``track`` of a VGM set.

    The set is ``set_name``, by default the shown one.

    The service answers with ``UMSA.Music.Event.favorite_changed``; the
    window then shows the list again with the new colour.

    Raises:
        IndexError: ``track`` is not a track of the set.
        FileNotFoundError: The zip of the set is missing.
        BadZipFile, OSError: The zip of the set cannot be read.
    """

    if set_name is None:
        set_name = ctx.gamelist.listing.vgm_set
    set_id = ctx.software.vgm_ids.get(set_name)
    if set_id is None:
        xbmc.log(f"UMSA gui: no set id for VGM set {set_name}", xbmc.LOGWARNING)
        return
    member = track_member(vgm_archive(ctx.services.emulation, set_name), track)
    music_client.toggle_favorite(
        KIND_VGM, set_id, member=member, title=os.path.splitext(member)[0])


def music_sets(ctx):
    """Return the music sets of the shown software in the order of the music group.

    VGM sets and SPC sets by title, then the SIDs in the order of the sets;
    an SPC set or SID only when a player for it is available.
    """

    software = ctx.software
    sets = []
    if software.vgms:
        for title, name in _sorted_titles(software.vgms, software.vgm_titles):
            sets.append(MusicSet(KIND_VGM, name, title))
    if software.spcs and optional_plugins.music_players(ctx.settings.music).spc_playable():
        for title, name in _sorted_titles(software.spcs, software.spc_titles):
            sets.append(MusicSet(KIND_SPC, name, title))
    if optional_plugins.music_players(ctx.settings.music).sid_playable():
        for art, set_info in _sid_rows(software):
            stem = os.path.splitext(os.path.basename(sid_playback.relative_sid_path(art)))[0]
            sets.append(MusicSet(KIND_SID, str(art['art_id']), stem, art, set_info))
    return sets


def _read_music_files(ctx, music_set):
    """Read the files of a music set (worker thread: no database, no dialog).

    Returns the track list of a VGM set, the ``SpcSet`` of an SPC set or the
    local path of a SID file.

    Raises:
        Exception: The set cannot be read; the caller skips it.
    """

    if music_set.kind == KIND_VGM:
        return vgm_track_lengths(vgm_archive(ctx.services.emulation, music_set.key))
    if music_set.kind == KIND_SPC:
        return spc_playback.read_spc_set(
            ctx.services, ctx.settings.music, ctx.software, music_set.key)
    return sid_local_path(
        ctx.settings, ctx.services.archive_cache, music_set.art, music_set.set_info)


def _read_music_sets(ctx, sets):
    """Return ``[(music set, files or None)]``; a set that cannot be read is logged and gives ``None``."""

    result = []
    for music_set in sets:
        try:
            result.append((music_set, _read_music_files(ctx, music_set)))
        except Exception as error:  # noqa: BLE001 - one broken set must not hide the others
            xbmc.log(f"UMSA gui: music set {music_set.kind}:{music_set.key} skipped: {error}",
                     xbmc.LOGWARNING)
            result.append((music_set, None))
    return result


def _loaded_set(ctx, music_set, files):
    """Return the ``LoadedSet`` of ``music_set`` from what ``_read_music_files`` read, or ``None``.

    Runs in the window thread (it reads the databases).
    """

    if music_set.kind == KIND_VGM:
        return LoadedSet(KIND_VGM, music_set.key, music_set.title, files)
    if music_set.kind == KIND_SPC:
        return LoadedSet(KIND_SPC, music_set.key, files.gamename, files)
    loaded = sid_playback.load_sid(
        ctx.services, music_set.art, music_set.set_info, files, notify=False)
    if loaded is None:
        return None
    tune, start = loaded
    return LoadedSet(KIND_SID, music_set.key, f"{tune.name} - {tune.gamename}", tune, start)


def _loaded_sets(ctx, read):
    """Return the ``LoadedSet`` of every set of ``read`` that could be read; the others are logged."""

    loaded = []
    for music_set, files in read:
        if files is None:
            continue
        try:
            entry = _loaded_set(ctx, music_set, files)
        except Exception as error:  # noqa: BLE001 - one broken set must not hide the others
            xbmc.log(f"UMSA gui: music set {music_set.kind}:{music_set.key} skipped: {error}",
                     xbmc.LOGWARNING)
            continue
        if entry is not None:
            loaded.append(entry)
    return loaded


def load_music_set(ctx, music_set):
    """Read the tracks of one music set behind the progress dialog.

    Returns its ``LoadedSet``, or ``None`` when it cannot be read (reported
    with one notification) or the user cancelled.
    """

    try:
        ((_set, files),) = progress_call.call_with_progress(
            ctx.services, S.MEDIA_MUSIC, S.LOADING,
            lambda: _read_music_sets(ctx, [music_set]))
        if files is None:
            error_notify.notify_error(
                ctx.services.dialog, S.VGM_FAILED, reason_id=S.REASON_FILE_MISSING)
            return None
        return _loaded_set(ctx, music_set, files)
    except CallCancelled:
        xbmc.log("UMSA gui: music set loading cancelled", xbmc.LOGDEBUG)
    except ShutdownRequested:
        xbmc.log("UMSA gui: music set loading stopped by Kodi shutdown", xbmc.LOGINFO)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: music set {music_set.key} failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)
    return None


def _track_labels(ctx, loaded):
    """Return the labels of the tracks of a ``LoadedSet``, favourites in red."""

    if loaded.kind == KIND_VGM:
        return vgm_track_labels(ctx, loaded.key, loaded.data)
    if loaded.kind == KIND_SPC:
        return spc_playback.track_labels(ctx.services, loaded.data)
    return sid_playback.tune_labels(ctx.services, loaded.data, loaded.start)


def show_loaded_tracks(ctx, pos=1):
    """Show the remembered ``LoadedSet`` list: a title row per set, its tracks below.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    rows = []
    for index, loaded in enumerate(ctx.gamelist.listing.all_tracks, start=1):
        rows.append({'id': f"{ENTRY_ALL_TRACK_SET}::{index}",
                     'name': f"[B]{loaded.title}[/B]", 'year': '', 'maker': ''})
        for number, label in enumerate(_track_labels(ctx, loaded), start=1):
            rows.append({'id': f"{ENTRY_ALL_TRACK}::{loaded.kind}|{loaded.key}|{number}",
                         'name': label, 'year': '', 'maker': ''})
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_ALL_TRACKS), pos=pos, kind=KIND_ALL_TRACKS)


def show_all_tracks(ctx):
    """Show the tracks of every music set of the software in one list.

    The sets are read behind one progress dialog; a set that cannot be read is
    logged and left out. When none can be read the user is told so; a cancel
    and a Kodi shutdown stay silent.
    """

    sets = music_sets(ctx)
    if not sets:
        return
    try:
        read = progress_call.call_with_progress(
            ctx.services, S.MEDIA_MUSIC, S.LOADING, lambda: _read_music_sets(ctx, sets))
        loaded = _loaded_sets(ctx, read)
        if not loaded:
            error_notify.notify_error(
                ctx.services.dialog, S.VGM_FAILED, reason_id=S.REASON_NOTHING_FOUND)
            return
        ctx.gamelist.listing.all_tracks = loaded
        show_loaded_tracks(ctx)
    except CallCancelled:
        xbmc.log("UMSA gui: all tracks loading cancelled", xbmc.LOGDEBUG)
    except ShutdownRequested:
        xbmc.log("UMSA gui: all tracks loading stopped by Kodi shutdown", xbmc.LOGINFO)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: all tracks failed: {error}\n{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)


def search_youtube(ctx):
    """Search YouTube for the shown game and return ``[(video_id, label), ...]``.

    The add-on is asked first; when it finds nothing the user is told so before
    youtube.com is scraped (the notification comes from the GUI thread, the
    workers only return data). Without the add-on only the web is searched.
    Every failure and a missing YouTube are reported here.

    Returns:
        ``None`` when nothing was searched (no add-on and no browser, cancelled
        by the user, error), else the hits, possibly an empty list.

    Raises:
        ShutdownRequested: Kodi shuts down during the search.
    """

    mode = optional_plugins.youtube_mode()
    if mode is optional_plugins.YOUTUBE_NONE:
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_YOUTUBE_MISSING)
        return None
    actset = ctx.software.actset
    title = split_gamename(actset['gamename'])[0]
    query = f"{title} {actset.get('system_abbr') or actset['swl_name']}"
    try:
        if mode == optional_plugins.YOUTUBE_PLUGIN:
            hits = progress_call.call_with_progress(
                ctx.services, S.MEDIA_YOUTUBE, S.PROGRESS_SEARCHING,
                lambda: youtube.plugin_search(query))
            if hits:
                return hits
            ctx.services.dialog.notification(
                tr(S.YOUTUBE_TITLE), tr(S.YOUTUBE_ADDON_NOTHING),
                xbmcgui.NOTIFICATION_INFO, 3000)
        return progress_call.call_with_progress(
            ctx.services, S.MEDIA_YOUTUBE, S.PROGRESS_SEARCHING,
            lambda: youtube.web_search(query))
    except CallCancelled:
        xbmc.log("UMSA gui: youtube search cancelled", xbmc.LOGDEBUG)
    except ShutdownRequested:
        xbmc.log("UMSA gui: youtube search stopped by Kodi shutdown", xbmc.LOGINFO)
        raise
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: youtube search failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED, error=error)
    return None


def play_youtube_video(ctx, video_id):
    """Show a YouTube video through the add-on or the browser and tell the user when it fails.

    Runs in the GUI thread. ``ctx.software.already_playing`` is cleared only
    when Kodi's player took the video.
    """

    mode = optional_plugins.youtube_mode()
    if mode is optional_plugins.YOUTUBE_NONE:
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_YOUTUBE_MISSING)
        return
    try:
        shown = youtube.play_or_open(ctx.services, video_id)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: youtube video {video_id!r} failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED, error=error)
        return
    if not shown:
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_BROWSER_FAILED)
    elif mode == optional_plugins.YOUTUBE_PLUGIN:
        ctx.software.already_playing = False


def open_youtube_in_browser(ctx, video_id):
    """Open a YouTube video in the default browser of the desktop, also with the add-on.

    Runs in the GUI thread. No desktop browser or a failed start is one
    notification.
    """

    if not browser.browser_available():
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_NO_EXTERNAL_PROGRAM)
        return
    try:
        opened = youtube.open_in_browser(video_id)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: youtube video {video_id!r} in the browser failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED, error=error)
        return
    if not opened:
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_BROWSER_FAILED)


def play_random_youtube(ctx):
    """Search YouTube for the shown game and show one hit at random.

    Without YouTube (no add-on, no browser), without a hit or on an error the
    user is told so; a cancelled search stays silent.

    Returns:
        ``False`` when Kodi shuts down during the search, else ``True``.
    """

    try:
        hits = search_youtube(ctx)
    except ShutdownRequested:
        return False
    if hits is None:
        return True
    if hits:
        play_youtube_video(ctx, choice(hits)[0])
    else:
        xbmc.log("UMSA gui: youtube search found nothing", xbmc.LOGINFO)
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_NOTHING_FOUND)
    return True
