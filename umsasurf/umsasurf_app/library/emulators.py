"""The emulators of the profile: which a set can start with, their names and their values."""

from __future__ import annotations

import plistlib
import shutil
from pathlib import Path
from xml.parsers.expat import ExpatError

from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator, emulator_link

from ..errors import UsageError

RETROPLAYER_EXE = BUILTIN_EMULATORS['kodi']['exe']
# the numbers of the database by their names here
ARCHIVES = {'extract': 0, 'keep': 1}
MODES = {'normal': 0, 'watch': 1, 'fallback': 2}
ARCHIVE_TEXTS = {'extract': 'extract them before the start', 'keep': 'hand them over as they are'}
MODE_TEXTS = {
    'normal': 'normal', 'watch': 'watch: shows the output after an error',
    'fallback': 'fallback: in a terminal, "Stop" cannot end it'}


def usable_emulators(actset, emulators, mame_available: bool) -> tuple:
    """Return ``(names of the built-in ones, rows of the configured ones)`` for ``actset``.

    ``emulators`` is the ``EmulatorRepository`` of the profile.
    """

    builtin = ['mame'] if mame_available else []
    if actset['swl_name'] == 'exodos':
        builtin += ['exodos', 'exodos_alt']
    return builtin, emulators.get_emulators(**emulator_link(actset))


def start_choices(actset, emulators, mame_available: bool) -> list[dict]:
    """Return the emulators ``actset`` can start with, the default one first.

    RetroPlayer runs only inside Kodi and is left out. ``emulators`` is the
    ``EmulatorRepository``.
    """

    builtin, linked = usable_emulators(actset, emulators, mame_available)
    default, _scope = default_emulator(actset, emulators, mame_available)
    choices: list = []
    for emulator in (default, *(BUILTIN_EMULATORS[name] for name in builtin), *linked):
        known = [(entry.get('id'), entry['exe']) for entry in choices]
        if (emulator['exe'] != RETROPLAYER_EXE
                and (emulator.get('id'), emulator['exe']) not in known):
            choices.append(dict(emulator))
    return choices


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


def program_path(path: Path) -> str:
    """Return the full path of the program ``path``; a bare name is looked up in the PATH.

    An application of macOS (``RetroArch.app``) gives the program inside of it.

    Raises:
        UsageError: There is no such file.
    """

    text = str(path.expanduser())
    found = shutil.which(text) if path.name == text else None
    full = _in_bundle(Path(found or text).absolute())
    if not full.is_file():
        raise UsageError(f'there is no program {path}')
    return str(full)


def _in_bundle(path: Path) -> Path:
    if path.suffix != '.app' or not path.is_dir():
        return path
    try:
        with (path / 'Contents' / 'Info.plist').open('rb') as file:
            name = plistlib.load(file)['CFBundleExecutable']
    except (OSError, KeyError, ValueError, ExpatError):
        return path
    return path / 'Contents' / 'MacOS' / name


def change_emulator(emulator, name=None, folder: Path | None = None, archive=None, mode=None) -> None:
    """Write new values into the row ``emulator``; ``None`` keeps the old one.

    ``archive`` and ``mode`` are keys of :data:`ARCHIVES` and :data:`MODES`.

    Raises:
        UsageError: The name is empty or the folder is missing.
    """

    if name is not None:
        if not name.strip():
            raise UsageError('an emulator needs a name')
        emulator['name'] = name
    if folder is not None:
        full = folder.expanduser().absolute()
        if not full.is_dir():
            raise UsageError(f'there is no folder {full}')
        emulator['dir'] = str(full)
    if archive is not None:
        emulator['zip'] = ARCHIVES[archive]
    if mode is not None:
        emulator['mode'] = MODES[mode]


def value_name(names: dict, number) -> str:
    """Return the name of a stored number; another one counts as the first, as in the frontend."""

    return next((name for name, value in names.items() if value == number), next(iter(names)))


def name_is_taken(emulators, name: str) -> bool:
    """Return whether a configured emulator is called ``name``."""

    return name.casefold() in [(row['name'] or '').casefold() for row in emulators.get_emulators()]
