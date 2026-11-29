"""GameBase64 scan: ``VERSION.NFO`` metadata into dat.db, then screenshots and covers into artwork.db.

Steps run in a ``_ScanRun``: start checks, set names from umsa.db, one listing
of ``Games``, the NFO of every archive that is not stored yet (batches of 250
per transaction) and the artwork phase. A missing root, set mapping or
``Games`` folder aborts before any change. ``gb64scan.log`` is written once the
metadata phase started. Uses its own connections.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from contextlib import contextmanager
from datetime import datetime

from .artwork import root_key_for_path
from .artwork_repository import ArtworkRepository, create_artwork_tables
from .dat_repository import DatRepository, create_dat_tables
from .gb64_artwork import scan_gb64_artwork
from .gb64_names import (
    DAT_FILE,  # noqa: F401 - the frontend imports it from here
    GAMES_DIR,
    MATCH_NAME,
    NFO_MEMBER,
    SCREENSHOT_DIR,
    SWL_PREFIX,
    Gb64Index,
    normalize_ref,
    unique_id,
)
from .gb64_parser import entry_text, parse_version_nfo
from .gb64_sources import games_inventory, read_nfo
from .logging import log
from .scan_coordinator import ScanBusyError, ScanLockContext, scan_coordinator
from .scan_inventory import PROGRESS_EVERY, STATE_CANCELLED, STATE_COMPLETE, probe_root
from .scan_log import ScanLog
from .sqlite import connect_sqlite, connect_sqlite_readonly

# Archives written per transaction: one commit per archive costs three fsyncs
# and invalidates the screensaver's candidate cache.
COMMIT_EVERY = 250


def _new_summary(busy=False):
    """Return a fresh scan summary with every key at its neutral value."""

    return {
        'busy': busy,
        'aborted': False,
        'errors': 0,
        'cancelled': False,
        'sets': 0,
        'archives': 0,
        'matched': 0,
        'matched_by_uid': 0,
        'archives_without_set': 0,
        'sets_without_archive': 0,
        'nfo_read': 0,
        'nfo_unchanged': 0,
        'nfo_errors': 0,
        'artwork_units': 0,
        'artwork_rows': 0,
        'artwork_errors': 0,
        'artwork_aborted': False,
        'screenshots_missing': 0,
        'screenshots_invalid': 0,
        'covers_unmatched': 0,
        'log': None,
    }


class GB64Scanner:
    """Import GameBase64 metadata and artwork into the UMSA databases.

    Args:
        db_paths: Resolved Core data paths (needs ``umsa_db``, ``dat_db``,
            ``artwork_db`` and ``scan_log``).
        initialize_dat: Optional callable taking the DAT DB cursor; default
            :func:`umsa_core.dat_repository.create_dat_tables`.
        initialize_art: Optional callable taking the artwork DB cursor;
            default :func:`umsa_core.artwork_repository.create_artwork_tables`.
        progress: Optional ``progress(percent, what)`` callback; ``None`` for
            either value keeps it.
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

    def scan(self, gb64_root, cancel_event=None):
        """Scan a GameBase64 installation under the shared scan lock; return the summary.

        When another scan holds the lock, return at once with ``busy`` set.
        The metadata is committed per batch, so a later artwork failure or
        cancel keeps it. An archive whose relative path is stored already is
        not opened again; a full re-read starts from an empty ``dat.db``.

        Returns:
            Summary with ``busy``, ``aborted`` (pre-scan failure), ``errors``,
            ``cancelled``, ``sets``, ``archives``, ``matched``,
            ``matched_by_uid``, ``archives_without_set``,
            ``sets_without_archive``, ``nfo_read``, ``nfo_unchanged``,
            ``nfo_errors``, ``artwork_units``, ``artwork_rows``,
            ``artwork_errors``, ``artwork_aborted``, ``screenshots_missing``,
            ``screenshots_invalid``, ``covers_unmatched`` and ``log`` (path of
            ``gb64scan.log`` or ``None``).
        """

        try:
            lock_ctx = ScanLockContext(scan_coordinator)
            lock_ctx.__enter__()
        except ScanBusyError:
            log("UMSA gb64 scan: rejected, another scan is already running",
                level='warning')
            return _new_summary(busy=True)

        try:
            return _ScanRun(self, gb64_root, cancel_event).execute()
        finally:
            lock_ctx.__exit__(None, None, None)


class _ScanRun:
    """State and steps of one scan while the caller holds the scan lock."""

    def __init__(self, scanner, gb64_root, cancel_event):
        self._scanner = scanner
        self._root = os.path.abspath(gb64_root) if gb64_root else ""
        self._cancel_event = cancel_event
        self.summary = _new_summary()
        self._set_rows = []
        self._set_counts = Counter()
        self._index = None
        self._archives = []
        self._matched = []
        self._by_uid_lines = []
        self._without_set = []
        self._without_archive = []
        self._nfo_errors = []
        self._invalid_refs = []
        self._metadata_started = False
        self._predicate_failed = False
        self._artwork = None
        self._dat_conn = None
        self._dat_repo = None
        self._art_repo = None

    def execute(self):
        """Run the scan steps in order and return the summary."""

        if not self._check_start():
            return self.summary
        if not self._load_sets():
            return self.summary
        if not self._list_games():
            return self.summary
        with self._connections():
            self._metadata_started = True
            self._read_metadata()
            if not self.summary['cancelled']:
                self._scan_artwork()
        self._finish()
        return self.summary

    # -- helpers ---------------------------------------------------------

    def _report(self, percent=None, what=None):
        """Forward a progress update to the host, if a callback was given."""

        if self._scanner._progress is not None:
            self._scanner._progress(percent, what)

    def _stop_requested(self, where):
        """Return ``True`` when the scan must stop at ``where``.

        A cancel event, a cancelling predicate or a failing predicate stop the
        scan. A failure is logged once and remembered, so it is counted as one
        error.
        """

        if self._cancel_event is not None and self._cancel_event.is_set():
            return True
        if self._predicate_failed:
            return True
        try:
            return bool(self._scanner._is_cancelled())
        except Exception as exc:  # noqa: BLE001 - a failing host predicate counts as a stop request
            self._predicate_failed = True
            log(f"UMSA gb64 scan: cancellation predicate failed {where} "
                f"({exc}); stopping", level='error')
            return True

    def _abort(self):
        """Mark the scan as aborted by one error."""

        self.summary['aborted'] = True
        self.summary['errors'] += 1

    # -- steps -----------------------------------------------------------

    def _check_start(self):
        """Return ``True`` when the scan may start (no stop request, usable root)."""

        if self._stop_requested("at the start"):
            self._abort()
            return False
        if not self._root:
            log("UMSA gb64 scan: no GameBase64 root configured", level='error')
            self._abort()
            return False
        state = probe_root(self._root)
        if state != STATE_COMPLETE:
            log(f"UMSA gb64 scan: root '{self._root}' is not usable ({state})",
                level='error')
            self._abort()
            return False
        return True

    def _load_sets(self):
        """Load the sets of the ``gb64_*`` lists from umsa.db; abort on failure or none.

        Aborting before anything is touched means a failed scan can never look
        like a valid empty result.
        """

        try:
            uconn = connect_sqlite_readonly(self._scanner._db_paths.umsa_db)
            try:
                rows = uconn.execute(
                    "SELECT sets.id, sets.name, sets.gamename, swl.name "
                    "FROM sets JOIN swl ON sets.swllink_id = swl.id "
                    "WHERE swl.name LIKE ?", (SWL_PREFIX + "%",)).fetchall()
            finally:
                uconn.close()
        except Exception as exc:  # noqa: BLE001 - any failure aborts the scan, logged and counted
            log(f"UMSA gb64 scan: cannot load gb64 set mapping: {exc}",
                level='error')
            self._abort()
            return False
        self._set_rows = [(row[0], row[1], row[2]) for row in rows if row[1]]
        self._set_counts = Counter(row[3] for row in rows if row[1])
        if not self._set_rows:
            log("UMSA gb64 scan: no GameBase64 sets in the UMSA mapping; "
                "aborting without changes", level='error')
            self._abort()
            return False
        self._index = Gb64Index.from_sets(
            {name: set_id for set_id, name, _gamename in self._set_rows})
        self.summary['sets'] = len(self._set_rows)
        return True

    def _list_games(self):
        """List ``Games`` once and match the archives to the sets; abort unless complete.

        A missing or unreadable folder must never look like "all games gone".
        """

        self._report(0, 'reading Games...')
        inventory = games_inventory(
            self._root, lambda: self._stop_requested("while listing Games"),
            lambda count: self._report(None, f"reading Games... ({count} files)"))
        if inventory.state != STATE_COMPLETE:
            log(f"UMSA gb64 scan: Games listing is {inventory.state} "
                f"({inventory.label}); aborting without changes", level='error')
            if inventory.state == STATE_CANCELLED:
                self.summary['aborted'] = True
                self.summary['cancelled'] = True
                if self._predicate_failed:
                    self.summary['errors'] += 1
            else:
                self._abort()
            return False
        self._archives = sorted(inventory.files, key=lambda item: item.relative)
        self.summary['archives'] = len(self._archives)
        self._match_archives()
        return True

    def _match_archives(self):
        """Match every archive to a set: by name first, then by Unique-ID."""

        index = self._index
        claimed = set()
        pending = []
        for item in self._archives:
            stem = item.relative[:-4]
            set_id = index.by_name.get(stem)
            if set_id is None:
                pending.append((stem, item))
            else:
                claimed.add(stem)
                self._matched.append((set_id, item, MATCH_NAME))
        for stem, item in pending:
            set_id, how = index.match_archive(stem, claimed)
            if set_id is None:
                self._without_set.append(item.relative)
                continue
            claimed.add(index.name_of[set_id])
            self._matched.append((set_id, item, how))
            self._by_uid_lines.append(
                f"{index.name_of[set_id]} -> {item.relative}")
        matched_ids = {set_id for set_id, _item, _how in self._matched}
        self._without_archive = sorted(
            name for set_id, name, _gamename in self._set_rows
            if set_id not in matched_ids)
        summary = self.summary
        summary['matched'] = len(self._matched)
        summary['matched_by_uid'] = len(self._by_uid_lines)
        summary['archives_without_set'] = len(self._without_set)
        summary['sets_without_archive'] = len(self._without_archive)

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

    # -- metadata --------------------------------------------------------

    def _game_row(self, set_id, item, nfo):
        """Return the ``gb64_game`` row of one archive; note an invalid screenshot reference."""

        state, screenshot = normalize_ref(nfo.screenshot, SCREENSHOT_DIR)
        if state == 'invalid':
            self.summary['screenshots_invalid'] += 1
            self._invalid_refs.append(f"{item.relative}: {nfo.screenshot}")
            screenshot = ''
        uid = nfo.unique_id
        if uid is None:
            uid = unique_id(item.relative)
        return {
            'set_id': set_id,
            'zip_path': f"{GAMES_DIR}/{item.relative}",
            'unique_id': uid,
            'gb_version': nfo.gb_version,
            'name': nfo.value('Name') or item.relative[:-4],
            'published': nfo.value('Published'),
            'music': nfo.value('Music'),
            'screenshot': screenshot,
            'sid': nfo.sid,
            'intro_sid': nfo.intro_sid,
        }

    def _store_archive(self, set_id, item):
        """Read the NFO of one archive and store it; return ``False`` after an error.

        The error is logged, counted and listed; the old rows of the set stay.
        """

        path = os.path.join(self._root, GAMES_DIR, *item.relative.split('/'))
        try:
            nfo = parse_version_nfo(read_nfo(path))
            row = self._game_row(set_id, item, nfo)
            self._dat_repo.replace_gb64_game(row, entry_text(nfo))
        except Exception as exc:  # noqa: BLE001 - a damaged archive is logged, counted and listed; the scan goes on
            log(f"UMSA gb64 scan: cannot read {NFO_MEMBER} of '{path}': "
                f"{exc!r}", level='error')
            self.summary['nfo_errors'] += 1
            self.summary['errors'] += 1
            self._nfo_errors.append(f"{item.relative}: {exc!r}")
            return False
        self.summary['nfo_read'] += 1
        return True

    def _commit_batch(self, read_before):
        """Commit the open batch; a failed commit rolls it back and counts one error.

        The archives of the batch keep their previous rows and are read again
        by the next scan, so ``nfo_read`` returns to ``read_before``.
        """

        try:
            self._dat_conn.commit()
        except sqlite3.Error as exc:
            log(f"UMSA gb64 scan: could not commit a batch: {exc}; its "
                "archives keep their previous records", level='error')
            self.summary['errors'] += 1
            self.summary['nfo_read'] = read_before
            try:
                self._dat_conn.rollback()
            except sqlite3.Error as rollback_exc:
                log(f"UMSA gb64 scan: could not roll back the batch: "
                    f"{rollback_exc}", level='error')

    def _read_metadata(self):
        """Store the NFO of every archive that is not stored yet, in batches."""

        summary = self.summary
        stored = self._dat_repo.get_gb64_games()
        total = len(self._matched)
        self._dat_conn.execute("BEGIN")
        read_before = summary['nfo_read']
        for index, (set_id, item, _how) in enumerate(self._matched):
            if index and index % COMMIT_EVERY == 0:
                self._commit_batch(read_before)
                self._dat_conn.execute("BEGIN")
                read_before = summary['nfo_read']
            if self._stop_requested("before an archive"):
                summary['cancelled'] = True
                if self._predicate_failed:
                    summary['errors'] += 1
                log("UMSA gb64 scan: stopped while reading info files")
                break
            if index % PROGRESS_EVERY == 0:
                self._report(
                    int(index / total * 100) if total else 100,
                    f"reading info files... ({index}/{total})")
            known = stored.get(set_id)
            if known and known['zip_path'] == f"{GAMES_DIR}/{item.relative}":
                summary['nfo_unchanged'] += 1
                continue
            self._store_archive(set_id, item)
        self._commit_batch(read_before)
        if not summary['cancelled'] and summary['errors'] == 0:
            self._publish_complete(stored)

    def _publish_complete(self, stored):
        """Drop the sets without an archive and write the source row.

        Called only after a complete, error-free, non-cancelled pass.
        """

        matched = {set_id for set_id, _item, _how in self._matched}
        gone = [set_id for set_id in stored if set_id not in matched]
        try:
            if gone:
                self._dat_repo.delete_gb64_sets(gone)
            self._dat_repo.replace_gb64_source({
                'file': NFO_MEMBER,
                'version': None,
                'date': None,
                'entries': len(self._matched),
                'unmatched_entries': len(self._without_set),
                'unmatched_sets': len(self._without_archive),
                'unmatched_drivers': 0,
                'scanned_at': datetime.now().isoformat(timespec='seconds'),
            })
        except sqlite3.Error as exc:
            log(f"UMSA gb64 scan: could not publish the cleanup: {exc}",
                level='error')
            self.summary['errors'] += 1

    # -- artwork ---------------------------------------------------------

    def _scan_artwork(self):
        """Index screenshots and covers; the metadata stays whatever the outcome."""

        summary = self.summary
        root_key = root_key_for_path(self._root)

        def stop():
            return self._stop_requested("in the artwork phase")

        try:
            games = self._dat_repo.get_gb64_games()
            self._artwork = scan_gb64_artwork(
                self._root, games, self._set_rows, self._art_repo, root_key,
                self._report, stop)
        except Exception as exc:  # noqa: BLE001 - artwork phase failure is logged and counted; the metadata stays
            log(f"UMSA gb64 scan: artwork phase failed: {exc}", level='error')
            summary['artwork_aborted'] = True
            summary['artwork_errors'] += 1
            summary['errors'] += 1
        phase = self._artwork
        if phase is not None:
            summary['artwork_units'] = phase.units
            summary['artwork_rows'] = phase.rows
            summary['artwork_errors'] += phase.errors
            summary['errors'] += phase.errors
            summary['artwork_aborted'] = phase.aborted
            summary['screenshots_missing'] = len(phase.missing)
            summary['covers_unmatched'] = phase.covers_unmatched
        if self._predicate_failed:
            summary['artwork_aborted'] = True
            summary['artwork_errors'] += 1
            summary['errors'] += 1

    # -- finish ----------------------------------------------------------

    def _finish(self):
        """Write ``gb64scan.log`` and one summary line."""

        summary = self.summary
        scan_log = ScanLog(
            self._scanner._db_paths.scan_log('gb64'), 'UMSA gb64 scan')
        scan_log.line(f"Root: {self._root}")
        if summary['cancelled']:
            scan_log.line("Cancelled: yes")
        scan_log.line("Sets in umsa.db: " + ", ".join(
            f"{name} {count}" for name, count
            in sorted(self._set_counts.items())) + f" (total {summary['sets']})")
        scan_log.line(
            f"Archives: listed {summary['archives']}, matched by name "
            f"{summary['matched'] - summary['matched_by_uid']}, by Unique-ID "
            f"{summary['matched_by_uid']}, without a set "
            f"{summary['archives_without_set']}")
        scan_log.line(f"Sets without an archive: {summary['sets_without_archive']}")
        scan_log.line(
            f"NFO: read {summary['nfo_read']}, unchanged "
            f"{summary['nfo_unchanged']}, errors {summary['nfo_errors']}")
        art = self._artwork
        if art is None:
            scan_log.line("Artwork: not scanned")
        else:
            scan_log.line(
                f"Screenshots: references {art.references}, found {art.found}, "
                f"found case-insensitive {art.found_ci}, missing "
                f"{len(art.missing)}, invalid {summary['screenshots_invalid']}")
            scan_log.line(
                f"Covers: files {art.cover_files}, matched "
                f"{art.covers_matched}, unmatched {art.covers_unmatched}")
            scan_log.line(
                f"Artwork: units {art.units}, rows {art.rows}, "
                f"errors {art.errors}")
        for heading, lines in (
                ('archives matched by Unique-ID (set -> archive)',
                 self._by_uid_lines),
                ('archives without a set', self._without_set),
                ('sets without an archive', self._without_archive),
                ('NFO errors', self._nfo_errors),
                ('missing screenshots (set: reference)',
                 art.missing if art else []),
                ('invalid references', self._invalid_refs),
                ('cover files without a set', art.unmatched if art else []),
                ('failed units', art.failed_units if art else [])):
            if lines:
                scan_log.section(heading, lines)
        if scan_log.write():
            summary['log'] = scan_log.path

        self._report(100, 'gamebase64 finished!')
        log(f"UMSA gb64 scan: {summary['matched']} of {summary['archives']} "
            f"archives matched ({summary['matched_by_uid']} by Unique-ID), "
            f"NFO read {summary['nfo_read']}, unchanged "
            f"{summary['nfo_unchanged']}, errors {summary['errors']}, "
            f"cancelled {summary['cancelled']}; artwork: "
            f"{summary['artwork_rows']} rows; log: {summary['log']}",
            level='info')
