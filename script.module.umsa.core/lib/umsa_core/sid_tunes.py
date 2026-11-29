"""HVSC song lengths: parse ``Songlengths.md5``/``.txt`` and the dat.db storage form.

Pure functions, no I/O: the caller opens the file.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

_LENGTH = re.compile(r"^(\d+):(\d{1,2})(?:\.(\d+))?$")
_MARKER = re.compile(r"\(.*\)$")
_PATH_LINE = "; /"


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
