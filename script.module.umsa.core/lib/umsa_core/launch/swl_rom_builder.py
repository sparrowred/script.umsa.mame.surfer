"""Assemble the ROM image of a MAME software-list set from its chip dumps.

The software-list XML says where every chip of a cartridge goes (``dataarea``,
``rom offset``, ``loadflag``). The image is the region as MAME lays it out
before it byte-swaps it for the host, which is the layout of the usual dumps
(``SEGA`` at 0x100 for Mega Drive). ``nes`` sets get an iNES header. Anything
this module does not understand raises :class:`BuildError`.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass

from ..swl_xml import DataArea, Part, Rom, Software

# Lists whose cartridges are built; other lists keep their files as they are
# (an extra area such as the TI-99 GROMs is part of the cartridge there).
BUILD_LISTS = (
    'nes', 'pico', 'snes', 'coleco', 'megadriv', 'msx1_cart', 'msx2_cart', 'n64',
    'sms', 'gamegear', '32x', 'videopac', 'a7800', 'a5200', 'jaguar', 'gameboy',
    'gbcolor', 'gba', 'wswan', 'a2600',
)

# Load flag -> (group size in bytes, bytes skipped after a group, reverse bytes of a group).
_PLAIN = (1, 0, False)
_LAYOUTS = {
    None: _PLAIN,
    'load16_byte': (1, 1, False),
    'load16_word': (2, 0, False),
    'load16_word_swap': (2, 0, True),
    'load32_byte': (1, 3, False),
    'load32_word': (2, 2, False),
    'load32_word_swap': (2, 2, True),
}
_MIRRORS = ('reload', 'reload_plain')
_NOT_A_FILE = ('reload', 'reload_plain', 'continue', 'ignore', 'fill')

# MAME ``nes_slot`` name -> iNES mapper number (boards without a plain
# iNES 1.0 number are left out).
NES_SLOT_MAPPER = {
    'nrom': 0, 'nrom368': 0, 'hvc_basic': 0,
    'sxrom': 1, 'sorom': 1, 'szrom': 1,
    'uxrom': 2,
    'cnrom': 3,
    'txrom': 4, 'hkrom': 4,
    'exrom': 5,
    'axrom': 7,
    'pxrom': 9,
    'fxrom': 10,
    'discrete_74x377': 11,
    'fcg': 16,
    'ss88006': 18,
    'namcot_163': 19,
    'g101': 32,
    'tc0190fmc': 33,
    'nina001': 34,
    'tc0190fmcp': 48,
    'tengen_800032': 64,
    'gxrom': 66, 'jf11': 66,
    'sunsoft3': 67,
    'sunsoft4': 68,
    'sunsoft_fme7': 69, 'sunsoft5a': 69, 'sunsoft5b': 69,
    'bf9093': 71,
    'jf17': 72, 'jf17pcm': 72,
    'vrc1': 75,
    'nina006': 79,
    'x1_005': 80,
    'x1_017': 82,
    'vrc7': 85,
    'jf13': 86,
    'namcot_3433': 88,
    'jf19': 92, 'jf19pcm': 92,
    'ntdec_asder': 112,
    'hes': 113,
    'txsrom': 118,
    'tqrom': 119,
    'sa72008': 133,
    's8259d': 137, 's8259b': 138, 's8259c': 139, 's8259a': 141,
    'tca01': 143,
    'sa72007': 145,
    'tcu01': 147,
    'sa0037': 148, 'sa0036': 149,
    's74x374': 150,
    'daou_306': 156,
    'tengen_800037': 158,
    'sa009': 160,
    'nanjing': 163,
    'ntdec_fh': 193,
    'namcot_175': 210, 'namcot_340': 210,
    'action52': 228,
    's74x374a': 243,
}
_NES_PRG_BANK = 16 * 1024
_NES_CHR_BANK = 8 * 1024
_NES_MIRRORING = {'horizontal': 0, 'vertical': 1, '4screen': 8}


class BuildError(Exception):
    """Raised when a set cannot be assembled or does not match the XML."""


def needs_build(software, swl):
    """Return whether the cartridge of ``software`` is assembled from its chips.

    True for ``nes`` (always: the dump needs an iNES header) and for the other
    lists of :data:`BUILD_LISTS` when the first part has several ROM areas,
    several named chips or a load flag other than a mirror (``reload``: MAME
    repeats the dump, the file is the dump). Multi-part sets (floppies, tapes)
    stay files.
    """

    if swl not in BUILD_LISTS or len(software.parts) != 1:
        return False
    areas = [area for area in software.parts[0].dataareas if area.roms]
    if swl == 'nes':
        return any(area.name == 'prg' for area in areas)
    main = next((area for area in areas if area.name == 'rom'), None)
    if main is None:
        return False
    return (len(areas) > 1 or sum(1 for rom in main.roms if rom.name) > 1
            or any(rom.loadflag and rom.loadflag not in _MIRRORS for rom in main.roms))


def _is_file(rom):
    """Return whether ``rom`` names a dump file (not a reload, continue or fill entry)."""

    return bool(rom.name) and rom.loadflag not in _NOT_A_FILE


def _layout(flag):
    try:
        return _LAYOUTS[flag]
    except KeyError:
        raise BuildError(f'unknown load flag {flag!r}') from None


def _file_sizes(area):
    """Return ``{index of the file's rom entry: bytes of the file}``.

    A file is the named entry plus the ``continue`` and ``ignore`` entries
    that follow it.
    """

    sizes = {}
    chip = None
    for index, rom in enumerate(area.roms):
        if _is_file(rom):
            chip = index
            sizes[chip] = rom.size
        elif rom.loadflag in ('continue', 'ignore') and chip is not None:
            sizes[chip] += rom.size
    return sizes


def _blocks(area):
    """Yield ``(kind, chip, rom, pos, layout)`` for the entries that place data.

    ``kind`` is ``'load'`` (file data), ``'mirror'`` (a reload of the file
    start), ``'skip'`` (file bytes that are not placed) or ``'fill'``;
    ``chip`` is the index of the file's rom entry and ``pos`` the start of the
    block in that file.
    """

    chip = None
    pos = 0
    layout = _PLAIN
    for index, rom in enumerate(area.roms):
        flag = rom.loadflag
        if flag == 'fill':
            yield 'fill', None, rom, 0, _PLAIN
            continue
        if flag == 'ignore':
            yield 'skip', chip, rom, pos, layout
            pos += rom.size
            continue
        kind = 'load'
        if _is_file(rom):
            chip, pos, layout = index, 0, _layout(flag)
        elif chip is None or flag not in ('continue', *_MIRRORS):
            raise BuildError(f'rom entry {index} has no file ({flag!r})')
        elif flag in _MIRRORS:
            kind, pos = 'mirror', 0
            if flag == 'reload_plain':
                layout = _PLAIN
        yield kind, chip, rom, pos, layout
        pos += rom.size


def check_chip(rom, data, size):
    """Raise :class:`BuildError` unless ``data`` has ``size`` bytes and the CRC32 of ``rom``."""

    if len(data) != size:
        raise BuildError(f'{rom.name}: {len(data)} bytes, expected {size}')
    if rom.crc and format(zlib.crc32(data) & 0xffffffff, '08x') != rom.crc:
        raise BuildError(f'{rom.name}: CRC32 does not match')


def _lanes(offset, length, layout):
    """Return ``[(slice of the region, slice of the data)]`` of one placed block."""

    group, skip, reverse = layout
    step = group + skip
    groups = length // group
    if length % group or groups == 0:
        raise BuildError(f'{length} bytes do not fill groups of {group}')
    lanes = []
    for byte in range(group):
        start = offset + (group - 1 - byte if reverse else byte)
        lanes.append((slice(start, start + step * (groups - 1) + 1, step),
                      slice(byte, None, group)))
    return lanes


def _scatter(region, offset, data, layout):
    """Write ``data`` into ``region`` the way ``layout`` says."""

    for target, source in _lanes(offset, len(data), layout):
        if target.stop > len(region):
            raise BuildError('chip does not fit into its data area')
        region[target] = data[source]


def _gather(region, offset, length, layout):
    """Read back ``length`` bytes of a chip written by :func:`_scatter`."""

    data = bytearray(length)
    for target, source in _lanes(offset, length, layout):
        if target.stop > len(region):
            raise BuildError('chip does not fit into its data area')
        data[source] = region[target]
    return bytes(data)


def build_area(area: DataArea, read_rom) -> bytes:
    """Return the region of ``area`` (``area.size`` bytes) built from its chips.

    ``read_rom(rom) -> bytes`` returns a dump file; its size and CRC32 are
    checked against the XML. Bytes no entry writes stay 0; MAME's mirrors
    (``reload``) are not written, the image holds each dump once.

    Raises:
        BuildError: A chip is missing or wrong, does not fit, or two chips
            write the same bytes (the plain dumps are used then).
    """

    region = bytearray(area.size)
    # which chip wrote a byte (index + 1, 0: none), to find overlapping chips
    owners = bytearray(area.size)
    sizes = _file_sizes(area)
    files = {}
    for kind, chip, rom, pos, layout in _blocks(area):
        if kind in ('skip', 'mirror'):
            continue
        if kind == 'fill':
            if rom.offset + rom.size > len(region):
                raise BuildError('fill does not fit into its data area')
            region[rom.offset:rom.offset + rom.size] = bytes([rom.value or 0]) * rom.size
            continue
        if chip not in files:
            files[chip] = read_rom(area.roms[chip])
            check_chip(area.roms[chip], files[chip], sizes[chip])
        chunk = files[chip][pos:pos + rom.size]
        if len(chunk) != rom.size:
            raise BuildError(f'{area.roms[chip].name}: file ends before offset {pos + rom.size}')
        _claim(owners, rom.offset, len(chunk), layout, chip % 255 + 1)
        _scatter(region, rom.offset, chunk, layout)
    return bytes(region)


def _claim(owners, offset, length, layout, owner):
    """Mark the bytes of one block as written by ``owner``; raise when another chip wrote one."""

    for target, _source in _lanes(offset, length, layout):
        if target.stop > len(owners):
            raise BuildError('chip does not fit into its data area')
        written = owners[target]
        if written.count(0) + written.count(owner) != len(written):
            raise BuildError('chips overlap')
        owners[target] = bytes([owner]) * len(written)


def _verify_area(area, image):
    """Raise :class:`BuildError` unless every chip of ``area`` reads back from ``image``."""

    if len(image) != area.size:
        raise BuildError('image size differs from the data area')
    sizes = _file_sizes(area)
    pieces = {}
    skipped = set()
    for kind, chip, rom, _pos, layout in _blocks(area):
        if kind == 'load':
            pieces.setdefault(chip, []).append(_gather(image, rom.offset, rom.size, layout))
        elif kind == 'skip':
            skipped.add(chip)
    for chip, chunks in pieces.items():
        # Ignored file bytes are not in the image: such a file cannot be checked.
        if chip not in skipped:
            check_chip(area.roms[chip], b''.join(chunks), sizes[chip])


def _main_area(part):
    area = next((a for a in part.dataareas if a.name == 'rom' and a.roms), None)
    if area is None:
        raise BuildError('no rom data area')
    return area


@dataclass(frozen=True)
class _NesArea:
    """The PRG or CHR part of an iNES image.

    Attributes:
        chips: The dumps in image order.
        fills: The ``fill`` entries in XML order; MAME patches or pads with them.
        size: End of the last chip, or of the fills that continue it.
    """

    chips: tuple = ()
    fills: tuple = ()
    size: int = 0

    def write_fills(self, region):
        """Write the bytes of the ``fill`` entries into the bytearray ``region``."""

        for rom in self.fills:
            region[rom.offset:rom.offset + rom.size] = bytes([rom.value or 0]) * rom.size


def _nes_area(part, name):
    """Return the :class:`_NesArea` of the data area ``name``; empty without one."""

    area = next((a for a in part.dataareas if a.name == name), None)
    if area is None:
        return _NesArea()
    chips = sorted((rom for rom in area.roms if _is_file(rom)), key=lambda rom: rom.offset)
    end = 0
    for rom in chips:
        if rom.offset != end:
            raise BuildError(f'{name} chips are not contiguous')
        end += rom.size
    fills = [rom for rom in area.roms if rom.loadflag == 'fill']
    for rom in sorted(fills, key=lambda rom: rom.offset):
        if rom.offset > end or rom.offset + rom.size > area.size:
            raise BuildError(f'{name} fill is outside of the image')
        end = max(end, rom.offset + rom.size)
    return _NesArea(tuple(chips), tuple(fills), end)


def _nes_areas(part: Part):
    """Return the PRG and the CHR :class:`_NesArea` of an NES part."""

    prg, chr_ = _nes_area(part, 'prg'), _nes_area(part, 'chr')
    if not prg.chips:
        raise BuildError('no prg chip')
    return prg, chr_


def _build_nes(part, read):
    """Return the iNES image of an NES part; ``read(rom)`` returns a dump file."""

    areas = _nes_areas(part)
    image = bytearray()
    for area in areas:
        region = bytearray()
        for rom in area.chips:
            data = read(rom)
            check_chip(rom, data, rom.size)
            region += data
        region += bytes(area.size - len(region))
        area.write_fills(region)
        image += region
    return _nes_header(part, areas[0].size, areas[1].size) + bytes(image)


def _verify_nes(part, image):
    """Raise :class:`BuildError` unless ``image`` is the iNES image of ``part``.

    A chip under a ``fill`` has no CRC to compare: its own bytes are not in
    the image.
    """

    areas = _nes_areas(part)
    if image[:16] != _nes_header(part, areas[0].size, areas[1].size):
        raise BuildError('iNES header differs')
    pos = 16
    for area in areas:
        region = image[pos:pos + area.size]
        pos += area.size
        filled = bytearray(region)
        area.write_fills(filled)
        if filled != region:
            raise BuildError('fill bytes differ')
        for rom in area.chips:
            end = rom.offset + rom.size
            if not any(fill.offset < end and rom.offset < fill.offset + fill.size
                       for fill in area.fills):
                check_chip(rom, region[rom.offset:end], rom.size)
    if pos != len(image):
        raise BuildError('image size differs')


def _nes_header(part, prg_size, chr_size):
    """Return the 16 byte iNES 1.0 header of an NES part."""

    slot = part.features.get('slot', '')
    if slot not in NES_SLOT_MAPPER:
        raise BuildError(f'unknown NES board {slot!r}')
    mapper = NES_SLOT_MAPPER[slot]
    if prg_size % _NES_PRG_BANK or chr_size % _NES_CHR_BANK:
        raise BuildError('chip sizes are no whole iNES banks')
    prg_banks, chr_banks = prg_size // _NES_PRG_BANK, chr_size // _NES_CHR_BANK
    if prg_banks > 255 or chr_banks > 255:
        raise BuildError('too many iNES banks')
    battery = any(area.name == 'bwram' for area in part.dataareas)
    flags6 = (_NES_MIRRORING.get(part.features.get('mirroring'), 0)
              | (2 if battery else 0) | ((mapper & 0x0f) << 4))
    return bytes([0x4e, 0x45, 0x53, 0x1a, prg_banks, chr_banks, flags6, mapper & 0xf0]) + bytes(8)


def build_set(software: Software, open_member, swl) -> bytes:
    """Return the ROM image of the first part of ``software``.

    ``open_member(name, crc) -> bytes`` returns a dump file (the set's ZIP,
    then the parent's, by CRC first, then by name) or raises
    :class:`BuildError`. ``swl`` ``'nes'`` gives an iNES image.
    """

    part = software.parts[0]

    def read(rom: Rom):
        return open_member(rom.name, rom.crc)

    if swl != 'nes':
        return build_area(_main_area(part), read)
    return _build_nes(part, read)


def verify_image(software: Software, swl, data) -> bool:
    """Return whether ``data`` is the image :func:`build_set` makes of ``software``.

    Every chip is read back through the placement of the build and compared
    with the size and CRC32 of the XML; for ``nes`` also the header and the
    ``fill`` bytes.
    """

    part = software.parts[0]
    try:
        if swl != 'nes':
            _verify_area(_main_area(part), data)
        else:
            _verify_nes(part, data)
        return True
    except BuildError:
        return False
