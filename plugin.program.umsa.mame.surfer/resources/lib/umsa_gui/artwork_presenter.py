"""Artwork collection and presentation for the UMSA frontend.

The module resolves the artwork of the selected software (Core helpers do the
path resolution) and fills the skin controls that show it.
"""

import re
import traceback
from dataclasses import dataclass
from typing import Callable

import xbmc
import xbmcgui
from umsa_core import (
    categorize_art_type,
    check_image_aspect,
    find_local_snapshots,
    get_machine_artwork_path,
    resolve_artwork_path,
)
from umsa_core.dat_parser import DAT_HISTORY, INFO_WIP_LABELS, split_info_text
from umsa_core.media_files import MEDIA_KINDS, art_file_name, is_sid, media_kind
from umsa_core.rom_finder import NONMAME

from . import error_notify, menu, optional_plugins
from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    IMAGE_BIG_LIST,
    IMAGE_LIST,
    MACHINE_FAVORITE_PROPERTY,
    MACHINE_FAVORITE_YES,
    MACHINE_GAME_OTHER,
    MACHINE_GAME_PROPERTY,
    MAIN_MENU,
    SHADOW_DAT,
    SYSTEM_WRAPLIST,
    TEXTLIST,
    TEXTLIST_KEY_NO_INFO,
    TEXTLIST_KEY_PROPERTY,
    TEXTLIST_KEY_STATUS,
    TEXTLIST_KEY_XML_INFO,
    TEXTLIST_ORDER,
    TEXTLIST_OTHER_CATEGORIES,
)
from .paths import SKIN_MEDIA_FOLDER
from .strings import tr
from .swl_labels import swl_label

# layout slots of the rows that go into the media menu
MEDIA_CATEGORIES = ('video', 'manual', 'audio', 'extra')

_TEXTLIST_RANK = {name: rank for rank, name in enumerate(TEXTLIST_ORDER)}


@dataclass
class ArtworkCtx:
    """Artwork and DAT texts of the shown software.

    Attributes:
        menu: Context of the main menu, rebuilt after the artwork changed.
        default_emulator_line: Returns the default-emulator line of the status entry.
    """

    view: object = None
    services: object = None
    software: object = None
    listing: object = None
    settings: object = None
    menu: object = None
    default_emulator_line: Callable[[], str] = lambda: ''


def textlist_sort_key(category):
    """Sort key of a DAT label in TEXTLIST: fixed rank, then name.

    Labels missing from ``TEXTLIST_ORDER`` take the rank of the
    ``TEXTLIST_OTHER_CATEGORIES`` placeholder and sort alphabetically there.
    """

    rank = _TEXTLIST_RANK.get(
        category, _TEXTLIST_RANK[TEXTLIST_OTHER_CATEGORIES])
    return rank, category


def textlist_label(category):
    """Return the TEXTLIST heading of a DAT label: first letter upper case.

    Only an all lower-case file name is changed; a name with its own case
    (``eXoDOS``, ``GameBase64``, ``WIP Mame``) is shown as it is.
    """

    return category[:1].upper() + category[1:] if category.islower() else category


def kodi_text(text):
    """Return a Core text with its line breaks as Kodi label markup ``[CR]``."""

    return text.replace('\n', '[CR]')


def displayed_dat(set_dat):
    """Return the DAT texts of a set as TEXTLIST shows them.

    The info texts of ``INFO_WIP_LABELS`` are split: the rest without
    ``Recommended Games`` keeps the label, the ``WIP:`` section gets the
    label ``WIP Mame``/``WIP Mess``; an empty part is left out.
    """

    shown = {}
    for label, text in set_dat.items():
        wip_label = INFO_WIP_LABELS.get(label)
        if wip_label is None:
            shown[label] = text
            continue
        rest, wip = split_info_text(text)
        if rest:
            shown[label] = rest
        if wip:
            shown[wip_label] = wip
    return shown


def create_gui_element_from_snap(set_info, image, art_type='unset'):
    """Return a Kodi list item for a snapshot."""

    if image:
        # Windows paths use "\", artwork URLs and POSIX paths "/".
        parts = re.split(r'[\\/]', image)
        dir_split = parts[:-1]
        if len(dir_split) < 2:
            art = art_type
        else:
            art = dir_split[-2]
            if art == set_info['swl_name']:
                art = parts[-1][:-4]
    else:
        art = art_type

    list_item = xbmcgui.ListItem(offscreen=True)
    label = swl_label(set_info)
    list_item.setLabel(f"{art}: {set_info['detail']} ({label})")
    list_item.setArt({'icon': image})
    list_item.setProperty('detail', f"{art}: {label} {set_info['detail']}")
    aspect = check_image_aspect(set_info)
    for name in ('Vertical', 'Horizontal', 'NotScaled'):
        list_item.setProperty(name, '1' if aspect == name else '')
    return list_item


def get_machine_pic(ctx, use_set):
    """Return the machine artwork path for the current game set.

    Scanned cabinets (``ctx.software.machine_cabinets``) win; without a
    cabinet scan the fixed progettosnaps path (``ctx.settings.cab_path``) is
    used, after one a machine without a cabinet gets ``''`` (empty tile).
    """

    return get_machine_artwork_path(
        use_set, ctx.settings.cab_path, SKIN_MEDIA_FOLDER,
        cabinets=ctx.software.machine_cabinets,
        source_roots=ctx.settings.artwork_source_roots(),
        guess_cabinet=not ctx.services.ggdb.art_queries.has_cabinet_scan())


def search_snaps(ctx, set_info):
    """Return list items for the files of the set in the MAME snapshot folder."""

    return [
        create_gui_element_from_snap(set_info, snap_path)
        for snap_path in find_local_snapshots(
            ctx.services.emulation.snapshot_directory, set_info)
    ]


def create_artworklist(ctx):
    """Fill the left and right artwork lists; also sum up play count and time played."""

    has_media = False
    sidplay = optional_plugins.sid_playable(ctx.settings)
    ctx.software.panel_snap = None
    snap_of_actset = False
    actset_id = (ctx.software.actset or {}).get('id')

    for machine in ctx.software.info:
        for set_info in machine:

            set_info['right_pics'] = []
            set_info['right_art'] = []
            set_info['left_pics'] = []
            set_info['left_art'] = []
            set_info['media'] = []
            set_info.pop('video_art', None)
            set_info.pop('manual', None)

            set_info['localsnaps'] = search_snaps(ctx, set_info)

            if set_info['id'] not in ctx.software.all_art:
                continue
            for art in ctx.software.all_art[set_info['id']]:

                art_category = categorize_art_type(art['type'])
                # only pictures are resolved here: resolving a media row lets the
                # cache extract or copy it, which the media menu does on demand
                if art_category in ('right', 'left'):
                    filename = resolve_artwork_path(
                        art, set_info, ctx.settings.artwork_source_roots(),
                        archive_cache=ctx.services.archive_cache)
                # the game list previews this very URL, which Kodi has cached by now
                if (art['type'] == 'snap' and filename and not snap_of_actset
                        and (ctx.software.panel_snap is None
                             or set_info['id'] == actset_id)):
                    ctx.software.panel_snap = (set_info.get('software_id'), filename)
                    snap_of_actset = set_info['id'] == actset_id
                if art_category == 'right':
                    list_item = xbmcgui.ListItem(offscreen=True)
                    label = swl_label(set_info)
                    list_item.setLabel(f"{art['type']}: {set_info['detail']} ({label})")
                    list_item.setProperty('detail', f"{art['type']}: {label} {set_info['detail']}")
                    list_item.setArt({'icon': filename})
                    set_info['right_pics'].append(list_item)
                    set_info['right_art'].append((art['type'], filename))
                elif art_category == 'left':
                    set_info['left_art'].append((art['type'], filename))
                    set_info['left_pics'].append(
                        create_gui_element_from_snap(set_info, filename, art)
                    )
                elif art_category in MEDIA_CATEGORIES:
                    set_info['media'].append(art)
                    shown = (media_kind(art_file_name(art)) in MEDIA_KINDS
                             or (sidplay and is_sid(art_file_name(art))))
                    if art_category == 'video':
                        # the automatic video on selection plays the first one;
                        # it is resolved only when it is chosen
                        set_info.setdefault('video_art', art)
                    has_media = has_media or bool(shown)
                else:
                    xbmc.log(f"UMSA gui: create_artworklist: cant identify artwork type = {art}")

    ctx.software.has_media = has_media
    sum_played(ctx)


def sum_played(ctx):
    """Sum play count and time played of all sets into ``software.played``."""

    count = 0
    seconds = 0
    for machine in ctx.software.info:
        for set_info in machine:
            if set_info['last_played']:
                count += set_info['last_played']['play_count']
                seconds += set_info['last_played']['time_played2']
    ctx.software.played = {'count': count, 'played': _hours(seconds)}


def _hours(seconds):
    """Return ``seconds`` as ``H:MM``."""

    hours, minutes = divmod(divmod(seconds, 60)[0], 60)
    return f'{hours}:{minutes:02d}'


def refresh_played(ctx):
    """Read the play status of the current set again and redraw the text list.

    Called after a recorded emulator run: the statistics in the text list
    are built only when the set changes.
    """

    actset = ctx.software.actset
    actset['last_played'] = ctx.services.ggdb.software.get_status_for_set(actset['id'])
    sum_played(ctx)
    ctx.software.oldset = ()
    show_artwork(ctx, 'set')


def _fill_image_list(control, items):
    """Fill an image list with ``items`` numbered ``(n/total)``, or one disabled entry.

    The items are kept in the set info and shown again on every machine or
    set move. They are created offscreen, so a label must only change while
    no list shows them: the list is reset first.
    """

    control.reset()
    if not items:
        placeholder = xbmcgui.ListItem(offscreen=True)
        placeholder.setProperty('NotEnabled', '1')
        control.addItem(placeholder)
        return
    total = len(items)
    for count, item in enumerate(items, start=1):
        item.setLabel(f"{item.getProperty('detail')} ({count}/{total})")
    control.addItems(items)


def show_artwork(ctx, howmuch='all'):
    """Show the artwork of the current set."""

    rlist = []
    llist = []

    if howmuch == 'set':
        rlist = ctx.software.actset['right_pics']
        llist = ctx.software.actset['left_pics'] + ctx.software.actset['localsnaps']
    elif howmuch == 'machine':
        for i in ctx.software.info[ctx.view.getControl(SYSTEM_WRAPLIST).getSelectedPosition()]:
            rlist += i['right_pics']
            llist += i['left_pics'] + i['localsnaps']
    else:
        for j in ctx.software.info:
            for i in j:
                rlist += i['right_pics']
                llist += i['left_pics'] + i['localsnaps']

    _fill_image_list(ctx.view.getControl(IMAGE_BIG_LIST), rlist)
    _fill_image_list(ctx.view.getControl(IMAGE_LIST), llist)

    if show_text(ctx):
        menu.build_main_menu(ctx.menu)
    xbmc.log("UMSA gui: show_artwork: pics, dats done")


def show_text(ctx):
    """Fill the text list of the current set unless it shows that set already.

    Needs only the software data, no artwork, so a new software shows its
    text before the pictures. Returns ``True`` when the list was filled.
    """

    if ctx.software.oldset == (ctx.software.actset['swl_name'], ctx.software.actset['name']):
        return False
    stattext = ''
    if ctx.software.played['count'] > 0:
        if ctx.software.actset['last_played']:
            played_text = tr(S.PLAYED_AGO, ctx.software.actset['last_played']['last_nice'])
        else:
            played_text = tr(S.PLAYED_NEVER)
        stattext = (
            f"{played_text}, {ctx.software.played['played']}h, "
            f"{ctx.software.played['count']}x[CR]"
        )

    list_items = []
    if ctx.software.actset['id'] in ctx.software.all_dat:
        set_dat = displayed_dat(ctx.software.all_dat[ctx.software.actset['id']])
        for k in sorted(set_dat, key=textlist_sort_key):
            moretext = ''
            if k == DAT_HISTORY:
                moretext = stattext

            list_item = xbmcgui.ListItem(offscreen=True)
            list_item.setLabel(textlist_label(k))
            list_item.setProperty('text', moretext + kodi_text(set_dat[k]))
            list_items.append(list_item)

    if len(list_items) == 0:
        list_item = xbmcgui.ListItem(offscreen=True)
        list_item.setLabel(tr(S.NO_INFO))
        list_item.setProperty(TEXTLIST_KEY_PROPERTY, TEXTLIST_KEY_NO_INFO)
        list_item.setProperty('text', stattext)
        list_items.append(list_item)

    if ctx.software.actset['swl_name'] not in NONMAME:
        list_item = xbmcgui.ListItem(offscreen=True)
        list_item.setLabel(tr(S.TEXTLIST_XML_INFO))
        list_item.setProperty(TEXTLIST_KEY_PROPERTY, TEXTLIST_KEY_XML_INFO)
        list_item.setProperty('text', tr(S.XML_INFO_CLICK_TO_FILL))
        list_items.append(list_item)

    list_item = xbmcgui.ListItem(offscreen=True)
    list_item.setLabel(tr(S.TEXTLIST_STATUS))
    list_item.setProperty(TEXTLIST_KEY_PROPERTY, TEXTLIST_KEY_STATUS)
    list_item.setProperty('text', status_text(ctx))
    list_items.append(list_item)

    ctx.view.getControl(TEXTLIST).reset()
    ctx.view.getControl(TEXTLIST).addItems(list_items)

    # the status entry makes it always more than one entry
    ctx.view.getControl(SHADOW_DAT).setVisible(True)

    ctx.software.oldset = (ctx.software.actset['swl_name'], ctx.software.actset['name'])
    return True


def play_status_text(ctx):
    """Return the play status of the whole software: the total, then one line per played set.

    The sets are listed most recently played first.
    """

    played_sets = [
        set_info for machine in ctx.software.info or [] for set_info in machine
        if set_info.get('last_played')]
    lines = [f"[B]{tr(S.PLAY_STATUS)}[/B]"]
    if not played_sets:
        lines.append(tr(S.PLAY_STATUS_NONE))
        return '[CR]'.join(lines)
    played_sets.sort(key=lambda set_info: set_info['last_played']['last_played'] or '',
                     reverse=True)
    total = sum(set_info['last_played']['time_played2'] or 0 for set_info in played_sets)
    count = sum(set_info['last_played']['play_count'] or 0 for set_info in played_sets)
    lines.append(tr(S.PLAY_STATUS_TOTAL, count, _hours(total),
                    played_sets[0]['last_played']['last_nice']))
    for set_info in played_sets:
        status = set_info['last_played']
        lines.append("- " + tr(
            S.PLAY_STATUS_SET, f"{set_info['name']} ({swl_label(set_info)})",
            status['play_count'], _hours(status['time_played2'] or 0),
            status['last_nice']))
    return '[CR]'.join(lines)


def status_text(ctx):
    """Return the text of the TEXTLIST status entry.

    Favourite set, default emulator and the play status of the software; a
    part that cannot be built is left out (logged).
    """

    try:
        favorite = ctx.services.ggdb.software.get_favorite_for_set(ctx.software.actset['id'])
    except Exception as error:  # noqa: BLE001 - the text list must still be shown
        xbmc.log(f"UMSA gui: favourite could not be read: {error}", xbmc.LOGWARNING)
        favorite = None
    text = tr(S.FAVORITE_NONE) if favorite is None else tr(S.FAVORITE_SET, favorite['name'])
    try:
        line = ctx.default_emulator_line()
    except Exception as error:  # noqa: BLE001 - the favourite text must still be shown
        xbmc.log(f"UMSA gui: default emulator line could not be built: {error}",
                 xbmc.LOGWARNING)
        line = ''
    if line:
        text = f"{text}[CR]{line}"
    try:
        play_status = play_status_text(ctx)
    except Exception as error:  # noqa: BLE001 - the favourite text must still be shown
        xbmc.log(f"UMSA gui: play status could not be built: {error}", xbmc.LOGWARNING)
        return text
    return f"{text}[CR][CR]{play_status}"


def save_favorite(ctx, list_item):
    """Save the selected set as favourite of its software and refresh ``list_item``.

    ``list_item`` is the TEXTLIST status entry; a failure is reported to the
    user and leaves the stored favourite unchanged.
    """

    try:
        ctx.services.ggdb.software.save_favorite(ctx.software.actset['id'])
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: favourite could not be saved: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.FAVORITE_FAILED, error=error)
        return
    list_item.setProperty('text', status_text(ctx))
    refresh_machine_favorites(ctx)


def mark_machines(ctx):
    """Set the ``game`` and ``favorite`` properties of the machine tiles.

    ``game`` is ``other`` for the machines of software with the same name
    (another game) than ``software.software_id``.
    """

    machines = ctx.software.info or []
    control = ctx.view.getControl(SYSTEM_WRAPLIST)
    for index, machine in enumerate(machines[:control.size()]):
        list_item = control.getListItem(index)
        other = machine[0]['software_id'] != ctx.software.software_id
        list_item.setProperty(MACHINE_GAME_PROPERTY, MACHINE_GAME_OTHER if other else '')
        favorite = any(set_info['favorite'] for set_info in machine)
        list_item.setProperty(MACHINE_FAVORITE_PROPERTY,
                              MACHINE_FAVORITE_YES if favorite else '')


def refresh_machine_favorites(ctx):
    """Read the favourites of the shown sets again and update the machine tiles."""

    machines = ctx.software.info or []
    try:
        favorites = ctx.services.ggdb.status.get_favorites_among(
            set_info['id'] for machine in machines for set_info in machine)
    except Exception as error:  # noqa: BLE001 - the tiles keep their old marks
        xbmc.log(f"UMSA gui: favourites could not be read: {error}", xbmc.LOGWARNING)
        return
    for machine in machines:
        for set_info in machine:
            set_info['favorite'] = set_info['id'] in favorites
    mark_machines(ctx)


def refresh_status_text(ctx):
    """Update the text of the TEXTLIST status entry, if the list has one."""

    control = ctx.view.getControl(TEXTLIST)
    for index in range(control.size()):
        list_item = control.getListItem(index)
        if list_item.getProperty(TEXTLIST_KEY_PROPERTY) == TEXTLIST_KEY_STATUS:
            list_item.setProperty('text', status_text(ctx))
            return


def on_textlist_action(ctx, action_id):
    """Handle a key on the text list: the context key opens the main menu."""

    ctx.listing.main_focus = TEXTLIST
    if action_id in ACTION_CONTEXT:
        ctx.view.setFocus(ctx.view.getControl(MAIN_MENU))
