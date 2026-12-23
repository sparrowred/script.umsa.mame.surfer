"""Shared base of the eXoDOS and GameBase64 scan runs: progress, stop, connections, counting."""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager

from ..artwork_repository import ArtworkRepository, create_artwork_tables
from ..dat_repository import DatRepository, create_dat_tables
from ..logging import log
from ..sqlite import connect_sqlite
from .progress import range_reporter


class ScanRunBase:
    """State and helpers of one scan while the caller holds the scan lock.

    A subclass sets ``LABEL``, runs its steps and writes its log. The scanner
    provides ``_db_paths``, ``_initialize_dat``, ``_initialize_art``,
    ``_progress`` and ``_is_cancelled``.

    Args:
        scanner: The scanner the run belongs to.
        cancel_event: Optional ``threading.Event`` that stops the scan.
        summary: The fresh summary; the run counts in ``aborted``,
            ``cancelled``, ``errors`` and the ``artwork_*`` numbers.

    Attributes:
        LABEL: Prefix of the log lines (``"UMSA exodos scan"``).
        summary: The summary the scan returns.
    """

    LABEL = "UMSA scan"

    def __init__(self, scanner, cancel_event, summary):
        self._scanner = scanner
        self._cancel_event = cancel_event
        self.summary = summary
        self._predicate_failed = False
        self._last_progress = 0
        self._dat_conn = None
        self._dat_repo = None
        self._art_repo = None
        self._started_at = time.monotonic()
        self._finished_normally = False

    def _report(self, percent=None, what=None):
        """Forward a nondecreasing progress update to the host, if configured."""

        if self._scanner._progress is not None:
            if percent is not None:
                percent = max(self._last_progress, min(99, max(0, percent)))
                self._last_progress = percent
            self._scanner._progress(percent, what)

    def _range_reporter(self, start, end):
        """Return a callback that maps a phase's 0-100 progress into its range."""

        return range_reporter(self._report, start, end)

    def _complete_progress(self):
        """Report 100% when the run finished normally; call it after the log was written."""

        if self._finished_normally and self._scanner._progress is not None:
            self._last_progress = 100
            self._scanner._progress(100, "scan complete")

    def _stop_requested(self, where):
        """Return ``True`` when the scan must stop at ``where``.

        A cancel event, a cancelling predicate or a failing predicate stop the
        scan. A failure is logged once and remembered, so the subclass can
        count it as one error.
        """

        if self._cancel_event is not None and self._cancel_event.is_set():
            return True
        if self._predicate_failed:
            return True
        try:
            return bool(self._scanner._is_cancelled())
        except Exception as exc:  # noqa: BLE001 - a failing host predicate counts as a stop request
            self._predicate_failed = True
            log(f"{self.LABEL}: cancellation predicate failed {where} "
                f"({exc}); stopping", level='error')
            return True

    def _abort(self):
        """Mark the scan as aborted by one error."""

        self.summary['aborted'] = True
        self.summary['errors'] += 1

    def _cancel(self):
        """Mark the scan as stopped on request before anything was stored.

        That is no error unless a failing predicate caused the stop.
        """

        self.summary['aborted'] = True
        self.summary['cancelled'] = True
        if self._predicate_failed:
            self.summary['errors'] += 1

    def _count_unexpected_end(self):
        """Mark a run that an exception ended as aborted by one error.

        Call it in the ``finally`` of the steps, before the log is written. A
        run that finished, aborted or was cancelled by itself stays as it is.
        """

        if not (self._finished_normally or self.summary['aborted']
                or self.summary['cancelled']):
            self._abort()

    @contextmanager
    def _connections(self):
        """Open the dat and artwork connections with their schema; close both at the end."""

        paths = self._scanner._db_paths
        dat_conn = None
        art_conn = None
        try:
            dat_conn = connect_sqlite(paths.dat_db, row_factory=sqlite3.Row)
            self._init_schema(
                dat_conn, self._scanner._initialize_dat, create_dat_tables)
            art_conn = connect_sqlite(paths.artwork_db, row_factory=sqlite3.Row)
            self._init_schema(
                art_conn, self._scanner._initialize_art, create_artwork_tables)
            self._dat_conn = dat_conn
            self._dat_repo = DatRepository(dat_conn)
            self._art_repo = ArtworkRepository(art_conn)
            yield
        finally:
            if art_conn is not None:
                art_conn.close()
            if dat_conn is not None:
                dat_conn.close()

    @staticmethod
    def _init_schema(conn, initialize, default):
        """Create the schema on ``conn`` with ``initialize`` or ``default``; commit."""

        cursor = conn.cursor()
        try:
            (initialize or default)(cursor)
        finally:
            cursor.close()
        conn.commit()

    def _record(self, phase):
        """Add the numbers of a finished artwork phase to the summary."""

        summary = self.summary
        summary['artwork_units'] += phase.units
        summary['artwork_rows'] += phase.rows
        summary['artwork_errors'] += phase.errors
        summary['errors'] += phase.errors
        summary['artwork_aborted'] = summary['artwork_aborted'] or phase.aborted
        summary['cancelled'] = summary['cancelled'] or phase.aborted
