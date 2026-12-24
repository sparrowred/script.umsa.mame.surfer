"""Batocera system folders of MAME drivers and software lists, and the sets FBNeo knows."""

from __future__ import annotations

import os

_DATA = os.path.join(os.path.dirname(__file__), 'data')
DEFAULT_BATOCERA_MAPPING = os.path.join(_DATA, 'batocera.txt')
DEFAULT_FBNEO_SETS = os.path.join(_DATA, 'fbneo.txt')


def _lines(path: str) -> list[str]:
    """Return the lines without comments and empty ones, ``[]`` when the file cannot be read."""

    try:
        with open(path, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return []
    return [line for line in lines if line and not line.startswith('#')]


def load_batocera_mapping(mapping_file: str = DEFAULT_BATOCERA_MAPPING) -> dict[str, list[str]]:
    """Return ``{name: [Batocera folder, …]}`` from the mapping file.

    Lines are ``<folder>:<name>,<name>…``. A name is a MAME driver source
    (``snk/neogeo.cpp``), a software list (``nes.xml``) or a BIOS set
    (``naomi2``). A name of several lines can go to each of their folders,
    in the order of the file.
    The default file ships with Core.
    A missing or unreadable file gives ``{}``.
    """
    mapping: dict[str, list[str]] = {}
    for line in _lines(mapping_file):
        folder, separator, names = line.partition(':')
        if not separator:
            continue
        for name in filter(None, (part.strip() for part in names.split(','))):
            folders = mapping.setdefault(name, [])
            if folder.strip() not in folders:
                folders.append(folder.strip())
    return mapping


def load_fbneo_sets(sets_file: str = DEFAULT_FBNEO_SETS) -> frozenset[str]:
    """Return the arcade sets FBNeo knows (one name per line), empty without a readable file."""

    return frozenset(_lines(sets_file))
