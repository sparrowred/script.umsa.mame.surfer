"""ROM definitions of the Supermodel emulator (``Games.xml``).

Supermodel finds the game of a zip by the CRCs of its files. ``Games.xml``
belongs to the installed version and names every file of a game::

    <game name="scudau" parent="scud">
      <roms><region name="crom" stride="8" chunk_size="2" byte_swap="true">
        <file offset="0" name="epr-19734.20" crc32="0xBE897336" size="0x80000"/>
"""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET

from ..logging import log
from ..mame_xml import ROM_OPTIONAL, ROM_OWN, SetRom

GAMES_XML = 'Games.xml'

_memo: dict = {}


def is_supermodel(exe) -> bool:
    """Return whether the emulator ``exe`` is Supermodel."""

    return 'supermodel' in (exe or '').lower()


def find_games_xml(exe, working_dir='') -> str:
    """Return the ``Games.xml`` Supermodel would read, ``''`` when there is none.

    Its own order: ``Config`` in the working folder, on Linux then
    ``~/.supermodel`` and the XDG configuration folder; at last the folder
    of the program.
    """

    folders = [working_dir] if working_dir else []
    if sys.platform.startswith('linux'):
        home = os.path.expanduser('~')
        folders += [os.path.join(home, '.supermodel'), os.path.join(home, '.config', 'supermodel')]
        if os.environ.get('XDG_CONFIG_HOME'):
            folders.append(os.path.join(os.environ['XDG_CONFIG_HOME'], 'supermodel'))
    if os.path.dirname(exe or ''):
        folders.append(os.path.dirname(exe))
    for folder in folders:
        path = os.path.join(folder, 'Config', GAMES_XML)
        if os.path.isfile(path):
            return path
    return ''


def load_games(path):
    """Return ``{game: tuple of SetRom}`` of the ``Games.xml`` ``path``.

    Every game has all of its files, also those of its parent. Files of
    regions with ``required="false"`` are ``ROM_OPTIONAL``. The last file is
    kept until it changes; an unreadable one is logged and gives ``None``.
    """

    try:
        stat = os.stat(path)
        key = (path, stat.st_size, stat.st_mtime)
        if key not in _memo:
            games = _parse(ET.parse(path).getroot())
            _memo.clear()
            _memo[key] = games
        return _memo[key]
    except (OSError, ET.ParseError, ValueError) as error:
        log(f'UMSA supermodel: cannot read {path}: {error}', level='warning')
        return None


def _parse(root) -> dict:
    regions: dict = {}
    for game in root.findall('game'):
        regions.setdefault(game.get('name', ''), (game.get('parent'), _regions(game)))
    games = {}
    for name, (parent, own) in regions.items():
        merged = _merge(regions[parent][1], own) if parent in regions else own
        games[name] = tuple(
            SetRom(file.get('name', ''), int(file.get('crc32', '0'), 16),
                   int(file.get('size', '0'), 0), ROM_OWN if region['required'] else ROM_OPTIONAL)
            for region in merged.values() for file in region['files'])
    return games


def _regions(game) -> dict:
    """Return the regions of a ``<game>`` by name."""

    regions: dict = {}
    for element in game.iterfind('roms/region'):
        region = regions.setdefault(element.get('name', ''), {
            'required': element.get('required') != 'false',
            'merge': element.get('merge') != 'false',
            'files': [],
        })
        region['files'] += element.findall('file')
    return regions


def _offset(file) -> int:
    return int(file.get('offset', '0'), 0)


def _merge(parent, child) -> dict:
    """Return the regions of a clone: a file replaces the parent's at its offset.

    A region with ``merge="false"`` replaces the whole region of the parent.
    """

    merged = {}
    for name, region in {**child, **parent}.items():
        own = child.get(name)
        if own is None:
            merged[name] = region
        elif name not in parent or not own['merge']:
            merged[name] = own
        else:
            replaced = {_offset(file) for file in own['files']}
            merged[name] = {**region, 'files': own['files'] + [
                file for file in region['files'] if _offset(file) not in replaced]}
    return merged
