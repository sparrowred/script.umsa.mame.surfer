"""Batocera folder mapping of MAME drivers and software lists."""

from __future__ import annotations

import os

DEFAULT_BATOCERA_MAPPING = os.path.join(
    os.path.dirname(__file__), 'data', 'batocera-dir-struct-map.txt')


def load_batocera_mapping(mapping_file: str = DEFAULT_BATOCERA_MAPPING) -> dict[str, str]:
    """Return ``{driver source or '<swl>.xml': Batocera folder}`` from the mapping file.

    Lines are ``<folder>:<name>,<name>…``; the first mapping of a name wins.
    The default file ships with Core.
    A missing or unreadable file gives ``{}``.
    """
    mapping: dict[str, str] = {}
    try:
        with open(mapping_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.rstrip()
                if not line or line[0] == '#':
                    continue
                if ':' not in line:
                    continue
                bato, fmame = line.split(':', 1)
                for mame_name in fmame.split(','):
                    mame_name = mame_name.strip()
                    if mame_name and mame_name not in mapping:
                        mapping[mame_name] = bato.strip()
    except OSError:
        pass
    return mapping
