"""Values from the databases and the settings, for the attribute ``completer`` of an argument."""

from __future__ import annotations

import sys
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

from umsa_core.library import open_profile
from umsa_core.settings import EmulationPaths, SharedSettings, path_settings, setting_choices

from ..library.emulators import usable_emulators
from ..library.find import find_game
from ..terminal.output import UsageError
from .walk import FILES, FOLDERS

# a shorter name has too many answers to be of use
MIN_LETTERS = 2
MAX_SETS = 200
ARCADE_LIST = 'mame'


def _home(request):
    """Return the home of ``request`` with the ``--profile`` of the line."""

    profile = request.given.get('profile')
    if profile is None:
        return request.home
    return request.home.with_profile(Path(profile).expanduser().absolute())


def _profile(request):
    return open_profile(_home(request).host().paths)


def games(request) -> list:
    """Return arcade sets and software lists (``nes/``), behind a list its sets."""

    typed = request.typed
    if len(typed) < MIN_LETTERS:
        return []
    swl_name, slash, set_name = typed.partition('/')
    with _profile(request) as profile:
        if slash:
            return [(f'{swl_name}/{name}', title) for name, title in
                    profile.games.get_set_names(set_name, swl_name, MAX_SETS)]
        lists = [(f"{row['id']}/", row['name']) for row in profile.games.get_swl()
                 if row['id'].startswith(typed)]
        return lists + profile.games.get_set_names(typed, ARCADE_LIST, MAX_SETS)


def filters(request) -> list:
    """Return the names of the saved filters."""

    with _profile(request) as profile:
        return [(name, '') for name in profile.history.list_filter_names()]


def emulators(request) -> list:
    """Return the emulators of the game in the line, without a game all configured ones."""

    host = _home(request).host()
    settings = host.settings()
    paths = EmulationPaths.from_core(settings, sys.platform, str(Path.home()))
    with open_profile(host.paths) as profile:
        actset = _named_set(request.given, profile, settings)
        if actset is None:
            builtin = ['mame'] if paths.mame_exe else []
            rows = profile.emulators.get_emulators()
        else:
            builtin, rows = usable_emulators(actset, profile.emulators, bool(paths.mame_exe))
    return [(name, '') for name in [*builtin, *(row['name'] for row in rows)] if name]


def _named_set(given, profile, settings) -> dict | None:
    """Return the set that ``given`` names, ``None`` without one or when it is not clear."""

    software_id = given.get('software_id')
    if 'set' not in given and not (software_id or '').isdecimal():
        return None
    args = SimpleNamespace(
        set=given.get('set'), software_id=None if software_id is None else int(software_id))
    try:
        return find_game(profile, args, settings.vgm_show_machine_list).actset
    except UsageError:
        return None


def settings(_request) -> list:
    """Return the names of the settings."""

    return [(field.name, '') for field in fields(SharedSettings)]


def setting_values(request) -> list | str:
    """Return the values of the setting in the line, for a path files or folders."""

    name = request.given.get('name', '')
    if name in path_settings():
        return FOLDERS if name.endswith('_dir') else FILES
    return [(value, '') for value in setting_choices(name)]
