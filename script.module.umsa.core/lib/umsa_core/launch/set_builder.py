"""Complete ROM sets for emulators that start one archive.

A split clone holds only what differs from its parent, a merged clone only
exists inside its parent's zip, and BIOS and device files are sets of their
own. :func:`plan_set` looks for the files of a set by CRC in the archives at
hand, :func:`build_set` writes them into one zip. The kind of the ROM set
collection is never asked for: the content of the archives decides.
"""

from __future__ import annotations

import os
import zlib
from dataclasses import dataclass, field
from functools import partial
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from ..logging import log
from ..mame_xml import ROM_BIOS, ROM_DEVICE, ROM_MERGED, ROM_OWN, SetRom
from .rom_cache import (
    COPY_BLOCK_SIZE,
    PART_SUFFIX,
    CopyProgress,
    _remove_part,
    _rename,
    archive_members,
    copy_to_cache,
)

LOGGED_NAMES = 10


@dataclass
class SetPlan:
    """Where the files of a set come from.

    Attributes:
        members: ``{name in the new zip: (archive, ZipInfo)}``.
        missing: ROMs in none of the archives.
        complete_archive: The set's own zip when nothing has to be added to it, else ``''``.
        bios_missing: The set has BIOS versions and none was found.
    """

    members: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    complete_archive: str = ''
    bios_missing: bool = False
    _names: dict = field(default_factory=dict)

    @property
    def startable(self) -> bool:
        """Every file that belongs to the set alone was found."""
        return bool(self.members) and not self.misses(ROM_OWN)

    @property
    def complete(self) -> bool:
        """Every file was found; of several BIOS versions one is enough."""
        return (self.startable and not self.bios_missing
                and not self.misses(ROM_MERGED, ROM_DEVICE))

    def misses(self, *roles) -> bool:
        """Return whether a file with one of ``roles`` was not found."""
        return any(rom.role in roles for rom in self.missing)

    def add(self, name, archive, info) -> None:
        """Add a file under ``name``; another file of that name gets a folder of its own."""

        known = self._names.setdefault(name.lower(), info.CRC)
        if known != info.CRC:
            # emulators find the file by its CRC
            name = f'{info.CRC:08x}/{name}'
        self.members[name] = (archive, info)


def software_roms(software) -> tuple:
    """Return the :class:`umsa_core.mame_xml.SetRom` files of a ``swl_xml.Software``."""

    return tuple(
        SetRom(rom.name, int(rom.crc, 16), rom.size)
        for part in software.parts for area in part.dataareas for rom in area.roms
        if rom.name and rom.crc)


def plan_set(roms, own, others, exact=False) -> SetPlan:
    """Return the :class:`SetPlan` of the files ``roms``.

    Args:
        roms: :class:`umsa_core.mame_xml.SetRom` of the complete set.
        own: The set's own zip, ``None`` without one.
        others: Archives of parent, BIOS and device sets, searched in this order.
        exact: Nothing but ``roms`` may be in the zip, for an emulator that
            takes other files as another game. Otherwise a zip of its own
            with more files counts as complete.
    """

    plan = SetPlan()
    by_crc: dict = {}
    own_crcs: set = set()
    for archive in ([own] if own else []) + list(others):
        for info in archive_members(archive):
            by_crc.setdefault(info.CRC, (archive, info))
            if archive == own:
                own_crcs.add(info.CRC)
    for rom in roms:
        if rom.crc in by_crc:
            plan.add(rom.name, *by_crc[rom.crc])
        else:
            plan.missing.append(rom)
    bios = [rom for rom in roms if rom.role == ROM_BIOS]
    plan.bios_missing = bool(bios) and all(rom.crc not in by_crc for rom in bios)
    crcs = {info.CRC for _archive, info in plan.members.values()}
    if own_crcs and (own_crcs == crcs if exact else own_crcs >= crcs):
        plan.complete_archive = own
    return plan


def build_set(plan, target, dialog=None, wait=None) -> str:
    """Write the zip of ``plan`` to ``target`` unless it is there already; return ``target``.

    A zip that is complete as it is gets copied. The data goes to
    ``target + '.part'`` first, so ``target`` is never half written.

    Raises:
        BadZipFile: A source archive is damaged.
        OSError: A file could not be read or written.
        CacheCopyCancelled: The user cancelled.
        ShutdownRequested: The host asks to stop. No partial file stays behind.
    """

    if plan.complete_archive:
        return copy_to_cache(plan.complete_archive, target, dialog, wait)
    wanted = {(name, info.CRC) for name, (_archive, info) in plan.members.items()}
    if os.path.isfile(target) and wanted == {
            (info.filename, info.CRC) for info in archive_members(target)}:
        log(f'UMSA cache: hit {target}', level='debug')
        return target

    missing = [rom.name for rom in plan.missing if rom.role in (ROM_OWN, ROM_MERGED, ROM_DEVICE)]
    log(f'UMSA cache: building {target} with {len(plan.members)} files'
        + (f', not found: {missing[:LOGGED_NAMES]} ({len(missing)} files)' if missing else ''),
        level='info')
    part = target + PART_SUFFIX
    os.makedirs(os.path.dirname(target), exist_ok=True)
    progress = CopyProgress(
        'building', os.path.basename(target),
        sum(info.file_size for _archive, info in plan.members.values()), dialog, wait)
    try:
        _write_members(plan, part, progress)
        _rename(os.replace, part, target)
    except (zlib.error, EOFError) as error:
        _remove_part(part)
        # zipfile passes on what the decompressor says about a damaged member
        raise BadZipFile(f'a source of {target} is damaged: {error}') from error
    except BaseException:
        _remove_part(part)
        raise
    return target


def _write_members(plan, path, progress) -> None:
    """Write the files of ``plan`` into the new zip ``path``, one source archive after the other."""

    by_archive: dict = {}
    for name, (archive, info) in plan.members.items():
        by_archive.setdefault(archive, []).append((name, info))
    with ZipFile(path, 'w', ZIP_DEFLATED) as target:
        for archive, members in by_archive.items():
            with ZipFile(archive) as source:
                for name, info in members:
                    member = ZipInfo(name)
                    member.compress_type = ZIP_DEFLATED
                    # zipfile decides by the size whether the member needs ZIP64
                    member.file_size = info.file_size
                    with source.open(info) as reader, target.open(member, 'w') as writer:
                        for block in iter(partial(reader.read, COPY_BLOCK_SIZE), b''):
                            writer.write(block)
                            progress.advance(len(block))
