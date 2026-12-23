"""Default emulator per set, software list or MAME source.

A click starts the stored default (``current_default``). After a successful
run longer than a minute the user may be asked whether the used emulator
becomes the default (``offer_default``), unless it is already the automatic
RetroPlayer fallback; this is the only place that writes a default.
"""

import traceback
from dataclasses import dataclass

import xbmc
import xbmcaddon
from umsa_core.launch import emulator_choice
from umsa_core.launch.emulator_choice import SCOPE_SET, SCOPE_SOURCE, SCOPE_SWL

from . import error_notify
from . import strings as S
from .strings import tr
from .swl_labels import swl_label


@dataclass
class DefaultEmulatorCtx:
    """What the default-emulator workflow needs from the window.

    Attributes:
        services: ``ggdb`` and ``dialog``.
        software: ``actset`` and ``oldset``.
        settings: The MAME executable.
        show_artwork: Refreshes the text list (``show_artwork``); set after
            the artwork context exists.
    """

    services: object = None
    software: object = None
    settings: object = None
    show_artwork: object = None


def current_default(ctx):
    """Return ``(emu_infos, scope)`` a click on the shown set starts.

    ``scope`` is ``None`` for the automatic choice, which is also the result
    when the database cannot be read.
    """

    actset = ctx.software.actset
    mame_available = bool(ctx.settings.paths.mame_exe)
    try:
        emulators = ctx.services.ggdb.emulators
        defaults = emulators.get_default_emulators(
            actset['swl_name'], actset['name'], actset.get('source') or '')
        return emulator_choice.resolve_default(
            actset, defaults,
            lambda emu_id: emulators.get_emulator(emu_id=emu_id),
            mame_available)
    except Exception as error:  # noqa: BLE001 - a click must still start an emulator; logged
        xbmc.log(f"UMSA gui: default emulator could not be read: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGWARNING)
        return emulator_choice.auto_emulator(mame_available), None


def scope_label(mapping):
    """Return the text of the scope of a default mapping (set, list or source)."""

    scope = mapping["scope"]
    target = mapping["set_name"] or mapping["swl"] or mapping["source"]
    if scope == SCOPE_SET:
        return f'{tr(S.DEFAULT_EMU_SCOPE_SET)} ({target})'
    if scope == SCOPE_SWL:
        return tr(S.DEFAULT_EMU_SCOPE_SWL, target)
    if scope == SCOPE_SOURCE:
        return tr(S.DEFAULT_EMU_SCOPE_SOURCE, target)
    return scope


def _store(ctx, choice, emu_infos):
    """Write the default of one scope; ``choice`` 0 is the set, 1 the list or source."""

    actset = ctx.software.actset
    if choice == 0:
        scope = SCOPE_SET
        keys = {'swl': actset['swl_name'], 'set_name': actset['name']}
    elif emulator_choice.list_scope(actset) == SCOPE_SOURCE:
        scope = SCOPE_SOURCE
        keys = {'source': actset['source']}
    else:
        scope = SCOPE_SWL
        keys = {'swl': actset['swl_name']}
    if emu_infos.get('id'):
        target = {'emu_id': emu_infos['id']}
    else:
        target = {'builtin': emu_infos['exe'],
                  'game_client': emu_infos.get('game_client', '') or ''}
    ctx.services.ggdb.emulators.set_default_emulator(scope, **keys, **target)


def offer_default(ctx, emu_infos, seconds, ok):
    """Ask whether ``emu_infos`` becomes the default after a finished run.

    Nothing happens unless ``emulator_choice.should_offer`` agrees. Cancel
    means "No". A failed write is reported to the user and logged.
    """

    current, scope = current_default(ctx)
    if (scope is None
            and current.get('exe') == emulator_choice.RETROPLAYER_EMULATOR['exe']
            and emu_infos.get('exe') == emulator_choice.RETROPLAYER_EMULATOR['exe']):
        return
    if not emulator_choice.should_offer(
            emulator_choice.emulator_key(emu_infos),
            emulator_choice.emulator_key(current), seconds, ok):
        return

    actset = ctx.software.actset
    if emulator_choice.list_scope(actset) == SCOPE_SOURCE:
        list_label = tr(S.DEFAULT_EMU_SOURCE, actset['source'])
    else:
        list_label = tr(S.DEFAULT_EMU_SWL, swl_label(actset, with_system=True))
    choice = ctx.services.dialog.select(
        tr(S.DEFAULT_EMU_TITLE, emu_infos['name']),
        [tr(S.DEFAULT_EMU_SET, actset['name']), list_label, tr(S.DEFAULT_EMU_NO)])
    if choice not in (0, 1):
        return

    try:
        _store(ctx, choice, emu_infos)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: default emulator could not be saved: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(
            ctx.services.dialog, S.DEFAULT_EMU_FAILED, error=error)
        return
    ctx.software.oldset = None
    ctx.show_artwork('set')


def _emulator_label(emu_infos):
    """Return the emulator name; RetroPlayer with its core gets ``name (core)``."""

    name = emu_infos['name']
    client = emu_infos.get('game_client', '')
    if not client:
        return name
    try:
        client_name = xbmcaddon.Addon(client).getAddonInfo('name') or client
    except Exception as error:  # noqa: BLE001 - the add-on name is optional; the id is shown
        xbmc.log(f"UMSA gui: name of game client {client!r} not read: {error}",
                 xbmc.LOGDEBUG)
        client_name = client
    return f"{name} ({client_name})"


def status_line(ctx):
    """Return the status line of the default emulator of the shown set, its label bold."""

    emu_infos, scope = current_default(ctx)
    actset = ctx.software.actset
    if scope == SCOPE_SET:
        scope_text = tr(S.DEFAULT_EMU_SCOPE_SET)
    elif scope == SCOPE_SWL:
        scope_text = tr(S.DEFAULT_EMU_SCOPE_SWL, swl_label(actset, with_system=True))
    elif scope == SCOPE_SOURCE:
        scope_text = tr(S.DEFAULT_EMU_SCOPE_SOURCE, actset['source'])
    else:
        scope_text = tr(S.DEFAULT_EMU_SCOPE_AUTO)
    return (f"[B]{tr(S.DEFAULT_EMU_LABEL)}:[/B] "
            f"{tr(S.DEFAULT_EMU_LINE, _emulator_label(emu_infos), scope_text)}")
