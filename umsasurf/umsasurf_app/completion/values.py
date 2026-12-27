"""Values from the databases and the settings, for the attribute ``completer`` of an argument."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

from umsa_core.library import open_profile
from umsa_core.settings import SharedSettings, path_settings, setting_choices

from ..errors import UsageError
from ..library.emulators import usable_emulators
from ..library.filters import CATEGORIES, filter_entries
from ..library.find import Game, find_game
from ..library.folder_tree import folder_nodes, folders_on_level
from ..library.personal import read_personal
from ..library.settings import emulation_paths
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


def folders(request) -> list:
    """Return the folders on the level of what is typed; one that holds others ends with a slash."""

    typed = request.typed
    with _profile(request) as profile:
        nodes = [*read_personal(profile).folders(),
                 *folder_nodes(profile.gamelist.folders(profile.gamelist.all_software()))]
    # upper and lower case stay as they are typed: the shell goes on from there
    return [(f"{typed}{path[len(typed):]}{'/' if node.children else ''}", '')
            for path, node in folders_on_level(nodes, typed)]


def emulators(request) -> list:
    """Return the emulators of the game in the line, without a game all configured ones."""

    host = _home(request).host()
    settings = host.settings()
    paths = emulation_paths(settings)
    with open_profile(host.paths) as profile:
        game = _named_game(request.given, profile, settings)
        if game is None:
            builtin = ['mame'] if paths.mame_exe else []
            rows = profile.emulators.get_emulators()
        else:
            builtin, rows = usable_emulators(
                game.actset, profile.emulators, bool(paths.mame_exe))
    return [(name, '') for name in [*builtin, *(row['name'] for row in rows)] if name]


def configured_emulators(request) -> list:
    """Return the names of the configured emulators."""

    with _profile(request) as profile:
        return [(row['name'], row['exe']) for row in profile.emulators.get_emulators()
                if row['name']]


def links(request) -> list:
    """Return the software lists and the MAME drivers."""

    if len(request.typed) < MIN_LETTERS:
        return []
    with _profile(request) as profile:
        lists = [(row['id'], row['name']) for row in profile.games.get_swl()
                 if row['id'] != ARCADE_LIST]
        return lists + [(row['source'], '') for row in profile.games.get_source() if row['source']]


def filter_entry(request) -> list:
    """Return the categories of a filter, behind one its entries."""

    if not request.taken:
        return [(name, '') for name in CATEGORIES]
    if request.taken[0] not in CATEGORIES:
        return []
    with _profile(request) as profile:
        return [(entry.name, entry.title if entry.title != entry.name else '')
                for entry in filter_entries(profile.games, request.taken[0])]


def texts(request) -> list:
    """Return the names of the texts about the game in the line."""

    host = _home(request).host()
    with open_profile(host.paths) as profile:
        game = _named_game(request.given, profile, host.settings())
        return [] if game is None else [(name, '') for name in ('all', *game.texts)]


def _named_game(given, profile, settings) -> Game | None:
    """Return the game that ``given`` names, ``None`` without one or when it is not clear."""

    software_id = given.get('software_id')
    if 'set' not in given and not (software_id or '').isdecimal():
        return None
    args = SimpleNamespace(
        set=given.get('set'), software_id=None if software_id is None else int(software_id))
    try:
        return find_game(profile, args, settings.vgm_show_machine_list)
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
