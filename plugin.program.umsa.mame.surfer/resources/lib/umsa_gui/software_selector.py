"""Software, set and machine selection of the UMSA frontend.

``select_software`` loads the sets of a software, fills the skin controls and
starts the optional intro video or VGM. ``remember_and_select`` adds it to the
history (in memory, persisted in ``status.db``). ``restore_software`` shows
the current software again after a repeated ``onInit`` without reloading it.
"""

import threading
import time
from dataclasses import dataclass
from random import choice

import xbmc
import xbmcgui
from umsa_core.artwork import (
    cached_media_path,
    copies_media,
    local_media_path,
    machine_cabinet_names,
    machine_set_name,
    resolve_artwork_path,
)
from umsa_core.emulation_status import marker_names
from umsa_core.game_labels import split_gamename
from umsa_core.music_lists import MUSIC_LISTS, SPCSETS_LIST, VGMPLAY_LIST
from umsa_core_kodi import is_emulator_running, is_screensaver_running

from . import artwork_presenter, menu, music_client
from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    ACTION_MOVEMENT_DOWN,
    ACTION_MOVEMENT_LEFT,
    ACTION_MOVEMENT_RIGHT,
    ACTION_MOVEMENT_UP,
    COMPILATION_LABEL,
    IMAGE_BIG_LIST,
    IMAGE_LIST,
    M_ALL,
    M_MACHINE,
    M_SOURCE,
    M_SWL,
    MACHINE_COUNT,
    MACHINE_PLUS,
    MACHINE_SEP1,
    MACHINE_SEP2,
    MACHINE_SEP3,
    MAIN_MENU,
    MEDIA_LABEL,
    SET_EMULATION_PROPERTY,
    SET_EMULATION_SYSTEM_PROPERTY,
    SET_LIST,
    SHADOW_DAT,
    SOFTWARE_BUTTON,
    SYSTEM_BORDER,
    SYSTEM_WRAPLIST,
    TEXTLIST,
)
from .request_queue import REQUEST_PLAY_VIDEO
from .strings import tr
from .swl_labels import set_list_labels, swl_label

# One background copy of an automatic video at a time: a copy that queued up
# behind another one is dropped when a newer selection superseded it.
_VIDEO_COPY_LOCK = threading.Lock()


@dataclass
class SoftwareCtx:
    """Selection of a software: its sets, the history and the intro media.

    Attributes:
        artwork: Context of the artwork lists.
        menu: Context of the main menu the context key opens.
        backlog: ``ActionBacklog`` of the window: drops software moves that
            queued up while a held key was processed.
        post_request: ``post(kind, value)`` of the window's ``RequestQueue``.
    """

    view: object = None
    services: object = None
    software: object = None
    history: object = None
    listing: object = None
    settings: object = None
    artwork: object = None
    menu: object = None
    backlog: object = None
    post_request: object = None


def fill_set_list(ctx, pos):
    """Fill the set list for the machine at position ``pos``; a set without found ROMs is grey."""

    control = ctx.view.getControl(SET_LIST)
    control.reset()
    sets = ctx.software.info[pos]
    length = len(sets)
    swl_labels = set_list_labels(sets)
    set_list_items = []
    for count, set_info in enumerate(sets, start=1):
        gamename, gamedetail = split_gamename(set_info['gamename'])

        label = ""
        if set_info['category'] != 'Not Classified' or set_info['nplayers'] != '???':
            if gamedetail:
                label = f"{gamedetail} - {set_info['category']}, {set_info['nplayers']}"
            else:
                label = f"{set_info['category']}, {set_info['nplayers']}"
        elif gamedetail:
            label = gamedetail

        if swl_labels[count - 1]:
            label = f"{label} ({swl_labels[count - 1]})"

        if length > 1:
            clone = '*' if set_info['clone'] else ''
            label = f'{label} ({clone}{count:d}/{length:d})'

        if not set_info.get('found', True):
            label, gamename = _grey(label), _grey(gamename)

        # offscreen: the item is shown only by addItems, so setting its
        # label and properties needs no GUI lock
        list_item = xbmcgui.ListItem(label, offscreen=True)
        list_item.setProperty('Titel', gamename)
        list_item.setProperty('Year', set_info['year'])
        list_item.setProperty('Company', set_info['publisher'])
        list_item.setProperty('Machine', set_info['machine_label'])
        upper, lower = marker_names(set_info.get('emulation_status'),
                                    set_info.get('system_emulation_status'))
        list_item.setProperty(SET_EMULATION_PROPERTY, upper)
        list_item.setProperty(SET_EMULATION_SYSTEM_PROPERTY, lower)
        set_list_items.append(list_item)

    control.addItems(set_list_items)


def _grey(text):
    return f"[COLOR grey]{text}[/COLOR]" if text else text


def forget_ended_video(software, player):
    """Clear ``already_playing`` once the video that played before UMSA started is gone.

    Returns:
        ``player.isPlayingVideo()``, asked once, so callers need not ask again.
    """

    playing = player.isPlayingVideo()
    if not playing:
        software.already_playing = False
    return playing


def select_software(ctx, software_id, set_id=None):
    """Load all machines and sets of a software and fill the skin.

    ``set_id`` (search result) selects that set instead of the latest played
    one; a requested music set (``vgmplay``, ``snes_spcsets``) that
    ``vgm_show_machine_list`` hides falls back to the first visible set. Text, machines and pictures are
    shown before the automatic video or intro VGM starts, as resolving the
    video may cost file access on a share.

    Returns ``True`` when the software was displayed and ``False`` when
    the display failed, so history-adding callers can avoid phantom
    entries.
    """

    started = time.monotonic()
    xbmc.log(f"UMSA gui: select_software: id = {software_id}")
    # a copy started for an earlier selection must not start its video
    ctx.software.video_generation += 1
    _stop_previous_media(ctx)

    ggdb = ctx.services.ggdb
    all_info, pos_machine, pos_set, all_dat, all_art = ggdb.software.get_all_for_software(
        software_id, set_id=set_id, only_found=ggdb.gamelist.only_found)

    if not all_info:
        xbmc.log(f"UMSA gui: select_software: ERROR: software id={software_id}", xbmc.LOGERROR)
        ctx.services.dialog.notification(
            tr(S.SELECT_SOFTWARE), tr(S.SOFTWARE_BROKEN, software_id),
            xbmcgui.NOTIFICATION_ERROR, 4000)
        return False

    ctx.software.all_dat, ctx.software.all_art = all_dat, all_art
    # the software will be shown: its old text, pictures and machines go at once
    for control_id in (TEXTLIST, IMAGE_BIG_LIST, IMAGE_LIST, SYSTEM_WRAPLIST):
        ctx.view.getControl(control_id).reset()
    # the text list is empty now: show_text must fill it also for the same set
    # (a repeated onInit selects the shown software again)
    ctx.software.oldset = ()

    info, pos_machine, pos_set = _visible_machines(
        all_info, pos_machine, pos_set, ctx.settings.core.vgm_show_machine_list)
    ctx.software.info = info
    ctx.software.software_id = software_id
    ctx.software.actset = info[pos_machine][pos_set]

    # text first: cabinets, machine pictures and artwork may cost file
    # access on a share
    artwork_presenter.sum_played(ctx.artwork)
    text_shown = artwork_presenter.show_text(ctx.artwork)
    _fill_machine_list(ctx, pos_machine, pos_set)
    artwork_presenter.create_artworklist(ctx.artwork)
    _remember_music_sets(ctx.software, all_info)

    artwork_presenter.show_artwork(ctx.artwork)
    # the menu follows the new software (series, number of machines); the
    # text of a repeated selection of the same set leaves it as it is
    if text_shown:
        menu.build_main_menu(ctx.menu)
    _show_labels(ctx, software_id, len(info))

    _start_intro_media(ctx, software_id)

    xbmc.log("UMSA gui: select_software: complete  %0.3f ms"
             % ((time.monotonic() - started) * 1000.0))
    return True


def _stop_previous_media(ctx):
    """Stop the automatic video or the intro VGM of the software shown before.

    A video that already played before UMSA started keeps playing.
    """

    video_playing = forget_ended_video(ctx.software, ctx.services.player)
    if ctx.settings.core.auto_play_videos and video_playing and not ctx.software.already_playing:
        ctx.services.player.stop()
    elif time.monotonic() < ctx.software.intro_vgm_until:
        # the service has no "stop the intro" command; the window only ends music it started itself
        ctx.software.intro_vgm_until = 0.0
        if music_client.kind() == 'vgm':
            music_client.stop_all()


def _visible_machines(all_info, pos_machine, pos_set, show_vgm):
    """Return ``(machines, pos_machine, pos_set)`` without the hidden music sets.

    Music sets are the sets of the ``MUSIC_LISTS`` (``vgmplay``, ``snes_spcsets``).

    With ``show_vgm`` nothing is hidden. A selected set that is hidden moves
    the selection to the first visible set; a software with only music sets
    keeps showing them.
    """

    if show_vgm:
        return all_info, pos_machine, pos_set
    selected = all_info[pos_machine][pos_set]
    visible = []
    selection = (0, 0)
    for machine in all_info:
        sets = [set_info for set_info in machine
                if set_info['swl_name'] not in MUSIC_LISTS]
        if not sets:
            continue
        for index, set_info in enumerate(sets):
            if set_info is selected:
                selection = (len(visible), index)
        visible.append(sets)
    if not visible:
        return all_info, pos_machine, pos_set
    return (visible, *selection)


# Machine frame per number of machines: width, image, visible separators.
_MACHINE_FRAMES = {
    1: (186, "border1.png", 0),
    2: (369, "border2.png", 1),
    3: (552, "border3.png", 2),
}
_MACHINE_FRAME_MANY = (735, "border4.png", 3)
_MACHINE_SEPARATORS = (MACHINE_SEP1, MACHINE_SEP2, MACHINE_SEP3)
_MACHINE_TILE_WIDTH = 180
# the wraplist shows four tiles; more get the "more" marker
_MACHINE_TILES_SHOWN = 4


def _fill_machine_list(ctx, pos_machine, pos_set):
    """Fill the set list and the machine wraplist with its frame.

    Every machine tile shows the cabinet of the selected set (the first set
    of the other machines).
    """

    machines = ctx.software.info
    ctx.software.machine_cabinets = _machine_cabinets(ctx, machines)

    fill_set_list(ctx, pos_machine)
    ctx.view.getControl(SET_LIST).selectItem(pos_set)

    tiles = []
    for index, machine in enumerate(machines):
        use_set = machine[pos_set if index == pos_machine else 0]
        tile = xbmcgui.ListItem(offscreen=True)
        artwork_presenter.set_machine_pic(ctx.artwork, tile, use_set)
        tiles.append(tile)
    wraplist = ctx.view.getControl(SYSTEM_WRAPLIST)
    wraplist.addItems(tiles)
    wraplist.selectItem(pos_machine)
    artwork_presenter.mark_machines(ctx.artwork)
    _show_machine_frame(ctx, len(machines))


def _machine_cabinets(ctx, machines):
    """Return the scanned cabinets for the machine wraplist (own artwork before progettosnaps).

    The stand-in machines are read only for sets whose machine has none.
    """

    art_queries = ctx.services.ggdb.art_queries
    sets = [set_info for machine in machines for set_info in machine]
    cabinets = art_queries.get_machine_cabinets(
        {machine_set_name(set_info) for set_info in sets})
    stand_ins = {name for set_info in sets if machine_set_name(set_info) not in cabinets
                 for name in machine_cabinet_names(set_info)[1:]}
    if stand_ins:
        cabinets.update(art_queries.get_machine_cabinets(stand_ins))
    return cabinets


def _show_machine_frame(ctx, count):
    """Size the machine wraplist and its frame for ``count`` machines."""

    wraplist = ctx.view.getControl(SYSTEM_WRAPLIST)
    width, image, separators = _MACHINE_FRAMES.get(count, _MACHINE_FRAME_MANY)
    border = ctx.view.getControl(SYSTEM_BORDER)
    border.setWidth(width)
    border.setImage(image)
    for index, control_id in enumerate(_MACHINE_SEPARATORS):
        ctx.view.getControl(control_id).setVisible(index < separators)
    # set for every software: history navigation reuses the controls
    ctx.view.getControl(MACHINE_PLUS).setVisible(count > _MACHINE_TILES_SHOWN)
    wraplist.setWidth(min(count, _MACHINE_TILES_SHOWN) * _MACHINE_TILE_WIDTH)


def _remember_music_sets(software, all_info):
    """Keep the ``vgmplay`` and ``snes_spcsets`` sets of the software, also hidden ones.

    ``vgm_titles`` / ``spc_titles`` map the short set name to the title shown
    in the media list, ``vgm_ids`` / ``spc_ids`` to the set id; ``vgms`` /
    ``spcs`` are ``None`` without such sets.
    """

    titles = {VGMPLAY_LIST: {}, SPCSETS_LIST: {}}
    ids = {VGMPLAY_LIST: {}, SPCSETS_LIST: {}}
    for machine in all_info:
        for set_info in machine:
            swl_name = set_info['swl_name']
            if swl_name in titles:
                titles[swl_name][set_info['name']] = set_info['gamename']
                ids[swl_name][set_info['name']] = set_info['id']
    software.vgms = set(titles[VGMPLAY_LIST]) or None
    software.vgm_titles = titles[VGMPLAY_LIST]
    software.vgm_ids = ids[VGMPLAY_LIST]
    software.spcs = set(titles[SPCSETS_LIST]) or None
    software.spc_titles = titles[SPCSETS_LIST]
    software.spc_ids = ids[SPCSETS_LIST]
    xbmc.log(f"UMSA gui: vgm sets {software.vgms}, spc sets {software.spcs}", xbmc.LOGDEBUG)


def _show_labels(ctx, software_id, machines):
    """Show the media and compilation markers and the number of machines."""

    software = ctx.software
    ctx.view.getControl(MEDIA_LABEL).setVisible(
        software.has_media)
    # 1 = is a compilation, 2 = is on one
    ctx.view.getControl(COMPILATION_LABEL).setVisible(
        ctx.services.ggdb.games.check_compilation(software_id) in (1, 2))
    # number of machines next to the "more" marker, from 6 machines on
    ctx.view.getControl(MACHINE_COUNT).setLabel(str(machines) if machines >= 6 else '')


def _music_plays(ctx):
    """Return whether any music plays: Kodi audio or the music of the service.

    The service's music counts also between two tracks of a random playback
    and when a command line player plays it outside Kodi.
    """

    return bool(ctx.services.player.isPlayingAudio() or music_client.active())


def _start_intro_media(ctx, software_id):
    """Start the automatic video, else the intro VGM, unless music plays."""

    if _music_plays(ctx):
        return
    if (ctx.settings.core.auto_play_videos and not ctx.software.already_playing
            and _auto_video(ctx, software_id)):
        return

    intro_duration = ctx.settings.core.vgm_intro_duration
    if (intro_duration > 0 and ctx.software.vgms
            and not ctx.services.player.isPlayingVideo()):
        play_vgm = choice(tuple(ctx.software.vgms))
        xbmc.log(f'UMSA gui: play intro vgm {play_vgm}')
        # the service refuses the start while other music plays or ends
        if music_client.play_vgm(play_vgm, intro=True):
            ctx.software.intro_vgm_until = time.monotonic() + intro_duration
            ctx.services.dialog.notification(tr(S.VGM_INTRO), tr(S.VGM_PLAYING, play_vgm),
                xbmcgui.NOTIFICATION_INFO, 3000, False)


def _auto_video(ctx, software_id):
    """Play a random video of the shown sets; return whether one plays or is on its way.

    ``True`` also when the video plays already or a copying cache mode
    copies it in a thread first; ``False`` without a video or when the
    chosen one cannot be resolved, so the intro VGM may play instead.
    """

    videos = [
        set_info for machine in ctx.software.info for set_info in machine
        if 'video_art' in set_info]
    if not videos:
        return False
    set_info = choice(videos)
    roots = ctx.settings.core.artwork_roots()
    cache = ctx.services.archive_cache
    video = {'label': f"{set_info['gamename']} ({swl_label(set_info, with_system=True)})",
             'art': set_info['video_art'],
             'set_info': set_info}
    # only the chosen video is resolved; a copying cache mode serves it
    # from the cache or copies it in a thread instead
    if copies_media(cache, video['art']):
        video_file = cached_media_path(video['art'], set_info, roots, cache)
        if not video_file:
            _copy_video_later(ctx, software_id, video)
            return True
    else:
        video_file = resolve_artwork_path(
            video['art'], set_info, roots, archive_cache=cache)
        if not video_file:
            xbmc.log(f"UMSA gui: video of set {set_info['id']} cannot be resolved",
                     xbmc.LOGDEBUG)
            return False

    player = ctx.services.player
    if not player.isPlayingVideo() or video_file != player.getPlayingFile():
        player.play(video_file, listitem=xbmcgui.ListItem(video['label']), windowed=True)
        ctx.software.already_playing = False
    return True


def _copy_video_later(ctx, software_id, video):
    """Copy the automatic video in a thread and request its start afterwards.

    The Kodi callback that selects the software never waits for the copy.
    """

    args = (ctx, ctx.software.video_generation, software_id, video,
            ctx.settings.core.artwork_roots(), ctx.services.archive_cache)
    threading.Thread(
        target=_copy_video, args=args, name="umsa-video-copy", daemon=True).start()


def _copy_video(ctx, generation, software_id, video, roots, cache):
    """Copy the video into the cache and post ``REQUEST_PLAY_VIDEO`` (thread).

    A failed copy is only logged: the automatic video is optional.
    """

    set_info = video['set_info']
    with _VIDEO_COPY_LOCK:
        if ctx.software.video_generation != generation:
            return
        try:
            path = local_media_path(video['art'], set_info, roots, cache)
        except Exception as error:  # noqa: BLE001 - optional video, only logged
            xbmc.log(f"UMSA gui: video copy failed: {error}", xbmc.LOGWARNING)
            return
    if ctx.software.video_generation != generation:
        return
    ctx.post_request(
        REQUEST_PLAY_VIDEO, (software_id, set_info['id'], path, video['label']))


def play_requested_video(ctx, request):
    """Play the video of ``REQUEST_PLAY_VIDEO`` unless the situation changed.

    ``request`` is ``(software_id, set_id, path, label)``. A request that is
    stale (other software, media or emulator running, screensaver on,
    ``playvideo`` off) is dropped.
    """

    software_id, set_id, path, label = request
    player = ctx.services.player
    if (ctx.software.software_id != software_id
            or not ctx.settings.core.auto_play_videos
            or ctx.software.already_playing
            or player.isPlayingVideo() or player.isPlayingAudio()
            or music_client.active()
            or is_emulator_running() or is_screensaver_running()):
        xbmc.log(f"UMSA gui: dropped the video of set {set_id}: situation changed",
                 xbmc.LOGDEBUG)
        return
    player.play(path, listitem=xbmcgui.ListItem(label), windowed=True)
    ctx.software.already_playing = False


def machine_move(ctx):
    """Refill the set list and the artwork after the machine selection moved."""

    pos_m = ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedPosition()
    fill_set_list(ctx, pos_m)

    pos_s = ctx.view.getControl(SET_LIST).getSelectedPosition()
    ctx.software.actset = ctx.software.info[pos_m][pos_s]

    artwork_presenter.show_artwork(ctx.artwork, 'machine')


def software_move(ctx, direction):
    """Show the next random software or go back one step in the history."""

    # The navigable window is the latest 10 entries (or fewer if history is smaller)
    nav_start = max(0, len(ctx.history.last) - 10)

    if direction == 'left' and ctx.history.lastptr > nav_start:
        _show_entry(ctx, ctx.history.last, ctx.history.lastptr - 1)
        return
    if direction == 'right':
        if ctx.history.lastptr + 1 >= len(ctx.history.last):
            # moving past the newest entry appends a new random one
            software_id = ctx.services.ggdb.gamelist.get_random_id()
            # do not draw the software that is already shown
            for _retry in range(3):
                if str(software_id) != str(ctx.history.last[ctx.history.lastptr]):
                    break
                software_id = ctx.services.ggdb.gamelist.get_random_id()
            if software_id is None:
                xbmc.log("UMSA gui: no random software, database is empty")
                return
            remember_and_select(ctx, software_id)
        else:
            _show_entry(ctx, ctx.history.last, ctx.history.lastptr + 1)


def open_software(ctx, software_id):
    """Select software requested by the screensaver, keeping history."""

    xbmc.log(f"UMSA gui: open software from handoff: id = {software_id}")
    remember_and_select(ctx, software_id)


def load_history(ctx):
    """Read the stored history and point to the software shown when the frontend closed.

    Software without a set in umsa.db (gone with an update) is left out,
    unless umsa.db holds no software at all; when the shown one is gone, the
    pointer is on the next entry. A history of fewer than ten entries is
    filled with random software. Without a valid stored position the pointer
    is on the newest entry.
    """

    ggdb = ctx.services.ggdb
    stored = ggdb.history.load_lastgames()
    position = ggdb.history.load_lastgames_position()
    if position is not None and not 0 <= position < len(stored):
        position = None

    last = stored
    if ggdb.games.has_software():
        existing = ggdb.games.get_existing_software_ids(stored)
        last = [software_id for software_id in stored if software_id in existing]
        if len(last) < len(stored):
            xbmc.log("UMSA gui: history: no longer in umsa.db: "
                     f"{[entry for entry in stored if entry not in existing]}", xbmc.LOGINFO)
            if position is not None:
                position = sum(entry in existing for entry in stored[:position])

    while len(last) < 10:
        software_id = ggdb.gamelist.get_random_id()
        if software_id is None:
            # empty database: nothing to fill in
            break
        last.append(software_id)

    newest = len(last) - 1
    ctx.history.last = last
    ctx.history.lastptr = newest if position is None else min(position, newest)


def save_lastgames(ctx):
    """Persist the current in-memory history without trimming it."""

    if ctx.services.ggdb is not None:
        ctx.services.ggdb.history.save_lastgames(ctx.history.last)


def save_history_position(ctx):
    """Persist the history with the software shown now; the next start opens it."""

    if ctx.services.ggdb is not None and ctx.history.last:
        ctx.services.ggdb.history.save_lastgames(
            ctx.history.last, position=ctx.history.lastptr)


def _select(ctx, software_id, set_id):
    """``select_software`` with the set only when one is requested."""

    if set_id is None:
        return select_software(ctx, software_id)
    return select_software(ctx, software_id, set_id)


def _show_entry(ctx, entries, position, set_id=None):
    """Make ``entries`` the history and show the software at ``position``.

    The pointer moves first, the menu is built from it. It goes back when the
    software is not shown: after an exception with the old entries, else (no
    set in umsa.db) without the entry at ``position``.

    Returns:
        Like :func:`select_software`.
    """

    history = ctx.history
    old_entries, old_position = history.last, history.lastptr
    software_id = entries[position]
    history.last, history.lastptr = entries, position
    try:
        shown = _select(ctx, software_id, set_id)
    except Exception:
        # an error after its text is on the screen: the menu belongs to it
        if str(ctx.software.software_id) != str(software_id):
            history.last, history.lastptr = old_entries, old_position
        raise
    if not shown:
        del entries[position]
        history.lastptr = old_position - 1 if position < old_position else old_position
    return shown


def restore_software(ctx, refresh_text=False):
    """Show the current software again after a repeated ``onInit``, without reloading it.

    Kodi runs ``onInit`` again when a fullscreen window over the frontend
    closes (video screensaver, fullscreen video, RetroPlayer game) and keeps
    the list contents; only the markers ``onInit`` hid are set again. The
    chosen set and the list positions stay, a playing video or intro VGM
    plays on, nothing new starts. ``refresh_text`` builds the text list again
    (new play statistics). Without a shown software, or when the lists are
    empty, the software of the history is selected as on a new choice.

    Returns:
        Like :func:`select_software`.
    """

    software = ctx.software
    shown = software.software_id
    lists_filled = (ctx.view.getControl(TEXTLIST).size() > 0
                    and ctx.view.getControl(SYSTEM_WRAPLIST).size() > 0)
    if shown is None or not software.actset or not software.info or not lists_filled:
        software_id = ctx.history.last[ctx.history.lastptr]
        set_id = None
        if software.actset and str(shown) == str(software_id):
            set_id = software.actset.get('id')
        xbmc.log(f"UMSA gui: restore_software: nothing to restore, selecting {software_id}")
        if set_id is None:
            return select_software(ctx, software_id)
        return select_software(ctx, software_id, set_id)
    if refresh_text:
        artwork_presenter.sum_played(ctx.artwork)
        software.oldset = ()
        artwork_presenter.show_text(ctx.artwork)
    else:
        # the text list always holds the status entry
        ctx.view.getControl(SHADOW_DAT).setVisible(True)
    menu.build_main_menu(ctx.menu)
    _show_machine_frame(ctx, len(software.info))
    _show_labels(ctx, shown, len(software.info))
    return True


def remember_and_select(ctx, software_id, set_id=None):
    """Insert a display event, select it, and persist only on success.

    A failed display must not leave a phantom entry: the in-memory insert is
    rolled back and nothing is persisted (:func:`_show_entry`).

    ``set_id`` (search result) selects that set. A software that is shown
    already is reloaded only for another set; the history stays as it is.
    """

    position = ctx.history.lastptr + 1
    # no identical entries next to each other in the history
    if ctx.history.last and 0 <= ctx.history.lastptr < len(ctx.history.last):
        if str(ctx.history.last[ctx.history.lastptr]) == str(software_id):
            actset = ctx.software.actset
            if set_id is not None and (not actset or actset.get('id') != set_id):
                xbmc.log(f"UMSA gui: remember_and_select: {software_id} shown, "
                         f"moving to set {set_id}")
                return select_software(ctx, software_id, set_id)
            xbmc.log(f"UMSA gui: remember_and_select: {software_id} already shown")
            return True
        if (position < len(ctx.history.last)
                and str(ctx.history.last[position]) == str(software_id)):
            return _show_entry(ctx, ctx.history.last, position, set_id)

    entries = [*ctx.history.last[:position], software_id, *ctx.history.last[position:]]
    if not _show_entry(ctx, entries, position, set_id):
        return False
    # Cap in-memory history at 100 entries to match persistent storage limit.
    # Only applied after successful selection; failed selection fully rolls back.
    if len(ctx.history.last) > 100:
        del ctx.history.last[0]
        ctx.history.lastptr -= 1
    save_lastgames(ctx)
    return True


def _open_main_menu(ctx, select):
    menu.build_main_menu(ctx.menu, select=select)
    ctx.view.setFocus(ctx.view.getControl(MAIN_MENU))


def on_software_button_action(ctx, action_id):
    """Handle a key on the software button.

    Left/right move through the history (right past the end draws a new
    random software), entering the button by up/down switches the artwork
    scope to the software, the context key opens the main menu.
    """

    ctx.listing.main_focus = SOFTWARE_BUTTON
    if action_id in ACTION_MOVEMENT_RIGHT + ACTION_MOVEMENT_LEFT:
        direction = 'right' if action_id in ACTION_MOVEMENT_RIGHT else 'left'
        if ctx.backlog.is_backlog():
            xbmc.log("UMSA gui: software move skipped (backlog)", xbmc.LOGDEBUG)
        else:
            software_move(ctx, direction)
        ctx.backlog.done()
    elif action_id in ACTION_MOVEMENT_DOWN + ACTION_MOVEMENT_UP:
        artwork_presenter.show_artwork(ctx.artwork)
    elif action_id in ACTION_CONTEXT:
        _open_main_menu(ctx, M_ALL)


def on_machine_action(ctx, action_id):
    """Handle a key on the machine list.

    Left/right select another machine, entering the list by up/down
    switches the artwork scope to the machine, the context key opens the main
    menu at the driver (MAME) or software list entry.
    """

    ctx.listing.main_focus = SYSTEM_WRAPLIST
    if action_id in ACTION_MOVEMENT_RIGHT + ACTION_MOVEMENT_LEFT:
        machine_move(ctx)
    elif action_id in ACTION_MOVEMENT_DOWN + ACTION_MOVEMENT_UP:
        artwork_presenter.show_artwork(ctx.artwork, 'machine')
    elif action_id in ACTION_CONTEXT:
        _open_main_menu(ctx, M_SOURCE if ctx.software.actset['swl_name'] == 'mame' else M_SWL)


def on_set_action(ctx, action_id):
    """Handle a key on the set list.

    Left/right select another set (the machine picture follows its driver),
    entering the list by up/down switches the artwork scope to the set, the
    context key opens the main menu at the machine entry.
    """

    ctx.listing.main_focus = SET_LIST
    if action_id in ACTION_MOVEMENT_LEFT + ACTION_MOVEMENT_RIGHT:
        pos_m = ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedPosition()
        pos_s = ctx.view.getControl(SET_LIST).getSelectedPosition()
        ctx.software.actset = ctx.software.info[pos_m][pos_s]
        artwork_presenter.set_machine_pic(
            ctx.artwork, ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedItem(),
            ctx.software.actset)
        artwork_presenter.show_artwork(ctx.artwork, 'set')
    elif action_id in ACTION_MOVEMENT_DOWN + ACTION_MOVEMENT_UP:
        artwork_presenter.show_artwork(ctx.artwork, 'set')
    elif action_id in ACTION_CONTEXT:
        _open_main_menu(ctx, M_MACHINE)
