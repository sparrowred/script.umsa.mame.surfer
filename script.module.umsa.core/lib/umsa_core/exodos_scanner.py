"""eXoDOS scan: XML metadata into dat.db, then images and media into artwork.db.

The metadata (dat rows, game mapping, source row) is published atomically after
the XML was parsed; a missing root, an empty set mapping, a missing XML or an
XML without a matched game aborts before any change. Artwork is replaced per
scan unit. The two databases are not atomic across each other. Every run that acquires the scan lock writes
``exodosscan.log`` with its status and duration, including aborted runs. Uses
its own connections.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

from .artwork import root_key_for_path
from .artwork_repository import ArtworkRepository, create_artwork_tables
from .dat_repository import DatRepository, create_dat_tables
from .exodos_artwork import PhaseResult, delete_other_roots
from .exodos_images import scan_images
from .exodos_media import scan_media
from .exodos_names import ExodosIndex
from .exodos_parser import parse_exodos_metadata
from .exodos_sources import STATE_CANCELLED, STATE_SKIPPED, open_metadata_xml
from .logging import log
from .scan_coordinator import ScanBusyError, ScanLockContext, scan_coordinator
from .scan_log import ScanLog
from .sqlite import connect_sqlite, connect_sqlite_readonly

METADATA_FILE = "MS-DOS.xml"
METADATA_PROGRESS_END = 10
IMAGE_PROGRESS_RANGE = (10, 50)
MEDIA_PROGRESS_RANGE = (50, 95)


def _new_summary(busy=False):
    """Return a fresh scan summary with every key at its neutral value."""

    return {
        'busy': busy,
        'aborted': False,
        'errors': 0,
        'matched': 0,
        'unmatched': 0,
        'sets_without_game': 0,
        'artwork_units': 0,
        'artwork_rows': 0,
        'artwork_errors': 0,
        'artwork_aborted': False,
        'artwork_unmatched': 0,
        'artwork_images_unmatched': 0,
        'artwork_image_state': 'skipped',
        'artwork_media_state': 'skipped',
        'log': None,
    }


class ExodosScanner:
    """Import eXoDOS metadata and artwork into the UMSA databases.

    Args:
        db_paths: Resolved Core data paths (needs ``umsa_db``, ``dat_db``,
            ``artwork_db`` and ``scan_log``).
        initialize_dat: Optional callable taking the DAT DB cursor; default
            :func:`umsa_core.dat_repository.create_dat_tables`.
        initialize_art: Optional callable taking the artwork DB cursor;
            default :func:`umsa_core.artwork_repository.create_artwork_tables`.
        progress: Optional ``progress(percent, what)`` callback. Percentages
            never decrease across scan stages and reach 100 when the scan
            completes; ``None`` for either value keeps it.
        is_cancelled: Optional predicate returning ``True`` when the host wants
            the scan to stop; a predicate that raises stops the scan.
    """

    def __init__(self, db_paths, initialize_dat=None, initialize_art=None,
                 progress=None, is_cancelled=None):
        self._db_paths = db_paths
        self._initialize_dat = initialize_dat
        self._initialize_art = initialize_art
        self._progress = progress
        self._is_cancelled = is_cancelled or (lambda: False)

    def scan(self, exodos_path, cancel_event=None):
        """Scan an eXoDOS installation under the shared scan lock; return the summary.

        When another scan holds the lock, return at once with ``busy`` set.
        The metadata is published before the artwork phase, so a later artwork
        failure or cancel keeps it. Every run that acquires the scan lock
        writes ``exodosscan.log`` with its status and duration, including runs
        that abort before publication (a write failure is only logged).

        Returns:
            Summary with ``busy``, ``aborted`` (metadata phase or pre-scan
            failure), ``errors``, ``matched`` (games stored), ``unmatched``
            (games without a set), ``sets_without_game``, ``artwork_units``,
            ``artwork_rows``, ``artwork_errors``, ``artwork_aborted``,
            ``artwork_unmatched`` (GameData archives without a set),
            ``artwork_images_unmatched`` (image names without a set),
            ``artwork_image_state`` / ``artwork_media_state``
            (``complete``, ``missing``, ``inaccessible``, ``not_a_directory``,
            ``incomplete``, ``cancelled`` or ``skipped`` when the phase was not
            attempted) and ``log`` (path of ``exodosscan.log`` or ``None``).
        """

        try:
            lock_ctx = ScanLockContext(scan_coordinator)
            lock_ctx.__enter__()
        except ScanBusyError:
            log("UMSA exodos scan: rejected, another scan is already running",
                level='warning')
            return _new_summary(busy=True)

        try:
            return self._scan_locked(exodos_path, cancel_event)
        finally:
            lock_ctx.__exit__(None, None, None)

    def _load_sets(self):
        """Return ``{sets.name: id}`` of software list ``exodos`` from umsa.db."""

        uconn = connect_sqlite_readonly(self._db_paths.umsa_db)
        try:
            rows = uconn.execute(
                "SELECT sets.id, sets.name "
                "FROM sets JOIN swl ON sets.swllink_id=swl.id "
                "WHERE swl.name = 'exodos'"
            ).fetchall()
        finally:
            uconn.close()
        return {name: set_id for set_id, name in rows if name}

    def _scan_locked(self, exodos_path, cancel_event=None):
        """Run the scan while the caller holds the scan lock."""

        return _ScanRun(self, exodos_path, cancel_event).execute()


class _ScanRun:
    """State and steps of one scan while the caller holds the scan lock."""

    def __init__(self, scanner, exodos_path, cancel_event):
        self._scanner = scanner
        self._root = exodos_path
        self._cancel_event = cancel_event
        self.summary = _new_summary()
        self._sets = {}
        self._label = ""
        self._parsed = None
        self._sets_without_game = []
        self._published = False
        self._predicate_failed = False
        self._last_progress = 0
        self._images = PhaseResult(state=STATE_SKIPPED)
        self._media = PhaseResult(state=STATE_SKIPPED)
        self._dat_conn = None
        self._dat_repo = None
        self._art_repo = None
        self._started_at = time.monotonic()

    def execute(self):
        """Run the scan steps in order and return the summary."""

        try:
            if not self._check_start():
                return self.summary
            if not self._load_sets():
                return self.summary
            if not self._read_metadata():
                return self.summary
            with self._connections():
                if not self._publish_metadata():
                    return self.summary
                self._scan_artwork()
                self._dat_conn.commit()
            self._complete_progress()
            return self.summary
        finally:
            self._finish()

    # -- helpers ---------------------------------------------------------

    def _report(self, percent=None, what=None):
        """Forward a nondecreasing progress update to the host, if configured."""

        if self._scanner._progress is not None:
            if percent is not None:
                percent = max(self._last_progress, min(99, max(0, percent)))
                self._last_progress = percent
            self._scanner._progress(percent, what)

    def _range_reporter(self, start, end):
        """Return a callback that maps a phase's 0-100 progress into its range."""

        def report(percent=None, what=None):
            if percent is None:
                self._report(what=what)
            else:
                percent = max(0, min(100, percent))
                mapped = start + (end - start) * percent // 100
                self._report(mapped, what)

        return report

    def _complete_progress(self):
        """Report 100% once all scan phases and finalization have returned."""

        if self._scanner._progress is not None:
            self._last_progress = 100
            self._scanner._progress(100, "scan complete")

    def _stop_requested(self, where):
        """Return ``True`` when the scan must stop at ``where``.

        A cancel event, a cancelling predicate or a failing predicate stop the
        scan. A failure is logged once and remembered, so the artwork phase can
        count it as an error.
        """

        if self._cancel_event is not None and self._cancel_event.is_set():
            return True
        if self._predicate_failed:
            return True
        try:
            return bool(self._scanner._is_cancelled())
        except Exception as exc:  # noqa: BLE001 - a failing host predicate counts as a stop request
            self._predicate_failed = True
            log(f"UMSA exodos scan: cancellation predicate failed {where} "
                f"({exc}); stopping", level='error')
            return True

    def _abort(self):
        """Mark the scan as aborted by one error."""

        self.summary['aborted'] = True
        self.summary['errors'] += 1

    # -- steps -----------------------------------------------------------

    def _check_start(self):
        """Return ``True`` when the scan may start (no cancel, root configured)."""

        if self._stop_requested("at the start"):
            self._abort()
            return False
        if not self._root:
            log("UMSA exodos scan: no eXoDOS root configured", level='error')
            self._abort()
            return False
        return True

    def _load_sets(self):
        """Load ``{sets.name: id}`` of software list ``exodos``; abort on failure.

        Aborting before anything is touched means a failed scan can never look
        like a valid empty result.
        """

        try:
            self._sets = self._scanner._load_sets()
        except Exception as exc:  # noqa: BLE001 - any failure aborts the scan, logged and counted
            log(f"UMSA exodos scan: cannot load exodos set mapping: {exc}",
                level='error')
            self._abort()
            return False
        if not self._sets:
            log("UMSA exodos scan: no eXoDOS sets in the UMSA mapping; "
                "aborting without changes", level='error')
            self._abort()
            return False
        return True

    def _parse_metadata(self):
        """Parse the metadata XML into ``self._parsed``; return ``False`` on failure."""

        try:
            with open_metadata_xml(self._root) as (label, stream):
                self._label = label
                self._parsed = parse_exodos_metadata(stream, self._sets)
        except FileNotFoundError as exc:
            log("UMSA exodos scan: no MS-DOS.xml (unpacked or in "
                f"Content/XODOSMetadata.zip): {exc}", level='error')
            return False
        except Exception as exc:  # noqa: BLE001 - an unreadable metadata source aborts the scan, logged and counted
            log(f"UMSA exodos scan: cannot read or parse MS-DOS.xml: {exc}",
                level='error')
            return False
        return True

    def _read_metadata(self):
        """Parse the metadata XML and count the unmatched games and sets; abort on failure."""

        self._report(percent=0, what='reading MS-DOS.xml')
        if not self._parse_metadata():
            self._report(what='exodos metadata failed', percent=0)
            self._abort()
            return False

        self._report(what='scanning xml...', percent=5)
        report = self._parsed.report
        for game_label in report.unmatched:
            log(f"UMSA exodos scan: no set for game {game_label}",
                level='warning')
        matched = {game.set_id for game in self._parsed.games}
        self._sets_without_game = sorted(
            name for name, set_id in self._sets.items()
            if set_id not in matched)
        self.summary['unmatched'] = len(report.unmatched)
        self.summary['sets_without_game'] = len(self._sets_without_game)
        return True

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

    def _publish_metadata(self):
        """Publish the parsed games; return ``False`` when the scan stops here.

        An empty result never wipes the stored metadata and aborts the scan,
        so the artwork phases never run with an empty game index.
        """

        if self._stop_requested("before writing metadata"):
            log("UMSA exodos scan: stopped before writing metadata, "
                "existing records kept", level='warning')
            self._abort()
            return False

        games = self._parsed.games
        if games:
            report = self._parsed.report
            self._dat_repo.replace_exodos(games, {
                'file': METADATA_FILE,
                'version': None,
                'date': report.latest_change or None,
                'entries': len(games),
                'unmatched_entries': len(report.unmatched),
                'unmatched_sets': len(self._sets_without_game),
                'unmatched_drivers': 0,
                'scanned_at': datetime.now().isoformat(timespec='seconds'),
            })
            self._published = True
        else:
            log("UMSA exodos scan: no game of the metadata matched an eXoDOS "
                "set; aborting, existing records kept", level='error')
            self.summary['matched'] = 0
            self._abort()
            return False
        self.summary['matched'] = len(games)
        self._report(percent=METADATA_PROGRESS_END, what='metadata complete')
        return True

    def _run_phases(self):
        """Run the image phase, then the media phase unless the first one was stopped."""

        index = ExodosIndex.from_games(self._parsed.games)
        root_key = root_key_for_path(self._root)

        def stop():
            return self._stop_requested("in the artwork phase")

        image_report = self._range_reporter(*IMAGE_PROGRESS_RANGE)
        self._images = scan_images(
            self._root, index, self._art_repo, root_key, image_report, stop)
        if not self._images.aborted:
            image_report(100, "image scan complete")
        self._record(self._images)
        if self._images.aborted:
            return
        if stop():
            self.summary['artwork_aborted'] = True
            self._media = PhaseResult(state=STATE_CANCELLED, aborted=True)
            return
        media_report = self._range_reporter(*MEDIA_PROGRESS_RANGE)
        self._media = scan_media(
            self._root, index, self._art_repo, root_key, media_report, stop)
        if not self._media.aborted:
            media_report(100, "media scan complete")
        if not self._media.aborted and (
                self._images.errors + self._media.errors == 0):
            delete_other_roots(self._art_repo, root_key, self._media)
        self._record(self._media)

    def _record(self, phase):
        """Add the numbers of a finished phase to the summary."""

        summary = self.summary
        summary['artwork_units'] += phase.units
        summary['artwork_rows'] += phase.rows
        summary['artwork_errors'] += phase.errors
        summary['errors'] += phase.errors
        summary['artwork_aborted'] = summary['artwork_aborted'] or phase.aborted

    def _scan_artwork(self):
        """Index images and media; the metadata stays whatever the outcome."""

        summary = self.summary
        try:
            self._run_phases()
        except Exception as exc:  # noqa: BLE001 - artwork phase failure is logged and counted; the metadata stays
            log(f"UMSA exodos scan: artwork phase failed: {exc}",
                level='error')
            summary['artwork_aborted'] = True
            summary['artwork_errors'] += 1
            summary['errors'] += 1
        summary['artwork_unmatched'] = len(self._media.unmatched)
        summary['artwork_images_unmatched'] = len(self._images.unmatched)
        summary['artwork_image_state'] = self._images.state
        summary['artwork_media_state'] = self._media.state
        if self._predicate_failed:
            summary['artwork_aborted'] = True
            summary['artwork_errors'] += 1
            summary['errors'] += 1

    def _finish(self):
        """Write ``exodosscan.log`` and one summary line."""

        summary = self.summary
        report = self._parsed.report if self._parsed is not None else None
        games = len(self._parsed.games) if self._parsed is not None else 0
        status = ('published' if self._published else
                  'aborted' if summary['aborted'] else 'not published')

        scan_log = ScanLog(
            self._scanner._db_paths.scan_log('exodos'), 'UMSA exodos scan',
            started_at=self._started_at)
        scan_log.line(f"Root: {self._root}")
        scan_log.line(f"Status: {status}")
        scan_log.line(f"Metadata: {self._label or 'not read'}")
        scan_log.line(f"Sets in umsa.db (exodos): {len(self._sets)}")
        if report is None:
            scan_log.line("Games in XML: not read")
        else:
            scan_log.line(
                f"Games in XML: {report.games}, stored: {games}, "
                f"without a set: {len(report.unmatched)}, "
                f"case-insensitive matches: {report.case_matches}, "
                f"ambiguous: {len(report.ambiguous)}, "
                f"sets without a game: {len(self._sets_without_game)}")
        images, media = self._images, self._media
        scan_log.line(
            f"Images: {images.label} ({images.state}), "
            f"units {images.units}, rows {images.rows}")
        scan_log.line(
            f"Media: GameData {media.label} ({media.state}), "
            f"archives {media.archives}, "
            f"unchanged archives {media.skipped['unchanged archives']}, "
            f"unpacked games {media.unpacked}, "
            f"rows {media.rows}")
        for heading, lines in (
                ('games without a set (not stored)',
                 report.unmatched if report else []),
                ('sets without an XML game', self._sets_without_game),
                ('ambiguous names', report.ambiguous if report else []),
                ('images without a set', images.unmatched),
                ('ambiguous image titles', images.ambiguous),
                ('image categories not mapped',
                 [f"{name}: {files}"
                  for name, files in sorted(images.skipped.items())]),
                ('GameData archives without a set', media.unmatched),
                ('failed units', images.failed_units + media.failed_units)):
            if lines:
                scan_log.section(
                    heading, lines,
                    limit=12 if heading == 'sets without an XML game' else None)
        if scan_log.write():
            summary['log'] = scan_log.path

        if report is None:
            log(f"UMSA exodos scan: {status}; errors {summary['errors']}; "
                f"log: {summary['log']}", level='info')
        else:
            log(f"UMSA exodos scan: {games} games stored from {report.games} in "
                f"the XML; {len(report.unmatched)} without a set, "
                f"{len(self._sets_without_game)} sets without a game; artwork: "
                f"{summary['artwork_rows']} rows, {summary['artwork_errors']} "
                f"errors; log: {summary['log']}", level='info')
