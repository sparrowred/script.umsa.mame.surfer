"""Choose the emulator a click on a set starts.

A stored default (set, then software list or MAME source) wins over the
automatic choice.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from ..logging import log

SCOPE_SET, SCOPE_SWL, SCOPE_SOURCE = 'set', 'swl', 'source'

MAME_EMULATOR = {'exe': 'mame', 'name': 'MAME'}
RETROPLAYER_EMULATOR = {'exe': 'kodi', 'name': 'Retroplayer'}

BUILTIN_EMULATORS = {
    'mame': MAME_EMULATOR,
    'kodi': RETROPLAYER_EMULATOR,
    'exodos': {'name': "eXoDOS", 'exe': "exodos"},
    'exodos_alt': {'name': "exoDOS Alternate", 'exe': "exodos_alt"},
}

MIN_SECONDS_FOR_DEFAULT = 60


def auto_emulator(mame_available: bool) -> dict:
    """Return a copy of the MAME entry when MAME exists, else of the RetroPlayer entry."""

    return dict(MAME_EMULATOR if mame_available else RETROPLAYER_EMULATOR)


def emulator_key(emu_infos) -> tuple | None:
    """Return the comparable identity of an emulator that can be a default.

    ``('emu', id)`` for a configured emulator, ``('builtin', exe, game_client)``
    for MAME, RetroPlayer and eXoDOS (the libretro core is part of the
    identity), ``None`` for MARP and unknown emulators.
    """

    if not emu_infos:
        return None
    if emu_infos.get('id'):
        return ('emu', emu_infos['id'])
    exe = emu_infos.get('exe')
    if exe in BUILTIN_EMULATORS:
        return ('builtin', exe, emu_infos.get('game_client', '') or '')
    return None


def new_emulator(exe: str, start_mode: int) -> dict:
    """Return the entry of a new emulator: name and folder of ``exe``, archives are extracted.

    ``start_mode`` is the setting ``emulation_start``.
    """

    return {
        'name': os.path.splitext(os.path.basename(exe))[0],
        'exe': exe,
        'dir': os.path.dirname(exe),
        'zip': 0,
        'mode': start_mode,
    }


def list_scope(actset) -> str:
    """Return ``SCOPE_SOURCE`` for MAME sets (``swl_name == 'mame'``), else ``SCOPE_SWL``."""

    return SCOPE_SOURCE if actset.get('swl_name') == 'mame' else SCOPE_SWL


def emulator_link(actset) -> dict:
    """Return what an emulator of ``actset`` is linked to: its MAME driver or its software list.

    The result is the keyword argument of ``EmulatorRepository.get_emulators``,
    ``save_emulator`` and ``connect_emulator``.
    """

    if list_scope(actset) == SCOPE_SOURCE:
        return {'source': actset['source']}
    return {'swl_name': actset['swl_name']}


def _default_key(actset, whole_list: bool) -> tuple:
    """Return scope and columns of the default of ``actset`` or of its whole driver or list."""

    if not whole_list:
        return SCOPE_SET, {'swl': actset['swl_name'], 'set_name': actset['name']}
    if list_scope(actset) == SCOPE_SOURCE:
        return SCOPE_SOURCE, {'source': actset['source']}
    return SCOPE_SWL, {'swl': actset['swl_name']}


def store_default(actset, emulators, emu_infos, whole_list: bool) -> None:
    """Make ``emu_infos`` the default of ``actset``, with ``whole_list`` of its driver or list.

    ``emulators`` is the ``EmulatorRepository``.
    """

    scope, columns = _default_key(actset, whole_list)
    if emu_infos.get('id'):
        target = {'emu_id': emu_infos['id']}
    else:
        target = {'builtin': emu_infos['exe'],
                  'game_client': emu_infos.get('game_client', '') or ''}
    emulators.set_default_emulator(scope, **columns, **target)


def clear_default(actset, emulators, whole_list: bool) -> bool:
    """Remove the default :func:`store_default` stores; return whether there was one."""

    scope, columns = _default_key(actset, whole_list)
    return emulators.clear_default_emulator(scope, **columns)


def resolve_default(actset, defaults, get_emulator: Callable[[int], dict | None],
                    mame_available: bool) -> tuple:
    """Return ``(emu_infos, scope)`` a click starts.

    Order: default of the set, of the software list or MAME source, automatic
    choice. ``scope`` is ``None`` for the automatic choice. A default whose
    configured emulator was deleted, or a stored MAME without a MAME
    executable, is skipped. ``defaults`` is the result of
    ``EmulatorRepository.get_default_emulators``.
    """

    for scope in (SCOPE_SET, list_scope(actset)):
        row = defaults.get(scope)
        if not row:
            continue
        emu_infos = _emulator_of_row(row, get_emulator, mame_available)
        if emu_infos is None:
            log(f'UMSA emulator choice: default of scope {scope!r} skipped',
                level='debug')
            continue
        return emu_infos, scope
    return auto_emulator(mame_available), None


def default_emulator(actset, emulators, mame_available: bool) -> tuple:
    """Return ``(emu_infos, scope)`` of :func:`resolve_default` for the defaults stored for ``actset``.

    ``emulators`` is the ``EmulatorRepository``; its errors propagate.
    """

    defaults = emulators.get_default_emulators(
        actset['swl_name'], actset['name'], actset.get('source') or '')
    return resolve_default(
        actset, defaults, lambda emu_id: emulators.get_emulator(emu_id=emu_id), mame_available)


def _emulator_of_row(row, get_emulator, mame_available) -> dict | None:
    """Return the emulator dict of a stored default, or ``None`` when unusable."""

    if row.get('emu_id'):
        emu_infos = get_emulator(row['emu_id'])
        return dict(emu_infos) if emu_infos else None
    builtin = row.get('builtin')
    if builtin not in BUILTIN_EMULATORS:
        return None
    if builtin == MAME_EMULATOR['exe'] and not mame_available:
        return None
    emu_infos = dict(BUILTIN_EMULATORS[builtin])
    if builtin == RETROPLAYER_EMULATOR['exe']:
        emu_infos['game_client'] = row.get('game_client', '') or ''
    return emu_infos


def should_offer(used_key, current_key, seconds, ok) -> bool:
    """Return True after a successful run longer than the minimum with a new emulator."""

    return bool(ok and seconds > MIN_SECONDS_FOR_DEFAULT
                and used_key is not None and used_key != current_key)
