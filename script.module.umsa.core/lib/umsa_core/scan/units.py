"""Shared base of the eXoDOS and GameBase64 artwork phases: result, unit writer, root cleanup.

Scan units are replaced atomically. A unit that cannot be read completely keeps
its previous artwork; stale units are removed only after a complete, successful,
non-cancelled phase, so an unavailable source never looks like an empty one.
"""

from __future__ import annotations

import posixpath
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from ..logging import log
from .inventory import STATE_COMPLETE

_UNIT_SEPARATORS = re.compile(r"[\\/]+")


@dataclass
class PhaseResult:
    """Outcome of one artwork phase.

    Attributes:
        state: ``STATE_*`` of the phase; only ``complete`` allows cleanup.
        units: Scan units replaced.
        rows: Artwork rows written.
        errors: Failed units and failed reads.
        aborted: The phase was cancelled.
        label: Source shown in the log.
        archives: Archives scanned (media phase).
        unpacked: Games served from unpacked files (media phase).
        unmatched: Log lines of names without a set.
        ambiguous: Log lines of names that fit several sets.
        skipped: Files not stored, counted per reason (for example the
            unmapped image category).
        failed_units: ``"<unit>: <error>"`` of every failed unit.
    """

    state: str = STATE_COMPLETE
    units: int = 0
    rows: int = 0
    errors: int = 0
    aborted: bool = False
    label: str = ""
    archives: int = 0
    unpacked: int = 0
    unmatched: list = field(default_factory=list)
    ambiguous: list = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    failed_units: list = field(default_factory=list)


def file_extension(name) -> str:
    """Return the lower-case extension of a file name or path, without the dot."""

    return posixpath.splitext(name)[1][1:].lower()


def split_unit(unit) -> list:
    """Split a stored scan unit into path components (portable separators)."""

    return [part for part in _UNIT_SEPARATORS.split(unit or "") if part]


class UnitWriter:
    """Replace the scan units of one phase and record their errors.

    Args:
        art_repo: The :class:`~umsa_core.artwork_repository.ArtworkRepository`.
        root_key: Root key of the collection folder.
        result: The phase result that counts units, rows and errors.
        source: ``art_set.source`` of the collection.
        label: Prefix of the log lines (``"UMSA exodos artwork"``).
    """

    def __init__(self, art_repo, root_key, result, *, source, label):
        self._repo = art_repo
        self._root_key = root_key
        self._result = result
        self._source = source
        self._label = label

    def replace(self, unit, rows, dir_mtime=None) -> bool:
        """Replace one unit; return ``False`` after recording its error.

        ``dir_mtime`` is stored with the unit (the archive's mtime).
        """

        try:
            self._repo.replace_scan_unit(
                self._source, self._root_key, unit, rows, dir_mtime=dir_mtime)
        except Exception as exc:  # noqa: BLE001 - a failed unit is recorded; the scan goes on
            self.record_error(unit, exc)
            return False
        self._result.units += 1
        self._result.rows += len(rows)
        return True

    def replace_many(self, items) -> None:
        """Replace several units in one transaction; record what fails.

        ``items`` are ``(unit, rows, dir_mtime)``. A failed unit keeps its rows
        and is recorded like in :meth:`replace`, the others are stored. A
        failed commit is one error and keeps the rows of every unit.
        """

        failed = []
        rows_written = 0
        try:
            with self._repo.batch():
                for unit, rows, dir_mtime in items:
                    try:
                        self._repo.replace_scan_unit(
                            self._source, self._root_key, unit, rows,
                            dir_mtime=dir_mtime)
                    except Exception as exc:  # noqa: BLE001 - a failed unit is recorded; the scan goes on
                        failed.append((unit, exc))
                    else:
                        rows_written += len(rows)
        except Exception as exc:  # noqa: BLE001 - a failed commit is recorded; the scan goes on
            self._result.errors += 1
            self._result.failed_units.append(f"{len(items)} units not stored: {exc}")
            log(f"{self._label}: {len(items)} units not stored: {exc}", level="error")
        else:
            self._result.units += len(items) - len(failed)
            self._result.rows += rows_written
        for unit, error in failed:
            self.record_error(unit, error)

    def stored_units(self) -> dict:
        """Return the stored state of every unit: ``{unit: (status, dir_mtime, set_ids)}``."""

        return self._repo.get_scan_unit_sets(self._source, self._root_key)

    def keeps_unavailable(self, classify, what) -> bool:
        """Return whether a source that lists nothing must be treated as unavailable.

        ``True`` (and one warning) when a stored unit that ``classify``
        recognizes has artwork rows: an unmounted share lists as an empty
        folder, so the phase must neither replace nor clean up those units.
        A failed read also gives ``True``.
        """

        try:
            stored = self.stored_units()
        except Exception as exc:  # noqa: BLE001 - when in doubt the stored units are kept
            log(f"{self._label}: {what} lists nothing and the stored units cannot "
                f"be read ({exc}); keeping them", level="warning")
            return True
        kept = [unit for unit, (_status, _mtime, set_ids) in stored.items()
                if set_ids and classify(unit)]
        if not kept:
            return False
        log(f"{self._label}: {what} lists nothing while {len(kept)} unit(s) with "
            "artwork are stored; treating it as unavailable, keeping them",
            level="warning")
        return True

    def note_missing(self, classify, what) -> None:
        """Log a missing source: a warning while rows of it are stored, else an info line.

        Missing is no error; the caller must keep the units ``classify`` recognizes.
        """

        if not self.keeps_unavailable(classify, f"{what} (missing)"):
            log(f"{self._label}: {what} is missing, skipped", level="info")

    def record_unreadable(self, what, state) -> None:
        """Count a source that exists but was not read in full as one error.

        ``state`` is its ``STATE_*``. The caller must keep the stored units.
        """

        self._result.errors += 1
        self._result.failed_units.append(f"{what}: inventory {state}")
        log(f"{self._label}: {what} inventory is {state}, keeping its existing rows",
            level="error")

    def units_below(self, folders) -> set:
        """Return the stored units with a file below one of ``folders`` (root-relative)."""

        return self._repo.get_units_below(self._source, self._root_key, folders)

    def record_error(self, unit, exc) -> None:
        """Count a unit error, log it and mark the unit errored (best effort)."""

        self._result.errors += 1
        self._result.failed_units.append(f"{unit}: {exc}")
        log(f"{self._label}: unit '{unit}' failed: {exc}", level="error")
        try:
            self._repo.set_scan_unit_error(
                self._source, self._root_key, unit, str(exc))
        except Exception as status_exc:  # noqa: BLE001 - error status is best effort; must not mask the original error
            log(f"{self._label}: could not record error for unit "
                f"'{unit}': {status_exc}", level="error")

    def cleanup(self, present_units, classify) -> None:
        """Remove persisted units that ``classify`` recognizes but that are gone.

        Call it only after a complete, error-free, non-cancelled phase. A
        failed list or delete is one counted error and leaves every unit in
        place (the delete is one savepoint).
        """

        present = {tuple(split_unit(unit)) for unit in present_units}
        try:
            persisted = self._repo.list_scan_units(self._source, self._root_key)
        except Exception as exc:  # noqa: BLE001 - a failed cleanup is logged and counted
            self._cleanup_failed(f"cannot list existing units: {exc}")
            return
        obsolete = [
            unit for unit in persisted
            if classify(unit) and tuple(split_unit(unit)) not in present]
        if not obsolete:
            return
        try:
            removed = self._repo.delete_scan_units(
                self._source, self._root_key, obsolete)
        except Exception as exc:  # noqa: BLE001 - a failed cleanup is logged and counted
            self._cleanup_failed(f"cannot remove obsolete units: {exc}")
            return
        log(f"{self._label}: removed {removed} artwork rows of "
            f"{len(obsolete)} obsolete unit(s)", level="info")

    def _cleanup_failed(self, message) -> None:
        """Count a failed cleanup and log it."""

        self._result.errors += 1
        log(f"{self._label}: {message}", level="error")


def delete_other_roots(art_repo, source, root_key, summary, label) -> None:
    """Delete the rows of ``source`` folders other than ``root_key``.

    A moved collection folder gets a new root key and its rows can never be
    resolved again. Call it only after complete, error-free phases. A database
    error is logged with the prefix ``label`` and counted in ``summary.errors``.
    """

    try:
        removed = art_repo.delete_other_roots(source, [root_key])
    except sqlite3.Error as exc:
        summary.errors += 1
        log(f"{label}: old root cleanup failed: {exc}", level="error")
        return
    if removed:
        log(f"{label}: removed {removed} artwork record(s) "
            "of roots no longer configured")
