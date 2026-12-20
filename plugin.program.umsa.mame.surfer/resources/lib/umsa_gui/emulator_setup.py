"""Emulator configuration and MARP replay handling.

Starting the emulator stays in ``gui.py`` (``EmulatorSetupCtx.run_emulator``):
it dispatches between MAME, the Kodi retroplayer and the MARP replayer.
"""

import os
import sqlite3
import time
import traceback
from dataclasses import dataclass
from random import choice, sample

import xbmc
import xbmcgui
from umsa_core import ShutdownRequested
from umsa_core.background_call import CallCancelled
from umsa_core.marp_list import VERSIONS_CACHE_KEY, dump_versions_cache, parse_versions_cache
from umsa_core.support import marp_search_versions
from umsa_core.window_properties import SCREENSAVER_MODE_NONE

from . import default_emulator, error_notify, progress_call
from . import strings as S
from .constants import TEXTLIST, TEXTLIST_KEY_EMU_OUTPUT, TEXTLIST_KEY_PROPERTY
from .strings import tr
from .swl_labels import swl_info_label


@dataclass
class EmulatorSetupCtx:
    """Emulator dialogs for the selected set.

    Attributes:
        run_emulator: Window callback that starts the emulator,
            ``run_emulator(emu_infos)``.
    """

    view: object = None
    services: object = None
    software: object = None
    settings: object = None
    run_emulator: object = None


def get_diff_emulator(ctx):
    """Let the user pick another emulator for the set, connect it and start it."""

    emus = ctx.services.ggdb.emulators.get_emulators()
    if emus:
        emu_names = [tr(S.EMU_CONFIGURE_NEW)]
        for i in emus:
            emu_names.append(i['name'])
        ret = ctx.services.dialog.select(tr(S.EMULATORS), emu_names)
        if ret == -1:
            return
        if ret == 0:
            configure_emulator(ctx)
        else:
            if ctx.software.actset['swl_name'] == "mame":
                ctx.services.ggdb.emulators.connect_emulator(
                    emus[ret - 1]['id'], source=ctx.software.actset['source'])
            else:
                ctx.services.ggdb.emulators.connect_emulator(
                    emus[ret - 1]['id'], swl_name=ctx.software.actset['swl_name'])
            ctx.run_emulator(emus[ret - 1])
    else:
        configure_emulator(ctx)


ACTION_SAVE = 'save'
ACTION_CONNECTIONS = 'connections'
ACTION_DEFAULTS = 'defaults'
ACTION_DELETE = 'delete'

# string ids of the option texts; the database stores the index
EXTRACT_OPTIONS = (S.EMU_EXTRACT, S.EMU_START_ARCHIVE)

# MAME versions (first, last) of the random MARP replays
MARP_VERSIONS = (270, 289)
# random replays shown in the MARP select dialog
MARP_SELECT_COUNT = 100
START_MODES = (S.EMU_MODE_NORMAL, S.EMU_MODE_WATCH, S.EMU_MODE_FALLBACK)


def _option_labels(options):
    """Texts of an option list in the order of the stored indexes."""

    return [tr(string_id) for string_id in options]


def _option_label(options, index):
    """Label of a stored option index; out-of-range values show the first."""

    valid = isinstance(index, int) and 0 <= index < len(options)
    return tr(options[index] if valid else options[0])


def _emulator_menu(emu_info, save_label, extra=()):
    """Return ``(keys, labels)`` of the emulator menu with the current values.

    ``keys`` are the field numbers 0-4, ``'save'`` and the ``extra`` actions
    as ``(key, label)`` pairs; control flow uses the keys, never the labels.
    """

    labels = [
        tr(S.EMU_FIELD_EXECUTABLE, emu_info['exe']),
        tr(S.EMU_FIELD_DIRECTORY, emu_info['dir']),
        tr(S.EMU_FIELD_EXTRACT, _option_label(EXTRACT_OPTIONS, emu_info['zip'])),
        tr(S.EMU_FIELD_MODE, _option_label(START_MODES, emu_info['mode'])),
        tr(S.EMU_FIELD_NAME, emu_info['name']),
        save_label,
    ]
    keys = [0, 1, 2, 3, 4, ACTION_SAVE]
    for key, label in extra:
        keys.append(key)
        labels.append(label)
    return keys, labels


def _edit_emulator_field(ctx, emu_info, field):
    """Edit one field; a cancelled dialog keeps the current value.

    Kodi's browse dialog returns the preset path on cancel, so a browse
    result equal to the preset simply keeps the value.
    """

    if field == 0:
        exe = ctx.services.dialog.browse(
            1, tr(S.EMU_EXECUTABLE), 'files', defaultt=emu_info['exe'])
        if exe:
            emu_info['exe'] = exe
    elif field == 1:
        default = emu_info['dir'] or os.path.dirname(emu_info['exe'])
        work_dir = ctx.services.dialog.browse(0, tr(S.EMU_DIRECTORY), 'files', defaultt=default)
        if work_dir:
            emu_info['dir'] = work_dir
    elif field == 2:
        ret = ctx.services.dialog.select(
            tr(S.EMU_EXTRACT_PROMPT), _option_labels(EXTRACT_OPTIONS),
            preselect=emu_info['zip'])
        if ret > -1:
            emu_info['zip'] = ret
    elif field == 3:
        ret = ctx.services.dialog.select(
            tr(S.EMU_START_PROMPT), _option_labels(START_MODES),
            preselect=emu_info['mode'])
        if ret > -1:
            emu_info['mode'] = ret
    elif field == 4:
        name = ctx.services.dialog.input(tr(S.EMU_NAME_PROMPT), emu_info['name'])
        if name:
            emu_info['name'] = name


def _delete_emulator(ctx, emu_info):
    """Ask, then delete the emulator; return whether it was deleted."""

    if not ctx.services.dialog.yesno(
            tr(S.EMU_DELETE_TITLE), tr(S.EMU_DELETE_CONFIRM, emu_info['name'])):
        return False
    ctx.services.ggdb.emulators.delete_emulator(emu_info['id'])
    return True


def _connection_label(ctx, connection):
    """Label of a link to a software list or a MAME source."""

    if connection['swl']:
        info = ctx.services.ggdb.games.get_swl_info(connection['swl'])
        swl = swl_info_label(info) if info else connection['swl']
        return f"{tr(S.STATUS_SOFTWARE_LIST_LINK)} {swl}"
    return f"{tr(S.STATUS_SOURCE_LINK)} {connection['source']}"


def _edit_connections(ctx, emu_info):
    """List the links of the emulator and delete the chosen ones.

    Returns ``True`` when the last link was deleted together with the
    emulator.
    """

    emulators = ctx.services.ggdb.emulators
    selected = 0
    while True:
        connections = emulators.get_emulator_connections(emu_info['id'])
        if not connections:
            ctx.services.dialog.notification(
                tr(S.EMU_CONNECTIONS), tr(S.EMU_NO_CONNECTIONS),
                xbmcgui.NOTIFICATION_INFO, 2500, False)
            return False
        selected = ctx.services.dialog.select(
            tr(S.EMU_CONNECTIONS), [_connection_label(ctx, c) for c in connections],
            preselect=min(selected, len(connections) - 1))
        if selected == -1:
            return False
        connection = connections[selected]
        if len(connections) == 1:
            if ctx.services.dialog.yesno(
                    tr(S.EMU_DELETE_TITLE),
                    tr(S.EMU_DELETE_LAST_CONNECTION, emu_info['name'])):
                emulators.delete_emulator(emu_info['id'])
                return True
        elif ctx.services.dialog.yesno(
                tr(S.EMU_DELETE_TITLE),
                tr(S.EMU_REMOVE_CONNECTION_CONFIRM, _connection_label(ctx, connection))):
            emulators.delete_emulator_connection(connection['id'])


def _edit_defaults(ctx, emu_info):
    """List the defaults of the emulator and delete the chosen ones."""

    emulators = ctx.services.ggdb.emulators
    selected = 0
    while True:
        defaults = emulators.get_emulator_defaults(emu_info['id'])
        if not defaults:
            return
        selected = ctx.services.dialog.select(
            tr(S.EMU_DEFAULTS), [default_emulator.scope_label(d) for d in defaults],
            preselect=min(selected, len(defaults) - 1))
        if selected == -1:
            return
        default = defaults[selected]
        if ctx.services.dialog.yesno(
                tr(S.EMU_DELETE_TITLE),
                tr(S.EMU_REMOVE_DEFAULT_CONFIRM, default_emulator.scope_label(default))):
            emulators.delete_default_emulator(default['id'])


def _extra_actions(ctx, emu_info):
    """Menu actions of a stored emulator as ``(key, label)`` pairs."""

    extra = [(ACTION_CONNECTIONS, tr(S.EMU_CONNECTIONS))]
    if ctx.services.ggdb.emulators.get_emulator_defaults(emu_info['id']):
        extra.append((ACTION_DEFAULTS, tr(S.EMU_DEFAULTS)))
    extra.append((ACTION_DELETE, f"[COLOR red]{tr(S.EMU_DELETE)}[/COLOR]"))
    return extra


def configure_emulator(ctx, emu_info=None, reconfigure=False):
    """Dialog to configure emulators.

    A new emulator starts with the executable (cancel ends the dialog);
    working directory and name are derived from it. Then a field menu shows
    every value: a field dialog that is cancelled keeps the value, cancelling
    the menu itself ends without saving - no dialog follows a cancel. A
    stored emulator (``reconfigure``) also offers its connections, its
    defaults and deletion; edited fields are kept until *save*.

    Returns ``True`` when the emulator was deleted.
    """

    if not emu_info:
        exe = ctx.services.dialog.browse(1, tr(S.EMU_EXECUTABLE), 'files', defaultt='')
        if not exe:
            ctx.services.dialog.notification(tr(S.EMU_CONFIGURE), tr(S.EMU_NO_EXECUTABLE),
                xbmcgui.NOTIFICATION_ERROR, 3000, False)
            return False
        emu_info = {
            'name': os.path.splitext(os.path.basename(exe))[0],
            'exe': exe,
            'dir': os.path.dirname(exe),
            'zip': 0,
            'mode': ctx.settings.emulation_start,
        }
    else:
        emu_info = dict(emu_info)

    save_label = tr(S.EMU_SAVE if reconfigure else S.EMU_SAVE_AND_START)
    stored = bool(reconfigure and emu_info.get('id'))
    selected = ACTION_SAVE
    while True:
        keys, labels = _emulator_menu(
            emu_info, save_label, _extra_actions(ctx, emu_info) if stored else ())
        selected = ctx.services.dialog.select(
            tr(S.EMU_TITLE, emu_info['name']).strip(), labels,
            preselect=keys.index(selected) if selected in keys else keys.index(ACTION_SAVE))
        if selected == -1:
            ctx.services.dialog.notification(tr(S.EMU_CONFIGURE), tr(S.EMU_CANCELLED),
                xbmcgui.NOTIFICATION_INFO, 2500, False)
            return False
        selected = keys[selected]
        if selected == ACTION_SAVE:
            if emu_info['exe'] and emu_info['dir'] and emu_info['name']:
                break
            ctx.services.dialog.notification(tr(S.EMU_CONFIGURE), tr(S.EMU_INCOMPLETE),
                xbmcgui.NOTIFICATION_ERROR, 3000, False)
        elif selected == ACTION_DELETE:
            if _delete_emulator(ctx, emu_info):
                return True
        elif selected == ACTION_CONNECTIONS:
            if _edit_connections(ctx, emu_info):
                return True
        elif selected == ACTION_DEFAULTS:
            _edit_defaults(ctx, emu_info)
        else:
            _edit_emulator_field(ctx, emu_info, selected)
    # stored option indexes stay valid even when an old entry held -1
    emu_info['zip'] = emu_info['zip'] if emu_info['zip'] in (0, 1) else 0
    emu_info['mode'] = emu_info['mode'] if emu_info['mode'] in (0, 1, 2) else 0
    if ctx.software.actset['swl_name'] == "mame":
        emu_id = ctx.services.ggdb.emulators.save_emulator(
            emu_info, reconfigure, source=ctx.software.actset['source'])
    else:
        emu_id = ctx.services.ggdb.emulators.save_emulator(
            emu_info, reconfigure, swl_name=ctx.software.actset['swl_name'])
    if not reconfigure:
        # with its id the first run can already become a default
        if emu_id is not None:
            emu_info['id'] = emu_id
        ctx.run_emulator(emu_info)
    return False


def manage_emulators(ctx):
    """Show the emulators in a dialog; a choice opens its reconfigure menu.

    The dialog shows again after the menu ends; cancel closes it.
    """

    emulators = ctx.services.ggdb.emulators
    selected = 0
    while True:
        emus = emulators.get_emulators()
        if not emus:
            ctx.services.dialog.notification(
                tr(S.EMULATORS), tr(S.EMU_NONE), xbmcgui.NOTIFICATION_INFO, 2500, False)
            return
        selected = ctx.services.dialog.select(
            tr(S.EMULATORS), [emu['name'] for emu in emus],
            preselect=min(selected, len(emus) - 1))
        if selected == -1:
            return
        configure_emulator(
            ctx, emulators.get_emulator(emu_id=emus[selected]['id']), reconfigure=True)


def _marp_select_items(ctx, marps):
    """Return the list items of the MARP select dialog, the snap of each set as icon."""

    snaps = ctx.services.ggdb.art_queries.get_mame_snaps(
        [marp['set_name'] for marp in marps], ctx.settings.artwork_source_roots())
    items = []
    for marp in marps:
        item = xbmcgui.ListItem(
            marp['gamename'],
            f"{marp['player']}: {marp['rank']} ({marp['percentage']}, {marp['points']})")
        snap = snaps.get(marp['set_name'])
        if snap:
            item.setArt({'icon': snap, 'thumb': snap})
        items.append(item)
    return items


def _cached_marps(history):
    """Return the stored replays of ``MARP_VERSIONS`` younger than a week, or ``None``."""

    try:
        text = history.get_meta(VERSIONS_CACHE_KEY)
    except sqlite3.Error as error:
        xbmc.log(f"UMSA gui: MARP cache unreadable: {error}", xbmc.LOGWARNING)
        return None
    return parse_versions_cache(text, MARP_VERSIONS, time.time())


def _store_marps(history, marps):
    """Store the fetched replays of ``MARP_VERSIONS``; a failure is only logged."""

    try:
        history.set_meta(VERSIONS_CACHE_KEY, dump_versions_cache(MARP_VERSIONS, time.time(), marps))
    except sqlite3.Error as error:
        xbmc.log(f"UMSA gui: MARP cache not stored: {error}", xbmc.LOGWARNING)


def _version_marps(ctx, versions):
    """Return the replays of ``MARP_VERSIONS``: stored for a week, else fetched and stored.

    Returns:
        The replays (empty when the site has none), ``None`` after a cancel,
        a Kodi shutdown or a reported failure.
    """

    history = ctx.services.ggdb.history
    marps = _cached_marps(history)
    if marps is not None:
        return marps
    try:
        marps = progress_call.call_with_progress(
            ctx.services, S.MARP, S.PROGRESS_SEARCHING,
            lambda: marp_search_versions(*MARP_VERSIONS))
    except CallCancelled:
        xbmc.log("UMSA gui: MARP search cancelled", xbmc.LOGDEBUG)
        return None
    except ShutdownRequested:
        xbmc.log("UMSA gui: MARP search stopped by Kodi shutdown", xbmc.LOGINFO)
        return None
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: MARP search for versions {versions} failed: "
                 f"{error}\n{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.MARP_FAILED, error=error)
        return None
    # an empty result (site down, changed layout) is not kept for a week
    if marps:
        _store_marps(history, marps)
    return marps


def marp_replayer(ctx, dl_file=None, set_name=None, random=None):
    """Start MAME with a MARP replay input file.

    Without arguments the user picks one of ``MARP_SELECT_COUNT`` random
    replays of ``MARP_VERSIONS``; with ``random`` one of them is played.
    """

    if not dl_file:
        versions = f"{MARP_VERSIONS[0]}-{MARP_VERSIONS[1]}"
        all_marps = _version_marps(ctx, versions)
        if all_marps is None:
            return
        if not all_marps:
            ctx.services.dialog.notification(
                tr(S.MARP), tr(S.MARP_NO_REPLAYS, versions))
            return
        if random:
            marp_rand = choice(all_marps)
            dl_file = marp_rand['download']
            set_name = marp_rand['set_name']
        else:
            shown = sample(all_marps, min(MARP_SELECT_COUNT, len(all_marps)))
            marp_list = _marp_select_items(ctx, shown)
            ret = ctx.services.dialog.select(
                tr(S.MARP_SELECT_REPLAY, versions), marp_list, useDetails=True)
            # A cancelled select() returns -1; index 0 is a valid choice.
            if ret < 0:
                return
            dl_file = shown[ret]['download']
            set_name = shown[ret]['set_name']

    ctx.run_emulator({
        'name': "MARP Replay", 'exe': "marp", 'set_name': set_name, 'marp_dl': dl_file})


def add_or_update_emu_output(ctx, out, err, exit_code, cmd_args):
    """Show the emulator output in the text list of the skin."""

    no_emu_out = True
    try:
        for i in range(ctx.view.getControl(TEXTLIST).size()):
            if (ctx.view.getControl(TEXTLIST).getListItem(i).getProperty(TEXTLIST_KEY_PROPERTY)
                    == TEXTLIST_KEY_EMU_OUTPUT):
                no_emu_out = False
                emu_out_item = ctx.view.getControl(TEXTLIST).getListItem(i)
                break
    except Exception as error:  # noqa: BLE001 - Kodi list access; the output window is optional
        xbmc.log(f'UMSA gui: could not look up emulator output entry: {error}', xbmc.LOGWARNING)
        return
    if no_emu_out and (out or err):
        try:
            emu_out_item = xbmcgui.ListItem()
            emu_out_item.setLabel(tr(S.EMULATOR_OUTPUT))
            ctx.view.getControl(TEXTLIST).addItem(emu_out_item)
        except Exception as error:  # noqa: BLE001 - Kodi list access; the output window is optional
            xbmc.log(f'UMSA gui: could not add emulator output entry: {error}', xbmc.LOGWARNING)
            return
    try:
        cmd_str = ' '.join(cmd_args) if cmd_args else ''
        # the key marks the entry for the next emulator run
        emu_out_item.setProperty(TEXTLIST_KEY_PROPERTY, TEXTLIST_KEY_EMU_OUTPUT)
        emu_out_item.setProperty(
            'text', f'cmd: {cmd_str}\nerr {exit_code}: {err}\nout: {out}')
        ctx.view.getControl(TEXTLIST).selectItem(ctx.view.getControl(TEXTLIST).size() - 1)
    except Exception as error:  # noqa: BLE001 - Kodi list access; the output window is optional
        xbmc.log(
            f'UMSA gui: could not update emulator output: {error}',
            xbmc.LOGWARNING)


def notify_final_launch(ctx, notif_text, emu_name, mode):
    """Tell the user that the emulator stopped."""

    if mode != SCREENSAVER_MODE_NONE:
        try:
            ctx.services.emu_dialog.update(
                90, f"{notif_text}\n{tr(S.RUN_SAVER_ACTIVE)}")
        except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
            xbmc.log(
                f'UMSA gui: could not update emulator dialog: {error}',
                xbmc.LOGWARNING)
    else:
        try:
            ctx.services.emu_dialog.close()
        except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
            xbmc.log(
                f'UMSA gui: could not close emulator dialog: {error}',
                xbmc.LOGWARNING)
        try:
            ctx.services.dialog.notification(tr(S.RUN_EMULATOR_STOPPED, emu_name), f'{notif_text}',
                                    xbmcgui.NOTIFICATION_INFO, 3000, False)
        except Exception as error:  # noqa: BLE001 - Kodi notification at the end of the run; logged
            xbmc.log(
                f'UMSA gui: could not show final launch notification: {error}',
                xbmc.LOGWARNING)
