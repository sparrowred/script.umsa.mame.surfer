"""ID666 tags of SPC files, the track list of an SPC set and the music info title.

Parsing is pure; only :func:`read_id666` opens a file.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

SIGNATURE = b"SNES-SPC700 Sound File Data"
HEADER_BYTES = 0x100
SPC_EXTENSION = ".spc"

# Byte 0x23: 26 = the file has an ID666 tag, 27 = it has none.
_TAG_FLAG = 0x23
_TAG_PRESENT = 26

# Offsets of the ID666 fields. Length and fade are text in the original
# layout and binary in the later one, which also moves the artist by one byte.
_TITLE = (0x2E, 32)
_GAME = (0x4E, 32)
_DUMPER = (0x6E, 16)
_LENGTH = (0xA9, 3)
_FADE = (0xAC, 5)
_ARTIST_TEXT = (0xB1, 32)
_ARTIST_BINARY = (0xB0, 32)

# A length above this is garbage; the player's own limit applies instead.
MAX_SECONDS = 3600

_DIGITS_OR_NUL = frozenset(b"0123456789\0")
_NUMBER = re.compile(r"(\d+)")


@dataclass(frozen=True)
class SpcTag:
    """The ID666 fields the frontend shows.

    Attributes:
        seconds: Play length before the fade, ``0`` when unknown.
        fade_seconds: Length of the fade-out, ``0`` when unknown.
    """

    title: str
    game: str
    artist: str
    dumper: str
    seconds: int
    fade_seconds: float


def _field(data: bytes, span) -> str:
    """Return the latin-1 text of a field, cut at the first NUL."""

    offset, size = span
    return data[offset:offset + size].split(b"\0", 1)[0].decode("latin-1").strip()


def _text_number(raw: bytes) -> int:
    """Return the number of a NUL-padded digit text, ``0`` when empty."""

    digits = raw.split(b"\0", 1)[0]
    return int(digits) if digits else 0


def parse_id666(data: bytes, fallback_title="") -> SpcTag:
    """Parse the first :data:`HEADER_BYTES` bytes of an SPC file.

    Without a tag (byte 0x23 is not 26) the result has ``fallback_title`` as
    title and nothing else. Length and fade are text when their bytes hold only
    digits or NUL (the rule of ``snes_spc`` and GME), else binary.

    Raises:
        ValueError: The block is too short or has no SPC signature.
    """

    if len(data) < HEADER_BYTES or not data.startswith(SIGNATURE):
        raise ValueError("not an SPC file")
    if data[_TAG_FLAG] != _TAG_PRESENT:
        return SpcTag(fallback_title, "", "", "", 0, 0.0)
    length_raw = data[_LENGTH[0]:_LENGTH[0] + _LENGTH[1]]
    fade_raw = data[_FADE[0]:_FADE[0] + _FADE[1]]
    if _DIGITS_OR_NUL.issuperset(length_raw + fade_raw):
        seconds = _text_number(length_raw)
        fade_ms = _text_number(fade_raw)
        artist = _field(data, _ARTIST_TEXT)
    else:
        seconds = int.from_bytes(length_raw, "little")
        fade_ms = int.from_bytes(fade_raw[:4], "little")
        artist = _field(data, _ARTIST_BINARY)
    if seconds > MAX_SECONDS:
        seconds = 0
    return SpcTag(
        title=_field(data, _TITLE) or fallback_title, game=_field(data, _GAME),
        artist=artist, dumper=_field(data, _DUMPER),
        seconds=seconds, fade_seconds=fade_ms / 1000.0)


def read_id666(path) -> SpcTag:
    """Read the tag of the SPC file at ``path``; the file stem is the fallback title.

    Raises:
        OSError: The file cannot be read.
        ValueError: The file has no SPC signature or is truncated.
    """

    with open(path, "rb") as handle:
        data = handle.read(HEADER_BYTES)
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    return parse_id666(data, fallback_title=stem)


def _natural_key(name: str) -> list:
    """Return a sort key that orders digit runs by value (``a-2`` before ``a-10``)."""

    return [int(part) if part.isdigit() else part
            for part in _NUMBER.split(name.lower())]


def spc_members(names) -> list:
    """Return the ``.spc`` names of a listing in natural order; other files are ignored."""

    members = [name for name in names if name.lower().endswith(SPC_EXTENSION)]
    return sorted(members, key=_natural_key)


def format_spc_title(tag, number, count, gamename) -> str:
    """Return the music info title ``Song "<title> (<number>/<count>)" from "<gamename>"``.

    A tag without a title gives ``Track <number>``.
    """

    title = tag.title or f"Track {number}"
    return f'Song "{title} ({number}/{count})" from "{gamename}"'
