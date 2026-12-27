"""Filter user interface of the UMSA frontend.

The active filter and the rules of the saved ones are the Core
``FilterSession``; this module only drives the dialogs and the skin controls.
The category list also holds the switches (only those that can count: some
need a scan) and the saved filters: OK loads one, the context key renames or
deletes it.
"""

import sqlite3
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core import FILTER_CATEGORIES
from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.filter_session import FilterExistsError
from umsa_core.history_repository import (
    FILTER_COVERS,
    FILTER_MUSIC,
    FILTER_SCRAPED,
    FILTER_SNAPS,
)

from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    ACTION_ENTER,
    ACTION_LIST_SCROLL,
    ACTION_MOVEMENT_LEFT,
    FILTER_CATEGORY_KEYS,
    FILTER_CATEGORY_LIST,
    FILTER_CONTENT_LIST_ACTIVE,
    FILTER_CONTENT_LIST_INACTIVE,
    FILTER_ITEM_PREFIX,
    FILTER_KEY_MORE,
    FILTER_KEY_NEW,
    FILTER_LABEL,
    FILTER_LABEL2,
    FILTER_SWITCH_PREFIX,
    LABEL_STATUS,
)
from .error_notify import notify_error
from .strings import tr

# category shown after loading or creating a filter
FILTER_START_CATEGORY = "Softwarelists"

# saved filters shown directly in the category list; "more..." opens the rest
FILTER_LIST_MAX_SAVED = 8

# context menu entries
_MENU_RENAME = 0
_MENU_DELETE = 1

# text of the filter category list entries, by key
CATEGORY_LABELS = {
    "Softwarelists": S.FILTER_CAT_SOFTWARELISTS,
    "Game Categories": S.FILTER_CAT_GAME_CATEGORIES,
    "Machine Categories": S.FILTER_CAT_MACHINE_CATEGORIES,
    "Players": S.FILTER_CAT_PLAYERS,
    "Years": S.FILTER_CAT_YEARS,
    FILTER_KEY_NEW: S.FILTER_NEW,
    FILTER_KEY_MORE: S.FILTER_MORE,
}

# texts of the switches: on, off
SWITCH_LABELS = {
    FILTER_SCRAPED: (S.FILTER_SCRAPED_ON, S.FILTER_SCRAPED_OFF),
    FILTER_COVERS: (S.FILTER_COVERS_ON, S.FILTER_COVERS_OFF),
    FILTER_SNAPS: (S.FILTER_SNAPS_ON, S.FILTER_SNAPS_OFF),
    FILTER_MUSIC: (S.FILTER_MUSIC_ON, S.FILTER_MUSIC_OFF),
}


@dataclass
class FilterCtx:
    """The filter session, the database behind it and the focus to return to."""

    view: object = None
    services: object = None
    filters: object = None
    listing: object = None


def category_label(key):
    string_id = CATEGORY_LABELS.get(key)
    return tr(string_id) if string_id else key


def _filter_item(label, key):
    """Return a list item of the filter lists; ``key`` goes to label2.

    Offscreen: it is shown only through ``addItems``, so setting it up needs
    no GUI lock.
    """

    return xbmcgui.ListItem(label, key, offscreen=True)


def category_list_items(filter_names=(), switches=()):
    """Return the entries of the filter category list.

    label2 holds the key the handlers dispatch on: the category name as it
    is stored in status.db, ``FILTER_ITEM_PREFIX`` + name for a saved filter
    (the first ``FILTER_LIST_MAX_SAVED`` of ``filter_names``),
    ``FILTER_KEY_NEW`` / ``FILTER_KEY_MORE`` for the two actions,
    ``FILTER_SWITCH_PREFIX`` + name for a switch of ``switches``, pairs of a
    name and whether it is on, and nothing for the separator.
    """

    items = []
    for name in FILTER_CATEGORIES:
        key = name if name in FILTER_CATEGORY_KEYS else ''
        if not key:
            for switch, is_on in switches:
                label_on, label_off = SWITCH_LABELS[switch]
                items.append(_filter_item(
                    tr(label_on if is_on else label_off), FILTER_SWITCH_PREFIX + switch))
        # the separator has no key and shows as it is
        items.append(_filter_item(category_label(key) if key else name, key))
    for name in filter_names[:FILTER_LIST_MAX_SAVED]:
        items.append(_filter_item(name, FILTER_ITEM_PREFIX + name))
    items.append(_filter_item(category_label(FILTER_KEY_NEW), FILTER_KEY_NEW))
    if len(filter_names) > FILTER_LIST_MAX_SAVED:
        items.append(_filter_item(category_label(FILTER_KEY_MORE), FILTER_KEY_MORE))
    return items


def refresh_category_list(ctx, select_key=None):
    """Rebuild the category list from the saved filters (newest use first).

    Selects the entry with the key ``select_key``, else the previous position.
    """

    control = ctx.view.getControl(FILTER_CATEGORY_LIST)
    position = control.getSelectedPosition()
    session = ctx.filters.session
    ctx.filters.switches_shown = session.usable_switches()
    items = category_list_items(
        session.names(), [(name, session.is_on(name)) for name in ctx.filters.switches_shown])
    control.reset()
    control.addItems(items)
    if select_key is not None:
        for index, item in enumerate(items):
            if item.getLabel2() == select_key:
                position = index
                break
    control.selectItem(max(0, min(position, len(items) - 1)))


def update_switches(ctx):
    """Rebuild the category list when a scan made other switches usable; the selected entry stays."""

    if ctx.filters.session.usable_switches() != ctx.filters.switches_shown:
        item = ctx.view.getControl(FILTER_CATEGORY_LIST).getSelectedItem()
        refresh_category_list(ctx, item.getLabel2() if item else None)


def _toggle_switch(ctx, switch):
    """Turn the switch ``switch`` of Core on or off."""

    ctx.filters.session.toggle_switch(switch)
    refresh_category_list(ctx, FILTER_SWITCH_PREFIX + switch)
    update_filter_status(ctx)


def update_filter_status(ctx):
    """Apply the shown selection and show the count of filtered items."""

    ctx.view.getControl(LABEL_STATUS).setLabel(
        tr(S.FILTERED_ITEMS, ctx.filters.session.apply()))


def close_filterlist(ctx):
    """Close the filter list window and save a changed selection."""

    xbmc.log("UMSA gui: close_filterlist")
    saved = False
    try:
        saved = ctx.filters.session.save()
    except sqlite3.Error as error:
        _notify_failed(ctx, error)
    if saved:
        refresh_category_list(ctx)
    update_filter_status(ctx)
    ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))


def _notify_failed(ctx, error):
    """End a failed filter action in one notification."""

    xbmc.log(f"UMSA gui: filter: action failed: {error}", xbmc.LOGERROR)
    notify_error(
        ctx.services.dialog, S.FILTER_NAME, ctx.filters.session.name, error=error)


def _show_active(ctx):
    """Show the name of the active filter."""
    ctx.view.getControl(FILTER_LABEL2).setLabel(tr(S.FILTER_NAME, ctx.filters.session.name))


def _show_switched(ctx):
    """Apply and show the filter that became the active one."""

    _show_active(ctx)
    update_filter_status(ctx)
    show_start_category(ctx)
    refresh_category_list(ctx)


def _load_filter(ctx, name):
    """Load the saved filter ``name``; after a failure, which is notified, the active one stays."""

    try:
        ctx.filters.session.load(name)
    except (sqlite3.Error, LookupError) as error:
        _notify_failed(ctx, error)
        return
    _show_switched(ctx)


def _new_filter(ctx):
    """Ask for a name and save the shown selection as a new active filter."""

    name = _ask_name()
    if name is None:
        return
    try:
        ctx.filters.session.create(name)
    except FilterExistsError:
        _notify(ctx, name, S.FILTER_EXISTS)
        return
    except sqlite3.Error as error:
        _notify_failed(ctx, error)
        return
    _show_active(ctx)
    refresh_category_list(ctx, FILTER_ITEM_PREFIX + name)


def _more_filters(ctx):
    """Let the user pick one of all saved filters and load it."""

    names = ctx.filters.session.names()
    chosen = ctx.services.dialog.select(tr(S.FILTER_LOAD), names)
    if chosen != -1:
        _load_filter(ctx, names[chosen])


def _ask_name(default=''):
    """Return the name typed on the keyboard, or ``None`` when cancelled or empty."""

    keyboard = xbmc.Keyboard(default, tr(S.FILTER_NAME_PROMPT), 0)
    keyboard.doModal()
    if not keyboard.isConfirmed():
        return None
    return keyboard.getText().strip() or None


def _notify(ctx, name, message_id):
    ctx.services.dialog.notification(
        tr(S.FILTER_NAME, name), tr(message_id), xbmcgui.NOTIFICATION_WARNING, 4000)


def filter_category(ctx):
    """Open the selected filter category, load a saved filter or run an action."""

    item = ctx.view.getControl(FILTER_CATEGORY_LIST).getSelectedItem()
    if item is None:
        return
    cat = item.getLabel2()

    if cat.startswith(FILTER_ITEM_PREFIX):
        _load_filter(ctx, cat[len(FILTER_ITEM_PREFIX):])
    elif cat == FILTER_KEY_NEW:
        _new_filter(ctx)
    elif cat == FILTER_KEY_MORE:
        _more_filters(ctx)
    elif cat.startswith(FILTER_SWITCH_PREFIX):
        _toggle_switch(ctx, cat[len(FILTER_SWITCH_PREFIX):])

    # or load the content lists of the chosen category and move into them
    elif cat in FILTER_CATEGORY_KEYS:
        set_filter_content(ctx, cat)


def filter_context_menu(ctx):
    """Offer rename and delete for the selected saved filter."""

    item = ctx.view.getControl(FILTER_CATEGORY_LIST).getSelectedItem()
    if item is None or not item.getLabel2().startswith(FILTER_ITEM_PREFIX):
        return
    name = item.getLabel2()[len(FILTER_ITEM_PREFIX):]
    chosen = ctx.services.dialog.contextmenu([tr(S.FILTER_RENAME), tr(S.FILTER_DELETE)])
    if chosen == _MENU_RENAME:
        _rename_filter(ctx, name)
    elif chosen == _MENU_DELETE:
        _delete_filter(ctx, name)


def _rename_filter(ctx, name):
    """Rename the saved filter ``name``; ``default`` keeps its name."""

    if name == DEFAULT_FILTER_NAME:
        _notify(ctx, name, S.FILTER_DEFAULT_PROTECTED)
        return
    new_name = _ask_name(name)
    if new_name is None or new_name == name:
        return
    try:
        ctx.filters.session.rename(name, new_name)
    except FilterExistsError:
        _notify(ctx, new_name, S.FILTER_EXISTS)
        return
    except (sqlite3.Error, LookupError) as error:
        _notify_failed(ctx, error)
        return
    _show_active(ctx)
    refresh_category_list(ctx, FILTER_ITEM_PREFIX + new_name)


def _delete_filter(ctx, name):
    """Delete the saved filter ``name``; ``default`` can only be reset."""

    dialog = ctx.services.dialog
    if name == DEFAULT_FILTER_NAME:
        if dialog.yesno(tr(S.FILTER_NAME, name), tr(S.FILTER_RESET_DEFAULT_CONFIRM)):
            _reset_default(ctx)
        return
    if not dialog.yesno(tr(S.FILTER_NAME, name), tr(S.FILTER_DELETE_CONFIRM, name)):
        return
    session = ctx.filters.session
    was_active = name == session.name
    try:
        session.delete(name)
    except sqlite3.Error as error:
        _notify_failed(ctx, error)
        return
    if was_active:
        _show_switched(ctx)
    else:
        refresh_category_list(ctx)


def _reset_default(ctx):
    """Rewrite ``default`` from its original definition; apply it when active."""

    session = ctx.filters.session
    try:
        session.reset_default()
    except (sqlite3.Error, OSError, ValueError) as error:
        _notify_failed(ctx, error)
        return
    if session.name == DEFAULT_FILTER_NAME:
        _show_switched(ctx)
    else:
        refresh_category_list(ctx)


def show_start_category(ctx):
    """Select the Softwarelists category and show its lists (focus stays)."""

    ctx.view.getControl(FILTER_CATEGORY_LIST).selectItem(
        FILTER_CATEGORIES.index(FILTER_START_CATEGORY))
    # selectItem() is applied asynchronously: name the category explicitly
    set_filter_content(ctx, FILTER_START_CATEGORY, focus_lists=False)


def show_category_content(ctx, force=False):
    """Fill the active/inactive lists for the selected filter category.

    The focus stays in the category list. Entries that are no category
    (separator, saved filters, actions) leave the lists as they are. Without
    ``force`` an already shown category is not reloaded, so callbacks that
    queued up while a key was held cost nothing.
    """

    item = ctx.view.getControl(FILTER_CATEGORY_LIST).getSelectedItem()
    if not item:
        return
    cat = item.getLabel2()
    if cat not in FILTER_CATEGORY_KEYS:
        return
    if not force and ctx.filters.act_filter_category == cat:
        return
    set_filter_content(ctx, cat, focus_lists=False)


def filter_content(ctx, which_content):
    """Move the selected entry between the active and the inactive filter list.

    Called on an action in one of the two filter content lists.
    """

    contentlist = FILTER_CONTENT_LIST_ACTIVE if which_content == 'active' else FILTER_CONTENT_LIST_INACTIVE

    filter_category_name = ctx.filters.act_filter_category
    item = ctx.view.getControl(contentlist).getSelectedItem()
    if item is None:
        return
    filter_content_id = item.getLabel2()

    active = ctx.filters.session.toggle(filter_category_name, filter_content_id)
    xbmc.log(f"UMSA gui: filter_content: {'append' if active else 'remove'}: {filter_content_id}")

    set_filter_content(ctx, filter_category_name, update=which_content)
    update_filter_status(ctx)


def set_filter_content(ctx, cat, update=None, focus_lists=True):
    """Fill the active and inactive lists of a filter category.

    ``focus_lists=False`` keeps the focus in the category list on the
    initial fill (``update=None``).
    """

    filter_content_id = 0
    f_select = 0
    f_element = 0

    # only for action in list, not for inital fill
    if update in ('active', 'inactive'):
        control = ctx.view.getControl(
            FILTER_CONTENT_LIST_ACTIVE if update == 'active' else FILTER_CONTENT_LIST_INACTIVE)
        item = control.getSelectedItem()
        if item is None:
            return
        f_element = control.getSelectedPosition()
        filter_content_id = int(item.getLabel2())

    lists = ctx.filters.session.entries(cat)
    active = [
        _filter_item(f"{entry['name']} ({entry['count']})", entry['id'])
        for entry in lists['active']
    ]
    inactive = [
        _filter_item(f"{entry['name']} ({entry['count']})", entry['id'])
        for entry in lists['inactive']
    ]

    # check for selected item id, so we can select this in the other list
    if update == 'active':
        for index, entry in enumerate(lists['inactive']):
            if entry['id'] == str(filter_content_id):
                f_select = index
                break
    elif update == 'inactive':
        for index, entry in enumerate(lists['active']):
            if entry['id'] == str(filter_content_id):
                f_select = index
                break

    ctx.view.setFocus(ctx.view.getControl(FILTER_CATEGORY_LIST))
    ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE).reset()
    ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE).reset()
    ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE).addItems(active)
    ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE).addItems(inactive)
    ctx.view.getControl(FILTER_LABEL).setLabel(category_label(cat))
    ctx.filters.act_filter_category = cat

    if update == 'active':
        if f_element == len(active):
            f_element -= 1
        ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE).selectItem(f_element)
        ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE).selectItem(f_select)
        if len(active) > 0:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE))
        else:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE))
    elif update:
        if f_element == len(inactive):
            f_element -= 1
        ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE).selectItem(f_element)
        ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE).selectItem(f_select)
        if len(inactive) > 0:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE))
        else:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE))
    elif focus_lists:
        # switch to inactive when active is empty
        if len(active) > 0:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_ACTIVE))
        else:
            ctx.view.setFocus(ctx.view.getControl(FILTER_CONTENT_LIST_INACTIVE))


def apply_filter_option(ctx, option):
    """Select all, none or the inverse of the entries of the shown filter category.

    The focus moves to the active list, or to the inactive one when nothing
    is selected.
    """

    category = ctx.filters.act_filter_category
    session = ctx.filters.session
    session.apply_option(category, option)
    set_filter_content(ctx, category)
    update_filter_status(ctx)
    target = (FILTER_CONTENT_LIST_ACTIVE if session.selections[category]
              else FILTER_CONTENT_LIST_INACTIVE)
    ctx.view.setFocus(ctx.view.getControl(target))


def on_filter_category_action(ctx, action_id):
    """Handle a key on the filter categories.

    OK opens the category, loads the saved filter or runs the action, the context key offers
    rename and delete, left closes the filter dialog, scrolling shows the
    category.
    """

    if action_id in ACTION_ENTER:
        filter_category(ctx)
    elif action_id in ACTION_CONTEXT:
        filter_context_menu(ctx)
    elif action_id in ACTION_MOVEMENT_LEFT:
        # UMSA.onFocus applies the filter when the focus leaves the dialog;
        # close_filterlist here would apply it twice
        ctx.view.setFocus(ctx.view.getControl(ctx.listing.main_focus))
    elif action_id in ACTION_LIST_SCROLL:
        show_category_content(ctx)


def on_filter_content_action(ctx, action_id, which_content):
    """Handle a key on the ``'active'`` or ``'inactive'`` list.

    OK moves the entry over, left focuses the next filled list to the left
    (inactive → active), else the categories.
    """

    if action_id in ACTION_ENTER:
        filter_content(ctx, which_content)
    elif action_id in ACTION_MOVEMENT_LEFT:
        lists = (FILTER_CONTENT_LIST_ACTIVE,) if which_content == 'inactive' else ()
        _focus_filled_list_or_categories(ctx, lists)


def on_filter_options_action(ctx, action_id):
    """Handle a key on the filter options.

    Left focuses the next filled list to the left: inactive, active, else the
    categories.
    """

    if action_id in ACTION_MOVEMENT_LEFT:
        _focus_filled_list_or_categories(
            ctx, (FILTER_CONTENT_LIST_INACTIVE, FILTER_CONTENT_LIST_ACTIVE))


def _focus_filled_list_or_categories(ctx, control_ids):
    """Focus the first of ``control_ids`` with entries, else the categories."""

    # not a skin <onleft>: Kodi moves the focus before onAction runs, so the
    # handler of the new control would see the same key again and the
    # categories would close the dialog
    for control_id in control_ids:
        control = ctx.view.getControl(control_id)
        if control.size():
            ctx.view.setFocus(control)
            return
    ctx.view.setFocus(ctx.view.getControl(FILTER_CATEGORY_LIST))
