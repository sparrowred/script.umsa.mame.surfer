"""GameBase64 artwork phase: screenshots and covers into artwork.db.

Two scan units, both replaced as a whole: ``Screenshots`` (the game's own snap,
its title screen and the numbered gameplay shots, found through the NFO
reference) and ``Extras/Cover`` (covers matched by the file key of the name). A
unit is replaced only for a completely read inventory, so an unreadable tree
never looks like an empty one. The old-root cleanup is left to the caller.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field

from ..logging import log
from ..scan.inventory import PROGRESS_EVERY, STATE_CANCELLED, STATE_COMPLETE, STATE_MISSING
from ..scan.units import PhaseResult, UnitWriter
from .names import (
    COVER_DIR,
    SCREENSHOT_DIR,
    SOURCE,
    candidate_line,
    is_back_cover,
    title_sibling,
)
from .sources import cover_inventory, screenshot_inventory

LABEL = "UMSA gb64 artwork"
SCREENSHOT_UNIT = SCREENSHOT_DIR
COVER_UNIT = "/".join(COVER_DIR)
_GAMES_UNIT = "Games"
_COVER_LABEL = COVER_DIR[-1]


@dataclass
class ArtworkResult(PhaseResult):
    """A :class:`~umsa_core.scan.units.PhaseResult` with the GB64 counters.

    Attributes:
        references: Games with a screenshot reference.
        found: References found as written.
        found_ci: References found only by ignoring the case.
        missing: ``"<set>: <reference>"`` of every reference without a file.
        cover_files: Files of ``Extras/Cover``.
        covers_matched: Cover files stored for a set.
        covers_unmatched: Cover files without a set (``unmatched`` of the base
            class lists them).
        covers_ambiguous: Cover files that fit several sets (``ambiguous`` of
            the base class lists them; they are not stored).
        extra_snaps: Numbered ``_2``, ``_3``, ... shots stored as ``snap``.
    """

    references: int = 0
    found: int = 0
    found_ci: int = 0
    missing: list = field(default_factory=list)
    cover_files: int = 0
    covers_matched: int = 0
    covers_unmatched: int = 0
    covers_ambiguous: int = 0
    extra_snaps: int = 0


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


def _extra_snap_rows(set_id, path, lookup, mains, root_key) -> list:
    """Return the ``snap`` rows of ``<stem>_2``, ``_3``, ... that follow a main screenshot.

    The chain stops at the first missing number and before a file that is the
    main screenshot of another game.
    """

    folder, base = posixpath.split(path)
    stem, extension = posixpath.splitext(base)
    rows: list = []
    number = 2
    while True:
        name = f"{stem}_{number}{extension}"
        found, _ignored = lookup.find(f"{folder}/{name}" if folder else name)
        if found is None or found in mains:
            return rows
        rows.append((set_id, SOURCE, root_key, SCREENSHOT_UNIT, "snap",
                     _extension(found), f"{SCREENSHOT_DIR}/{found}", None))
        number += 1


def _screenshot_rows(games, names, lookup, root_key, result, report,
                     start, end) -> list:
    """Return the snap and title rows of every game; count what was found."""

    middle = start + (end - start) // 2
    total = len(games)
    report(start, f"matching screenshot references... (0/{total} games)")
    found_paths = {}
    for count, set_id in enumerate(sorted(games), 1):
        reference = games[set_id].get("screenshot") or ""
        if reference:
            result.references += 1
            path, ignored_case = lookup.find(reference)
            if path is None:
                result.missing.append(
                    f"{names.get(set_id, set_id)}: {reference}")
            else:
                result.found += 1
                if ignored_case:
                    result.found_ci += 1
                    log(f"UMSA gb64 artwork: screenshot of '{names.get(set_id)}' "
                        f"found as '{path}' for '{reference}'", level="debug")
                found_paths[set_id] = path
        if count % PROGRESS_EVERY == 0 or count == total:
            percent = start + int((middle - start) * count / total)
            report(percent,
                   f"matching screenshot references... ({count}/{total} games)")
    if not total:
        report(middle, "matching screenshot references... (0/0 games)")

    mains = set(found_paths.values())
    rows = []
    total_found = len(found_paths)
    report(middle, f"building screenshot rows... (0/{total_found} games)")
    for count, (set_id, path) in enumerate(found_paths.items(), 1):
        rows.append((set_id, SOURCE, root_key, SCREENSHOT_UNIT, "snap",
                     _extension(path), f"{SCREENSHOT_DIR}/{path}", None))
        title, _ignored = lookup.find(title_sibling(path))
        if title is not None and title not in mains:
            rows.append((set_id, SOURCE, root_key, SCREENSHOT_UNIT, "titles",
                         _extension(title), f"{SCREENSHOT_DIR}/{title}", None))
        extra = _extra_snap_rows(set_id, path, lookup, mains, root_key)
        result.extra_snaps += len(extra)
        rows.extend(extra)
        if count % PROGRESS_EVERY == 0 or count == total_found:
            percent = middle + int((end - middle) * count / total_found)
            report(percent,
                   f"building screenshot rows... ({count}/{total_found} games)")
    if not total_found:
        report(end, "building screenshot rows... (0/0 games)")
    return rows


def _cover_rows(inventory, index, root_key, result, report, start, end) -> list:
    """Return the cover rows; list the files that fit no set or several."""

    rows = []
    total = len(inventory.files)
    report(start, f"matching cover files... (0/{total} files)")
    for count, item in enumerate(inventory.files, 1):
        result.cover_files += 1
        stem, extension = posixpath.splitext(posixpath.basename(item.relative))
        set_id, problem = index.set_for_file(stem)
        line = f"{_COVER_LABEL}/{item.relative}"
        if set_id is None:
            if problem == "ambiguous":
                result.covers_ambiguous += 1
                result.ambiguous.append(
                    candidate_line(line, index.candidate_names(stem)))
            else:
                result.covers_unmatched += 1
                result.unmatched.append(line)
        else:
            art_type = "covers - back" if is_back_cover(stem) else "covers"
            rows.append((set_id, SOURCE, root_key, COVER_UNIT, art_type,
                         extension[1:], f"{COVER_UNIT}/{item.relative}", None))
            result.covers_matched += 1
        if count % PROGRESS_EVERY == 0 or count == total:
            percent = start + int((end - start) * count / total)
            report(percent,
                   f"matching cover files... ({count}/{total} files)")
    if not total:
        report(end, "matching cover files... (0/0 files)")
    return rows


def _usable(inventory, writer, result, unit) -> bool:
    """Return ``True`` for a complete inventory; record anything else.

    A cancel marks the phase aborted. A missing folder is no error, any other
    state is one; both leave the unit as it is.
    """

    if inventory.state == STATE_COMPLETE:
        return True
    if inventory.state == STATE_CANCELLED:
        result.state = inventory.state
        result.aborted = True
        return False
    if inventory.state == STATE_MISSING:
        if unit == SCREENSHOT_UNIT:
            result.state = inventory.state
        writer.note_missing(lambda stored: stored == unit, inventory.label or unit)
        return False
    result.state = inventory.state
    writer.record_unreadable(unit, inventory.state)
    return False


def _unavailable(inventory, writer, unit) -> bool:
    """Return whether a complete but empty inventory must keep the stored ``unit``."""

    return not inventory.files and writer.keeps_unavailable(
        lambda stored: stored == unit, inventory.label or unit)


def scan_gb64_artwork(root, games, index, art_repo, root_key, report,
                      is_cancelled) -> ArtworkResult:
    """Replace the ``Screenshots`` and ``Extras/Cover`` units of GameBase64.

    Each tree is listed once without a ``stat`` per file. A unit is replaced
    only when its inventory is complete and, while the unit has rows, lists a
    file (an empty folder is unavailable). A missing folder is no error, an
    unreadable one is. The stale per-archive units of earlier scans are
    removed only after an error-free, non-cancelled phase with readable
    screenshots.

    Args:
        root: The GameBase64 folder.
        games: ``{set id: gb64_game row}`` after the metadata phase.
        index: The :class:`~umsa_core.gb64.names.Gb64Index` of the sets, with
            the keys of ``games`` (``with_games``).
        art_repo: The artwork repository.
        root_key: Root key of ``root``.
        report: ``report(percent, what)`` progress callback.
        is_cancelled: Predicate that returns ``True`` to stop.
    """

    result = ArtworkResult()
    writer = UnitWriter(
        art_repo, root_key, result, source=SOURCE, label=LABEL)
    names = index.name_of

    shots = screenshot_inventory(
        root, is_cancelled,
        lambda count: report(None, f"reading screenshots... ({count} files)"))
    result.label = shots.label
    shots_ok = _usable(shots, writer, result, SCREENSHOT_UNIT)
    if result.aborted:
        return result
    covers = cover_inventory(
        root, is_cancelled,
        lambda count: report(None, f"reading covers... ({count} files)"))
    covers_ok = _usable(covers, writer, result, COVER_UNIT)
    if result.aborted:
        return result
    shots_ok = shots_ok and not _unavailable(shots, writer, SCREENSHOT_UNIT)
    covers_ok = covers_ok and not _unavailable(covers, writer, COVER_UNIT)

    if shots_ok:
        rows = _screenshot_rows(
            games, names, _Screenshots(shots), root_key, result,
            report, 0, 45)
        writer.replace(SCREENSHOT_UNIT, rows)
    else:
        report(45, "screenshot matching skipped")
    if covers_ok:
        writer.replace(COVER_UNIT, _cover_rows(
            covers, index, root_key, result, report, 45, 95))
    else:
        report(95, "cover matching skipped")

    if shots_ok and result.errors == 0:
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
            return result
        writer.cleanup(
            (SCREENSHOT_UNIT, COVER_UNIT),
            lambda unit: unit.replace("\\", "/").split("/")[0] == _GAMES_UNIT)
    if not result.aborted:
        report(100, "GameBase64 artwork complete")
    return result
