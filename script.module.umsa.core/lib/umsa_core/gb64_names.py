"""Names and name rules of the GameBase64 collection: constants, archive ids, references, covers.

Pure functions, no I/O.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from .logging import log

SOURCE = "gb64"
SWL_PREFIX = "gb64_"
DAT_FILE = "GameBase64"
GAMES_DIR = "Games"
SCREENSHOT_DIR = "Screenshots"
COVER_DIR = ("Extras", "Cover")
NFO_MEMBER = "VERSION.NFO"

MATCH_NAME = "name"
MATCH_UNIQUE_ID = "unique_id"

# <NAME>_<uid>_<gb version>: the name of a set and of its archive without .zip.
_ARCHIVE_ID = re.compile(r"_(\d+)_(\d+)$")


def unique_id(name) -> int | None:
    """Return the ``<uid>`` of a set name or archive path, ``None`` without one.

    A ``.zip`` suffix and any folder prefix are ignored.
    """

    base = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".zip"):
        base = base[:-4]
    found = _ARCHIVE_ID.search(base)
    return int(found.group(1)) if found else None


def normalize_ref(ref, prefix) -> tuple[str, str]:
    """Classify a path reference of a ``VERSION.NFO``; return ``(state, path)``.

    ``absent`` with ``''`` when there is no reference; ``valid`` with the path
    below ``prefix`` (forward slashes, a leading ``<prefix>/`` dropped);
    ``invalid`` with the original value for an absolute or ``..`` reference,
    which must never escape the collection folder.
    """

    if not ref:
        return "absent", ""
    raw = ref.replace("\\", "/").strip()
    if not raw:
        return "absent", ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        log(f"UMSA gb64: rejecting absolute reference '{ref}'",
            level="warning")
        return "invalid", ref
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        log(f"UMSA gb64: rejecting traversing reference '{ref}'",
            level="warning")
        return "invalid", ref
    if parts and parts[0] == prefix:
        parts = parts[1:]
    if not parts:
        return "absent", ""
    return "valid", "/".join(parts)


def title_sibling(path) -> str:
    """Return the title screen ``<dir>/<stem>_1<ext>`` of a screenshot path."""

    folder, base = os.path.split(path)
    stem, extension = os.path.splitext(base)
    name = f"{stem}_1{extension}"
    return f"{folder}/{name}" if folder else name


def parse_cover_filename(filename: str) -> tuple[str, str, str] | None:
    """Map a cover file name to ``(title, art_type, extension)``.

    The extension has no leading dot. A trailing ``[Back]`` token selects the
    ``covers - back`` type; a trailing ``(…)`` token is dropped; the remaining
    ``_``-separated tokens form the title. Returns ``None`` when no title
    token remains (e.g. ``[Back].png``).
    """

    filebase, filext = os.path.splitext(filename)
    extension = filext[1:] if filext.startswith('.') else filext

    tokens = filebase.split('_')
    if not tokens:
        return None

    art_type = 'covers'
    if tokens[-1] == '[Back]':
        art_type = 'covers - back'
        del tokens[-1]
    if not tokens:
        return None

    if tokens[-1].startswith('(') and tokens[-1].endswith(')'):
        tokens.pop()
    if not tokens:
        return None

    title = ' '.join(tokens)
    if not title:
        return None

    return title, art_type, extension


@dataclass(frozen=True)
class Gb64Index:
    """The sets of umsa.db by name and by Unique-ID.

    Attributes:
        by_name: Set name (archive path without ``.zip``) to set id.
        by_uid: Unique-ID to the ids of the sets that carry it.
        name_of: Set id to its name.
    """

    by_name: Mapping[str, int]
    by_uid: Mapping[int, tuple]
    name_of: Mapping[int, str]

    @classmethod
    def from_sets(cls, sets: Mapping[str, int]) -> Gb64Index:
        """Build the index from ``{set name: set id}``."""

        by_uid: dict = {}
        for name, set_id in sets.items():
            uid = unique_id(name)
            if uid is not None:
                by_uid.setdefault(uid, []).append(set_id)
        return cls(
            by_name=dict(sets),
            by_uid={uid: tuple(ids) for uid, ids in by_uid.items()},
            name_of={set_id: name for name, set_id in sets.items()})

    def match_archive(self, stem,
                      claimed: Collection[str] = ()) -> tuple[int | None, str]:
        """Return ``(set id, how)`` for an archive path without ``.zip``.

        ``how`` is ``name`` for an exact set name. Otherwise it is
        ``unique_id`` when the archive's Unique-ID belongs to exactly one set
        and that set is not in ``claimed`` (the set names that have an archive
        of their own name). Anything else gives ``(None, "")``.
        """

        set_id = self.by_name.get(stem)
        if set_id is not None:
            return set_id, MATCH_NAME
        uid = unique_id(stem)
        ids = self.by_uid.get(uid, ()) if uid is not None else ()
        if len(ids) == 1 and self.name_of[ids[0]] not in claimed:
            return ids[0], MATCH_UNIQUE_ID
        return None, ""
