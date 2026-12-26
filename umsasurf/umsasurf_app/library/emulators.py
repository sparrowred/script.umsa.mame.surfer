"""The emulators of the profile: which a set can start with, and by what they are named."""

from __future__ import annotations

from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator, emulator_link

from ..terminal.output import UsageError

RETROPLAYER_EXE = BUILTIN_EMULATORS['kodi']['exe']


def usable_emulators(actset, emulators, mame_available: bool) -> tuple:
    """Return ``(names of the built-in ones, rows of the configured ones)`` for ``actset``.

    ``emulators`` is the ``EmulatorRepository`` of the profile.
    """

    builtin = ['mame'] if mame_available else []
    if actset['swl_name'] == 'exodos':
        builtin += ['exodos', 'exodos_alt']
    return builtin, emulators.get_emulators(**emulator_link(actset))


def choose_emulator(actset, emulators, name, mame_available: bool) -> dict:
    """Return the emulator called ``name``, without one the default of the set.

    Raises:
        UsageError: ``name`` is unknown, or the emulator is RetroPlayer.
    """

    builtin, linked = usable_emulators(actset, emulators, mame_available)
    usable = ', '.join(builtin + [row['name'] for row in linked]) or 'none'
    if name is None:
        emulator, _scope = default_emulator(actset, emulators, mame_available)
    else:
        wanted = name.casefold()
        emulator = BUILTIN_EMULATORS.get(wanted) or next(
            (row for row in linked + emulators.get_emulators()
             if (row['name'] or '').casefold() == wanted), None)
        if emulator is None:
            raise UsageError(f'there is no emulator {name!r}, for this set there are: '
                             f'{usable}')
    if emulator['exe'] == RETROPLAYER_EXE:
        raise UsageError('RetroPlayer runs only inside Kodi; choose another emulator with '
                         f'--emulator, for this set there are: {usable}')
    return dict(emulator)


def find_emulator(emulators, text: str) -> dict:
    """Return the configured emulator with the name or, when several have it, the number ``text``.

    Raises:
        UsageError: There is none, or several have the name.
    """

    rows = emulators.get_emulators()
    found = ([row for row in rows if (row['name'] or '').casefold() == text.casefold()]
             or [row for row in rows if str(row['id']) == text])
    if not found:
        names = ', '.join(row['name'] for row in rows)
        raise UsageError(f"there is no emulator {text!r}, there are: {names or 'none'}")
    if len(found) > 1:
        numbers = ', '.join(str(row['id']) for row in found)
        raise UsageError(f'{len(found)} emulators are called {text!r}, '
                         f'use the number of one: {numbers}')
    return found[0]


def find_link(games, text: str) -> dict:
    """Return what an emulator can be linked to: a software list or a MAME driver.

    The result is that of ``emulator_choice.emulator_link``.

    Raises:
        UsageError: There is neither, or it is the list ``mame``.
    """

    if text == 'mame':
        raise UsageError('for arcade games name the driver, for example snk/neogeo.cpp; '
                         '"umsasurf info" shows it')
    if games.get_swl_info(text):
        return {'swl_name': text}
    if text and games.count_source(text):
        return {'source': text}
    raise UsageError(f'there is no software list and no MAME driver {text!r}')
