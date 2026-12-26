"""What the profile knows about a game, as lines of a name and a value."""

from __future__ import annotations

from umsa_core.emulation_status import marker_names
from umsa_core.game_labels import make_time_nice
from umsa_core.launch.emulator_choice import SCOPE_SET, SCOPE_SOURCE, SCOPE_SWL, default_emulator


def info_lines(profile, game, mame_available: bool) -> list[tuple[str, str]]:
    """Return ``(name, value)`` of everything known about ``game`` (``library.find.Game``)."""

    actset = game.actset
    lines = [
        ('set', set_label(actset)),
        ('year', actset['year']),
        ('publisher', actset['publisher']),
        ('list', actset['swl_description']),
        ('system', actset['machine_label']),
        ('driver', actset['driver']),
        ('category', actset['category']),
        ('players', actset['nplayers']),
        ('emulation', _emulation(actset)),
        # without a ROM scan every set counts as found
        ('ROMs', '' if actset['found'] else 'not found by the ROM scan'),
        ('favourite', set_label(game.favourite) if game.favourite else ''),
        ('starts with', _starts_with(actset, profile.emulators, mame_available)),
        ('played', _played(game.machines)),
    ]
    return [(name, str(value)) for name, value in lines if value]


def set_label(set_info) -> str:
    return f"{set_info['swl_name']}/{set_info['name']}"


def _emulation(actset) -> str:
    own, system = marker_names(actset['emulation_status'], actset['system_emulation_status'])
    return f'{own}, the system {system}' if system else own


def _starts_with(actset, emulators, mame_available) -> str:
    emulator, scope = default_emulator(actset, emulators, mame_available)
    why = {SCOPE_SET: 'default of this set',
           SCOPE_SWL: f"default of the list {actset['swl_name']}",
           SCOPE_SOURCE: f"default of the driver {actset['source']}"}.get(scope, 'automatic')
    return f"{emulator['name']} ({why})"


def _played(machines) -> str:
    """Return how often, how long and when any set of the game was played, ``''`` for never."""

    played = [set_info['last_played'] for machine in machines for set_info in machine
              if set_info['last_played']]
    if not played:
        return ''
    count = sum(status['play_count'] for status in played)
    seconds = sum(status['time_played2'] or 0 for status in played)
    last = max(status['last_played'] or '' for status in played)
    return f"{count}x, {make_time_nice(seconds)}, last {last}"
