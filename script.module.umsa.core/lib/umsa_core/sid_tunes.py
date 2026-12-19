"""HVSC song lengths, SID file headers and the Kodi subtune addresses.

Parsing functions are pure; only :func:`read_sid_header` opens a file.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field

_LENGTH = re.compile(r"^(\d+):(\d{1,2})(?:\.(\d+))?$")
_MARKER = re.compile(r"\(.*\)$")
_PATH_LINE = "; /"

# The HVSC folder (GameBase64 ships it beside the games).
C64MUSIC_DIR = "C64Music"
HEADER_BYTES = 0x7C
TRACK_EXT = ".sid_adecstrm"
_MAGICS = ("PSID", "RSID")
_TUNE_URL = re.compile(r"-(\d+)" + re.escape(TRACK_EXT) + "$")


def parse_length(text) -> float | None:
    """Return the seconds of ``m:ss`` or ``m:ss.SSS``; ``None`` for anything else."""

    found = _LENGTH.match(str(text).strip())
    if not found:
        return None
    whole = int(found.group(1)) * 60 + int(found.group(2))
    return float(f"{whole}.{found.group(3)}") if found.group(3) else float(whole)


def format_lengths(seq) -> str:
    """Return the storage form of lengths: seconds with up to 3 decimals, space separated."""

    return " ".join(f"{value:.3f}".rstrip("0").rstrip(".") for value in seq)


def split_lengths(text) -> tuple:
    """Return the lengths of a storage text (the inverse of :func:`format_lengths`)."""

    return tuple(float(part) for part in str(text or "").split())


@dataclass
class SongLengths:
    """The result of :func:`parse_songlengths`.

    Attributes:
        lengths: Path to the tuple of lengths per subtune; only the wanted
            paths when a selection was given, otherwise all.
        total: Entries of the file.
        by_top: Entries per first path part (``DEMOS``, ``GAMES``, ...).
        paths: Every path of the file, wanted or not.
    """

    lengths: dict = field(default_factory=dict)
    total: int = 0
    by_top: Counter = field(default_factory=Counter)
    paths: frozenset = frozenset()


def _entry_lengths(text) -> tuple:
    """Return the valid lengths of the part after ``=``; an old ``(G)`` marker is dropped."""

    values = (parse_length(_MARKER.sub("", token)) for token in text.split())
    return tuple(value for value in values if value is not None)


def parse_songlengths(stream, wanted=None) -> SongLengths:
    """Read the lines of a songlength file.

    A ``; /<path>`` line names the next entry, the following
    ``<md5>=<lengths>`` line gives its lengths; anything else is ignored.
    Paths have no leading ``/`` and are compared case-sensitively.

    Args:
        stream: Iterable of text lines (the file decoded as latin-1).
        wanted: Paths whose lengths are kept; ``None`` keeps all.
    """

    selection = None if wanted is None else frozenset(wanted)
    result = SongLengths()
    paths = set()
    pending = None
    for line in stream:
        text = line.strip()
        if text.startswith(_PATH_LINE):
            pending = text[len(_PATH_LINE) - 1:].lstrip("/")
            continue
        if pending is None or "=" not in text or text.startswith(";"):
            continue
        lengths = _entry_lengths(text.split("=", 1)[1])
        path, pending = pending, None
        paths.add(path)
        result.total += 1
        result.by_top[path.split("/", 1)[0]] += 1
        if lengths and (selection is None or path in selection):
            result.lengths[path] = lengths
    result.paths = frozenset(paths)
    return result


@dataclass(frozen=True)
class SidHeader:
    """The fields of a PSID/RSID header that the frontend shows.

    Attributes:
        start_song: 1-based; a header value of 0 or above ``songs`` becomes 1.
    """

    magic: str
    songs: int
    start_song: int
    name: str
    author: str
    released: str


def _header_text(data: bytes, offset: int) -> str:
    """Return the 32-byte latin-1 field at ``offset``, cut at the first NUL."""

    return data[offset:offset + 32].split(b"\0", 1)[0].decode("latin-1")


def parse_sid_header(data: bytes) -> SidHeader:
    """Parse the first :data:`HEADER_BYTES` bytes of a SID file.

    Raises:
        ValueError: The block is too short or does not start with PSID/RSID.
    """

    if len(data) < HEADER_BYTES:
        raise ValueError("SID header too short")
    magic = data[:4].decode("latin-1")
    if magic not in _MAGICS:
        raise ValueError("not a PSID/RSID file")
    songs = int.from_bytes(data[0x0E:0x10], "big")
    start = int.from_bytes(data[0x10:0x12], "big")
    if start < 1 or start > songs:
        start = 1
    return SidHeader(
        magic=magic, songs=songs, start_song=start,
        name=_header_text(data, 0x16), author=_header_text(data, 0x36),
        released=_header_text(data, 0x56))


def read_sid_header(path) -> SidHeader:
    """Read and parse the header of the SID file at ``path``.

    Raises:
        OSError: The file cannot be read.
        ValueError: The header is invalid (:func:`parse_sid_header`).
    """

    with open(path, "rb") as handle:
        return parse_sid_header(handle.read(HEADER_BYTES))


def tune_url(sid_path, tune) -> str:
    """Return the Kodi path of one subtune of a SID file.

    ``audiodecoder.sidplay`` takes the digits after the last ``-`` before
    ``.sid_adecstrm`` as the tune and the parent path as the file
    (``GetTrack``). The path always joins with ``/``: Kodi parses both
    separators and the result stays a Kodi path, also on Windows.
    """

    base = str(sid_path)
    name = base.replace("\\", "/").rsplit("/", 1)[-1]
    stem = posixpath.splitext(name)[0]
    return f"{base}/{stem}-{int(tune)}{TRACK_EXT}"


def tune_of_url(url) -> int | None:
    """Return the tune number of a :func:`tune_url` address, or ``None``."""

    found = _TUNE_URL.search(str(url or ""))
    return int(found.group(1)) if found else None


def play_seconds(length, max_seconds) -> float:
    """Return how long a tune plays: its length, capped by ``max_seconds``.

    An unknown length (``None``, 0 or negative) gives ``max_seconds``.
    """

    if length and length > 0:
        return float(min(length, max_seconds))
    return float(max_seconds)


def format_sid_title(name, tune, songs, gamename) -> str:
    """Return the music info title ``Song "<name> #<tune>/<songs>" from "<gamename>"``."""

    return f'Song "{name} #{tune}/{songs}" from "{gamename}"'
