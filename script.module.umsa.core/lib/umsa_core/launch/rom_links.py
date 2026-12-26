"""Download sources of missing ROMs: the file ``romlinks.txt`` of the Core profile.

One line per collection, the URLs separated by ``;``; the archive path of the
set is URL-encoded (``/`` kept) and appended to a URL (``%2F`` in a URL is an
encoded ``/``)::

    mame:https://example.org/roms/;https://mirror.example.org/mame/
    swl:
    gb64:https://example.org/gb64/Games/
    whdload:https://example.org/whdload/
"""

from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import quote

from ..logging import log
from ..mame_xml import required_rom_zips
from .rom_cache import find_in_rompath, software_chain
from .rom_finder import NONMAME, relative_name

LINK_KEYS = ('mame', 'swl', 'gb64', 'exodos', 'whdload')


@dataclass(frozen=True)
class RomDownload:
    """One archive to download.

    Attributes:
        name: Archive path below the collection root, also appended to every URL.
        urls: Full URLs, tried in this order.
        target: Path of the archive in the ROM cache.
    """

    name: str
    urls: tuple
    target: str


def parse_rom_links(text):
    """Return ``{key: [base URL, ...]}`` of the ``romlinks.txt`` content ``text``.

    Empty values, comment lines (``#``) and lines without ``:`` are skipped;
    an unknown key is logged and skipped. A key given twice keeps the URLs
    of both lines.
    """

    links: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or ':' not in line:
            continue
        key, _, value = line.partition(':')
        key = key.strip().lower()
        if key not in LINK_KEYS:
            log(f'UMSA romlinks: unknown key {key!r} skipped', level='warning')
            continue
        urls = [url.strip() for url in value.split(';') if url.strip()]
        if urls:
            links.setdefault(key, []).extend(urls)
    return links


def load_rom_links(path):
    """Return the links of the file ``path`` (:func:`parse_rom_links`); ``{}`` when it is missing or unreadable."""

    try:
        with open(path, encoding='utf-8-sig') as handle:
            text = handle.read()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as error:
        log(f'UMSA romlinks: cannot read {path}: {error}', level='warning')
        return {}
    return parse_rom_links(text)


def link_key(swl_name):
    """Return the ``romlinks.txt`` key of the software list ``swl_name``."""

    swl_name = swl_name or ''
    if swl_name == 'mame':
        return 'mame'
    if swl_name.startswith('gb64_'):
        return 'gb64'
    if swl_name == 'exodos':
        return 'exodos'
    if 'whdload' in swl_name:
        return 'whdload'
    return 'swl'


def _download(links, key, relative, target):
    """Return the :class:`RomDownload` of ``relative``, ``None`` without URLs of ``key``."""

    if links is None:
        return RomDownload(relative, (), target)
    bases = links.get(key) or []
    if not bases or not relative:
        return None
    # set names are plain; eXoDOS archive names carry spaces and brackets
    name = quote(relative, safe="/()!,'-_.~")
    return RomDownload(relative, tuple(base + name for base in bases), target)


def _missing(rel, rom_paths, layout, swl_name, set_name, source=None):
    return (find_in_rompath(rel.replace('/', os.sep), rom_paths) is None
            and layout.find_archive(swl_name, set_name, posixpath.basename(rel), source) is None)


def download_plan(emurun, links, layout, rom_paths=(), index=None, machine=None,
                  is_complete=lambda _swl, _name: False):
    """Return the :class:`RomDownload` list that fills the missing files of the set of ``emurun``.

    The set itself first (when its archive is in neither ``rom_paths`` nor
    the cache), then for MAME the parent, BIOS and device sets with ROMs of
    the machine index ``index`` (without an index the parent ``set_clone``),
    for a software list its parents and required software (``hashpath`` in
    ``emurun.hash_paths``) and, with ``machine`` (a MAME start), the missing
    sets of that machine. Everything goes where the ROM cache puts it
    (``layout``, a ``CacheLayout``). Sets without URLs are left out; with
    ``links`` ``None`` every missing one is listed, without URLs.
    ``is_complete(list, set)`` tells whether the archives at hand have every
    file of a set: a merged parent zip holds its clones, a non-merged zip its
    parent, BIOS and device files. Then nothing of that set is missing.
    """

    swl_name = emurun.swl_name or ''
    set_name = emurun.set_name or ''
    plan = []
    # one read of MAME's file list per set
    complete = lru_cache(maxsize=None)(is_complete)

    def add(key, rel, target):
        if any(entry.target == target for entry in plan):
            return
        entry = _download(links, key, rel, target)
        if entry is not None:
            plan.append(entry)

    relative = relative_name(emurun)
    if relative:
        target = layout.archive_path(
            swl_name, set_name, posixpath.basename(relative), emurun.source)
        nonmame = swl_name in NONMAME
        if (_missing(relative, () if nonmame else rom_paths, layout, swl_name, set_name,
                     emurun.source)
                and (nonmame or not complete(swl_name, set_name))):
            add(link_key(swl_name), relative, target)
    if swl_name in NONMAME:
        return plan

    def add_machine_sets(name, own_source):
        names = required_rom_zips(index, name) if index is not None else [name]
        for other in names:
            rel = f'{other}.zip'
            source = own_source if other == name else None
            if (_missing(rel, rom_paths, layout, 'mame', other, source)
                    and not complete('mame', name)):
                add('mame', rel, layout.archive_path('mame', other, rel, source))

    if swl_name == 'mame':
        if index is not None:
            add_machine_sets(set_name, emurun.source)
        elif emurun.set_clone and emurun.set_clone != set_name:
            add_machine_sets(emurun.set_clone, None)
        return plan

    (_swl, _name, software), *needed = software_chain(
        emurun.hash_paths or [], swl_name, set_name)
    for swl, name, _entry in needed:
        rel = f'{swl}/{name}.zip'
        parent = swl == swl_name and software is not None and name == software.cloneof
        if (_missing(rel, rom_paths, layout, swl, name)
                and not (parent and complete(swl_name, set_name))):
            add('swl', rel, layout.archive_path(swl, name, f'{name}.zip'))
    if machine:
        add_machine_sets(machine, emurun.source)
    return plan
