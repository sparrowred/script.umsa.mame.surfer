"""GameBase64 media phase: the Extras folders and the SIDs the games reference.

One scan unit per Extras folder (``Extras/<folder>``) and one for the SIDs
(``C64Music``). A file is stored for a game only when its name fits exactly
one game; a name that fits several is listed and never stored. The
``C64Music`` tree is never walked: ``Songlengths`` is its index and only the
folders of referenced SIDs are listed (names only). Progress counts files
and zip members in Extras, then SID folders and references.
"""

from __future__ import annotations

import os
import posixpath
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from zipfile import BadZipFile

from ..logging import log
from ..media_files import media_kind
from ..scan.inventory import (
    PROGRESS_EVERY,
    STATE_CANCELLED,
    STATE_COMPLETE,
    STATE_INCOMPLETE,
    STATE_MISSING,
)
from ..scan.units import PhaseResult, UnitWriter
from ..sid_tunes import C64MUSIC_DIR
from .names import (
    COVER_DIR,
    EXTRAS_DIR,
    EXTRAS_TYPES,
    SKIPPED_EXTRAS,
    SOURCE,
    candidate_line,
    normalize_ref,
)
from .sources import (
    extras_inventory,
    list_names,
    read_songlengths,
    zip_members,
)

LABEL = "UMSA gb64 media"
SID_UNIT = C64MUSIC_DIR
COVER_UNIT = "/".join(COVER_DIR)
_EXTRAS_PREFIX = EXTRAS_DIR + "/"
_GAMES = "GAMES"
_SUBTUNE = re.compile(r"\s*\(#\d+\)$")


@dataclass
class MediaResult(PhaseResult):
    """A :class:`~umsa_core.scan.units.PhaseResult` with the Extras folders found.

    The counters per Extras folder are in ``skipped`` as ``"<folder>: files"``,
    ``"<folder>: rows"`` and ``"<folder>: skipped .<ext>"``.

    Attributes:
        skipped_folders: Extras folders that are named but not scanned.
        unknown_folders: Extras folders that are in no list.
        folders: The Extras folders that were scanned, in order.
    """

    skipped_folders: list = field(default_factory=list)
    unknown_folders: list = field(default_factory=list)
    folders: list = field(default_factory=list)


@dataclass
class SidReport:
    """The numbers of the SID unit for the log.

    Attributes:
        referenced: Distinct ``(game, SID file)`` references of the NFOs.
        found: References whose file exists.
        missing: ``"<set>: <reference>"`` of every reference without a file.
        without_length: Found SIDs that have no entry in the song lengths.
        songlengths: Song length file that was read, ``''`` when there is none.
        total: Entries of the song length file (all SIDs of the HVSC).
        unassigned: Entries that no game references.
        unassigned_by_top: ``unassigned`` per first path part.
        unassigned_games: ``GAMES/...`` paths that no game references.
    """

    referenced: int = 0
    found: int = 0
    missing: list = field(default_factory=list)
    without_length: int = 0
    songlengths: str = ""
    total: int = 0
    unassigned: int = 0
    unassigned_by_top: Counter = field(default_factory=Counter)
    unassigned_games: list = field(default_factory=list)


def _cancel(result) -> None:
    """Mark the phase as cancelled."""

    result.aborted = True
    result.state = STATE_CANCELLED


def _extension(name) -> str:
    """Return the lower-case extension without the dot."""

    return posixpath.splitext(name)[1].lower()[1:]


def _skip(result, folder, name) -> None:
    """Count a file or member that Kodi cannot show, per extension."""

    result.skipped[f"{folder}: skipped .{_extension(name) or '(none)'}"] += 1


def _zip_rows(zip_path, stored, base, result, folder,
              report_members=None) -> list:
    """Return the rows of the displayable members of one Extras zip.

    ``base`` is ``(set id, source, root key, unit, type)`` of every row.

    Raises:
        BadZipFile: If the archive is damaged. ``OSError`` passes through.
    """

    rows = []
    members = zip_members(zip_path)
    total = len(members)
    for count, member in enumerate(members, 1):
        if media_kind(member) is None:
            _skip(result, folder, member)
        else:
            rows.append((*base, _extension(member), stored, member))
        if report_members and (
                count % PROGRESS_EVERY == 0 or count == total):
            report_members(count, total)
    return rows


def _unmatched(result, index, stem, problem, line) -> None:
    """List a file that fits no game or several; an ambiguous one with its candidates."""

    if problem == "ambiguous":
        result.ambiguous.append(
            candidate_line(line, index.candidate_names(stem)))
    else:
        result.unmatched.append(line)


def _folder_rows(folder, inventory, index, ctx, report, start, end):
    """Return ``(rows, state)`` of one Extras folder.

    ``state`` is ``complete``, ``incomplete`` when a zip could not be read, or
    ``cancelled``; only complete rows may be stored. The error of an
    unreadable zip is recorded and the rest of the folder is still read, so
    the log shows every problem at once.
    """

    root, root_key, result, writer, is_cancelled = ctx
    unit = f"{_EXTRAS_PREFIX}{folder}"
    rows = []
    failed = False
    total = len(inventory.files)
    report(start, f"indexing Extras/{folder}... (0/{total} files)")

    def report_item(done):
        if done % PROGRESS_EVERY == 0 or done == total:
            percent = start + int((end - start) * done / total)
            report(percent,
                   f"indexing Extras/{folder}... ({done}/{total} files)")

    def report_members(item_number, member_count, member_total):
        item_fraction = (member_count / member_total
                         if member_total else 1)
        fraction = (item_number - 1 + item_fraction) / total
        percent = start + int((end - start) * fraction)
        report(
            percent,
            f"reading Extras/{folder} archive... "
            f"({member_count}/{member_total} members)")

    for item_number, item in enumerate(inventory.files, 1):
        if is_cancelled():
            return rows, STATE_CANCELLED
        result.skipped[f"{folder}: files"] += 1
        name = posixpath.basename(item.relative)
        stem, extension = posixpath.splitext(name)
        is_zip = extension.lower() == ".zip"
        if not is_zip and media_kind(name) is None:
            _skip(result, folder, name)
            report_item(item_number)
            continue
        set_id, problem = index.set_for_file(stem)
        if set_id is None:
            _unmatched(result, index, stem, problem, f"{folder}/{item.relative}")
            report_item(item_number)
            continue
        base = (set_id, SOURCE, root_key, unit, EXTRAS_TYPES[folder])
        stored = f"{unit}/{item.relative}"
        if not is_zip:
            rows.append((*base, extension[1:].lower(), stored, None))
            report_item(item_number)
            continue
        zip_path = os.path.join(
            root, EXTRAS_DIR, folder, *item.relative.split("/"))
        try:
            rows.extend(_zip_rows(
                zip_path, stored, base, result, folder,
                lambda count, members, number=item_number: report_members(
                    number, count, members)))
        except (BadZipFile, OSError) as exc:
            writer.record_error(unit, exc)
            failed = True
        report_item(item_number)
    if not total:
        report(end, f"indexing Extras/{folder}... (0/0 files)")
    result.skipped[f"{folder}: rows"] += len(rows)
    return rows, STATE_INCOMPLETE if failed else STATE_COMPLETE


def _extras_folders(root, result) -> list:
    """Return the Extras folders to scan; name the skipped and the unknown ones.

    One directory read of ``Extras``: counting the files of a skipped folder
    would cost another walk of thousands of files on a share.
    """

    try:
        names = list_names(os.path.join(root, EXTRAS_DIR))
    except OSError as exc:
        result.errors += 1
        result.failed_units.append(f"{EXTRAS_DIR}: {exc}")
        log(f"{LABEL}: cannot list '{EXTRAS_DIR}': {exc}", level="error")
        return []
    if names is None:
        log(f"{LABEL}: '{EXTRAS_DIR}' is missing, skipped", level="info")
        return []
    result.skipped_folders = sorted(n for n in names if n in SKIPPED_EXTRAS)
    result.unknown_folders = sorted(
        n for n in names if n not in EXTRAS_TYPES and n not in SKIPPED_EXTRAS)
    for name in result.unknown_folders:
        log(f"{LABEL}: unknown Extras folder '{name}', skipped",
            level="warning")
    return sorted(n for n in names if n in EXTRAS_TYPES and n != "Cover")


def _scan_extras(root, index, root_key, result, writer, report,
                 is_cancelled, present) -> bool:
    """Replace the unit of every Extras folder; return ``False`` when cancelled.

    ``present`` receives the units the cleanup must keep: those of the listed
    folders, and of every other known folder while it has rows (a missing or
    empty folder is unavailable, not "every file gone").
    """

    ctx = (root, root_key, result, writer, is_cancelled)
    unavailable = {f"{_EXTRAS_PREFIX}{name}" for name in EXTRAS_TYPES} - {COVER_UNIT}
    folders = _extras_folders(root, result)
    total_folders = len(folders)
    for folder_index, folder in enumerate(folders, 1):
        start = (folder_index - 1) * 100 // total_folders
        end = folder_index * 100 // total_folders
        inventory = extras_inventory(
            root, folder, is_cancelled,
            lambda count, name=folder: report(
                None, f"reading Extras/{name}... ({count} files)"))
        unit = f"{_EXTRAS_PREFIX}{folder}"
        if inventory.state == STATE_CANCELLED:
            return False
        if inventory.state == STATE_MISSING:
            report(end, f"Extras/{folder} missing")
            continue
        if inventory.state == STATE_COMPLETE and not inventory.files:
            report(end, f"Extras/{folder} is empty")
            continue
        unavailable.discard(unit)
        present.append(unit)
        if inventory.state != STATE_COMPLETE:
            writer.record_unreadable(unit, inventory.state)
            report(end, f"Extras/{folder} inventory {inventory.state}")
            continue
        result.folders.append(folder)
        rows, state = _folder_rows(
            folder, inventory, index, ctx, report, start, end)
        if state == STATE_CANCELLED:
            return False
        if state == STATE_COMPLETE:
            writer.replace(unit, rows)
    if result.errors == 0 and writer.keeps_unavailable(
            lambda unit: unit in unavailable, "a missing or empty Extras folder"):
        present.extend(unavailable)
    if not total_folders:
        report(100, "Extras scan complete (0 folders)")
    return True


def _sid_references(games) -> list:
    """Return the distinct ``(set id, path, reference)`` of every NFO SID reference.

    ``path`` is below ``C64Music`` and without a trailing subtune number
    (``Hawkeye.sid (#3)``); an invalid reference has the path ``None``.
    ``reference`` is the value as written.
    """

    seen = set()
    found = []
    for set_id in sorted(games):
        for ref in (games[set_id].get("sid"), games[set_id].get("intro_sid")):
            state, path = normalize_ref(
                _SUBTUNE.sub("", (ref or "").rstrip()), C64MUSIC_DIR)
            if state == "absent":
                continue
            key = (set_id, path)
            if key not in seen:
                seen.add(key)
                found.append((set_id, path if state == "valid" else None, ref))
    return found


class _SidFolders:
    """The names of the folders that hold referenced SIDs, each listed once."""

    def __init__(self, root) -> None:
        self._root = root
        self._names: dict = {}

    def load(self, parents, report, is_cancelled) -> bool:
        """List every parent folder; return ``False`` when cancelled.

        Raises:
            OSError: If a folder exists but cannot be read.
        """

        ordered = sorted(parents)
        total = len(ordered)
        report(0, f"checking SID folders... (0/{total})")
        for count, parent in enumerate(ordered, 1):
            if is_cancelled():
                return False
            folder = os.path.join(
                self._root, C64MUSIC_DIR, *(parent.split("/") if parent else ()))
            try:
                names = list_names(folder)
            except NotADirectoryError:
                names = None
            lower: dict = {}
            for name in sorted(names or ()):
                lower.setdefault(name.lower(), name)
            self._names[parent] = (names, lower)
            if count % PROGRESS_EVERY == 0 or count == total:
                report(int(count / total * 70),
                       f"checking SID folders... ({count}/{total})")
        if not total:
            report(70, "checking SID folders... (0/0)")
        return True

    def find(self, path) -> str | None:
        """Return the existing path (exact, else ignoring the case), ``None`` when absent."""

        parent, name = posixpath.split(path)
        names, lower = self._names.get(parent, (None, {}))
        if not names:
            return None
        if name in names:
            return path
        actual = lower.get(name.lower())
        return posixpath.join(parent, actual) if actual else None


def _sid_rows(references, folders, index, root_key, sid, report) -> tuple:
    """Return ``(rows, found paths)`` and fill the counters and the missing list."""

    rows = []
    paths = set()
    total = len(references)
    report(70, f"matching SID references... (0/{total})")
    for count, (set_id, path, ref) in enumerate(references, 1):
        sid.referenced += 1
        actual = folders.find(path) if path is not None else None
        if actual is None:
            sid.missing.append(f"{index.name_of.get(set_id, set_id)}: {ref}")
        else:
            sid.found += 1
            paths.add(actual)
            rows.append((set_id, SOURCE, root_key, SID_UNIT, "soundtrack", "sid",
                         f"{C64MUSIC_DIR}/{actual}", None))
        if count % PROGRESS_EVERY == 0 or count == total:
            report(70 + int(count / total * 20),
                   f"matching SID references... ({count}/{total})")
    if not total:
        report(90, "matching SID references... (0/0)")
    return rows, paths


def _count_unassigned(sid, lengths, found) -> None:
    """Fill the SID report with what the song length file lists and no game uses."""

    assigned = found & lengths.paths
    assigned_top = Counter(path.split("/", 1)[0] for path in assigned)
    sid.total = lengths.total
    sid.unassigned = lengths.total - len(assigned)
    sid.unassigned_by_top = Counter({
        top: count - assigned_top.get(top, 0)
        for top, count in lengths.by_top.items()})
    sid.unassigned_games = sorted(
        path for path in lengths.paths
        if path.split("/", 1)[0] == _GAMES and path not in found)


def _store_lengths(root, found, dat_repo, result, sid) -> None:
    """Read the song lengths of the found SIDs and replace ``sid_tune``.

    Without a song length file, or after a failure, the table stays as it is.
    """

    try:
        read = read_songlengths(root, found)
    except OSError as exc:
        _fail(result, f"{SID_UNIT}: song lengths: {exc}")
        return
    if read is None:
        return
    label, lengths = read
    try:
        dat_repo.replace_sid_tunes(lengths.lengths)
    except sqlite3.Error as exc:
        _fail(result, f"{SID_UNIT}: sid_tune: {exc}")
        return
    sid.songlengths = label
    sid.without_length = len(found) - len(lengths.lengths)
    _count_unassigned(sid, lengths, found)


def _fail(result, message) -> None:
    """Count and log one error that has no unit of its own."""

    result.errors += 1
    result.failed_units.append(message)
    log(f"{LABEL}: {message}", level="error")


def _scan_sids(root, index, games, root_key, ctx) -> bool:
    """Replace the ``C64Music`` unit and store the song lengths; ``False`` when cancelled.

    A missing or empty ``C64Music`` folder keeps a stored unit and its song
    lengths (unavailable source).
    """

    result, writer, dat_repo, report, is_cancelled, sid = ctx
    try:
        music = list_names(os.path.join(root, C64MUSIC_DIR))
    except OSError as exc:
        writer.record_error(SID_UNIT, exc)
        return True
    if not music and writer.keeps_unavailable(
            lambda unit: unit == SID_UNIT, f"{C64MUSIC_DIR} ({'empty' if music is not None else 'missing'})"):
        report(100, "SID scan skipped (C64Music unavailable)")
        return True
    if music is None:
        log(f"{LABEL}: '{C64MUSIC_DIR}' is missing, no SID is stored", level="info")
    references = _sid_references(games)
    parents = {posixpath.dirname(path) for _set, path, _ref in references
               if path is not None}
    folders = _SidFolders(root)
    try:
        if not folders.load(parents, report, is_cancelled):
            return False
    except OSError as exc:
        writer.record_error(SID_UNIT, exc)
        return True
    rows, found = _sid_rows(
        references, folders, index, root_key, sid, report)
    report(95, "reading SID song lengths...")
    if writer.replace(SID_UNIT, rows):
        _store_lengths(root, found, dat_repo, result, sid)
    report(100, "SID scan complete")
    return True


def scan_gb64_media(root, index, games, art_repo, dat_repo, root_key, report,
                    is_cancelled) -> tuple:
    """Index the Extras folders and the referenced SIDs; return ``(result, SID report)``.

    Each Extras folder is listed once; a file is stored for a game when its
    name fits exactly one game, an ``Extras`` zip member by member (displayable
    members only). The SIDs come from the ``SID`` and ``Intro SID`` references
    of the NFOs, checked with one directory read per folder; the song lengths
    of the found ones go to dat.db. A unit that cannot be read completely
    keeps its rows; stale units are removed only after a complete, error-free,
    non-cancelled phase.

    Args:
        root: The GameBase64 folder.
        index: The :class:`~umsa_core.gb64.names.Gb64Index` with the keys of
            ``games``.
        games: ``{set id: gb64_game row}`` after the metadata phase.
        art_repo: The artwork repository.
        dat_repo: The DAT repository (``sid_tune``).
        root_key: Root key of ``root``.
        report: ``report(percent, what)`` progress callback.
        is_cancelled: Predicate that returns ``True`` to stop.
    """

    result = MediaResult()
    sid = SidReport()
    writer = UnitWriter(art_repo, root_key, result, source=SOURCE, label=LABEL)
    present = [COVER_UNIT]
    def range_reporter(start, end):
        def mapped(percent=None, what=None):
            if percent is None:
                report(None, what)
            else:
                percent = max(0, min(100, percent))
                report(start + (end - start) * percent // 100, what)

        return mapped

    extras_report = range_reporter(0, 70)
    sid_report = range_reporter(70, 95)
    if not _scan_extras(root, index, root_key, result, writer, extras_report,
                        is_cancelled, present):
        _cancel(result)
        return result, sid
    present.append(SID_UNIT)
    extras_report(100, "Extras scan complete")
    ctx = (result, writer, dat_repo, sid_report, is_cancelled, sid)
    if not _scan_sids(root, index, games, root_key, ctx):
        _cancel(result)
        return result, sid
    if result.errors == 0:
        if is_cancelled():
            _cancel(result)
            return result, sid
        writer.cleanup(
            present,
            lambda unit: unit.startswith(_EXTRAS_PREFIX) or unit == SID_UNIT)
    report(100, "GameBase64 media complete")
    return result, sid
