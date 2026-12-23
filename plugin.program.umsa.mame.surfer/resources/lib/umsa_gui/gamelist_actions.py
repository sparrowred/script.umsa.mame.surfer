"""Activation of a gamelist entry.

The module reacts on a click or a context action in the game list: it starts
emulators, plays media, changes the machine of a set or selects a new software.
"""

import os
import random
import traceback
from dataclasses import dataclass
from json import dumps

import xbmc
import xbmcgui
import xbmcvfs
from umsa_core import (
    ProcessRunner,
    ShutdownRequested,
    calculate_playback_plan,
    desktop,
    log,
    parse_vgm_header,
)
from umsa_core.artwork import (
    archive_location,
    copies_media,
    local_media_path,
    machine_cabinet_names,
    resolve_artwork_path,
)
from umsa_core.background_call import CallCancelled
from umsa_core.dat_parser import DAT_HISTORY
from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS
from umsa_core.marp_list import PAGE_SIZE, MarpList, append_page, dump_stored, next_window, parse_stored
from umsa_core.media_files import art_file_name, media_kind, read_text, text_fallback
from umsa_core.music.kinds import KIND_SID, KIND_SPC
from umsa_core.pdf_pages import extract_page_images
from umsa_core.support import marp_search
from umsa_core.vgm_header import format_vgm_title, track_member

from . import (
    artwork_presenter,
    artwork_viewer,
    emulator_setup,
    error_notify,
    media_list,
    music_client,
    optional_plugins,
    progress_call,
    sid_playback,
    software_selector,
    spc_playback,
    vgm_addon_playback,
)
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import (
    ACTION_CHOOSE_EMULATOR,
    ACTION_CONTEXT,
    ACTION_ENTER,
    ACTION_LIST_SCROLL,
    ACTION_MOVEMENT_LEFT,
    ACTION_START_EXODOS,
    ACTION_START_EXODOS_ALT,
    ACTION_START_KODI,
    ACTION_START_MAME,
    ARTWORK_ALL,
    ARTWORK_COMPARE,
    ARTWORK_COVER,
    ENTRY_ACTION,
    ENTRY_ALBUM,
    ENTRY_ALL_TRACK,
    ENTRY_ARTWORK,
    ENTRY_GROUP,
    ENTRY_MEDIA_FILE,
    ENTRY_SEARCH,
    ENTRY_SERIES,
    ENTRY_SID,
    ENTRY_SID_TUNE,
    ENTRY_SPC,
    ENTRY_SPC_TRACK,
    ENTRY_VGM_TRACK,
    GAME_LIST,
    GROUP_ARTWORK,
    GROUP_EXTRA,
    GROUP_MANUAL,
    GROUP_MUSIC,
    GROUP_VIDEO,
    KIND_ALL_TRACKS,
    KIND_MACHINES,
    KIND_MEDIA,
    KIND_SELECT,
    KIND_SID_TUNES,
    KIND_SPC_TRACKS,
    KIND_VGM_TRACKS,
    LISTMODE_MENU,
    M_CAT,
    M_FAVORITES,
    M_MACHINE,
    M_MAKER,
    M_MEDIA,
    M_PLAYERS,
    M_SEARCH,
    M_SWL,
    M_YEAR,
    SEARCH_MARP,
    SEARCH_MARP_MORE,
    SEARCH_YOUTUBE,
    SET_LIST,
    SYSTEM_WRAPLIST,
)
from .strings import tr

# own temp folder: only its page files are replaced by the next manual
MANUAL_PAGES_DIR = 'special://temp/umsa_manual/'

# emulators started by the action rows of the machine list
ACTION_EMULATORS = {
    ACTION_START_MAME: dict(BUILTIN_EMULATORS['mame']),
    ACTION_START_KODI: dict(BUILTIN_EMULATORS['kodi']),
    ACTION_START_EXODOS: dict(BUILTIN_EMULATORS['exodos']),
    ACTION_START_EXODOS_ALT: dict(BUILTIN_EMULATORS['exodos_alt']),
}

# track row key of each track list; every one ends with the album row
TRACK_ENTRIES = {
    KIND_VGM_TRACKS: ENTRY_VGM_TRACK,
    KIND_SID_TUNES: ENTRY_SID_TUNE,
    KIND_SPC_TRACKS: ENTRY_SPC_TRACK,
}

# lists of tracks: the favourite colours are refreshed, left goes back to the media list
TRACK_LIST_KINDS = (KIND_VGM_TRACKS, KIND_SID_TUNES, KIND_SPC_TRACKS, KIND_ALL_TRACKS)

# Gamelist query (``DBMod.gamelist``) behind an entry of a "Select ..." list, by menu code
SELECT_QUERIES = {
    M_SWL: 'get_by_swl',
    M_CAT: 'get_by_cat',
    M_MAKER: 'get_by_maker',
    M_YEAR: 'get_by_year',
    M_PLAYERS: 'get_by_players',
}


@dataclass
class GamelistActionsCtx:
    """What a click or a context action on a game list entry needs.

    Attributes:
        run_emulator: Window callback that starts the emulator.
        emulator: Context of the emulator setup, which an entry leads to.
        gamelist: Context of the game list, which an entry leads to.
        artwork: Context of the artwork presenter, which an entry leads to.
        selector: Context of the software selector, which an entry leads to.
        sid: Context of the SID playback, which a SID entry leads to.
        spc: Context of the SPC playback, which an SPC entry leads to.
        vgm_addon: Context of the VGM playback through the GME add-on.
        artwork_viewer: Context of the artwork viewer, which an artwork row leads to.
    """

    view: object = None
    services: object = None
    software: object = None
    listing: object = None
    settings: object = None
    run_emulator: object = None
    emulator: object = None
    gamelist: object = None
    artwork: object = None
    selector: object = None
    sid: object = None
    spc: object = None
    vgm_addon: object = None
    artwork_viewer: object = None


def gamelist_click(ctx):  # noqa: C901, PLR0912, PLR0915 - one branch per list kind and click target
    """Handle a click on a game list entry."""

    what = ""
    selected = ctx.view.getControl(GAME_LIST).getSelectedItem()
    if selected is None:
        return
    list_id = selected.getLabel2()
    if "::" in list_id:
        what, list_id = list_id.split("::", 1)
    if list_id == "0":
        return
    select_label = selected.getLabel()
    # the set a click selects (search results); read before the list changes
    set_id = selected.getProperty('set_id')
    kind = ctx.listing.gamelist_kind

    xbmc.log(f"UMSA gui: gamelist_click: what {what}, list_id {list_id}, kind {kind}, select_label {select_label}")

    # a "Select ..." row with a name is no paging row: a software list is called "next"
    if list_id in ('prev', 'next') and not (kind == KIND_SELECT and select_label):
        if ctx.listing.paged_rows is not None:
            gamelist_workflows.turn_page(ctx.gamelist, list_id)
            return
        if list_id == 'prev':
            sid = int(ctx.view.getControl(GAME_LIST).getListItem(1).getLabel2())
        else:
            size = ctx.view.getControl(GAME_LIST).size()
            sid = int(ctx.view.getControl(GAME_LIST).getListItem(size - 2).getLabel2())
        gamelist, pos, _result_count = ctx.services.ggdb.gamelist.execute_statement(
            software_id=sid, prevnext=list_id)
        list_items = gamelist_workflows.list_items(gamelist)
        ctx.view.getControl(GAME_LIST).reset()
        ctx.view.getControl(GAME_LIST).addItems(list_items)
        ctx.view.getControl(GAME_LIST).selectItem(pos)
        ctx.view.setFocus(ctx.view.getControl(GAME_LIST))
        return
    if kind == KIND_SELECT:
        if list_id == 'source':
            my_list, pos, count = ctx.services.ggdb.gamelist.get_software_for_source(
                ctx.software.actset['id'], select_label)
        else:
            query = getattr(
                ctx.services.ggdb.gamelist, SELECT_QUERIES[ctx.listing.gamelist_select])
            my_list, pos, count = query(list_id, ctx.software.actset['id'])
        gamelist_workflows.popup_gamelist(ctx.gamelist, my_list, f"{select_label} ({count})", pos)
        return
    # series row of the search list: the series list replaces it
    if what == ENTRY_SERIES:
        entries = ctx.services.ggdb.games.get_series_entries(int(list_id))
        if entries:
            gamelist_workflows.popup_gamelist(ctx.gamelist, entries, tr(S.LIST_SERIES))
        return
    if kind == KIND_ALL_TRACKS:
        _all_tracks_click(ctx, what, list_id)
        return
    if kind in TRACK_ENTRIES:
        _track_list_click(ctx, kind, what, int(list_id))
        return

    ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))

    # action rows of the machine list: choose emulator for source/swl or
    # start with MAME, Kodi RetroPlayer or an eXoDOS shell launcher
    if kind == KIND_MACHINES and what == ENTRY_ACTION:
        if list_id == ACTION_CHOOSE_EMULATOR:
            emulator_setup.get_diff_emulator(ctx.emulator)
        else:
            ctx.run_emulator(dict(ACTION_EMULATORS[list_id]))
    elif what == "emu_conn":
        ctx.run_emulator(ctx.services.ggdb.emulators.get_emulator(emu_conn_id=list_id))
    elif kind == KIND_MACHINES:
        ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))
        machine_name, machine_label = (
            ctx.services.ggdb.games.get_machine_name(list_id) or ('', ''))
        # save machine for set in self.info
        ctx.software.actset['machine_name'] = machine_name
        ctx.software.actset['machine_label'] = machine_label
        # scanned cabinet of the new machine (own artwork first) and of its stand-ins
        ctx.software.machine_cabinets.update(ctx.services.ggdb.art_queries.get_machine_cabinets(
            machine_cabinet_names(ctx.software.actset)))
        artwork_presenter.set_machine_pic(
            ctx.artwork, ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedItem(),
            ctx.software.actset)
        ctx.view.getControl(SET_LIST).getSelectedItem().setProperty(
            'Machine', machine_label)
    elif kind == KIND_MEDIA:
        extension = os.path.splitext(list_id)[1].lower()
        if what == ENTRY_MEDIA_FILE:
            open_media_file(ctx, int(list_id), select_label)
        elif what == ENTRY_SID:
            open_sid_file(ctx, int(list_id))
        elif what == ENTRY_SPC:
            spc_playback.open_spc(ctx.spc, list_id)
        elif what in (ENTRY_GROUP, ENTRY_ARTWORK):
            _heading_click(ctx, what, list_id)
        elif extension == '.zip':
            emulator_setup.marp_replayer(ctx.emulator, dl_file=list_id, set_name=what)
        elif what == "vgm":
            try:
                media_list.show_vgm_tracks(ctx.gamelist.media, list_id)
            except Exception as error:  # noqa: BLE001 - reported to the user
                _report(ctx, S.VGM_FAILED, f'VGM {list_id!r}', error)
        elif what == "yt":
            media_list.play_youtube_video(ctx.gamelist.media, list_id)
        elif what == ENTRY_SEARCH and list_id == SEARCH_YOUTUBE:
            _youtube_search_click(ctx)
        elif what == ENTRY_SEARCH and list_id in (SEARCH_MARP, SEARCH_MARP_MORE):
            _marp_page(ctx, more=list_id == SEARCH_MARP_MORE)
    else:
        xbmc.log(f"UMSA gui: gamelist_click: software id={list_id}")
        software_id = int(list_id)
        if set_id:
            software_selector.remember_and_select(
                ctx.selector, software_id, set_id=int(set_id))
        else:
            software_selector.remember_and_select(ctx.selector, software_id)


def _youtube_search_click(ctx):
    """Search YouTube for the shown game, store the hits and reload the media list."""

    try:
        yt_hits = media_list.search_youtube(ctx.gamelist.media)
    except ShutdownRequested:
        return
    if yt_hits is None:
        return
    if not yt_hits:
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_YOUTUBE_FAILED,
            reason_id=S.REASON_NOTHING_FOUND)
        return
    try:
        ctx.services.ggdb.status.save_further_media(
            ctx.software.actset['id'], youtube=dumps(yt_hits))
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_YOUTUBE_FAILED, 'youtube search', error)
        return
    gamelist_workflows.update_gamelist(ctx.gamelist, M_MEDIA)


def _marp_fetch(ctx, set_info, stored: MarpList, ranks):
    """Fetch the replays of ranks ``ranks`` for ``set_info`` and return ``stored`` with them added.

    Raises:
        CallCancelled: The user cancelled the search.
        ShutdownRequested: Kodi shuts down during the search.
        Exception: Network or database errors; the caller reports them.
    """

    first_rank, last_rank = ranks
    hits = progress_call.call_with_progress(
        ctx.services, S.MARP, S.PROGRESS_SEARCHING,
        lambda: marp_search(short_name=set_info['name'], first_rank=first_rank,
                            last_rank=last_rank, exact=True))
    return append_page(stored, hits)


def _marp_page(ctx, more):
    """Fetch a page of MARP replays of the shown software, store it and reload the media list.

    Without ``more`` the first page is fetched unless a list is stored
    already; with ``more`` the page after the stored replays is appended. A
    cancelled search or a Kodi shutdown stays silent; a failure is reported.
    """

    set_info = media_list.marp_set(ctx.software)
    if set_info is None:
        gamelist_workflows.update_gamelist(ctx.gamelist, M_MEDIA)
        return
    status = ctx.services.ggdb.status
    try:
        media = status.get_further_media(set_info['id'])
        stored = parse_stored(media['marp'] if media else None)
        if more or not (media and media['marp']):
            ranks = next_window(stored) if more else (1, PAGE_SIZE)
            page = _marp_fetch(ctx, set_info, stored, ranks)
            status.save_further_media(set_info['id'], marp=dump_stored(page))
            if more and len(page.replays) == len(stored.replays):
                ctx.services.dialog.notification(
                    tr(S.MARP), tr(S.MARP_NO_MORE), xbmcgui.NOTIFICATION_INFO)
    except CallCancelled:
        log('UMSA gui: MARP search cancelled', level='debug')
        return
    except ShutdownRequested:
        log('UMSA gui: MARP search stopped by Kodi shutdown')
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MARP_FAILED, 'MARP search', error)
        return
    gamelist_workflows.update_gamelist(ctx.gamelist, M_MEDIA)


def _report(ctx, title_id, what, error):
    """Log a failed media action with its traceback and tell the user."""

    log(f'UMSA gui: {what} failed: {error}\n{traceback.format_exc()}', level='error')
    error_notify.notify_error(ctx.services.dialog, title_id, error=error)


def _track_list_click(ctx, kind, what, number):
    """Play a row of a track list: a track alone, the list stays; the album row all, the list closes.

    The start replaces whatever music plays.
    """

    album = what == ENTRY_ALBUM
    if not album and what != TRACK_ENTRIES[kind]:
        return
    if album:
        ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))
        number = 1
    if kind == KIND_SID_TUNES:
        sid_playback.play_sid_tune(ctx.sid, number, album=album)
    elif kind == KIND_SPC_TRACKS:
        spc_playback.play_spc_track(ctx.spc, number, album=album)
    else:
        _play_vgm_reported(ctx, ctx.listing.vgm_set, number, album=album)


def _play_vgm_reported(ctx, set_name, number, album=False):
    """Play a VGM track as ``_play_vgm_track`` does; a failure is reported with one notification."""

    try:
        _play_vgm_track(ctx, set_name, number, album=album)
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.VGM_FAILED, f'VGM {set_name}:{number}', error)


def _play_vgm_track(ctx, set_name, track, album=False):
    """Play track ``track`` (1-based) of the vgmplay set ``set_name``, with ``album`` all tracks.

    The music service plays it: with the VGM backend on the GME add-on in its
    music session, else as a MAME VGM with the playback plan of the header
    (an album: the service reads the headers). The start replaces whatever
    music plays.

    Raises:
        FileNotFoundError: The zip of the set is missing.
    """

    if optional_plugins.music_players(ctx.settings.music).vgm_addon():
        vgm_addon_playback.play_vgm_track_addon(ctx.vgm_addon, set_name, track, album=album)
        return
    if album:
        music_client.play_vgm_album(set_name, ctx.software.actset['gamename'])
        return
    vgm_zipfile = media_list.vgm_archive(ctx.services.emulation, set_name)
    xbmc.log(f"UMSA gui: get vgmfile - {vgm_zipfile}")
    member = track_member(vgm_zipfile, track)
    header = parse_vgm_header(vgm_zipfile, member, logger=log)
    plan = calculate_playback_plan(header, max_seconds=ctx.settings.core.vgm_max_duration)
    # Core turns the title into "<title> -MM:ss (<dB> dB)"
    title = format_vgm_title(member, ctx.software.actset['gamename'])
    music_client.play_vgm(f'{set_name}:{track:03d}', info=title, plan=plan)


def _find_media_row(ctx, art_id):
    """Return ``(art row, set info)`` of ``art_id`` among the shown sets.

    Raises:
        LookupError: No shown set has that row.
    """

    for rows in (ctx.software.all_art or {}).values():
        for art in rows:
            if art['art_id'] != art_id:
                continue
            for machine in ctx.software.info:
                for set_info in machine:
                    if set_info['id'] == art['id']:
                        return art, set_info
    raise LookupError(f"media row {art_id}")


def _local_file(ctx, location, archive_member):
    """Return the path of a media file; a member is extracted into the cache first.

    Raises:
        OSError, KeyError, zipfile.BadZipFile: The member cannot be extracted.
        CallCancelled: The user cancelled the extraction.
    """

    if not archive_member:
        return location
    archive, member = location
    return progress_call.call_with_progress(
        ctx.services, S.CHOOSE_MEDIA, S.LOADING,
        lambda: ctx.services.archive_cache.extract(archive, member))


def _show_media_text(ctx, art, set_info, label):
    """Show a text or HTML file or member in the Kodi text viewer."""

    roots = ctx.settings.core.artwork_roots()
    location = archive_location(art, roots) if art.get('archive_member') else None
    fallback = text_fallback(art.get('source'))
    if location is not None:
        text = read_text(archive=location[0], member=location[1], fallback=fallback)
    else:
        text = read_text(path=resolve_artwork_path(art, set_info, roots), fallback=fallback)
    ctx.services.dialog.textviewer(label, text)


def _open_media(ctx, art, set_info, label, fullscreen=False):
    """Open the file of a media row according to its kind.

    A video plays in the window, with ``fullscreen`` fullscreen.

    Raises:
        LookupError: The file of the row cannot be located.
        OSError, KeyError, zipfile.BadZipFile: The file cannot be read.
    """

    kind = media_kind(art_file_name(art))
    if kind == 'text':
        _show_media_text(ctx, art, set_info, label)
        return
    roots = ctx.settings.core.artwork_roots()
    cache = ctx.services.archive_cache
    if copies_media(cache, art):
        path = progress_call.call_with_progress(
            ctx.services, S.CHOOSE_MEDIA, S.LOADING,
            lambda: local_media_path(art, set_info, roots, cache))
        if not path:
            raise LookupError(f"file of media row {art['art_id']}")
    elif kind == 'image':
        path = resolve_artwork_path(
            art, set_info, roots, archive_cache=ctx.services.archive_cache)
        if not path:
            raise LookupError(f"image of media row {art['art_id']}")
    else:
        if art.get('archive_member'):
            location = archive_location(art, roots)
            if location is None:
                raise LookupError(f"archive of media row {art['art_id']}")
        else:
            location = resolve_artwork_path(art, set_info, roots)
            if not location:
                raise LookupError(f"file of media row {art['art_id']}")
        path = _local_file(ctx, location, art.get('archive_member'))
    if kind == 'image':
        xbmc.executebuiltin(f'ShowPicture({path})')
        return
    if kind == 'pdf':
        open_manual(ctx, path)
        return
    ctx.services.player.play(
        path, listitem=xbmcgui.ListItem(label), windowed=not fullscreen)
    ctx.software.already_playing = False


def open_media_file(ctx, art_id, label, fullscreen=False):
    """Open the media row ``art_id`` (text viewer, PDF viewer, picture, player).

    A video plays in the window, with ``fullscreen`` fullscreen.

    When the media cache mode copies the row (``copies_media``: not in mode
    *needed*, only videos in mode *videos*) the file is copied into the
    cache first, behind the progress dialog. A failure is reported with one
    notification; a cancelled copy or extraction stays silent.
    """

    try:
        art, set_info = _find_media_row(ctx, art_id)
        _open_media(ctx, art, set_info, label, fullscreen=fullscreen)
    except CallCancelled:
        log('UMSA gui: media file extraction cancelled', level='debug')
    except ShutdownRequested:
        log('UMSA gui: media file extraction stopped by Kodi shutdown')
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_FILE_FAILED, f'media file {art_id}', error)


def _sid_file(ctx, art, set_info):
    """Return the local path of the SID file of a media row.

    When the media cache mode copies the row (not in modes *needed* and
    *videos*) the file is copied first, behind the progress dialog.

    Raises:
        LookupError: The file of the row cannot be located.
        CallCancelled: The user cancelled the copy.
    """

    roots = ctx.settings.core.artwork_roots()
    cache = ctx.services.archive_cache
    if copies_media(cache, art):
        path = progress_call.call_with_progress(
            ctx.services, S.CHOOSE_MEDIA, S.LOADING,
            lambda: local_media_path(art, set_info, roots, cache))
    else:
        path = resolve_artwork_path(art, set_info, roots)
    if not path:
        raise LookupError(f"file of media row {art['art_id']}")
    return path


def open_sid_file(ctx, art_id):
    """Open the SID media row ``art_id``: show the tune list of its file.

    A failure is reported with one notification; a cancelled copy stays silent.
    """

    try:
        art, set_info = _find_media_row(ctx, art_id)
        sid_playback.open_sid(ctx.sid, art, set_info, _sid_file(ctx, art, set_info))
    except CallCancelled:
        log('UMSA gui: SID file copy cancelled', level='debug')
    except ShutdownRequested:
        log('UMSA gui: SID file copy stopped by Kodi shutdown')
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_FILE_FAILED, f'SID file {art_id}', error)


def open_manual(ctx, path):
    """Open a PDF manual; the window stays open.

    The built-in reader shows the scanned pages of the PDF in the picture
    viewer of the artwork views until the user closes it. The external viewer
    of the settings opens the manual instead when it is preferred or when the
    PDF has no readable page; for a PDF with only some readable pages the user
    chooses. Without the viewer the user is told what is missing. A cancelled
    extraction stays silent.
    """

    viewer = ctx.settings.core.pdf_viewer
    if viewer and ctx.settings.core.pdf_prefer_external:
        _open_external_manual(ctx, viewer, path)
        return
    pages_dir = xbmcvfs.translatePath(MANUAL_PAGES_DIR)
    try:
        manual = progress_call.call_with_progress(
            ctx.services, S.MANUAL_TITLE, S.LOADING,
            lambda: extract_page_images(path, pages_dir))
    except CallCancelled:
        log('UMSA gui: manual extraction cancelled', level='debug')
        return
    except ShutdownRequested:
        log('UMSA gui: manual extraction stopped by Kodi shutdown')
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_MANUAL_FAILED, f'manual {path!r}', error)
        return
    shown, total = len(manual.pages), manual.page_count
    if shown and not manual.complete:
        log(f'UMSA gui: manual {path!r}: {shown} of {total} pages readable')
        if viewer:
            if ctx.services.dialog.yesno(
                    tr(S.MANUAL_TITLE), tr(S.MANUAL_PARTIAL_ASK, shown, total)):
                _open_external_manual(ctx, viewer, path)
                return
        else:
            ctx.services.dialog.notification(
                tr(S.MANUAL_TITLE), tr(S.MANUAL_PARTIAL, shown, total),
                xbmcgui.NOTIFICATION_INFO, 5000)
    if shown:
        caption = os.path.basename(path)
        artwork_viewer.show_pictures(
            [artwork_viewer.Picture(page, 'manual', caption) for page in manual.pages])
        _back_to_media_list(ctx)
        return
    log(f'UMSA gui: manual {path!r} has no readable pages')
    if viewer:
        _open_external_manual(ctx, viewer, path)
        return
    ctx.services.dialog.notification(
        tr(S.MANUAL_TITLE), tr(S.MANUAL_NO_PAGES),
        xbmcgui.NOTIFICATION_ERROR, 5000)


def _open_external_manual(ctx, viewer, path):
    """Start the external PDF viewer ``viewer`` with the manual ``path``."""

    # the viewer is a program of its own: the window stays open, nothing waits
    try:
        runner = ProcessRunner()
        runner.start([viewer, path], cwd=os.path.dirname(viewer) or '.')
    except OSError as error:
        log(
            f'UMSA gui: could not start PDF viewer {viewer!r}: {error}',
            level='error')
        ctx.services.dialog.notification(
            tr(S.MANUAL_TITLE), tr(S.MANUAL_VIEWER_FAILED, viewer),
            xbmcgui.NOTIFICATION_ERROR, 5000)
        return
    # keeps the process owned; a second manual replaces it
    ctx.services.manual_viewer = runner


def refresh_track_list(ctx):
    """Show the track list on screen again after a favourite of the music service changed.

    The selection stays; a list of anything else is left alone.
    """

    kind = ctx.listing.gamelist_kind
    if kind not in TRACK_LIST_KINDS:
        return
    pos = max(0, ctx.view.getControl(GAME_LIST).getSelectedPosition())
    if kind == KIND_ALL_TRACKS:
        media_list.show_loaded_tracks(ctx.gamelist.media, pos=pos)
    elif kind == KIND_VGM_TRACKS:
        media_list.show_vgm_tracks(ctx.gamelist.media, ctx.listing.vgm_set, pos=pos)
    elif kind == KIND_SID_TUNES:
        sid_playback.show_sid_tunes(ctx.sid, pos=pos)
    else:
        spc_playback.show_spc_tracks(ctx.spc, pos=pos)


def gamelist_context(ctx):
    """Handle the context action on a game list entry."""

    what = ""
    selected = ctx.view.getControl(GAME_LIST).getSelectedItem()
    if selected is None:
        return
    list_id = selected.getLabel2()
    if "::" in list_id:
        what, list_id = list_id.split("::", 1)
    label = selected.getLabel()
    set_id = selected.getProperty('set_id')

    xbmc.log(f"UMSA gui: gamelist_context: what {what}, list_id {list_id}, label {label}")

    if what == ENTRY_ALBUM:
        return
    if what == ENTRY_VGM_TRACK:
        try:
            media_list.toggle_vgm_track_favorite(ctx.gamelist.media, int(list_id))
        except Exception as error:  # noqa: BLE001 - reported to the user
            _report(ctx, S.FAVORITE_FAILED, f'VGM favourite {list_id}', error)
    elif what == ENTRY_SID_TUNE:
        try:
            sid_playback.toggle_sid_tune_favorite(ctx.sid, int(list_id))
        except Exception as error:  # noqa: BLE001 - reported to the user
            _report(ctx, S.FAVORITE_FAILED, f'SID favourite {list_id}', error)
    elif what == ENTRY_SPC_TRACK:
        try:
            spc_playback.toggle_spc_track_favorite(ctx.spc, int(list_id))
        except Exception as error:  # noqa: BLE001 - reported to the user
            _report(ctx, S.FAVORITE_FAILED, f'SPC favourite {list_id}', error)
    elif what == "emu_conn":
        if ctx.services.dialog.yesno(
                tr(S.EMU_TITLE, label), tr(S.EMU_WHAT_TO_DO),
                nolabel=tr(S.EMU_RECONFIGURE), yeslabel=tr(S.EMU_REMOVE)):
            last_emu_id = ctx.services.ggdb.emulators.delete_emulator_connection(list_id)
            if last_emu_id and ctx.services.dialog.yesno(
                    tr(S.EMU_DELETE_TITLE),
                    tr(S.EMU_DELETE_LAST_CONNECTION, label)):
                ctx.services.ggdb.emulators.delete_emulator(last_emu_id)
            gamelist_workflows.update_gamelist(ctx.gamelist, M_MACHINE)
        else:
            if emulator_setup.configure_emulator(
                    ctx.emulator,
                    emu_info=ctx.services.ggdb.emulators.get_emulator(emu_conn_id=list_id),
                    reconfigure=True):
                gamelist_workflows.update_gamelist(ctx.gamelist, M_MACHINE)
    elif ctx.listing.gamelist_kind == KIND_MACHINES:
        # machine rows have a numeric id; separator and action rows do nothing
        if list_id.isdigit() and list_id != "0":
            show_machine_dat(ctx, int(list_id), label)
    elif ctx.listing.listmode_shown == M_FAVORITES and set_id:
        delete_favorite(ctx, int(set_id), label)
    elif ctx.listing.gamelist_kind in (KIND_MEDIA, KIND_ALL_TRACKS):
        # the filter does not apply to the media list
        _media_context(ctx, what, list_id)
    else:
        gamelist_workflows.gamelist_switch_filter(ctx.gamelist)


# DAT texts the context key opens on a machine of the machine list, in this order
MACHINE_DATS = (DAT_HISTORY, 'messinfo')


def show_machine_dat(ctx, set_id, label):
    """Show the history or messinfo text of the machine ``set_id`` in the text viewer.

    With both texts the user picks one; without either a notification says so.
    """

    dats = ctx.services.ggdb.dats.get_dat_for_set(set_id)
    names = [name for name in MACHINE_DATS if dats.get(name)]
    if not names:
        ctx.services.dialog.notification(
            label, tr(S.MACHINE_NO_DAT), xbmcgui.NOTIFICATION_INFO, 2000, False)
        return
    choice = 0
    if len(names) > 1:
        choice = ctx.services.dialog.select(label, names)
        if choice < 0:
            return
    ctx.services.dialog.textviewer(f"{label}: {names[choice]}", dats[names[choice]])


def _media_context(ctx, what, list_id):
    """Handle the context key in the media list and in the all-tracks list.

    A heading plays or opens a random item of its group, a music set plays as
    an album, a file opens with an external program, a YouTube video opens in
    the web browser, a stored list is deleted; a track of the all-tracks list toggles its favourite. The list
    stays open and keeps its focus.
    """

    if ctx.listing.gamelist_kind == KIND_ALL_TRACKS:
        _all_tracks_context(ctx, what, list_id)
    elif what == ENTRY_GROUP:
        _group_context(ctx, list_id)
    elif what == ENTRY_MEDIA_FILE:
        _open_external(ctx, int(list_id))
    elif what in (ENTRY_SID, ENTRY_SPC, 'vgm'):
        _album_context(ctx, what, list_id)
    elif what == 'yt':
        media_list.open_youtube_in_browser(ctx.gamelist.media, list_id)
    else:
        _delete_stored_list(ctx, what, list_id)


def _open_random_file(ctx, category, fullscreen):
    """Open a random media file of ``category`` (``manual``, ``extra`` or ``video``)."""

    rows = media_list.media_rows(ctx.software, category)
    if not rows:
        log(f'UMSA gui: no {category} file to open at random', level='debug')
        return
    art, set_info = random.choice(rows)
    open_media_file(
        ctx, art['art_id'], media_list.media_label(art, set_info), fullscreen=fullscreen)


def _play_loaded(ctx, loaded, number, album=False):
    """Play track ``number`` of a ``LoadedSet``, with ``album`` all tracks from it on."""

    if loaded.kind == KIND_SID:
        sid_playback.play_sid_tune(ctx.sid, number, album=album, sid=loaded.data)
    elif loaded.kind == KIND_SPC:
        spc_playback.play_spc_track(ctx.spc, number, album=album, spc=loaded.data)
    else:
        _play_vgm_reported(ctx, loaded.key, number, album=album)


def _play_random_track(ctx):
    """Play a random track: first a random music set, then a random track of it.

    Only the chosen set is read, behind the progress dialog.
    """

    sets = media_list.music_sets(ctx.gamelist.media)
    if not sets:
        return
    loaded = media_list.load_music_set(ctx.gamelist.media, random.choice(sets))
    if loaded is None or loaded.count < 1:
        return
    _play_loaded(ctx, loaded, random.randint(1, loaded.count))


def _artwork_click(ctx, which):
    """Show the artwork view ``which`` (``ARTWORK_COVER``, ``_ALL`` or ``_COMPARE``).

    The viewer is modal over the window, so a playing video keeps playing.
    """

    try:
        if which == ARTWORK_COMPARE:
            shown = artwork_viewer.show_snap_compare(ctx.artwork_viewer)
        else:
            shown = artwork_viewer.show_slideshow(ctx.artwork_viewer, which)
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.ARTWORK_VIEW_FAILED, f'artwork slideshow {which}', error)
        return
    if not shown:
        error_notify.notify_error(
            ctx.services.dialog, S.ARTWORK_VIEW_FAILED, reason_id=S.REASON_NOTHING_FOUND)
        return
    _back_to_media_list(ctx)


def _back_to_media_list(ctx):
    """Focus the media list again after a picture viewer opened from it closed.

    The click moved the focus out of the game list before the viewer opened.
    """

    if ctx.listing.gamelist_kind == KIND_MEDIA:
        ctx.view.setFocus(ctx.view.getControl(GAME_LIST))


def _heading_click(ctx, what, list_id):
    """Handle a click on a heading or on a row of the artwork group."""

    if what == ENTRY_ARTWORK:
        _artwork_click(ctx, list_id)
    else:
        _group_click(ctx, list_id)


def _group_click(ctx, group):
    """Handle a click on a heading of the media list.

    Artwork shows the cover slideshow, music opens the all-tracks list;
    manuals, extras and videos open a random file (a video in the window).
    """

    if group == GROUP_ARTWORK:
        _artwork_click(ctx, ARTWORK_COVER)
    elif group == GROUP_MUSIC:
        media_list.show_all_tracks(ctx.gamelist.media)
    elif group in (GROUP_MANUAL, GROUP_EXTRA, GROUP_VIDEO):
        _open_random_file(ctx, group, fullscreen=False)


def _group_context(ctx, group):
    """Handle the context key on a heading of the media list.

    Artwork shows all artwork, music plays a random track; manuals, extras
    and videos open a random file (a video fullscreen).
    """

    if group == GROUP_ARTWORK:
        _artwork_click(ctx, ARTWORK_ALL)
    elif group == GROUP_MUSIC:
        _play_random_track(ctx)
    elif group in (GROUP_MANUAL, GROUP_EXTRA, GROUP_VIDEO):
        _open_random_file(ctx, group, fullscreen=group == GROUP_VIDEO)


def _album_context(ctx, what, list_id):
    """Play the music set of the row ``what``::``list_id`` as an album; the list stays."""

    if what == ENTRY_SPC:
        spc = spc_playback.load_spc(ctx.spc, list_id)
        if spc is not None:
            spc_playback.play_spc_track(ctx.spc, 1, album=True, spc=spc)
    elif what == ENTRY_SID:
        _play_sid_album(ctx, int(list_id))
    else:
        _play_vgm_reported(ctx, list_id, 1, album=True)


def _play_sid_album(ctx, art_id):
    """Play the SID media row ``art_id`` as an album.

    A failure is reported with one notification; a cancelled copy stays silent.
    """

    try:
        art, set_info = _find_media_row(ctx, art_id)
        loaded = sid_playback.load_sid(
            ctx.services, art, set_info, _sid_file(ctx, art, set_info))
        if loaded is not None:
            sid_playback.play_sid_tune(ctx.sid, 1, album=True, sid=loaded[0])
    except CallCancelled:
        log('UMSA gui: SID file copy cancelled', level='debug')
    except ShutdownRequested:
        log('UMSA gui: SID file copy stopped by Kodi shutdown')
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_FILE_FAILED, f'SID album {art_id}', error)


def _all_track(ctx, list_id):
    """Return ``(LoadedSet, number)`` of the all-tracks row id ``<kind>|<key>|<number>``, or ``None``."""

    try:
        kind, key, number = list_id.rsplit('|', 2)
        number = int(number)
    except ValueError:
        return None
    for loaded in ctx.listing.all_tracks or ():
        if loaded.kind == kind and loaded.key == key and 1 <= number <= loaded.count:
            return loaded, number
    return None


def _all_tracks_click(ctx, what, list_id):
    """Play the track of a row of the all-tracks list; the list stays, a set title does nothing."""

    found = _all_track(ctx, list_id) if what == ENTRY_ALL_TRACK else None
    if found is not None:
        _play_loaded(ctx, *found)


def _all_tracks_context(ctx, what, list_id):
    """Ask the music service to toggle the favourite of a track of the all-tracks list."""

    found = _all_track(ctx, list_id) if what == ENTRY_ALL_TRACK else None
    if found is None:
        return
    loaded, number = found
    try:
        if loaded.kind == KIND_SID:
            sid_playback.toggle_sid_tune_favorite(ctx.sid, number, sid=loaded.data)
        elif loaded.kind == KIND_SPC:
            spc_playback.toggle_spc_track_favorite(ctx.spc, number, spc=loaded.data)
        else:
            media_list.toggle_vgm_track_favorite(
                ctx.gamelist.media, number, set_name=loaded.key)
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.FAVORITE_FAILED, f'favourite {loaded.kind}:{loaded.key}:{number}', error)


def _external_file(settings, cache, art, set_info):
    """Return a local path of the media file ``art`` (worker thread).

    An archive member is extracted into the cache, a file the operating
    system cannot reach by that path is copied into the cache.

    Raises:
        LookupError: The file of the row cannot be located.
        OSError, KeyError, zipfile.BadZipFile: The copy or extraction fails.
    """

    roots = settings.core.artwork_roots()
    if art.get('archive_member'):
        location = archive_location(art, roots)
        if location is None:
            raise LookupError(f"archive of media row {art['art_id']}")
        return cache.extract(location[0], location[1])
    path = resolve_artwork_path(art, set_info, roots)
    if not path:
        raise LookupError(f"file of media row {art['art_id']}")
    return path if os.path.isfile(path) else cache.copy_file(path)


def _open_external_file(ctx, art, set_info):
    """Open the media file with an external program; no internal fallback.

    A PDF goes to the PDF viewer of the settings, everything else (and a PDF
    without a viewer) to the default program of the desktop. Without either
    the user is told so.
    """

    viewer = ctx.settings.core.pdf_viewer if media_kind(art_file_name(art)) == 'pdf' else ''
    if not viewer and not desktop.desktop_session():
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_FILE_FAILED, reason_id=S.REASON_NO_EXTERNAL_PROGRAM)
        return
    settings = ctx.settings
    cache = ctx.services.archive_cache
    path = progress_call.call_with_progress(
        ctx.services, S.CHOOSE_MEDIA, S.LOADING,
        lambda: _external_file(settings, cache, art, set_info))
    if viewer:
        _open_external_manual(ctx, viewer, path)
    elif not desktop.open_with_default_program(path):
        error_notify.notify_error(
            ctx.services.dialog, S.MEDIA_FILE_FAILED, reason_id=S.REASON_EXTERNAL_FAILED)


def _open_external(ctx, art_id):
    """Open the media row ``art_id`` with an external program.

    A failure is reported with one notification; a cancelled copy stays silent.
    """

    try:
        art, set_info = _find_media_row(ctx, art_id)
        _open_external_file(ctx, art, set_info)
    except CallCancelled:
        log('UMSA gui: external open cancelled', level='debug')
    except ShutdownRequested:
        log('UMSA gui: external open stopped by Kodi shutdown')
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MEDIA_FILE_FAILED, f'external open of media file {art_id}', error)


def _delete_stored_list(ctx, what, list_id):
    """Delete the stored replays or YouTube hits of a heading and reload the list.

    The replay heading clears the replays of the MARP set, the YouTube heading
    the hits of the active set. No confirmation: the list is rebuilt by a click.

    Any other media row (also a replay, a video or the "next 50" row) is left alone.
    """

    is_marp = what == ENTRY_SEARCH and list_id == SEARCH_MARP
    is_youtube = what == ENTRY_SEARCH and list_id == SEARCH_YOUTUBE
    if not (is_marp or is_youtube):
        return
    set_info = media_list.marp_set(ctx.software) if is_marp else ctx.software.actset
    if set_info is None:
        return
    try:
        ctx.services.ggdb.status.clear_further_media(
            set_info['id'], marp=is_marp, youtube=is_youtube)
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.MARP_DELETE_FAILED, 'delete stored media list', error)
        return
    gamelist_workflows.update_gamelist(ctx.gamelist, M_MEDIA)


def delete_favorite(ctx, set_id, label):
    """Ask, then delete the favourite ``set_id`` and drop its game list entry.

    The list is not reloaded: with one favourite left ``update_gamelist``
    would select that software instead of listing it.
    """

    if not ctx.services.dialog.yesno(
            tr(S.LIST_FAVORITES), tr(S.FAVORITE_DELETE_CONFIRM, label)):
        return
    try:
        ctx.services.ggdb.status.delete_favorite(set_id)
    except Exception as error:  # noqa: BLE001 - reported to the user
        _report(ctx, S.FAVORITE_FAILED, f'delete favourite {set_id}', error)
        return
    control = ctx.view.getControl(GAME_LIST)
    control.removeItem(control.getSelectedPosition())
    artwork_presenter.refresh_status_text(ctx.artwork)
    artwork_presenter.refresh_machine_favorites(ctx.artwork)


def back_from_track_list(ctx):
    """Show the media list again when the game list shows a track list.

    Returns:
        ``False`` when the game list shows any other list; nothing changed then.
    """

    if ctx.listing.gamelist_kind not in TRACK_LIST_KINDS:
        return False
    media_list.choose_media(ctx.gamelist.media)
    return True


def _left_closes_list(ctx):
    """Return whether left closes the game list like Back (machine list, search results, media list)."""

    return (ctx.listing.gamelist_kind in (KIND_MACHINES, KIND_MEDIA)
            or ctx.listing.listmode_shown == M_SEARCH)


def on_gamelist_action(ctx, action_id):
    """Handle a key on the game list.

    OK runs the entry, left goes back (the VGM track, SID tune, SPC track and all-tracks lists to the media list,
    the machine list, the search results and the media list close like Back,
    every other list to the list-mode submenu), the context key opens the
    context actions, scrolling shows the entry and reloads it once the list
    settled.
    """

    if action_id in ACTION_ENTER:
        gamelist_click(ctx)
    elif action_id in ACTION_MOVEMENT_LEFT:
        if not back_from_track_list(ctx):
            target = ctx.listing.main_focus if _left_closes_list(ctx) else LISTMODE_MENU
            ctx.view.setFocus(ctx.view.getControl(target))
    elif action_id in ACTION_CONTEXT:
        gamelist_context(ctx)
    elif action_id in ACTION_LIST_SCROLL:
        gamelist_workflows.gamelist_move(ctx.gamelist)
        ctx.gamelist.settle.schedule()


def on_list_options_action(ctx, action_id):
    """Handle a key on the list options: left goes back to the game list.

    The skin has no ``onleft`` for the options: it would land on the list
    entry that was focused before and skip the settle logic of the list.
    """

    if action_id in ACTION_MOVEMENT_LEFT:
        ctx.view.setFocus(ctx.view.getControl(GAME_LIST))
