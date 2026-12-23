"""Reader for MAME software-list XML files (``hash/<swl>.xml``).

Finds one software entry without parsing the whole file and returns it as
plain dataclasses. Numbers keep MAME's notation (``0x`` hex or decimal).
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .logging import log

MEMO_LIMIT = 32


@dataclass(frozen=True)
class Rom:
    """One ``rom`` element; ``name`` is ``None`` for reload, continue and fill entries."""

    name: str | None
    size: int
    crc: str | None
    sha1: str | None
    offset: int
    loadflag: str | None
    value: int | None


@dataclass(frozen=True)
class DataArea:
    """One ``dataarea`` with its ROM entries."""

    name: str
    size: int
    width: int | None
    endianness: str | None
    roms: tuple


@dataclass(frozen=True)
class Disk:
    """One ``disk`` (CHD) of a ``diskarea``."""

    name: str
    sha1: str | None


@dataclass(frozen=True)
class DiskArea:
    """One ``diskarea`` with its disks."""

    name: str
    disks: tuple


@dataclass(frozen=True)
class Part:
    """One ``part`` (cartridge, floppy, tape, ...) of a software entry."""

    name: str
    interface: str
    features: dict
    dataareas: tuple
    diskareas: tuple


@dataclass(frozen=True)
class Software:
    """One ``software`` entry with its metadata and parts.

    Attributes:
        supported: The ``supported`` attribute (``yes``, ``partial``, ``no``);
            ``""`` when the entry has none (MAME then means ``yes``).
        notes: The text of ``<notes>``, ``""`` without one.
    """

    name: str
    cloneof: str | None
    description: str
    year: str
    publisher: str
    info: dict
    sharedfeat: dict
    parts: tuple
    supported: str = ''
    notes: str = ''


@dataclass(frozen=True)
class SoftwareFiles:
    """The dumped files of one software entry, for a check of a whole list.

    Attributes:
        crcs: CRC32 of every dumped ROM.
        disks: Names of the dumped CHDs.
    """

    cloneof: str | None
    crcs: frozenset
    disks: tuple


_memo: dict = {}
_MISSING = object()


def find_hash_file(hash_paths, swl):
    """Return the first ``<dir>/<swl>.xml`` of ``hash_paths`` that exists, else ``None``."""

    for directory in hash_paths or ():
        path = os.path.join(directory, swl + '.xml')
        if os.path.isfile(path):
            return path
    return None


def _number(text, default=0):
    """Parse a MAME number: ``0x`` prefix is hex, anything else decimal."""

    text = (text or '').strip()
    if not text:
        return default
    return int(text, 16) if text[:2].lower() == '0x' else int(text)


def _lower(text):
    return text.lower() if text else None


def _name_values(element, tag):
    """Return ``{name: value}`` of the child elements ``tag``."""

    return {child.get('name', ''): child.get('value', '') for child in element.findall(tag)}


def _rom(element):
    value = element.get('value')
    return Rom(
        name=element.get('name'),
        size=_number(element.get('size')),
        crc=_lower(element.get('crc')),
        sha1=_lower(element.get('sha1')),
        offset=_number(element.get('offset')),
        loadflag=element.get('loadflag'),
        value=_number(value) if value else None,
    )


def _data_area(element):
    width = element.get('width')
    return DataArea(
        name=element.get('name', ''),
        size=_number(element.get('size')),
        width=_number(width) if width else None,
        endianness=element.get('endianness'),
        roms=tuple(_rom(rom) for rom in element.findall('rom')),
    )


def _disk_area(element):
    return DiskArea(
        name=element.get('name', ''),
        disks=tuple(Disk(disk.get('name', ''), _lower(disk.get('sha1')))
                    for disk in element.findall('disk')),
    )


def _part(element):
    return Part(
        name=element.get('name', ''),
        interface=element.get('interface', ''),
        features=_name_values(element, 'feature'),
        dataareas=tuple(_data_area(area) for area in element.findall('dataarea')),
        diskareas=tuple(_disk_area(area) for area in element.findall('diskarea')),
    )


def _software(element):
    return Software(
        name=element.get('name', ''),
        cloneof=element.get('cloneof'),
        description=element.findtext('description') or '',
        year=element.findtext('year') or '',
        publisher=element.findtext('publisher') or '',
        info=_name_values(element, 'info'),
        sharedfeat=_name_values(element, 'sharedfeat'),
        parts=tuple(_part(part) for part in element.findall('part')),
        supported=element.get('supported', ''),
        notes=(element.findtext('notes') or '').strip(),
    )


def _parse(hash_file, name):
    """Return the software ``name`` of ``hash_file`` or ``None``; stops at the match."""

    try:
        for _event, element in ET.iterparse(hash_file):
            if element.tag != 'software':
                continue
            if element.get('name') == name:
                return _software(element)
            # nes.xml is several MB: drop every entry once it was looked at.
            element.clear()
    except (ET.ParseError, ValueError, OSError) as error:
        log(f'UMSA swl_xml: cannot read {hash_file}: {error}', level='warning')
    return None


def load_software(hash_file, name):
    """Return the :class:`Software` ``name`` of the hash file, ``None`` when it is missing.

    A file that cannot be read or parsed (before the match) also gives
    ``None``. Results are remembered per file version, so the same set is
    parsed once.
    """

    try:
        key = (hash_file, os.stat(hash_file).st_mtime_ns, name)
    except OSError:
        return None
    # Another thread may clear the memo at any time, so never read a key back.
    software = _memo.get(key, _MISSING)
    if software is _MISSING:
        software = _parse(hash_file, name)
        if len(_memo) >= MEMO_LIMIT:
            _memo.clear()
        _memo[key] = software
    return software


def load_list_files(hash_file, is_cancelled=lambda: False) -> dict | None:
    """Return ``{set name: SoftwareFiles}`` of a whole hash file.

    ``None`` when the file cannot be read or parsed, or when
    ``is_cancelled()`` was true meanwhile.
    """

    files = {}
    try:
        for _event, element in ET.iterparse(hash_file):
            if element.tag != 'software':
                continue
            if is_cancelled():
                return None
            files[element.get('name', '')] = SoftwareFiles(
                cloneof=element.get('cloneof'),
                crcs=frozenset(int(rom.get('crc', ''), 16)
                               for rom in element.iterfind('part/dataarea/rom') if rom.get('crc')),
                disks=tuple(disk.get('name', '')
                            for disk in element.iterfind('part/diskarea/disk')
                            if disk.get('status') != 'nodump'),
            )
            element.clear()
    except (ET.ParseError, ValueError, OSError) as error:
        log(f'UMSA swl_xml: cannot read {hash_file}: {error}', level='warning')
        return None
    return files
