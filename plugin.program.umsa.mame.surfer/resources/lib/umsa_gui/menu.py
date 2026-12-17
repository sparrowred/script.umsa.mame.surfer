"""Main menu and list-mode submenu of the UMSA frontend.

Builds both menus from the current selection state and handles the keys on
the main menu: each entry opens its list or dialog, the context key its
shortcut.
"""

import traceback
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core.dat_parser import find_recommended
from umsa_core_kodi import open_core_settings

from . import (
    emulator_setup,
    error_notify,
    filter_ui,
    media_list,
    music_client,
    scan_orchestrator,
    screensaver_vgm,
    status_overview,
)
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    ACTION_ENTER,
    ACTION_MOVEMENT_LEFT,
    ACTION_MOVEMENT_RIGHT,
    FILTER_CATEGORY_LIST,
    LISTMODE_MENU,
    M_ALL,
    M_ASETTINGS,
    M_CAT,
    M_EXIT,
    M_FAVORITES,
    M_FILTER,
    M_FULLSCREEN,
    M_HELP,
    M_LSSAVER,
    M_MACHINE,
    M_MAKER,
    M_MEDIA,
    M_PLAY_MUSIC,
    M_PLAYERS,
    M_PLAYSTAT,
    M_REC,
    M_SEARCH,
    M_SEARCH_NEW,
    M_SERIES,
    M_SOURCE,
    M_SSAVER,
    M_STATUS_OVERVIEW,
    M_SWL,
    M_UPD,
    M_YEAR,
    MAIN_MENU,
    SERIES_LABEL,
    SUBMENU_ORDER,
)
from .music_control import next_current_music, stop_current_music
from .strings import tr
from .swl_labels import swl_label


@dataclass
class MenuCtx:
    """What the menus read (selection, history, search, filter name) and open.

    Attributes:
        filter_ui: Context of the filter dialog.
        gamelist: Context of the game list the list entries open.
        scan: Context of the database update and the scans.
        screensaver: Context of the screensaver and VGM workflows.
        media: Context of the media list (YouTube shortcut).
        status_overview: Context of the whole-library dashboard.
        emulator: Context of the emulator dialog (context key on *Machine*).
        exit: Window callback that closes the add-on.
        read_settings: Window callback that reads the settings again and
            hands them to the running services.
    """

    view: object = None
    services: object = None
    settings: object = None
    software: object = None
    history: object = None
    listing: object = None
    filters: object = None
    filter_ui: object = None
    gamelist: object = None
    scan: object = None
    screensaver: object = None
    media: object = None
    status_overview: object = None
    emulator: object = None
    exit: object = None
    read_settings: object = None


# context key on an entry -> the list it shows instead
SHORTCUT_LISTS = {M_EXIT: M_PLAYSTAT}
# entries whose context key shows their list in the list-mode submenu
SUBMENU_ENTRIES = (M_ALL, M_SOURCE, M_SWL, M_SERIES)


def _menu_item(label, entry):
    """Return a menu entry; ``entry`` (the ``M_*`` id as text) goes to label2.

    Offscreen: it is shown only through ``addItems``, so setting it up needs
    no GUI lock.
    """

    return xbmcgui.ListItem(label, entry, offscreen=True)


def build_sublist_menu(ctx, select):
    """Build the sublist menu for the listmode."""

    if select in SUBMENU_ORDER:
        position = SUBMENU_ORDER[select]
    else:
        position = 0
        xbmc.log(f"UMSA gui: build_sublist_menu: select unknown: {select}")

    list_items = []
    list_items.append(_menu_item(tr(S.MENU_SHOW_ALL), str(M_ALL)))

    last_val = ctx.history.last[ctx.history.lastptr] if ctx.history.last else None
    xbmc.log(f"UMSA gui: build_sublist_menu: last={ctx.history.last}, lastptr={ctx.history.lastptr}, "
             f"last_val={last_val}")
    series = ctx.services.ggdb.games.check_series(last_val) if last_val is not None else 0
    xbmc.log(f"UMSA gui: build_sublist_menu: series={series}")
    if series:
        list_items.append(_menu_item(tr(S.MENU_SERIES, series), str(M_SERIES)))
    else:
        position = position - 1

    list_items.append(_menu_item(tr(S.MENU_MAKER), str(M_MAKER)))
    list_items.append(_menu_item(tr(S.MENU_CATEGORY), str(M_CAT)))

    if any(find_recommended(set_dats) for set_dats in ctx.software.all_dat.values()):
        list_items.append(_menu_item(tr(S.RECOMMENDED), str(M_REC)))
    else:
        position = position - 1

    list_items.append(_menu_item(tr(S.MENU_YEAR), str(M_YEAR)))
    list_items.append(_menu_item(tr(S.MENU_PLAYERS), str(M_PLAYERS)))

    if ctx.software.actset['swl_name'] == 'mame':
        count_source = ctx.services.ggdb.games.count_source(ctx.software.actset['source'])
        if count_source > 1:
            list_items.append(_menu_item(
                tr(S.MENU_SOURCE, ctx.software.actset['source'][:-4], count_source),
                str(M_SOURCE)))
        else:
            xbmc.log(f"UMSA gui: build_sublist_menu: only 1 source: {ctx.software.actset['source']}")
    else:
        list_items.append(_menu_item(
            swl_label(ctx.software.actset, with_system=True), str(M_SWL)))

    list_items.append(_menu_item(tr(S.MENU_FAVORITES), str(M_FAVORITES)))
    list_items.append(_menu_item(tr(S.MENU_SAVER_SESSION), str(M_LSSAVER)))
    list_items.append(_menu_item(tr(S.MENU_PLAY_STATUS), str(M_PLAYSTAT)))

    ctx.view.getControl(LISTMODE_MENU).reset()
    ctx.view.getControl(LISTMODE_MENU).addItems(list_items)
    ctx.view.getControl(LISTMODE_MENU).selectItem(position)


def build_main_menu(ctx, select=None):
    """Show the context menu."""

    position = 0
    list_items = []
    series = ctx.services.ggdb.games.check_series(ctx.history.last[ctx.history.lastptr])
    if series:
        ctx.view.getControl(SERIES_LABEL).setVisible(True)
    else:
        ctx.view.getControl(SERIES_LABEL).setVisible(False)
    if select == M_SOURCE:
        list_items.append(_menu_item(tr(S.MENU_SHOW_SOURCE), str(M_SOURCE)))
    elif select == M_SWL:
        list_items.append(_menu_item(tr(S.MENU_SHOW_SWL), str(M_SWL)))
    elif series:
        list_items.append(_menu_item(tr(S.MENU_SERIES, series), str(M_SERIES)))
    else:
        list_items.append(_menu_item(tr(S.MENU_SHOW_ALL), str(M_ALL)))
    if select == M_MACHINE:
        position = 2
    list_items.append(_menu_item(tr(S.MENU_MEDIA), str(M_MEDIA)))
    count_machines = 0
    if ctx.software.actset['swl_name'] != 'mame':
        count_machines = ctx.services.ggdb.games.count_machines_for_swl(ctx.software.actset['swl_name'])
    if count_machines > 1:
        list_items.append(
            _menu_item(tr(S.MENU_EMULATOR_COUNT, count_machines), str(M_MACHINE)))
    else:
        list_items.append(_menu_item(tr(S.MENU_EMULATOR), str(M_MACHINE)))
    if ctx.listing.searchold:
        list_items.append(_menu_item(
            tr(S.MENU_SEARCH_TERM, ctx.listing.searchold), str(M_SEARCH_NEW)))
    else:
        list_items.append(_menu_item(tr(S.SEARCH), str(M_SEARCH_NEW)))
    if ctx.services.ggdb.gamelist.use_filter:
        list_items.append(_menu_item(
            tr(S.MENU_FILTER_NAME, ctx.filters.act_filter), str(M_FILTER)))
    else:
        list_items.append(_menu_item(tr(S.MENU_FILTER_OFF), str(M_FILTER)))
    list_items.append(_menu_item(tr(S.SCREENSAVER), str(M_SSAVER)))
    list_items.append(_menu_item(
        tr(S.MENU_STATUS_OVERVIEW), str(M_STATUS_OVERVIEW)))
    if _video_is_playing(ctx):
        list_items.append(_menu_item(tr(S.MENU_FULLSCREEN), str(M_FULLSCREEN)))
    if _music_is_playing(ctx) or _music_available(ctx):
        list_items.append(_menu_item(tr(S.MENU_PLAY_MUSIC), str(M_PLAY_MUSIC)))
    list_items.append(_menu_item(tr(S.MENU_UPDATE), str(M_UPD)))
    list_items.append(_menu_item(tr(S.MENU_SETTINGS), str(M_ASETTINGS)))
    list_items.append(_menu_item(tr(S.MENU_HELP), str(M_HELP)))
    list_items.append(_menu_item(tr(S.MENU_EXIT), str(M_EXIT)))
    ctx.view.getControl(MAIN_MENU).reset()
    ctx.view.getControl(MAIN_MENU).addItems(list_items)
    ctx.view.getControl(MAIN_MENU).selectItem(position)


def on_main_menu_action(ctx, action_id):
    """Handle a key on the main menu.

    Left closes the menu, right/OK opens the selected entry, the context key
    runs the shortcut of the entry.
    """

    if action_id in ACTION_MOVEMENT_LEFT:
        _close(ctx)
    elif action_id in ACTION_MOVEMENT_RIGHT + ACTION_ENTER:
        _open_entry(ctx, _selected_entry(ctx))
    elif action_id in ACTION_CONTEXT:
        _entry_shortcut(ctx, _selected_entry(ctx))


# (heading, lines) of the help text, as string ids
HELP_SECTIONS = (
    (S.HELP_HEAD_GENERAL, (S.HELP_ARROWS, S.HELP_SELECT, S.HELP_CONTEXT, S.HELP_BACK,
                           S.HELP_JUMP)),
    (S.HELP_HEAD_MUSIC, (S.HELP_MUSIC_FAVORITE, S.HELP_MUSIC_NEXT, S.HELP_MUSIC_FAST_FORWARD,
                         S.HELP_MUSIC_STOP, S.HELP_MUSIC_VOLUME, S.HELP_MUSIC_MENU,
                         S.HELP_MUSIC_AFTER_EXIT)),
    (S.HELP_HEAD_MEDIA, (S.HELP_MEDIA_HEADINGS, S.HELP_MEDIA_HEADINGS_CONTEXT, S.HELP_MEDIA_SETS,
                         S.HELP_MEDIA_FILES, S.HELP_MEDIA_LISTS, S.HELP_MEDIA_ARTWORK)),
    (S.HELP_HEAD_SCREENSAVER, (S.HELP_SAVER_MUSIC, S.HELP_SAVER_START, S.HELP_SAVER_RIGHT,
                               S.HELP_SAVER_CONTEXT, S.HELP_SAVER_END)),
)


def help_text():
    """Return the description of the controls with Kodi markup."""

    blocks = []
    for heading, lines in HELP_SECTIONS:
        blocks.append("[CR]".join([f"[B]{tr(heading)}[/B]"] + [f"- {tr(line)}" for line in lines]))
    blocks.append(f"[I]{tr(S.HELP_NOTE)}[/I]")
    return "[CR][CR]".join(blocks)


def show_help(ctx):
    """Show the description of the controls in a text box."""

    ctx.services.dialog.textviewer(tr(S.HELP_TITLE), help_text())


def _selected_entry(ctx):
    return int(ctx.view.getControl(MAIN_MENU).getSelectedItem().getLabel2())


def _video_is_playing(ctx):
    player = ctx.services.player
    return player is not None and player.isPlayingVideo()


def _music_is_playing(ctx):
    return music_client.active()


def _music_available(ctx):
    return music_client.any_kind_playable(ctx.settings)


def _close(ctx):
    ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))


def _open_entry(ctx, entry):
    """Open the list or the dialog of a main menu entry."""

    xbmc.log(f"UMSA gui: main menu: entry = {entry}")
    if entry == M_STATUS_OVERVIEW:
        _close(ctx)
        status_overview.show(ctx.status_overview)
        return
    if entry == M_FULLSCREEN:
        _close(ctx)
        if _video_is_playing(ctx):
            xbmc.executebuiltin('ActivateWindow(fullscreenvideo)')
        return
    if entry == M_PLAY_MUSIC:
        _close(ctx)
        _play_music(ctx)
        return
    if entry == M_HELP:
        _close(ctx)
        show_help(ctx)
        return
    if entry == M_FILTER:
        ctx.view.setFocus(ctx.view.getControl(FILTER_CATEGORY_LIST))
        # show the lists of the selected category right away
        filter_ui.show_category_content(ctx.filter_ui, force=True)
        filter_ui.update_filter_status(ctx.filter_ui)
        return
    if entry == M_EXIT:
        ctx.exit()
        return
    # close the menu; 'loading...' shows in LABEL_STATUS until a list pops up
    _close(ctx)
    if entry == M_UPD:
        scan_orchestrator.choose_update(ctx.scan)
    elif entry == M_SSAVER:
        if screensaver_vgm.choose_screensaver(ctx.screensaver):
            gamelist_workflows.update_gamelist(ctx.gamelist, M_LSSAVER)
    elif entry == M_ASETTINGS:
        open_settings(ctx)
    else:
        gamelist_workflows.update_gamelist(ctx.gamelist, entry)


def _music_choices(ctx):
    """Return the ``(string id, key)`` choices of the "Play music" dialog.

    While music plays: next title, favourite (the service saves it only for
    a title of the playlist), stop and a new choice.
    """

    if not _music_is_playing(ctx):
        return []
    return [(S.MUSIC_NEXT, 'next'), (S.MUSIC_FAVORITE_TOGGLE, 'favorite'),
            (S.MUSIC_STOP, 'stop'), (S.MUSIC_SELECT_NEW, 'new')]


def _play_music(ctx):
    """Run the main menu entry "Play music": control the running music or choose new."""

    choices = _music_choices(ctx)
    replace_current = False
    if choices:
        selected = ctx.services.dialog.select(
            tr(S.MENU_PLAY_MUSIC), [tr(string_id) for string_id, _key in choices])
        if selected < 0:
            return
        key = choices[selected][1]
        if key == 'favorite':
            music_client.toggle_current_favorite()
            return
        if key in ('next', 'stop'):
            _control_music(ctx, key)
            return
        replace_current = True
    try:
        screensaver_vgm.choose_playlist_music(
            ctx.screensaver, replace_current=replace_current)
    except Exception as error:  # noqa: BLE001 - reported for this user action
        xbmc.log(f"UMSA gui: could not start music: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)


def _control_music(ctx, key):
    """Skip or stop the music that plays; report a failure."""

    try:
        if key == 'next':
            next_current_music()
        else:
            stop_current_music()
    except Exception as error:  # noqa: BLE001 - reported for this user action
        xbmc.log(f"UMSA gui: could not {key} music: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(
            ctx.services.dialog,
            S.MUSIC_STOP_FAILED if key == 'stop' else S.VGM_FAILED, error=error)


def _entry_shortcut(ctx, entry):
    """Run the context-key shortcut of a main menu entry."""

    if entry in SUBMENU_ENTRIES:
        gamelist_workflows.update_gamelist(ctx.gamelist, entry)
        ctx.view.setFocus(ctx.view.getControl(LISTMODE_MENU))
    elif entry == M_FILTER:
        toggle_filter(ctx)
    elif entry == M_UPD:
        _close(ctx)
        scan_orchestrator.update_database(ctx.scan)
    elif entry in SHORTCUT_LISTS:
        gamelist_workflows.update_gamelist(ctx.gamelist, SHORTCUT_LISTS[entry])
    elif entry == M_MACHINE:
        emulator_setup.manage_emulators(ctx.emulator)
    elif entry == M_SEARCH_NEW:
        if ctx.listing.searchold:
            gamelist_workflows.update_gamelist(ctx.gamelist, M_SEARCH)
    elif entry == M_MEDIA:
        if media_list.play_random_youtube(ctx.media):
            _close(ctx)
    elif entry == M_SSAVER:
        _close(ctx)
        screensaver_vgm.start_random_screensaver(ctx.screensaver)
    elif entry == M_ASETTINGS:
        _close(ctx)
        screensaver_vgm.open_screensaver_settings(ctx.screensaver)


def toggle_filter(ctx):
    """Switch the filter of the lists on or off; the filter entry shows the state."""

    gamelist = ctx.services.ggdb.gamelist
    if gamelist.use_filter:
        gamelist.set_filter_enabled(False)
        label = tr(S.MENU_FILTER_OFF)
    else:
        gamelist.set_filter_enabled(True)
        label = tr(S.MENU_FILTER_NAME, ctx.filters.act_filter)
    ctx.view.getControl(MAIN_MENU).getSelectedItem().setLabel(label)


def open_settings(ctx):
    """Open the UMSA (Core) settings and take over the changes."""

    try:
        open_core_settings()
        ctx.read_settings()
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: settings could not be read: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.SETTINGS_FAILED, error=error)
