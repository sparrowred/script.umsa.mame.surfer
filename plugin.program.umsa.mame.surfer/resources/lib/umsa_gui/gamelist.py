"""Gamelist construction, presentation and navigation.

``update_gamelist`` dispatches to the strategies in ``gamelist_strategies`` and
``popup_gamelist`` fills the game list control. The activation of a gamelist
entry lives in ``gamelist_actions``.
"""

import threading
import time
from dataclasses import dataclass
from functools import partial

import xbmc
import xbmcgui
from gamelist_strategies import EARLY_RETURN, GAMELIST_STRATEGIES, favorite_rows
from umsa_core.gamelist_filter import PAGE_SIZE, list_page

from . import media_list, menu, snap_aspect, software_selector
from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    ACTION_ENTER,
    ACTION_LIST_SCROLL,
    ACTION_MOVEMENT_LEFT,
    ACTION_MOVEMENT_RIGHT,
    GAME_LIST,
    GAME_LIST_IMAGE_BOX,
    GAME_LIST_IMAGE_FIXED,
    GAME_LIST_LABEL,
    GAME_LIST_OPTIONS,
    GAME_LIST_SORT,
    GAMELIST_SETTLE_DELAY,
    KIND_MACHINES,
    KIND_SELECT,
    KIND_SOFTWARE,
    LABEL_STATUS,
    LISTMODE_MENU,
    M_CAT,
    M_COMPANY,
    M_FAVORITES,
    M_LSSAVER,
    M_MACHINE,
    M_MEDIA,
    M_PLAYERS,
    M_PLAYSTAT,
    M_REC,
    M_SEARCH,
    M_SEARCH_NEW,
    M_SERIES,
    M_SOURCE,
    M_SWL,
    M_YEAR,
    OPTION_NEW_SEARCH,
    OPTIONS_YEAR_SPAN,
    SOFTWARE_BUTTON,
)
from .strings import tr

# lists the active filter never applies to: no filter switch in GAME_LIST_SORT
UNFILTERED_LISTS = (
    M_SOURCE, M_MACHINE, M_SERIES, M_REC, M_FAVORITES, M_LSSAVER, M_PLAYSTAT)

# "Select ..." lists shown page by page, by menu code
PAGED_SELECT_LISTS = (M_COMPANY, M_SOURCE, M_SWL, M_CAT)

# text of the GAME_LIST_OPTIONS entries, by option key; other keys show as is
OPTION_LABELS = {
    OPTION_NEW_SEARCH: S.OPTION_NEW_SEARCH,
    'name': S.OPTION_NAME,
    'year': S.OPTION_YEAR,
    'publisher': S.OPTION_PUBLISHER,
    'time_played': S.OPTION_TIME_PLAYED,
    'last_played': S.OPTION_LAST_PLAYED,
    'play_count': S.OPTION_PLAY_COUNT,
    'fav_name': S.OPTION_NAME,
    'fav_year': S.OPTION_YEAR,
    'fav_publisher': S.OPTION_PUBLISHER,
    'fav_swl': S.OPTION_SWL,
    'fav_last_played': S.OPTION_LAST_PLAYED,
    'all swls': S.OPTION_ALL_SWLS,
    'get connected swls': S.OPTION_CONNECTED_SWLS,
}

# lists that hold no software entries, by menu code
LIST_KINDS = {
    M_MACHINE: KIND_MACHINES,
}


def option_label(key):
    """Return the text shown for the option ``key``."""

    if key in OPTIONS_YEAR_SPAN:
        return tr(S.OPTION_YEAR_SPAN, OPTIONS_YEAR_SPAN[key])
    string_id = OPTION_LABELS.get(key)
    return tr(string_id) if string_id else key


def ask_search_term():
    """Ask for a search term; None when the keyboard was cancelled."""

    keyboard = xbmc.Keyboard('', tr(S.SEARCH_FOR), 0)
    keyboard.doModal()
    if not keyboard.isConfirmed():
        return None
    return keyboard.getText()


def _label_list(value):
    """Return ``[str(value)]``; ``[]`` for ``None`` or ``''`` (the setters reject ``None``)."""

    return [] if value is None or value == '' else [str(value)]


def list_items(rows):
    """Game-list entries for ``rows`` (``name``, ``id``, optional ``year``/``company``).

    label2 carries the id the click and move handlers dispatch on. A row
    with ``set_id`` (search results) carries it as the list item property
    ``set_id``: the set a click selects; a row with ``text`` (machine list)
    carries the text of the status area as the property ``text``.
    """

    items = []
    for row in rows:
        if not row:
            xbmc.log(f"UMSA gui: list_items: broken row: {row}", xbmc.LOGERROR)
            continue
        item = xbmcgui.ListItem(row['name'], str(row['id']), offscreen=True)
        if 'year' in row:
            # the skin shows year and company as ListItem.Writer / ListItem.Studio
            tag = item.getVideoInfoTag()
            tag.setWriters(_label_list(row['year']))
            tag.setStudios(_label_list(row['company']))
        if row.get('set_id') is not None:
            # the set a click selects (search results)
            item.setProperty('set_id', str(row['set_id']))
        if row.get('text'):
            item.setProperty('text', row['text'])
        items.append(item)
    return items


def show_play_status(ctx, key):
    """Refill the game list with the first page of the play status ordered by ``key``."""

    rows, _pos = ctx.services.ggdb.software.get_last_played(key)
    ctx.listing.paged_rows = rows
    ctx.listing.page_start = 0
    slist, pos = list_page(rows, 0)
    control = ctx.view.getControl(GAME_LIST)
    control.reset()
    control.addItems(list_items(slist))
    control.selectItem(pos)
    ctx.view.setFocus(control)


def turn_page(ctx, direction):
    """Show the ``'prev'`` or ``'next'`` page of the paged list.

    As in the software lists, neighbouring pages share one row, and the
    selection is on it.
    """

    step = PAGE_SIZE - 1
    ctx.listing.page_start += step if direction == 'next' else -step
    slist, pos = list_page(ctx.listing.paged_rows, ctx.listing.page_start)
    if direction == 'prev':
        pos = len(slist) - 2  # the shared row, before the Next entry
    control = ctx.view.getControl(GAME_LIST)
    control.reset()
    control.addItems(list_items(slist))
    control.selectItem(pos)
    ctx.view.setFocus(control)


def show_favorites(ctx, order):
    """Refill the game list with the favourites sorted by ``order`` and keep the order."""

    ctx.listing.favorites_order = order
    rows = favorite_rows(ctx.services.ggdb.software.get_favorites(order), order)
    control = ctx.view.getControl(GAME_LIST)
    control.reset()
    control.addItems(list_items(rows))
    ctx.view.setFocus(control)


@dataclass
class GamelistUiCtx:
    """Game list control, its state and what a list entry needs.

    Attributes:
        settle: Deferred reload of the selected entry (``GamelistSettle``).
        menu: Context of the main menu, which the game list calls.
        media: Context of the media list, which the game list calls.
        selector: Context of the software selector, which the game list calls.
    """

    view: object = None
    services: object = None
    listing: object = None
    software: object = None
    history: object = None
    settings: object = None
    settle: object = None
    menu: object = None
    media: object = None
    selector: object = None


@dataclass
class GamelistCtx:
    """What a gamelist strategy (``gamelist_strategies``) works with.

    ``year_span`` is the ± span of the year list, ``favorites_order`` the
    sort order of the favourites list.
    """

    db: object = None
    actset: object = None
    last: object = None
    lastptr: int = 0
    searchold: object = None
    year_span: int = 0
    favorites_order: object = None
    popup_gamelist: object = None
    show_rec: object = None


class GamelistSettle:
    """Deferred reload of the gamelist entry once the list stopped moving.

    While a key is held (or the analog trigger scrolls) the ``onAction``
    callbacks queue up behind the synchronous artwork lookups, and the entry
    the list finally stops on may never be shown. Every movement restarts a
    timer; when it fires, ``Action(noop)`` is sent to the window, and its
    ``onAction`` handler reloads the selected entry on the script thread.

    The timer thread only calls ``executebuiltin``: the database connection
    and the controls stay on the script thread. The builtin names the
    window (``window_id``, set by ``onInit``): without it Kodi sends the
    action to the topmost window, which may be a dialog.
    """

    def __init__(self, delay=GAMELIST_SETTLE_DELAY, window_id=None):
        self.delay = delay
        self.window_id = window_id
        self._timer = None
        self._lock = threading.Lock()

    def schedule(self):
        """(Re)start the timer."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.delay, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def cancel(self):
        """Stop a pending timer."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def _fire(self):
        with self._lock:
            self._timer = None
        if self.window_id is None:
            xbmc.executebuiltin('Action(noop)')
        else:
            xbmc.executebuiltin(f'Action(noop,{self.window_id})')


def _empty_list(ctx):
    """Empty the game list; it shows the list of no menu code until it is filled."""

    ctx.listing.listmode_shown = None
    ctx.view.getControl(GAME_LIST).reset()


def update_gamelist(ctx, item, focus=True, year_span=None):
    """Fill the game list for the menu code ``item``.

    ``focus=False`` is the preview of the list-mode submenu: the list is
    filled while the focus stays in the submenu, a single hit is listed
    instead of selected, an empty result gives no notification, and the
    submenu is not rebuilt.

    An empty result shows the empty list with its heading, options and filter
    switch and leaves the focus alone.

    ``year_span`` sets the ± span of the year list; without it the span is
    kept only while the year list stays shown.
    """

    if year_span is not None:
        ctx.listing.year_span = year_span
    elif item != M_YEAR or ctx.listing.listmode_shown != M_YEAR:
        ctx.listing.year_span = 0

    results, pos, gl_label, gl_options = [], 0, '', ()

    # a new search (or a repeated one without a term) asks first: a cancelled
    # keyboard leaves the shown list alone. The new term replaces the stored
    # one (and the shown list) only when it fills a list: more than one row or
    # one series row.
    new_term = None
    if item == M_SEARCH_NEW or (item == M_SEARCH and not ctx.listing.searchold):
        new_term = ask_search_term() if focus else None
        if new_term is None:
            return
        item = M_SEARCH

    xbmc.log(f"UMSA gui: update_gamelist: item = {item}")
    if new_term is None:
        _empty_list(ctx)

    if item == M_MEDIA:
        media_list.choose_media(ctx.media)
        return

    if new_term is None:
        ctx.view.getControl(GAME_LIST_LABEL).setLabel(tr(S.LOADING))
    ctx.view.getControl(LABEL_STATUS).setLabel(tr(S.LOADING))
    time1 = time.time()

    strategy = GAMELIST_STRATEGIES.get(item)
    if strategy is not None:
        gl_ctx = GamelistCtx(
            db=ctx.services.ggdb,
            actset=ctx.software.actset,
            last=ctx.history.last,
            lastptr=ctx.history.lastptr,
            searchold=new_term if new_term is not None else ctx.listing.searchold,
            year_span=ctx.listing.year_span,
            favorites_order=ctx.listing.favorites_order,
            popup_gamelist=(partial(popup_gamelist, ctx) if focus
                            else partial(popup_gamelist, ctx, focus=False)),
            show_rec=(partial(media_list.show_rec, ctx.media) if focus
                      else partial(media_list.show_rec, ctx.media, focus=False)),
        )
        outcome = strategy(gl_ctx)
        if outcome is EARLY_RETURN:
            # Ensure the submenu is populated for strategies that open a gamelist
            # (Series, Recommended) so that left navigation from the gamelist works.
            if focus:
                menu.build_sublist_menu(ctx.menu, item)
            ctx.listing.listmode_shown = item
            ctx.view.getControl(LABEL_STATUS).setLabel('')
            return
        results, pos, gl_label, gl_options = outcome

    # a new search term without results leaves the shown list and the stored
    # term alone; a stored term is never forgotten
    if focus and not results:
        ctx.services.dialog.notification(tr(S.SEARCH), tr(S.SEARCH_NOTHING),
            xbmcgui.NOTIFICATION_ERROR, 3000, False)
        if new_term is not None:
            ctx.view.getControl(LABEL_STATUS).setLabel('')
            return

    # one software result = select (a new search term with one hit leaves the
    # shown list and the stored term alone); a single series row
    # (``series::<id>``) is no software: it fills a list
    if (focus and len(results) == 1 and item != M_MACHINE
            and '::' not in str(results[0]['id'])):
        ctx.services.dialog.notification(tr(S.SEARCH), tr(S.SEARCH_ONE_HIT),
            xbmcgui.NOTIFICATION_INFO, 2000, False)
        if results[0].get('set_id') is not None:
            software_selector.remember_and_select(
                ctx.selector, results[0]['id'], set_id=results[0]['set_id'])
        else:
            software_selector.remember_and_select(ctx.selector, results[0]['id'])
        ctx.view.setFocus(ctx.view.getControl(SOFTWARE_BUTTON))
        return

    # the new term fills the list: it is the stored term now
    if new_term is not None:
        ctx.listing.searchold = new_term
        _empty_list(ctx)

    if item in UNFILTERED_LISTS:
        use_filter = None
    elif ctx.services.ggdb.gamelist.use_filter:
        use_filter = [tr(S.LIST_FILTER_ON), tr(S.LIST_FILTER_OFF)]
    else:
        use_filter = [tr(S.LIST_FILTER_OFF), tr(S.LIST_FILTER_ON)]

    time2 = time.time()
    ctx.view.getControl(LABEL_STATUS).setLabel(
        tr(S.QUERY_TOOK, f'{(time2-time1)*1000:.0f}') if results else ''
    )

    popup_gamelist(ctx,
        results, gl_label, pos=pos, sort=use_filter, options=gl_options,
        kind=LIST_KINDS.get(item, KIND_SOFTWARE), focus=focus and bool(results),
        paged=item == M_PLAYSTAT)
    ctx.listing.listmode_shown = item
    if focus and results:
        menu.build_sublist_menu(ctx.menu, item)

    time3 = time.time()
    xbmc.log(f'UMSA gui: update_gamelist: popup in gui: {(time3-time2)*1000:.0f}ms')
    xbmc.log(f'UMSA gui: update_gamelist: time overall: {(time3-time1)*1000:.0f}ms')


def popup_gamelist(ctx, gamelist, label, pos=0, sort=None, options=None,  # noqa: PLR0913 - many options
                   kind=KIND_SOFTWARE, select_what=None, focus=True, paged=False):
    """Pop up gamelist.

    ``kind`` tells the click and move handlers what the list holds
    (``KIND_*``); ``select_what`` is the menu code of a ``KIND_SELECT`` list.
    ``options`` are option keys: the entries carry them in label2.
    ``focus=False`` fills the list without moving the focus into it.
    ``paged=True`` shows the first page of ``gamelist`` and keeps all rows for
    ``turn_page``; ``pos`` is ignored then.
    """

    # the list no longer shows a submenu entry (update_gamelist sets it again)
    ctx.listing.listmode_shown = None
    ctx.listing.gamelist_kind = kind
    ctx.listing.gamelist_select = select_what
    ctx.listing.paged_rows = gamelist if paged else None
    ctx.listing.page_start = 0
    if paged:
        gamelist, pos = list_page(gamelist, 0)

    entries = list_items(gamelist)

    ctx.view.getControl(GAME_LIST_LABEL).setLabel(label)
    ctx.view.getControl(GAME_LIST_OPTIONS).reset()
    if options:
        ctx.view.getControl(GAME_LIST_OPTIONS).addItems(
            [xbmcgui.ListItem(option_label(option), option, offscreen=True)
             for option in options])
    ctx.view.getControl(GAME_LIST_SORT).reset()
    if sort:
        ctx.view.getControl(GAME_LIST_SORT).addItems(sort)
    ctx.view.getControl(GAME_LIST).reset()
    ctx.view.getControl(GAME_LIST).addItems(entries)
    ctx.view.getControl(GAME_LIST).selectItem(pos)

    if focus:
        ctx.view.setFocus(ctx.view.getControl(GAME_LIST))
    # load snap, all_machines for the entry at pos: selectItem() runs
    # asynchronously in Kodi, getSelectedItem() would still return entry 0
    gamelist_move(ctx, pos)
    # reload once Kodi applied the selection
    ctx.settle.schedule()


def preview_listmode_gamelist(ctx):
    """Load the gamelist of the selected list-mode submenu entry.

    The focus stays in the submenu. An entry whose list is already shown is
    not reloaded, so callbacks that queued up while a key was held cost
    nothing.
    """

    item = ctx.view.getControl(LISTMODE_MENU).getSelectedItem()
    if not item:
        return
    try:
        menu_item = int(item.getLabel2())
    except ValueError:
        return
    if ctx.listing.listmode_shown == menu_item:
        return
    update_gamelist(ctx, menu_item, focus=False)


def open_listmode_gamelist(ctx, menu_item):
    """Move from the list-mode submenu into the list of ``menu_item``.

    A list the game list already shows (loaded by the preview or opened
    before) only gets the focus and keeps its position. A list with fewer
    than two entries is loaded as usual: a single hit is selected, an empty
    result is reported.
    """

    if (ctx.listing.listmode_shown == menu_item
            and ctx.view.getControl(GAME_LIST).size() > 1):
        ctx.view.setFocus(ctx.view.getControl(GAME_LIST))
        return
    update_gamelist(ctx, menu_item)


def _gamelist_entry(ctx, pos):
    """Return ``(pos, list item)`` of the entry at ``pos`` (default: the selected one).

    The item is ``None`` when there is no such entry.
    """

    control = ctx.view.getControl(GAME_LIST)
    if pos is None:
        return control.getSelectedPosition(), control.getSelectedItem()
    return pos, control.getListItem(pos) if 0 <= pos < control.size() else None


def _machine_move(ctx, pos, force):
    """Load the cabinet of a machine entry of the machine list.

    Only the machine's own cabinet: neither parent nor clone stand in.
    """

    pos, gamelist_item = _gamelist_entry(ctx, pos)
    if not gamelist_item:
        return
    gamelist_id = gamelist_item.getLabel2()
    # separator, emulator and action rows have no cabinet
    if not gamelist_id.isdigit() or gamelist_id == "0":
        return
    snap = gamelist_item.getProperty('snap')
    if snap:
        if force:
            gamelist_item.setArt({'icon': snap})
        return
    cabinet = ctx.services.ggdb.art_queries.get_set_artwork(
        int(gamelist_id), 'cabinets', ctx.settings.core.artwork_roots(), family=False)
    xbmc.log(f"UMSA gui: gamelist_move: pos {pos}: cabinet of machine {gamelist_id}: {cabinet!r}",
             xbmc.LOGDEBUG)
    if cabinet:
        gamelist_item.setArt({'icon': cabinet})
        gamelist_item.setProperty('snap', cabinet)
        gamelist_item.setProperty(snap_aspect.NOT_SCALED, '1')


def _fit_preview(ctx, gamelist_item):
    """Size the preview control of a snap with a fixed aspect ratio."""

    ratio = gamelist_item.getProperty(snap_aspect.RATIO)
    if ratio:
        snap_aspect.fit_control(
            ctx.view.getControl(GAME_LIST_IMAGE_FIXED), float(ratio),
            GAME_LIST_IMAGE_BOX, ctx.settings.core.aspect_ratio, centered=True)


def gamelist_move(ctx, pos=None, force=False):
    """Load snap and machines for a gamelist entry (the cabinet in the machine list).

    ``pos`` names the entry explicitly (default: the selected one).
    ``force`` re-applies already loaded data without a database lookup so
    that Kodi refreshes the info labels of the selected entry.
    """

    if ctx.listing.gamelist_kind == KIND_MACHINES:
        _machine_move(ctx, pos, force)
        return
    # only software lists have a snap and machines to load
    if ctx.listing.gamelist_kind != KIND_SOFTWARE:
        xbmc.log(f"UMSA gui: gamelist_move: list kind {ctx.listing.gamelist_kind} = return")
        return
    pos, gamelist_item = _gamelist_entry(ctx, pos)
    if not gamelist_item:
        xbmc.log("UMSA gui: gamelist_move: no selected item = return")
        return
    gamelist_id = gamelist_item.getLabel2()
    # check if gamelist_id is valid (0 = invalid, prev/next = paging entries)
    if gamelist_id in ("0", "prev", "next") or "::" in gamelist_id:
        xbmc.log(f"UMSA gui: gamelist_move: pos {pos}: no software id ({gamelist_id}) = return")
        return
    # data already loaded: only refresh when forced
    if gamelist_item.getProperty('text'):
        _fit_preview(ctx, gamelist_item)
        if force:
            snap = gamelist_item.getProperty('snap')
            if snap:
                gamelist_item.setArt({'icon': snap})
            gamelist_item.setProperty('text', gamelist_item.getProperty('text'))
            xbmc.log(f"UMSA gui: gamelist_move: pos {pos}: refreshed {gamelist_id} (force)")
        else:
            xbmc.log(f"UMSA gui: gamelist_move: pos {pos}: text already there = return")
        return
    xbmc.log(f"UMSA gui: gamelist_move: pos {pos}: db fetch snap, machines for {gamelist_id}")
    # the panel of the loaded software shows a snap already: same URL, so
    # Kodi's texture cache has it
    panel_snap = ctx.software.panel_snap
    in_panel = bool(panel_snap) and str(panel_snap[0]) == gamelist_id
    snap, machines, display = ctx.services.ggdb.art_queries.get_artwork_by_software_id(
        gamelist_id, 'snap', ctx.settings.core.artwork_roots(), not in_panel)
    if in_panel:
        _software_id, snap, display = panel_snap
    if snap:
        snap_aspect.mark_aspect(gamelist_item, display)
        _fit_preview(ctx, gamelist_item)
        gamelist_item.setArt({'icon': snap})
        gamelist_item.setProperty('snap', snap)
    gamelist_item.setProperty('text', machines)
    xbmc.log(f"UMSA gui: gamelist_move: properties set = {gamelist_item.getProperty('text')}")


def gamelist_switch_filter(ctx):
    """Toggle the filter for the game list and reload it.

    Does nothing in a list without a filter switch: the lists of
    ``UNFILTERED_LISTS``, the "Select ..." lists and the lists opened from them.
    """

    item = ctx.listing.listmode_shown
    if item is None or item in UNFILTERED_LISTS:
        return
    gamelist = ctx.services.ggdb.gamelist
    gamelist.set_filter_enabled(not gamelist.use_filter)
    ctx.view.setFocus(ctx.view.getControl(GAME_LIST_OPTIONS))
    update_gamelist(ctx, item)


def show_fulllist(ctx, what, label):
    """Show full list of company, cat, year...

    Menu entries without such a list (Show all, Series, Recommended,
    Favourites, Screensaver session, Play Status) are ignored.
    """

    if what == M_COMPANY:
        my_list = ctx.services.ggdb.games.get_company()
    elif what == M_SWL:
        my_list = ctx.services.ggdb.games.get_swl()
    elif what == M_SOURCE:
        my_list = []
        for i in ctx.services.ggdb.games.get_source():
            my_list.append({'id': "source", 'name': i['source']})
    elif what == M_YEAR:
        my_list = ctx.services.ggdb.games.get_year()
    elif what == M_PLAYERS:
        my_list = ctx.services.ggdb.games.get_players()
    elif what == M_CAT:
        my_list = ctx.services.ggdb.games.get_categories()
    else:
        xbmc.log(
            f"UMSA gui: show_fulllist: no select list for menu code {what}",
            xbmc.LOGDEBUG)
        return
    popup_gamelist(ctx,
        my_list, tr(S.LIST_SELECT, label), kind=KIND_SELECT, select_what=what,
        paged=what in PAGED_SELECT_LISTS)


def on_listmode_action(ctx, action_id):
    """Handle a key on the list-mode submenu.

    Right/OK opens the list of the entry, left closes the submenu, scrolling
    loads the list of the entry right away, the context key shows its full
    list.
    """

    entry = ctx.view.getControl(LISTMODE_MENU).getSelectedItem()
    if entry is None and action_id in ACTION_MOVEMENT_RIGHT + ACTION_ENTER + ACTION_CONTEXT:
        return
    if action_id in ACTION_MOVEMENT_RIGHT + ACTION_ENTER:
        open_listmode_gamelist(ctx, int(entry.getLabel2()))
    elif action_id in ACTION_MOVEMENT_LEFT:
        ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))
    elif action_id in ACTION_LIST_SCROLL:
        preview_listmode_gamelist(ctx)
    elif action_id in ACTION_CONTEXT:
        show_fulllist(ctx, int(entry.getLabel2()), entry.getLabel())
