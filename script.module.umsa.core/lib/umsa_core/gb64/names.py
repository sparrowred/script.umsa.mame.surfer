"""Names and name rules of the GameBase64 collection: constants, archive ids, references, file keys.

Pure functions, no I/O.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace

from ..logging import log

SOURCE = "gb64"
SWL_PREFIX = "gb64_"
DAT_FILE = "GameBase64"
GAMES_DIR = "Games"
SCREENSHOT_DIR = "Screenshots"
EXTRAS_DIR = "Extras"
COVER_DIR = (EXTRAS_DIR, "Cover")
NFO_MEMBER = "VERSION.NFO"
SONGLENGTHS = ("DOCUMENTS/Songlengths.md5", "DOCUMENTS/Songlengths.txt")

# Extras folder -> artwork type of its files. Cover is scanned with the
# screenshots (gb64.artwork), the others by gb64.media.
EXTRAS_TYPES = {
    "Cover": "covers",
    "Docs": "manuals",
    "Maps": "extras",
    "Tips": "extras",
    "Listings": "extras",
    "Type-Ins": "extras",
    "mp3s": "soundtrack",
    "Trailer": "videosnaps",
    "mkv": "videosnaps",
}
# Disk and tape images of other releases cannot be shown; the rest is not
# related to a single game.
SKIPPED_EXTRAS = (
    "Disks", "Tapes", "Carts", "Adverts", "Books", "Magcover", "Coverdisks",
    "Covertapes", "PD-Disks", "SceneMags", "Missing")
ARTICLES = ("The", "A", "An", "Der", "Die", "Das", "Le", "La", "Les", "El", "Il")
CANDIDATES_SHOWN = 5

MATCH_NAME = "name"
MATCH_UNIQUE_ID = "unique_id"

# <NAME>_<uid>_<gb version>: the name of a set and of its archive without .zip.
_BACK = "[Back]"
_ARTICLES_LOWER = frozenset(item.lower() for item in ARTICLES)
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

    ``absent`` with ``''`` when there is no reference (empty, or the literal
    ``None`` some NFOs carry); ``valid`` with the path
    below ``prefix`` (forward slashes, a leading ``<prefix>/`` dropped);
    ``invalid`` with the original value for an absolute or ``..`` reference,
    which must never escape the collection folder.
    """

    if not ref:
        return "absent", ""
    raw = ref.replace("\\", "/").strip()
    if not raw or raw.lower() == "none":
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


def title_key(text) -> str:
    """Return ``text`` in lower case with every character outside ``a-z0-9`` removed."""

    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _moved_article(text) -> str:
    """Return the key of ``<Article> <rest>`` as ``rest + article``; ``''`` without an article."""

    first, _space, rest = text.partition(" ")
    if rest and first in ARTICLES:
        return title_key(rest + first)
    return ""


def _without_article(text) -> str:
    """Return the key of ``<rest>, <Article>`` without the article; ``''`` without an article."""

    rest, _comma, last = text.rpartition(", ")
    return title_key(rest) if last in ARTICLES else ""


def name_keys(name) -> set:
    """Return the keys of a game name.

    The key of the name and, for a name that starts with an article, of the
    name with the article moved to the end.
    """

    keys = {title_key(name), _moved_article(name)}
    keys.discard("")
    return keys


def is_back_cover(stem) -> bool:
    """Return whether a file stem ends with the ``[Back]`` token (or is just that token)."""

    return stem == _BACK or stem.endswith("_" + _BACK)


_EDITION = re.compile(r"_\([^()]*\)$")


def file_keys(stem) -> list:
    """Return the keys of a file stem, the best one first.

    In order: the stem without a trailing ``_[Back]``, the same without a
    trailing ``_(...)`` edition group, then each of these with a trailing
    ``_<Article>`` moved to the front (``Rats_The`` is ``The Rats``).
    Duplicates and empty keys are left out.
    """

    base = stem[:-len(_BACK)].rstrip("_") if is_back_cover(stem) else stem
    bases = [base]
    plain = _EDITION.sub("", base)
    if plain != base:
        bases.append(plain)
    keys = [title_key(item) for item in bases]
    for item in bases:
        head, _sep, last = item.rpartition("_")
        if head and last.lower() in _ARTICLES_LOWER:
            keys.append(title_key(last + head))
    unique = []
    for key in keys:
        if key and key not in unique:
            unique.append(key)
    return unique


def candidate_line(path, names) -> str:
    """Return ``"<path>: <names>"`` with at most ``CANDIDATES_SHOWN`` names."""

    shown = sorted(names)[:CANDIDATES_SHOWN]
    more = len(names) - len(shown)
    return f"{path}: {', '.join(shown)}" + (f" (+{more})" if more > 0 else "")


@dataclass(frozen=True)
class Gb64Index:
    """The sets of umsa.db by name and by Unique-ID.

    Attributes:
        by_name: Set name (archive path without ``.zip``) to set id.
        by_uid: Unique-ID to the ids of the sets that carry it.
        name_of: Set id to its name.
        by_stem: Title key of a game's screenshot stem to the ids of the sets
            that carry it; empty until :meth:`with_games`.
        by_title: Title keys of a game's name (see :func:`name_keys`) to the
            ids of the sets that carry it; empty until :meth:`with_games`.
        by_bare_title: Title key of a name ``<rest>, <Article>`` without the
            article to the ids of the sets that carry it; only for a file that
            fits no other key. Empty until :meth:`with_games`.
    """

    by_name: Mapping[str, int]
    by_uid: Mapping[int, tuple]
    name_of: Mapping[int, str]
    by_stem: Mapping[str, tuple] = field(default_factory=dict)
    by_title: Mapping[str, tuple] = field(default_factory=dict)
    by_bare_title: Mapping[str, tuple] = field(default_factory=dict)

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

    def with_games(self, games: Mapping[int, Mapping]) -> Gb64Index:
        """Return the index with the key maps built from ``{set id: gb64_game row}``."""

        stems: dict = {}
        titles: dict = {}
        bare: dict = {}
        for set_id, row in games.items():
            reference = row.get("screenshot") or ""
            stem = os.path.splitext(reference.replace("\\", "/").rsplit("/", 1)[-1])[0]
            key = title_key(stem)
            if key:
                stems.setdefault(key, set()).add(set_id)
            name = row.get("name") or ""
            for key in name_keys(name):
                titles.setdefault(key, set()).add(set_id)
            key = _without_article(name)
            if key:
                bare.setdefault(key, set()).add(set_id)
        return replace(
            self,
            by_stem={key: tuple(sorted(ids)) for key, ids in stems.items()},
            by_title={key: tuple(sorted(ids)) for key, ids in titles.items()},
            by_bare_title={key: tuple(sorted(ids)) for key, ids in bare.items()})

    def _first_hit(self, stem) -> tuple:
        """Return the set ids of the first hit of ``stem``.

        The keys of the stem are tried in order, each one in ``by_stem``
        first, then in ``by_title``; the first map and key with candidates
        decides. Only when none has any, the keys are tried in
        ``by_bare_title``.
        """

        stem_keys = file_keys(stem)
        for key in stem_keys:
            for keys in (self.by_stem, self.by_title):
                ids = keys.get(key)
                if ids:
                    return ids
        for key in stem_keys:
            ids = self.by_bare_title.get(key)
            if ids:
                return ids
        return ()

    def set_for_file(self, stem) -> tuple[int | None, str]:
        """Return ``(set id, "")`` for a file stem that names exactly one game.

        ``(None, "ambiguous")`` when the first key with candidates has several
        and ``(None, "unmatched")`` when no key has any.
        """

        ids = self._first_hit(stem)
        if len(ids) == 1:
            return ids[0], ""
        return (None, "ambiguous") if ids else (None, "unmatched")

    def candidate_names(self, stem) -> list:
        """Return the names of the sets ``stem`` fits (for the log)."""

        return [self.name_of[set_id] for set_id in self._first_hit(stem)]
