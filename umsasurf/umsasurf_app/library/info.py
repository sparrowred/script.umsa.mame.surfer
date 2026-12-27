"""What the profile knows about a game, as lines of a name and a value."""

from __future__ import annotations

from umsa_core.artwork import COVER_FLYER_ART_TYPES, archive_location, resolve_artwork_path
from umsa_core.emulation_status import marker_names
from umsa_core.game_labels import make_time_nice
from umsa_core.launch.emulator_choice import SCOPE_SET, SCOPE_SOURCE, SCOPE_SWL, default_emulator

# the kinds of pictures by the type of their artwork rows, the most telling one first
PICTURES = {'snap': 'Snapshot', 'titles': 'Title', 'covers': 'Cover', 'cabinets': 'Cabinet',
            'flyers': 'Flyer'}
# titles of the info texts (``dat_texts.shown_texts``) as MAME writes them; the others are titles already
TEXT_TITLES = {'history': 'History', 'mameinfo': 'MAMEinfo', 'messinfo': 'MESSinfo', 'sysinfo': 'Sysinfo',
               'gameinit': 'Gameinit', 'command': 'Command', 'mamescore': 'Mamescore'}
# the kinds of pictures on the tiles; a set has a flyer or a cover, so these are one
TILE_PICTURES = {'snap': 'Snapshot', 'titles': 'Title', 'covers': 'Cover / Flyer',
                 'cabinets': 'Cabinet'}
_TILE_TYPES = {'covers': COVER_FLYER_ART_TYPES}
# pictures of a screen: their pixels are not square
SCREENS = ('snap', 'titles')


def info_lines(profile, game, mame_available: bool) -> list[tuple[str, str]]:
    """Return ``(name, value)`` of everything known about ``game`` (``library.find.Game``)."""

    actset = game.actset
    lines = [
        ('set', set_label(actset)),
        ('year', actset['year']),
        ('publisher', actset['publisher']),
        ('list', actset['swl_description']),
        ('system', actset['machine_label']),
        ('also on', ', '.join(other_systems(actset, game.machines))),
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


def other_systems(actset, machines) -> list[str]:
    """Return the other systems the software of ``actset`` exists on, by name."""

    systems = {info['machine_label'] for machine in machines for info in machine
               if info['software_id'] == actset['software_id']}
    return sorted(filter(None, systems - {actset['machine_label']}), key=str.casefold)


def find_pictures(actset, sets) -> dict[str, tuple]:
    """Return ``(artwork row, set it belongs to)`` by the type of the picture.

    The other ``sets`` of the same software lend what ``actset`` does not
    have, first those of the same system.
    """

    found: dict = {}
    for owner in _owners(actset, sets):
        for art in owner['media']:
            if art['type'] in PICTURES:
                found.setdefault(art['type'], (art, owner))
    return {kind: found[kind] for kind in PICTURES if kind in found}


def find_tile_picture(actset, sets, kind: str) -> tuple | None:
    """Return ``(artwork row, set it belongs to)`` for the tile of ``actset``, ``None`` without one.

    Args:
        sets: Lend what ``actset`` does not have, as in :func:`find_pictures`.
        kind: A key of :data:`TILE_PICTURES`.
    """

    for owner in _owners(actset, sets):
        for art_type in _TILE_TYPES.get(kind, (kind,)):
            for art in owner['media']:
                if art['type'] == art_type:
                    return art, owner
    return None


def _owners(actset, sets) -> list:
    """Return ``actset`` and the other ``sets`` of its software, first those of the same system."""

    return [actset, *sorted((info for info in sets if info['id'] != actset['id']
                             and info['software_id'] == actset['software_id']),
                            key=lambda info: info['swl_name'] != actset['swl_name'])]


def picture_lines(game, roots) -> list[tuple[str, str]]:
    """Return ``(kind, file)`` of the pictures of ``game``, for one in an archive ``archive: member``.

    ``roots`` are the ``SharedSettings.artwork_roots``; nobody looks whether
    the files are there.
    """

    lines = []
    sets = [info for machine in game.machines for info in machine]
    for kind, (art, owner) in find_pictures(game.actset, sets).items():
        if art.get('archive_member'):
            place = ': '.join(archive_location(art, roots) or ())
        else:
            place = resolve_artwork_path(art, owner, roots)
        if place:
            lines.append((PICTURES[kind].lower(), place))
    return lines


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
