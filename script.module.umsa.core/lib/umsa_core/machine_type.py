"""Machine type of a MAME set, derived from its umsa.db category.

Kodi-free. The software list ``mame`` holds arcade games, but also handhelds,
pinballs, slot machines and hardware; the type names what the set runs on.
Sets of other software lists have no type: their machine is a set of its own.
"""

from __future__ import annotations

from typing import NamedTuple

ARCADE = 'Arcade'
BOARD_GAME = 'Board Game'
ELECTROMECHANICAL = 'Electromechanical'
GAMBLING = 'Gambling'
GAME_CONSOLE = 'Game Console'
HANDHELD = 'Handheld'
MEDAL_GAME = 'Medal Game'
PINBALL = 'Pinball'
REDEMPTION_GAME = 'Redemption Game'
SLOT_MACHINE = 'Slot Machine'
TV_GAME = 'Plug & Play TV Game'
WATCH = 'Watch'

NOT_CLASSIFIED = 'Not Classified'

_SEPARATOR = ' / '
_MATURE = ' * Mature *'

# Game groups that are a type of their own; every other group is an arcade game.
_GAME_GROUPS = (ELECTROMECHANICAL, GAMBLING, GAME_CONSOLE, HANDHELD, MEDAL_GAME,
                REDEMPTION_GAME, SLOT_MACHINE, WATCH)

# Games sold as a device, shown with a picture of the set itself.
_DEVICE_GAMES = (GAME_CONSOLE, HANDHELD, TV_GAME, WATCH)

# Hardware groups that say less than their subcategory (``Drum Machine``).
_COLLECTIVE_GROUPS = ('Electromechanical', 'Misc.', 'Music Player', 'Musical Instrument',
                      'Musical Instrument Accessory', 'Player', 'System', 'Utilities')
_VAGUE_SUBCATEGORIES = ('', 'Instruments', 'Misc.', 'Unknown')


class MachineType(NamedTuple):
    """Type of a MAME set.

    Attributes:
        label: Short English name (``Handheld``, ``Drum Machine``).
        own_picture: Whether the cabinet picture of the set shows the machine;
            ``False`` for the types with a generic picture.
    """

    label: str
    own_picture: bool


def machine_type(category: str | None, is_hardware) -> MachineType:
    """Return the type for a category name and its hardware flag.

    An unknown or missing category of a game is ``Arcade``.
    """

    group, _, rest = (category or '').replace(_MATURE, '').partition(_SEPARATOR)
    subcategory = rest.partition(_SEPARATOR)[0]
    if is_hardware:
        collective = group in _COLLECTIVE_GROUPS and subcategory not in _VAGUE_SUBCATEGORIES
        return MachineType(subcategory if collective else group, True)
    if group == BOARD_GAME and subcategory.endswith((' Machine', ' Console')):
        return MachineType(subcategory, True)
    label = _game_label(group, subcategory)
    return MachineType(label, label in _DEVICE_GAMES)


def _game_label(group: str, subcategory: str) -> str:
    if subcategory == 'Reels':
        return SLOT_MACHINE
    # "Arcade / Pinball" is a video game, the real tables are electromechanical.
    if group == ELECTROMECHANICAL and subcategory == 'Pinball':
        return PINBALL
    if group == HANDHELD and subcategory.startswith("Plug n' Play"):
        return TV_GAME
    return group if group in _GAME_GROUPS else ARCADE


def machine_type_of_row(row) -> MachineType:
    """Return the type for a row with the columns ``game_repository.MACHINE_TYPE_COLUMNS``.

    A set without a classification takes the one of its parent.
    """

    if row['category'] == NOT_CLASSIFIED and row['parent_category']:
        return machine_type(row['parent_category'], row['parent_category_flag'])
    return machine_type(row['category'], row['category_flag'])


def machine_type_fields(row, swl_name: str, system_abbr: str | None) -> dict:
    """Return ``machine_type``, ``is_machine`` and ``system_abbr`` of a set dict.

    ``system_abbr`` is the abbreviation of the software list ``swl_name``;
    a MAME set shows its type instead. ``is_machine`` is ``True`` for a MAME
    set shown with its own cabinet picture. Other lists have no type
    (``None``). ``row`` as in :func:`machine_type_of_row`.
    """

    if swl_name != 'mame':
        return {'machine_type': None, 'is_machine': False, 'system_abbr': system_abbr}
    mame_type = machine_type_of_row(row)
    return {'machine_type': mame_type.label, 'is_machine': mame_type.own_picture,
            'system_abbr': mame_type.label}
