"""eXoDOS media phase: every file of the GameData archives, else the unpacked files.

One scan unit per archive (its root-relative path); the unpacked files of a game
without an archive form the unit ``unpacked:<short name>``. The type of a file
comes from its folder (:func:`umsa_core.exodos.names.media_type`).
"""

from __future__ import annotations

import os
import posixpath

from ..logging import log
from ..scan.inventory import PROGRESS_EVERY
from .artwork import SOURCE, PhaseResult, UnitWriter, split_unit
from .names import extras_short, media_type
from .sources import (
    DOS_DIR,
    GAMEDATA_DIR,
    STATE_CANCELLED,
    STATE_COMPLETE,
    STATE_MISSING,
    UNPACKED_MEDIA_DIRS,
    archive_members,
    dos_folders,
    gamedata_archives,
    unpacked_extras,
    unpacked_media,
)

UNPACKED_PREFIX = "unpacked:"
# Every commit waits for the disk (about 20 ms): one per archive would take most
# of the phase.
ARCHIVES_PER_COMMIT = 100


def is_media_unit(unit) -> bool:
    """Return whether a stored unit is a GameData archive or an ``unpacked:`` unit.

    Anything else never classifies and is never removed.
    """

    if (unit or "").startswith(UNPACKED_PREFIX):
        return True
    parts = split_unit(unit)
    if len(parts) < len(GAMEDATA_DIR) + 1:
        return False
    return (tuple(parts[:len(GAMEDATA_DIR)]) == GAMEDATA_DIR
            and parts[-1].lower().endswith(".zip"))


def _extension(name) -> str:
    """Return the lower-case extension without the dot."""

    return posixpath.splitext(name)[1].lower()[1:]


def _cancel(result) -> PhaseResult:
    """Mark the phase as cancelled and return it."""

    result.aborted = True
    result.state = STATE_CANCELLED
    return result


def _set_of_members(index, name, members):
    """Return the set id of an archive: by name, else by its Extras short name."""

    set_id = index.set_for_archive(name)
    if set_id is not None:
        return set_id
    for member in members:
        short = extras_short(member.relative)
        if short:
            return index.set_for_short(short)
    return None


def _archive_rows(unit, set_id, members, root_key, result, is_cancelled):
    """Return the rows of an archive, or ``None`` when cancelled.

    The check runs per member: one archive can hold thousands.
    """

    rows = []
    for member in members:
        if is_cancelled():
            return None
        kind = media_type(member.relative)
        if kind is None:
            if not member.relative.endswith("/"):
                result.skipped["skipped files"] += 1
            continue
        rows.append((set_id, SOURCE, root_key, unit, kind,
                     _extension(member.relative), unit, member.member))
    return rows


def _is_unchanged(stored, mtime, set_id) -> bool:
    """Return whether a stored unit still describes an archive.

    ``stored`` is ``(status, dir_mtime, set_ids)`` or ``None``. The unit must
    be ``done``, carry the archive's mtime and hold rows of exactly the set the
    archive's name maps to now. An archive without a set by name is always
    read again: it may match a new set through its Extras, and it has to
    appear in the list of unmatched archives of every scan.
    """

    if stored is None or set_id is None:
        return False
    status, stored_mtime, set_ids = stored
    if status != "done" or stored_mtime != mtime:
        return False
    return set_ids == {set_id}


class _ArchiveBatch:
    """The finished archive units, written ``ARCHIVES_PER_COMMIT`` at a time.

    They wait in memory: a transaction that stayed open while archives are
    read would lock artwork.db for the frontend.
    """

    def __init__(self, writer):
        self._writer = writer
        self._items = []

    def add(self, unit, rows, mtime) -> None:
        """Queue one unit; write the batch when it is full."""

        self._items.append((unit, rows, mtime))
        if len(self._items) >= ARCHIVES_PER_COMMIT:
            self.flush()

    def flush(self) -> None:
        """Write the queued units in one transaction."""

        items, self._items = self._items, []
        if items:
            self._writer.replace_many(items)


def _scan_archives(archives, ctx, matched) -> bool:
    """Replace the unit of every archive; return ``False`` when cancelled.

    Archives that were read completely are stored also after a cancel.
    """

    batch = _ArchiveBatch(ctx[4])
    try:
        return _read_archives(archives, ctx, matched, batch)
    finally:
        batch.flush()


def _read_archives(archives, ctx, matched, batch) -> bool:
    """Queue the unit of every archive in ``batch``; return ``False`` when cancelled.

    An archive whose stored unit is unchanged is not opened. ``matched``
    receives the ids of the sets that have an archive.
    """

    index, root, root_key, result, writer, report, is_cancelled = ctx
    total = len(archives)
    stored_units = writer.stored_units()

    def report_progress(count):
        if count % PROGRESS_EVERY == 0 or count == total:
            percent = 5 + int(count / total * 65)
            report(percent,
                   f"scan GameData zips... ({count}/{total} archives)")

    for count, item in enumerate(archives, 1):
        unit = item.stored_path
        name = os.path.basename(unit)
        result.archives += 1
        try:
            mtime = os.stat(os.path.join(root, unit)).st_mtime
        except OSError as exc:
            writer.record_error(unit, exc)
            report_progress(count)
            continue
        named = index.set_for_archive(name)
        if _is_unchanged(stored_units.get(unit), mtime, named):
            matched.add(named)
            result.skipped["unchanged archives"] += 1
            report_progress(count)
            continue
        try:
            members = archive_members(os.path.join(root, unit), root)
        except Exception as exc:  # noqa: BLE001 - a damaged archive is recorded; the scan goes on
            writer.record_error(unit, exc)
            if named is not None:
                matched.add(named)
            report_progress(count)
            continue
        set_id = _set_of_members(index, name, members)
        rows = []
        if set_id is None:
            result.unmatched.append(name)
            log(f"UMSA exodos media: archive '{name}' matched no set",
                level="warning")
        else:
            matched.add(set_id)
            rows = _archive_rows(
                unit, set_id, members, root_key, result, is_cancelled)
            if rows is None:
                return False
        if is_cancelled():
            return False
        batch.add(unit, rows, mtime)
        report_progress(count)
    return True


def _unpacked_by_set(inventory, index) -> dict:
    """Group the unpacked media files by the set their file name maps to."""

    by_set: dict = {}
    for item in inventory.files:
        stem = posixpath.splitext(posixpath.basename(item.relative))[0]
        set_id = index.set_for_archive(stem)
        if set_id is not None:
            by_set.setdefault(set_id, []).append(item)
    return by_set


def _unavailable_units(inventory, folders, pending, writer) -> set:
    """Return the ``unpacked:`` units of ``pending`` with files of an unavailable source.

    A source is one folder of the unpacked media or ``!dos``; it is unavailable
    when it lists nothing. ``pending`` are ``(set id, short name)`` pairs.
    """

    listed = {item.relative.split("/", 1)[0] for item in inventory.files}
    empty = [f"{name}/MS-DOS" for name in UNPACKED_MEDIA_DIRS if name not in listed]
    if not folders:
        empty.append("/".join(DOS_DIR))
    if not empty:
        return set()
    kept = writer.units_below(empty) & {
        UNPACKED_PREFIX + short for _set_id, short in pending}
    if kept:
        log(f"UMSA exodos media: nothing listed in {', '.join(empty)}, keeping "
            f"{len(kept)} unpacked unit(s) with files there", level="warning")
    return kept


def _scan_unpacked(inventory, ctx, matched, present) -> bool:
    """Replace the ``unpacked:`` unit of every game without an archive.

    A unit is written only when it has rows. Extras are listed only for those
    of these games that have a folder in ``!dos`` (one listing), to avoid one
    access per game of the whole collection. A ``!dos`` that cannot be read is
    one error and replaces nothing; a unit with files of an unavailable source
    stays as it is. ``present`` receives the names of the written and the kept
    units. Returns ``False`` when cancelled.
    """

    index, root, root_key, result, writer, report, is_cancelled = ctx
    by_set = _unpacked_by_set(inventory, index)
    pending = sorted(
        ((set_id, short) for set_id, short in index.short_names.items()
         if set_id not in matched),
        key=lambda pair: pair[1])
    total = len(pending)
    if not total:
        report(95, "scan extras... (0/0 games)")
        return True
    try:
        folders = dos_folders(root, is_cancelled)
    except OSError as exc:
        what = "/".join(DOS_DIR)
        result.errors += 1
        result.failed_units.append(f"{what}: {exc}")
        log(f"UMSA exodos media: cannot read '{what}', keeping the unpacked "
            f"media: {exc}", level="error")
        return True
    if folders is None:
        return False
    kept = _unavailable_units(inventory, folders, pending, writer)

    def report_progress(done):
        if done % PROGRESS_EVERY == 0 or done == total:
            report(70 + int(done / total * 25),
                   f"scan extras... ({done}/{total} games)")

    for done, (set_id, short) in enumerate(pending, 1):
        if is_cancelled():
            return False
        unit = UNPACKED_PREFIX + short
        if unit in kept:
            present.append(unit)
            report_progress(done)
            continue
        folder = folders.get(short.lower())
        try:
            extras = (unpacked_extras(root, folder, is_cancelled)
                      if folder else [])
        except OSError as exc:
            writer.record_error(unit, exc)
            report_progress(done)
            continue
        if extras is None:
            return False
        files = by_set.get(set_id, []) + extras
        rows = []
        for item in files:
            kind = media_type(item.relative)
            if kind is not None:
                rows.append((set_id, SOURCE, root_key, unit, kind,
                             _extension(item.relative), item.stored_path,
                             None))
        if rows and writer.replace(unit, rows):
            present.append(unit)
            result.unpacked += 1
        report_progress(done)
    return True


def scan_media(root, index, art_repo, root_key, report, is_cancelled):
    """Index every file of the GameData archives; unpacked files fill the gaps.

    The archive of a game wins; a game without one uses its unpacked
    ``Videos|Manuals|Music/MS-DOS`` files and ``!dos/<short>/Extras``. A missing
    GameData folder is allowed, but while archive units are stored a missing or
    empty one is unavailable and nothing is cleaned up. A source that exists
    but was not read in full is one error; like a damaged archive or a cancel
    it replaces or cleans up nothing further.

    Args:
        root: The eXoDOS folder.
        index: The :class:`~umsa_core.exodos.names.ExodosIndex`.
        art_repo: The artwork repository.
        root_key: Root key of ``root``.
        report: ``report(percent, what)`` progress callback. GameData progress
            counts processed archives; unpacked progress counts processed games.
        is_cancelled: Predicate that returns ``True`` to stop.

    Returns:
        The :class:`~umsa_core.exodos.artwork.PhaseResult`.
    """

    result = PhaseResult()
    report(None, "scan GameData zips...")
    archives = gamedata_archives(
        root, is_cancelled,
        progress=lambda n: report(None, f"scan GameData zips... ({n} files)"))
    result.label = archives.label
    writer = UnitWriter(art_repo, root_key, result)
    if archives.state == STATE_CANCELLED:
        return _cancel(result)
    if archives.state not in (STATE_COMPLETE, STATE_MISSING):
        result.state = archives.state
        writer.record_unreadable(archives.label, archives.state)
        return result
    inventory = unpacked_media(
        root, is_cancelled,
        progress=lambda n: report(None, f"scan media folders... ({n} files)"))
    if inventory.state == STATE_CANCELLED:
        return _cancel(result)
    if inventory.state not in (STATE_COMPLETE, STATE_MISSING):
        result.state = inventory.state
        writer.record_unreadable(inventory.label, inventory.state)
        return result
    if archives.state == inventory.state == STATE_MISSING:
        result.state = STATE_MISSING
        writer.note_missing(is_media_unit, "the GameData and the unpacked media folders")
        return result

    report(5, f"processing GameData archives... (0/{len(archives.files)} archives)")
    ctx = (index, root, root_key, result, writer, report, is_cancelled)
    matched = set()
    present = [item.stored_path for item in archives.files]
    if not _scan_archives(archives.files, ctx, matched):
        return _cancel(result)
    report(70, "scanning unpacked extras...")
    if not _scan_unpacked(inventory, ctx, matched, present):
        return _cancel(result)
    if result.errors == 0:
        if is_cancelled():
            return _cancel(result)
        if not archives.files and writer.keeps_unavailable(
                _is_archive_unit, archives.label or "the GameData folder"):
            report(100, "eXoDOS media complete (GameData unavailable)")
            return result
        writer.cleanup(present, is_media_unit)
    report(100, "eXoDOS media complete")
    return result


def _is_archive_unit(unit) -> bool:
    """Return whether a stored unit is a GameData archive (not an ``unpacked:`` unit)."""

    return is_media_unit(unit) and not unit.startswith(UNPACKED_PREFIX)
