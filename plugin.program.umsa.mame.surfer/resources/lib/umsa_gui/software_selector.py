"""Software, set and machine selection of the UMSA frontend.

``select_software`` loads the sets of a software, fills the skin controls and
starts the optional intro video or VGM. ``remember_and_select`` adds it to the
history (in memory, persisted in ``status.db``).
"""

import threading
import time
from dataclasses import dataclass
from random import choice

import xbmc
import xbmcgui
from umsa_core.archive_cache import MEDIA_CACHE_ARCHIVES
from umsa_core.artwork import (
    archive_location,
    copies_media,
    local_media_path,
    machine_set_name,
    resolve_artwork_path,
)
from umsa_core.game_labels import split_gamename
from umsa_core_kodi import is_emulator_running, is_screensaver_running

from . import artwork_presenter, menu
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
    SET_LIST,
    SOFTWARE_BUTTON,
    SYSTEM_BORDER,
    SYSTEM_WRAPLIST,
    TEXTLIST,
)
from .request_queue import REQUEST_PLAY_VIDEO
from .strings import tr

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
    """Fill the set list for the machine at position ``pos``."""

    ctx.view.getControl(SET_LIST).reset()
    length = len(ctx.software.info[pos])
    set_list_items = []
    for count, i in enumerate(ctx.software.info[pos], start=1):
        gamename, gamedetail = split_gamename(i['gamename'])

        label = ""
        list_item = xbmcgui.ListItem()

        if i['category'] != 'Not Classified' or i['nplayers'] != '???':
            if gamedetail:
                label = "{} - {}, {}".format(
                    gamedetail, i['category'], i['nplayers']
                )
            else:
                label = "{}, {}".format(
                    i['category'], i['nplayers']
                )
        elif gamedetail:
            label = f'{gamedetail}'

        if i['swl_name'] != 'mame':
            label = f'{label} ({i["swl_name"]})'

        clone = ''
        if i['clone']:
            clone = '*'

        if length > 1:
            label = f'{label} ({clone}{count:d}/{length:d})'

        list_item.setLabel(label)

        list_item.setProperty('Titel', gamename)
        list_item.setProperty('Year', i['year'])
        list_item.setProperty('Maker', i['publisher'])
        list_item.setProperty('Machine', i['machine_label'])

        set_list_items.append(list_item)

    ctx.view.getControl(SET_LIST).addItems(set_list_items)


def forget_ended_video(software, player):
    """Clear ``already_playing`` once the video that played before UMSA started is gone.

    Returns:
        ``player.isPlayingVideo()``, asked once, so callers need not ask again.
    """

    playing = player.isPlayingVideo()
    if not playing:
        software.already_playing = False
    return playing


def select_software(ctx, software_id, set_id=None):  # noqa: C901, PLR0912, PLR0915 - selection dialog flow with many branches
    """Get all machines and sets for a software and fill skin.

    ``set_id`` (search result) selects that set instead of the latest played
    one; a requested ``vgmplay`` set that ``vgm_show_machine_list`` hides
    falls back to the first visible set.

    Returns ``True`` when the software was displayed and ``False`` when
    the display failed, so history-adding callers can avoid phantom
    entries.
    """

    time1 = time.time()
    xbmc.log(f"UMSA gui: select_software: id = {software_id}")
    # a copy started for an earlier selection must not start its video
    ctx.software.video_generation += 1

    video_playing = forget_ended_video(ctx.software, ctx.services.player)
    if ctx.settings.playvideo and video_playing and not ctx.software.already_playing:
        ctx.services.player.stop()
    elif ctx.services.emulation.playintrovgm:
        ctx.services.emulation.playintrovgm = False
        ctx.services.emulation.send_vgmaction(b'exit')

    # Without a set id all sets of the software are loaded.
    if set_id is None:
        details = ctx.services.ggdb.software.get_all_for_software(software_id)
    else:
        details = ctx.services.ggdb.software.get_all_for_software(
            software_id, set_id=set_id)
    (all_info,
     pos_machine,
     pos_set,
     ctx.software.all_dat,
     ctx.software.all_art) = details

    if len(all_info) == 0:
        xbmc.log(f"UMSA gui: select_software: ERROR: software id={software_id}", xbmc.LOGERROR)
        ctx.services.dialog.notification(
            tr(S.SELECT_SOFTWARE), tr(S.SOFTWARE_BROKEN, software_id),
            xbmcgui.NOTIFICATION_ERROR, 4000)
        return False

    # the software will be shown: its old text and pictures go at once
    for control_id in (TEXTLIST, IMAGE_BIG_LIST, IMAGE_LIST):
        ctx.view.getControl(control_id).reset()

    ctx.software.info = all_info
    ctx.software.software_id = software_id
    if not ctx.settings.vgm_show_machine_list:
        selected_set = ctx.software.info[pos_machine][pos_set]
        visible_info = []
        visible_selection = None
        for machine in ctx.software.info:
            visible_sets = [
                set_info for set_info in machine
                if set_info['swl_name'] != 'vgmplay'
            ]
            if visible_sets:
                if selected_set in visible_sets:
                    visible_selection = (len(visible_info), visible_sets.index(selected_set))
                visible_info.append(visible_sets)
        # Fallback: a software with only vgmplay sets keeps showing them
        # (ctx.software.info and the selected position stay untouched).
        if visible_info:
            ctx.software.info = visible_info
            if visible_selection is None:
                pos_machine, pos_set = 0, 0
            else:
                pos_machine, pos_set = visible_selection

    no_machines = len(ctx.software.info)
    ctx.software.actset = ctx.software.info[pos_machine][pos_set]
    # text first: cabinets, machine pictures and artwork may cost file
    # access on a share
    artwork_presenter.sum_played(ctx.artwork)
    text_shown = artwork_presenter.show_text(ctx.artwork)

    # scanned cabinets for the machine wraplist (own artwork before progettosnaps)
    ctx.software.machine_cabinets = ctx.services.ggdb.art_queries.get_machine_cabinets(
        {machine_set_name(set_info) for machine in ctx.software.info for set_info in machine})

    ctx.view.getControl(SYSTEM_WRAPLIST).reset()
    fill_set_list(ctx, pos_machine)
    ctx.view.getControl(SET_LIST).selectItem(pos_set)

    list_items = []
    for count, i in enumerate(ctx.software.info):

        # check if we are at selected machine, to use the correct selected set
        set_no = 0
        if pos_machine == count:
            set_no = pos_set

        list_item = xbmcgui.ListItem()
        list_item.setArt({'icon': artwork_presenter.get_machine_pic(ctx.artwork, use_set=i[set_no])})
        list_items.append(list_item)

    ctx.view.getControl(SYSTEM_WRAPLIST).addItems(list_items)
    ctx.view.getControl(SYSTEM_WRAPLIST).selectItem(pos_machine)
    artwork_presenter.mark_machines(ctx.artwork)

    if no_machines == 1:
        ctx.view.getControl(SYSTEM_BORDER).setWidth(186)
        ctx.view.getControl(SYSTEM_BORDER).setImage("border1.png")
        ctx.view.getControl(MACHINE_SEP1).setVisible(False)
        ctx.view.getControl(MACHINE_SEP2).setVisible(False)
        ctx.view.getControl(MACHINE_SEP3).setVisible(False)
    elif no_machines == 2:
        ctx.view.getControl(SYSTEM_BORDER).setWidth(369)
        ctx.view.getControl(SYSTEM_BORDER).setImage("border2.png")
        ctx.view.getControl(MACHINE_SEP1).setVisible(True)
        ctx.view.getControl(MACHINE_SEP2).setVisible(False)
        ctx.view.getControl(MACHINE_SEP3).setVisible(False)
    elif no_machines == 3:
        ctx.view.getControl(SYSTEM_BORDER).setWidth(552)
        ctx.view.getControl(SYSTEM_BORDER).setImage("border3.png")
        ctx.view.getControl(MACHINE_SEP1).setVisible(True)
        ctx.view.getControl(MACHINE_SEP2).setVisible(True)
        ctx.view.getControl(MACHINE_SEP3).setVisible(False)
    else:
        ctx.view.getControl(SYSTEM_BORDER).setWidth(735)
        ctx.view.getControl(SYSTEM_BORDER).setImage("border4.png")
        ctx.view.getControl(MACHINE_SEP1).setVisible(True)
        ctx.view.getControl(MACHINE_SEP2).setVisible(True)
        ctx.view.getControl(MACHINE_SEP3).setVisible(True)

    # set width for wraplist; the "more" marker only beyond 4 machines
    # (set for every software: history navigation reuses the controls)
    ctx.view.getControl(MACHINE_PLUS).setVisible(no_machines > 4)
    if no_machines > 4:
        ctx.view.getControl(SYSTEM_WRAPLIST).setWidth(720)
    else:
        ctx.view.getControl(SYSTEM_WRAPLIST).setWidth(no_machines * 180)

    artwork_presenter.create_artworklist(ctx.artwork)

    # Keep database-linked VGM sets available even when hidden from the machine list.
    # vgm_titles maps the short set name to the title shown in the media list.
    vgm_titles = {
        set_info['name']: set_info['gamename']
        for machine in all_info
        for set_info in machine
        if set_info['swl_name'] == 'vgmplay'
    }
    ctx.software.vgms = set(vgm_titles) or None
    ctx.software.vgm_titles = vgm_titles
    ctx.software.vgm_ids = {
        set_info['name']: set_info['id']
        for machine in all_info
        for set_info in machine
        if set_info['swl_name'] == 'vgmplay'
    }
    xbmc.log(f"UMSA gui: {ctx.software.vgms}", xbmc.LOGDEBUG)

    # Auto-play a video first; the intro VGM is only the fallback.
    can_start_media = (
        not ctx.services.player.isPlayingAudio()
        and not ctx.services.emulation.playvgm
    )
    video_selected = False
    if ctx.settings.playvideo and can_start_media and not ctx.software.already_playing:
        video = []
        for j in ctx.software.info:
            for i in j:
                if 'video_art' in i:
                    video.append(
                        {'label': f"{i['gamename']} ({i['swl_name']})",
                         'art': i['video_art'],
                         'set_info': i,
                         }
                        )
        if video:
            video_rand = choice(video)
            video_selected = True
            # only the chosen video is resolved; a copying cache mode serves it
            # from the cache or copies it in a thread instead
            if _video_is_copied(ctx.services.archive_cache, video_rand['art']):
                video_file = _cached_video(ctx, video_rand['art'], video_rand['set_info'])
                if not video_file:
                    _copy_video_later(ctx, software_id, video_rand)
            else:
                video_file = resolve_artwork_path(
                    video_rand['art'], video_rand['set_info'],
                    ctx.settings.artwork_source_roots(),
                    archive_cache=ctx.services.archive_cache)
            if video_file and (not ctx.services.player.isPlayingVideo()
                               or video_file != ctx.services.player.getPlayingFile()):
                list_item = xbmcgui.ListItem(video_rand['label'])
                ctx.services.player.play(
                    video_file,
                    listitem=list_item,
                    windowed=True
                )
                ctx.software.already_playing = False

    intro_duration = ctx.settings.vgm_intro_duration
    if (can_start_media and not video_selected
            and not ctx.services.player.isPlayingVideo()
            and ctx.software.vgms and intro_duration > 0):
        play_vgm = choice(tuple(ctx.software.vgms))
        xbmc.log(f'UMSA gui: play intro vgm {play_vgm}')
        # Emulation refuses the start while an earlier playback still ends
        if ctx.services.emulation.play_vgm(play_vgm, intro_duration, intro=True):
            ctx.services.dialog.notification(tr(S.VGM_INTRO), tr(S.VGM_PLAYING, play_vgm),
                xbmcgui.NOTIFICATION_INFO, 3000, False)

    artwork_presenter.show_artwork(ctx.artwork)
    # the main menu counts the media of the artwork list
    if text_shown:
        menu.build_main_menu(ctx.menu)

    if ctx.software.vidman == (0, 0) and not ctx.software.media_other:
        ctx.view.getControl(MEDIA_LABEL).setVisible(False)
    else:
        ctx.view.getControl(MEDIA_LABEL).setVisible(True)
    is_compilation = ctx.services.ggdb.games.check_compilation(ctx.history.last[ctx.history.lastptr])
    if is_compilation == 2 or is_compilation == 1:  # on a compilation
        ctx.view.getControl(COMPILATION_LABEL).setVisible(True)
    else:
        ctx.view.getControl(COMPILATION_LABEL).setVisible(False)

    xbmc.log("UMSA gui: select_software: set number of machines")
    # number of machines next to the "more" marker, from 6 machines on
    if no_machines >= 6:
        ctx.view.getControl(MACHINE_COUNT).setLabel(str(no_machines))
    else:
        ctx.view.getControl(MACHINE_COUNT).setLabel('')

    time2 = time.time()
    xbmc.log("UMSA gui: select_software: complete  %0.3f ms" % ((time2 - time1) * 1000.0))
    return True


def _video_is_copied(cache, art):
    """Return whether the cache mode copies the video row before it plays.

    Modes *always* and *videos* copy every video. Mode *archives* copies only
    archive members: a single file plays from its path at once, as in mode
    *needed*.
    """

    if art is None or not copies_media(cache, art):
        return False
    return bool(art.get('archive_member')) or cache.mode != MEDIA_CACHE_ARCHIVES


def _cached_video(ctx, art, set_info):
    """Return the cached local copy of a video row, ``''`` if there is none."""

    roots = ctx.settings.artwork_source_roots()
    cache = ctx.services.archive_cache
    location = archive_location(art, roots)
    if location is not None:
        return cache.cached(location[0], location[1]) or ''
    path = resolve_artwork_path(art, set_info, roots)
    return (cache.cached(path) if path else '') or ''


def _copy_video_later(ctx, software_id, video):
    """Copy the automatic video in a thread and request its start afterwards.

    The Kodi callback that selects the software never waits for the copy.
    """

    args = (ctx, ctx.software.video_generation, software_id, video,
            ctx.settings.artwork_source_roots(), ctx.services.archive_cache)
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
    if not path:
        xbmc.log(f"UMSA gui: video copy gave no file for set {set_info.get('name')}", xbmc.LOGDEBUG)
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
            or not ctx.settings.playvideo
            or ctx.software.already_playing
            or player.isPlayingVideo() or player.isPlayingAudio()
            or ctx.services.emulation.playvgm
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
        ctx.history.lastptr -= 1
        select_software(ctx, ctx.history.last[ctx.history.lastptr])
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
            ctx.history.lastptr += 1
            select_software(ctx, ctx.history.last[ctx.history.lastptr])


def open_software(ctx, software_id):
    """Select software requested by the screensaver, keeping history."""

    xbmc.log(f"UMSA gui: open software from handoff: id = {software_id}")
    remember_and_select(ctx, software_id)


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


def remember_and_select(ctx, software_id, set_id=None):
    """Insert a display event, select it, and persist only on success.

    A failed display (empty `select_software`) must not leave a phantom
    entry: the in-memory insert is rolled back and nothing is persisted.

    ``set_id`` (search result) selects that set. A software that is shown
    already is reloaded only for another set; the history stays as it is.
    """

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
        if (ctx.history.lastptr + 1 < len(ctx.history.last)
                and str(ctx.history.last[ctx.history.lastptr + 1]) == str(software_id)):
            ctx.history.lastptr += 1
            if not _select(ctx, ctx.history.last[ctx.history.lastptr], set_id):
                ctx.history.lastptr -= 1
                return False
            return True

    ctx.history.lastptr += 1
    ctx.history.last.insert(ctx.history.lastptr, software_id)
    if not _select(ctx, software_id, set_id):
        del ctx.history.last[ctx.history.lastptr]
        ctx.history.lastptr -= 1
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
    random software), up/down show the next artwork, the context key opens
    the main menu.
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

    Left/right select another machine, up/down show the next machine
    artwork, the context key opens the main menu at the driver (MAME) or
    software list entry.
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
    up/down show the next set artwork, the context key opens the main menu
    at the machine entry.
    """

    ctx.listing.main_focus = SET_LIST
    if action_id in ACTION_MOVEMENT_LEFT + ACTION_MOVEMENT_RIGHT:
        pos_m = ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedPosition()
        pos_s = ctx.view.getControl(SET_LIST).getSelectedPosition()
        ctx.software.actset = ctx.software.info[pos_m][pos_s]
        ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedItem().setArt(
            {'icon': artwork_presenter.get_machine_pic(ctx.artwork, ctx.software.actset)})
        artwork_presenter.show_artwork(ctx.artwork, 'set')
    elif action_id in ACTION_MOVEMENT_DOWN + ACTION_MOVEMENT_UP:
        artwork_presenter.show_artwork(ctx.artwork, 'set')
    elif action_id in ACTION_CONTEXT:
        _open_main_menu(ctx, M_MACHINE)
