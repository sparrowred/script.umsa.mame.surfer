"""Readable labels of software lists: medium and variant instead of the short name.

Pure functions. The short name stays the key for logic and logs; these labels
are for display only.
"""

from __future__ import annotations

from umsa_core.swl_medium import (
    MEDIUM_CARD,
    MEDIUM_CARTRIDGE,
    MEDIUM_CASSETTE,
    MEDIUM_CD,
    MEDIUM_DVD,
    MEDIUM_FLOPPY,
    MEDIUM_HDD,
    MEDIUM_QUICKLOAD,
    MEDIUM_ROM,
    MEDIUM_SNAPSHOT,
    VARIANT_525,
    VARIANT_CRACKED,
    VARIANT_MISC,
    VARIANT_ORIGINAL,
    medium_of,
    variant_of,
)

from . import strings as S
from .strings import tr

MAME_LIST = 'mame'
SYSTEM_SEPARATOR = ' · '

MEDIUM_STRINGS = {
    MEDIUM_CARTRIDGE: S.SWL_MEDIUM_CARTRIDGE,
    MEDIUM_FLOPPY: S.SWL_MEDIUM_FLOPPY,
    MEDIUM_CASSETTE: S.SWL_MEDIUM_CASSETTE,
    MEDIUM_CD: S.SWL_MEDIUM_CD,
    MEDIUM_DVD: S.SWL_MEDIUM_DVD,
    MEDIUM_HDD: S.SWL_MEDIUM_HDD,
    MEDIUM_CARD: S.SWL_MEDIUM_CARD,
    MEDIUM_QUICKLOAD: S.SWL_MEDIUM_QUICKLOAD,
    MEDIUM_SNAPSHOT: S.SWL_MEDIUM_SNAPSHOT,
    MEDIUM_ROM: S.SWL_MEDIUM_ROM,
}

VARIANT_STRINGS = {
    VARIANT_ORIGINAL: S.SWL_VARIANT_ORIGINAL,
    VARIANT_MISC: S.SWL_VARIANT_MISC,
    VARIANT_CRACKED: S.SWL_VARIANT_CRACKED,
    VARIANT_525: S.SWL_VARIANT_525,
}


def _label(name, system_abbr, description, medium, variant, with_system):
    """Return the label of one software list from its parts."""
    if name == MAME_LIST:
        return system_abbr or name
    if medium in MEDIUM_STRINGS:
        label = tr(MEDIUM_STRINGS[medium])
        if variant in VARIANT_STRINGS:
            label = f"{label}, {tr(VARIANT_STRINGS[variant])}"
    else:
        return description or name
    if with_system and system_abbr:
        label = f"{system_abbr}{SYSTEM_SEPARATOR}{label}"
    return label


def swl_label(set_info, with_system=False) -> str:
    """Return the readable label of the software list of a set.

    ``Floppy, original``, with ``with_system`` ``C64 · Floppy, original``.
    A list without a recognised medium shows its description (the short name
    when that is empty); a MAME set shows its machine type (``Arcade``, ``Handheld``).
    """
    return _label(
        set_info['swl_name'], set_info.get('system_abbr'),
        set_info.get('swl_description'), set_info.get('swl_medium'),
        set_info.get('swl_variant'), with_system)


def set_list_labels(sets) -> list:
    """Return the software list labels of one set list; arcade sets get ``''``.

    Different lists with the same label get ``, <short name>`` appended
    (except the first one), so that the entries stay distinguishable.
    """
    owners = {}
    labels = []
    for set_info in sets:
        if set_info['swl_name'] == MAME_LIST:
            labels.append('')
            continue
        label = swl_label(set_info)
        owner = owners.setdefault(label, set_info['swl_name'])
        if owner != set_info['swl_name']:
            label = f"{label}, {set_info['swl_name']}"
        labels.append(label)
    return labels


def swl_info_label(info) -> str:
    """Return the label with system of a ``get_swl_info`` dict."""
    name = info['name']
    description = info.get('description')
    return _label(
        name, info.get('system_abbr'), description,
        medium_of(name, description), variant_of(name), True)
