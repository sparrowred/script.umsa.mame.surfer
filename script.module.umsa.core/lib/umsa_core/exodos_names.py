"""Name rules of the eXoDOS import: image keys, archive keys, media types and the set index.

Pure functions, constants and a frozen lookup index; no I/O and no SQLite.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# LaunchBox replaces these characters in image file names.
_INVALID = re.compile(r"[\\/:*?\"<>|']")
_GUID_SUFFIX = re.compile(
    r"\.([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})$")
_ARCHIVE_SUFFIX = re.compile(r"\.(?:zip|bat)$", re.IGNORECASE)

IMAGE_TYPES = {
    "Clear Logo": "marquees",
    "Advertisement Flyer - Back": "flyers",
    "Advertisement Flyer - Front": "flyers",
    "Arcade - Marquee": "marquees",
    "Banner": "marquees",
    "Box - 3D": "box",
    "Box - Spine": "box",
    "Box - Back": "covers - back",
    "Box - Back - Reconstructed": "covers - back",
    "Box - Front": "covers",
    "Box - Front - Reconstructed": "covers",
    "Cart - Front": "media",
    "Cart - Back": "media",
    "Disc": "media",
    "Fanart - Background": "fanart",
    "Fanart - Box - Front": "fanart",
    "Fanart - Disc": "media",
    "Screenshot - Game Over": "gameover",
    "Screenshot - Game Select": "select",
    "Screenshot - Game Title": "titles",
    "Screenshot - Gameplay": "snap",
    "Screenshot - High Scores": "scores",
}
IMAGE_EXTENSIONS = (".gif", ".png", ".jpg")
TITLE_CATEGORY = "Screenshot - Game Title"
BOX_FRONT_CATEGORY = "Box - Front"

MEDIA_TYPES = {
    "Videos": "videosnaps",
    "Manuals": "manuals",
    "Music": "soundtrack",
}
EXTRAS_TYPE = "extras"
SKIPPED_EXTENSIONS = (".bat", ".cmd", ".conf", ".exe", ".com")

_DOS_PREFIX = ("eXo", "eXoDOS", "!dos")
_EXTRAS_FOLDER = "Extras"


def normalize_title(title) -> str:
    """Return a game title as LaunchBox writes it into file names, lower case.

    Characters that are invalid in file names become ``_``; ``None`` gives
    ``""``.
    """

    return _INVALID.sub("_", title or "").lower()


def image_key(stem):
    """Split an image file stem into ``(normalized title, GUID or None)``.

    The trailing ``-<number>`` is cut off at the last ``-`` (titles may contain
    ``-`` themselves). A ``.<GUID>`` suffix of the title part, which LaunchBox
    adds to disambiguate games with equal titles, is returned in lower case.
    """

    title, separator, _number = (stem or "").rpartition("-")
    if not separator:
        title = stem or ""
    match = _GUID_SUFFIX.search(title)
    guid = None
    if match:
        guid = match.group(1).lower()
        title = title[:match.start()]
    return normalize_title(title), guid


def archive_key(name) -> str:
    """Return the lower-case stem of an archive or script name.

    A trailing ``.zip`` or ``.bat`` and trailing dots are removed (some videos
    are named ``<stem>..mp4``, which leaves ``<stem>.`` after the extension).
    """

    stem = _ARCHIVE_SUFFIX.sub("", name or "")
    return stem.rstrip(".").lower()


def media_type(member) -> str | None:
    """Return the artwork type of a GameData file, or ``None`` when it is not stored.

    ``member`` is a path with ``/`` separators relative to the eXoDOS root (an
    archive member or the same path of an unpacked file). The folder decides:
    ``Videos|Manuals|Music/MS-DOS/`` map through ``MEDIA_TYPES``, everything
    else is ``extras``. Directory entries, names without an extension and
    launcher files (``SKIPPED_EXTENSIONS``) give ``None``.
    """

    if not member or member.endswith("/"):
        return None
    extension = posixpath.splitext(member)[1].lower()
    if not extension or extension in SKIPPED_EXTENSIONS:
        return None
    parts = member.split("/")
    if len(parts) >= 3 and parts[1] == "MS-DOS":
        return MEDIA_TYPES.get(parts[0], EXTRAS_TYPE)
    return EXTRAS_TYPE


def extras_short(member) -> str | None:
    """Return the ``!dos`` folder name of a member below ``<short>/Extras/``, else ``None``."""

    parts = (member or "").split("/")
    prefix = len(_DOS_PREFIX)
    if (len(parts) > prefix + 2 and tuple(parts[:prefix]) == _DOS_PREFIX
            and parts[prefix + 1] == _EXTRAS_FOLDER and parts[prefix]):
        return parts[prefix]
    return None


@dataclass(frozen=True)
class ExodosIndex:
    """Lookups from eXoDOS names to set ids.

    Attributes:
        by_title: ``normalize_title(title)`` to set ids; two or more ids make
            the title ambiguous.
        by_game_id: Lower-case game GUID to set id.
        by_archive: ``archive_key`` of the script name to set id.
        by_short: Lower-case short name (the ``!dos`` folder) to set id.
        short_names: Set id to the short name in the spelling of umsa.db (the
            folder name on disk).
    """

    by_title: Mapping[str, tuple]
    by_game_id: Mapping[str, int]
    by_archive: Mapping[str, int]
    by_short: Mapping[str, int]
    short_names: Mapping[int, str] = field(default_factory=dict)

    @classmethod
    def from_games(cls, games: Iterable) -> ExodosIndex:
        """Build the index from parsed games (objects like ``ExodosGame``)."""

        by_title: dict = {}
        by_game_id: dict = {}
        by_archive: dict = {}
        by_short: dict = {}
        short_names: dict = {}
        for game in games:
            title_key = normalize_title(game.title)
            if title_key:
                by_title[title_key] = (
                    *by_title.get(title_key, ()), game.set_id)
            if game.game_id:
                by_game_id.setdefault(game.game_id.lower(), game.set_id)
            archive = archive_key(game.app_path.replace("\\", "/")
                                  .rsplit("/", 1)[-1])
            if archive:
                by_archive.setdefault(archive, game.set_id)
            if game.short_name:
                by_short.setdefault(game.short_name.lower(), game.set_id)
                short_names.setdefault(game.set_id, game.short_name)
        return cls(by_title, by_game_id, by_archive, by_short, short_names)

    def set_for_title(self, key: str) -> int | None:
        """Return the set id of a normalized title; ``None`` when unknown or ambiguous."""

        ids = self.by_title.get(key, ())
        return ids[0] if len(ids) == 1 else None

    def set_for_image(self, stem: str) -> tuple[int | None, str]:
        """Return ``(set id, reason)`` for an image file stem.

        The GUID of the name wins, then the normalized title. The reason is
        ``""`` for a match, ``"unmatched"`` or ``"ambiguous"`` (a title shared
        by several games and no known GUID).
        """

        title_key, guid = image_key(stem)
        if guid and guid in self.by_game_id:
            return self.by_game_id[guid], ""
        ids = self.by_title.get(title_key, ())
        if len(ids) == 1:
            return ids[0], ""
        return None, "ambiguous" if ids else "unmatched"

    def set_for_archive(self, name: str) -> int | None:
        """Return the set id of an archive or file name (through ``archive_key``), or ``None``."""

        return self.by_archive.get(archive_key(name))

    def set_for_short(self, short: str) -> int | None:
        """Return the set id of a ``!dos`` folder name (case-insensitive), or ``None``."""

        return self.by_short.get((short or "").lower())
