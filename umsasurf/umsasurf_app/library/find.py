"""Find a game or a saved filter by what was typed."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.music_lists import visible_machines

from ..terminal.output import UsageError


@dataclass(frozen=True)
class Game:
    """A game with all its sets.

    Attributes:
        machines: One list of set infos per machine, also the music sets the
            frontend hides; ``media`` of a set are its artwork rows.
        actset: The set that was named; for an ID the one the frontend would open.
    """

    machines: list
    actset: dict


def find_game(profile, args, show_music: bool) -> Game:
    """Return the game of ``arguments.add_game_arguments``.

    ``show_music`` is the setting ``vgm_show_machine_list``.

    Raises:
        UsageError: The game is unknown or its name is ambiguous.
    """

    if args.software_id is None:
        info = _set_by_name(profile.games, args.set)
        machines, pos_machine, pos_set = _machines(profile, info['software_id'], info['set_id'])
        return Game(machines, machines[pos_machine][pos_set])
    machines, pos_machine, pos_set = _machines(profile, args.software_id)
    if not machines:
        raise UsageError(f'there is no game with the ID {args.software_id}')
    visible, pos_machine, pos_set = visible_machines(machines, pos_machine, pos_set, show_music)
    return Game(machines, visible[pos_machine][pos_set])


def _machines(profile, software_id, set_id=None) -> tuple:
    """Return ``(machines, position of the machine, position of the set)`` with ``media``."""

    machines, pos_machine, pos_set, _dats, artwork = profile.software.get_all_for_software(
        software_id, set_id=set_id)
    for machine in machines:
        for set_info in machine:
            set_info['media'] = artwork.get(set_info['id'], ())
    return machines, pos_machine, pos_set


def _set_by_name(games, text: str) -> dict:
    """Return the info dict of the set ``text`` (``SET`` or ``LIST/SET``) names.

    Raises:
        UsageError: There is none, or several and none of them is an arcade set.
    """

    swl_name, slash, set_name = text.partition('/')
    found = []
    if slash and games.get_swl_info(swl_name):
        found = games.find_sets(set_name, swl_name)
    # set names of the GB64 lists contain slashes
    found = found or games.find_sets(text)
    if not found:
        raise UsageError(f'there is no set {text!r}')
    if len(found) > 1 and found[0]['swl'] != 'mame':
        names = '\n'.join(f"  {info['swl']}/{text}  {info['label']}" for info in found)
        raise UsageError(f'{text!r} is in several software lists, choose one:\n{names}')
    return found[0]


def filter_selections(profile, name: str) -> dict:
    """Return the selections of the saved filter ``name``.

    Raises:
        UsageError: There is no such filter.
    """

    names = profile.history.list_filter_names()
    if name not in names:
        raise UsageError(f"no filter {name!r}, there are: {', '.join(names)}")
    return profile.history.load_filter_selections(name)
