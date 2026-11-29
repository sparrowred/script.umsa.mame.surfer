"""GameBase64 artwork phase: screenshots and covers into artwork.db.

Two scan units, both replaced as a whole: ``Screenshots`` (the game's own
snap and title screen, found through the NFO reference) and ``Extras/Cover``
(covers matched by game name). A unit is replaced only for a completely read
inventory, so an unreadable tree never looks like an empty one.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field

from .gb64_names import (
    COVER_DIR,
    SCREENSHOT_DIR,
    SOURCE,
    parse_cover_filename,
    title_sibling,
)
from .gb64_sources import cover_inventory, screenshot_inventory
from .logging import log
from .scan_inventory import STATE_CANCELLED, STATE_COMPLETE
from .scan_units import PhaseResult, UnitWriter, delete_other_roots

LABEL = "UMSA gb64 artwork"
SCREENSHOT_UNIT = SCREENSHOT_DIR
COVER_UNIT = "/".join(COVER_DIR)
_GAMES_UNIT = "Games"


@dataclass
class ArtworkResult(PhaseResult):
    """A :class:`~umsa_core.scan_units.PhaseResult` with the GB64 counters.

    Attributes:
        references: Games with a screenshot reference.
        found: References found as written.
        found_ci: References found only by ignoring the case.
        missing: ``"<set>: <reference>"`` of every reference without a file.
        cover_files: Files of ``Extras/Cover``.
        covers_matched: Cover files stored for a set.
        covers_unmatched: Cover files without a set (``unmatched`` of the base
            class lists them).
    """

    references: int = 0
    found: int = 0
    found_ci: int = 0
    missing: list = field(default_factory=list)
    cover_files: int = 0
    covers_matched: int = 0
    covers_unmatched: int = 0


def _extension(path) -> str:
    """Return the extension of ``path`` without the dot."""

    return posixpath.splitext(path)[1][1:]


class _Screenshots:
    """Lookup of screenshot references in an inventory, exact first, then ignoring the case."""

    def __init__(self, inventory):
        self.files = {item.relative for item in inventory.files}
        self._lower = {}
        for name in sorted(self.files):
            self._lower.setdefault(name.lower(), name)

    def find(self, reference):
        """Return ``(path, ignored_case)``; ``(None, False)`` when absent."""

        if reference in self.files:
            return reference, False
        found = self._lower.get(reference.lower())
        return (found, True) if found else (None, False)


def _screenshot_rows(games, names, lookup, root_key, result) -> list:
    """Return the snap and title rows of every game; count what was found."""

    rows = []
    for set_id in sorted(games):
        reference = games[set_id].get("screenshot") or ""
        if not reference:
            continue
        result.references += 1
        path, ignored_case = lookup.find(reference)
        if path is None:
            result.missing.append(
                f"{names.get(set_id, set_id)}: {reference}")
            continue
        result.found += 1
        if ignored_case:
            result.found_ci += 1
            log(f"UMSA gb64 artwork: screenshot of '{names.get(set_id)}' "
                f"found as '{path}' for '{reference}'", level="debug")
        rows.append((set_id, SOURCE, root_key, SCREENSHOT_UNIT, "snap",
                     _extension(path), f"{SCREENSHOT_DIR}/{path}", None))
        title, _ignored = lookup.find(title_sibling(path))
        if title is not None:
            rows.append((set_id, SOURCE, root_key, SCREENSHOT_UNIT, "titles",
                         _extension(title), f"{SCREENSHOT_DIR}/{title}", None))
    return rows


def _cover_rows(inventory, by_gamename, root_key, result) -> list:
    """Return the cover rows; count the files that match no set."""

    rows = []
    for item in inventory.files:
        result.cover_files += 1
        parsed = parse_cover_filename(posixpath.basename(item.relative))
        set_id = by_gamename.get(parsed[0]) if parsed else None
        if parsed is None or set_id is None:
            result.covers_unmatched += 1
            result.unmatched.append(item.relative)
            continue
        _title, art_type, extension = parsed
        rows.append((set_id, SOURCE, root_key, COVER_UNIT, art_type, extension,
                     f"{COVER_UNIT}/{item.relative}", None))
        result.covers_matched += 1
    return rows


def _usable(inventory, result, what) -> bool:
    """Return ``True`` for a complete inventory; record anything else.

    A cancel marks the phase aborted. An inventory that is not complete counts
    one error and leaves the unit as it is.
    """

    if inventory.state == STATE_COMPLETE:
        return True
    result.state = inventory.state
    if inventory.state == STATE_CANCELLED:
        result.aborted = True
        return False
    result.errors += 1
    log(f"UMSA gb64 artwork: {what} inventory is {inventory.state} "
        f"({inventory.label}), keeping the existing {what}", level="error")
    result.failed_units.append(f"{what}: inventory {inventory.state}")
    return False


def _names_by_set(sets) -> tuple:
    """Return ``({set id: name}, {gamename: first set id})`` of the umsa.db rows."""

    names: dict = {}
    by_gamename: dict = {}
    for set_id, name, gamename in sets:
        names[set_id] = name
        by_gamename.setdefault(gamename, set_id)
    return names, by_gamename


def scan_gb64_artwork(root, games, sets, art_repo, root_key, report,
                      is_cancelled) -> ArtworkResult:
    """Replace the ``Screenshots`` and ``Extras/Cover`` units of GameBase64.

    Each tree is listed once without a ``stat`` per file. A unit is replaced
    only when its inventory is complete; the stale per-archive units of
    earlier scans and rows of other root keys are removed only after a
    complete, error-free, non-cancelled phase.

    Args:
        root: The GameBase64 folder.
        games: ``{set id: gb64_game row}`` after the metadata phase.
        sets: ``(set id, set name, gamename)`` rows of the umsa.db sets.
        art_repo: The artwork repository.
        root_key: Root key of ``root``.
        report: ``report(percent, what)`` progress callback.
        is_cancelled: Predicate that returns ``True`` to stop.
    """

    result = ArtworkResult()
    writer = UnitWriter(
        art_repo, root_key, result, source=SOURCE, label=LABEL)
    names, by_gamename = _names_by_set(sets)

    shots = screenshot_inventory(
        root, is_cancelled,
        lambda count: report(None, f"reading screenshots... ({count} files)"))
    result.label = shots.label
    shots_ok = _usable(shots, result, "screenshots")
    if result.aborted:
        return result
    covers = cover_inventory(
        root, is_cancelled,
        lambda count: report(None, f"reading covers... ({count} files)"))
    covers_ok = _usable(covers, result, "covers")
    if result.aborted:
        return result

    if shots_ok:
        rows = _screenshot_rows(
            games, names, _Screenshots(shots), root_key, result)
        writer.replace(SCREENSHOT_UNIT, rows)
    if covers_ok:
        writer.replace(COVER_UNIT, _cover_rows(
            covers, by_gamename, root_key, result))

    if shots_ok and covers_ok and result.errors == 0:
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
            return result
        writer.cleanup(
            (SCREENSHOT_UNIT, COVER_UNIT),
            lambda unit: unit.replace("\\", "/").split("/")[0] == _GAMES_UNIT)
        if result.errors == 0:
            delete_other_roots(art_repo, SOURCE, root_key, result, LABEL)
    return result
