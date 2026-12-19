"""Artwork folder scan into artwork.db: ``<type>/<software_list>`` scan units.

Each unit is inventoried and replaced atomically; the scan is resumable,
cancellable and retries transient filesystem errors. The host passes its
dependencies in (importing ``database`` here would be circular). Every run
that acquires the scan lock writes ``artscan.log`` with its status and duration.
"""

import errno
import os
import sqlite3
import threading
import time

from ..artwork import root_key_for_path
from ..artwork_repository import ArtworkRepository
from ..logging import log
from ..sqlite import connect_sqlite, connect_sqlite_readonly
from .coordinator import ScanBusyError, ScanLockContext, scan_coordinator
from .inventory import PROGRESS_EVERY
from .log import ScanLog

# Bounded retry for transient filesystem/network errors while listing artwork
# directories (for example an SMB share briefly dropping out), kept small so
# the UI stays responsive. ``_ART_LIST_ATTEMPTS`` counts the first try; each
# entry of ``_ART_LIST_RETRY_DELAYS`` is the wait in seconds before a retry.
_ART_LIST_ATTEMPTS = 3
_ART_LIST_RETRY_DELAYS = (0.5, 1.0)

# File-handle exhaustion (EMFILE/ENFILE) is *not* a network timeout. Retrying
# it like one just keeps the process pinned at its descriptor limit, so it gets
# a single short recovery attempt and then aborts the scan.
_ART_LIST_RESOURCE_RECOVERY_DELAY = 0.5


def _art_errno_values(*names):
    """Return the errno values of ``names``, skipping names missing on this platform."""

    return frozenset(
        code for code in (getattr(errno, name, None) for name in names)
        if code is not None
    )


# Transient network/filesystem conditions: retried a few times.
_ART_LIST_TRANSIENT_ERRNOS = _art_errno_values(
    "EAGAIN", "EWOULDBLOCK", "EINTR", "ETIMEDOUT",
    "ECONNRESET", "ECONNABORTED",
    "ENETRESET", "ENETDOWN", "ENETUNREACH",
    "EHOSTDOWN", "EHOSTUNREACH",
    "ESTALE", "EIO", "EREMOTEIO",
)

# Resource exhaustion: the process or the system is out of file handles. A
# single short recovery retry is allowed, then the scan aborts cleanly.
_ART_LIST_RESOURCE_ERRNOS = _art_errno_values("EMFILE", "ENFILE")

# Raw Win32 error codes (``OSError.winerror``); no portable module exposes
# them. Consulted only when ``winerror`` is present, with ``errno`` as the
# fallback; the numbering is unrelated to the POSIX errno sets.
_WINERROR_RESOURCE = frozenset({
    4,     # ERROR_TOO_MANY_OPEN_FILES
    8,     # ERROR_NOT_ENOUGH_MEMORY
    14,    # ERROR_OUTOFMEMORY
    1450,  # ERROR_NO_SYSTEM_RESOURCES
    1816,  # ERROR_NOT_ENOUGH_QUOTA
})
_WINERROR_TRANSIENT = frozenset({
    51,    # ERROR_REM_NOT_LIST
    53,    # ERROR_BAD_NETPATH
    54,    # ERROR_NETWORK_BUSY
    55,    # ERROR_DEV_NOT_EXIST
    59,    # ERROR_UNEXP_NET_ERR
    64,    # ERROR_NETNAME_DELETED
    67,    # ERROR_BAD_NET_NAME
    121,   # ERROR_SEM_TIMEOUT
    1117,  # ERROR_IO_DEVICE
    1231,  # ERROR_NETWORK_UNREACHABLE
    1232,  # ERROR_HOST_UNREACHABLE
})


class _ArtworkCancellationCheckError(Exception):
    """Raised when the host cancellation predicate itself fails."""


class _ArtworkScanResourceError(Exception):
    """Raised when listing keeps failing because file handles are exhausted."""

    def __init__(self, what, path, exc):
        super().__init__(f"{what} '{path}': {exc}")
        self.what = what
        self.path = path
        self.exc = exc


def _classify_listing_error(exc):
    """Classify an exception as ``'resource'``, ``'transient'`` or ``None``.

    Windows ``winerror`` takes precedence over ``errno`` when both are present,
    because the errno mapping can be lossy. Everything else (missing paths,
    wrong structure, permissions, programming errors) is ``None`` and must not
    be retried.
    """

    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        if winerror in _WINERROR_RESOURCE:
            return "resource"
        if winerror in _WINERROR_TRANSIENT:
            return "transient"

    err = getattr(exc, "errno", None)
    if err is not None:
        if err in _ART_LIST_RESOURCE_ERRNOS:
            return "resource"
        if err in _ART_LIST_TRANSIENT_ERRNOS:
            return "transient"

    return None


def _format_os_error(exc):
    """Return a concise diagnostic string for an exception, incl. winerror."""

    if not isinstance(exc, OSError):
        return str(exc)

    parts = []
    err = getattr(exc, "errno", None)
    if err is not None:
        try:
            message = os.strerror(err)
        except (ValueError, OverflowError):
            message = str(exc)
        parts.append(f"errno {err} ({message})")
    winerror = getattr(exc, "winerror", None)
    if winerror is not None:
        parts.append(f"winerror {winerror}")
    if not parts:
        parts.append(str(exc))
    return ", ".join(parts)


def _art_list_retry_delay(attempt):
    """Return the delay in seconds before retry ``attempt`` (0-based, clamped)."""

    delays = _ART_LIST_RETRY_DELAYS
    if attempt < len(delays):
        return delays[attempt]
    return delays[-1]


def _is_dir(entry):
    """Return ``(is_directory, error)`` for a directory entry.

    A failed check returns the error, so callers can report it instead of
    treating the entry as a file. Following symlinks preserves ``os.stat``
    behavior; ``DirEntry`` can avoid a separate metadata request.
    """

    try:
        return entry.is_dir(follow_symlinks=True), None
    except OSError as exc:
        return False, exc


def _umsa_stamp(path):
    """Return ``"<size>:<mtime_ns>"`` of umsa.db, ``None`` when it cannot be read."""

    try:
        status = os.stat(path)
    except (OSError, ValueError):
        return None
    return f"{status.st_size}:{status.st_mtime_ns}"


class ArtworkScanner:
    """Discover and inventory artwork roots into the artwork database.

    Args:
        db_paths: Resolved Core data paths (needs ``artwork_db`` and
            ``umsa_db``).
        initialize_tables: Callable taking the artwork DB cursor; must ensure
            the ``art_set``/``art_scan_unit`` tables exist.
        progress: Optional ``progress(percent, what)`` callback; ``None`` for
            either value keeps it.
        is_cancelled: Optional predicate that returns ``True`` when the host
            wants the scan to stop.
        scandir: Directory scan callable (default ``os.scandir``).
        stat: ``stat`` callable for the unit mtime (default ``os.stat``).
    """

    def __init__(self, db_paths, initialize_tables, progress=None,
                 is_cancelled=None, scandir=None, stat=None):
        self._db_paths = db_paths
        self._initialize_tables = initialize_tables
        self._progress = progress
        self._is_cancelled = is_cancelled or (lambda: False)
        self._scandir = scandir or os.scandir
        self._stat = stat or os.stat

    @staticmethod
    def _remove_vanished_units(repo, units, complete_roots, only_types,
                               unavailable_types=None):
        """Delete the records of units whose directory no longer exists.

        Only roots listed completely are cleaned up, and with ``only_types``
        only units of those types, so an unreadable root or a partial scan
        never loses artwork. ``unavailable_types`` maps ``(source, root_key)``
        to the artwork types whose folder listed nothing while units of them
        are stored; their units are kept. A failure is logged and leaves the
        records.
        """

        found = {(src, rkey, urel) for src, rkey, _path, urel, _swl, _type in units}
        unavailable_types = unavailable_types or {}
        for src, rkey in complete_roots:
            keep = unavailable_types.get((src, rkey), ())
            try:
                vanished = [
                    unit for unit in repo.list_scan_units(src, rkey)
                    if (src, rkey, unit) not in found
                    and (not only_types or unit.split('/', 1)[0] in only_types)
                    and unit.split('/', 1)[0] not in keep
                ]
                if vanished:
                    removed = repo.delete_scan_units(src, rkey, vanished)
                    log(f"UMSA artwork scan: source '{src}': removed {len(vanished)} "
                        f"vanished unit(s) with {removed} artwork record(s): "
                        f"{', '.join(vanished[:10])}")
            except sqlite3.Error as exc:
                log(f"UMSA artwork scan: could not remove vanished units of "
                    f"source '{src}': {exc}", level='error')

    @staticmethod
    def _remove_old_roots(repo, configured_roots, complete_roots):
        """Delete the records of roots a source is no longer configured for.

        A moved artwork folder gets a new root key; the rows of the old one
        can never be resolved again. A source is cleaned up only when every
        root configured for it was listed completely (an unreachable share
        never costs artwork). Every configured root key of the source is
        kept. A failure is logged and leaves the records.
        """

        complete = set(complete_roots)
        keys_by_source = {}
        for src, rkey in configured_roots:
            keys_by_source.setdefault(src, []).append(rkey)
        for src, keys in keys_by_source.items():
            if any((src, rkey) not in complete for rkey in keys):
                continue
            try:
                removed = repo.delete_other_roots(src, keys)
                if removed:
                    log(f"UMSA artwork scan: source '{src}': removed {removed} "
                        "artwork record(s) of roots no longer configured")
            except sqlite3.Error as exc:
                log(f"UMSA artwork scan: could not remove old roots of "
                    f"source '{src}': {exc}", level='error')

    @staticmethod
    def _load_softlist(gdbc, swl_name):
        """Return ``(swl_id, {set name: set id})`` of a software list.

        ``swl_id`` is ``None`` (with an empty dict) when umsa.db does not know
        the software list.
        """

        gdbc.execute("SELECT id FROM swl WHERE name = ?", (swl_name,))
        row = gdbc.fetchone()
        if row is None:
            return None, {}
        gdbc.execute("SELECT id,name FROM sets WHERE swllink_id=?", (row[0],))
        return row[0], {name: set_id for set_id, name in gdbc.fetchall()}

    def _unit_mtime(self, unit_path):
        """Return the mtime of a unit directory, ``None`` when it cannot be read."""

        try:
            return self._stat(unit_path).st_mtime
        except (OSError, ValueError) as exc:
            log(f"UMSA artwork scan: cannot stat '{unit_path}' "
                f"({_format_os_error(exc)}); unit is scanned again",
                level='debug')
            return None

    def _report(self, percent=None, what=None):
        """Forward a progress update to the host, if a callback was given."""

        if self._progress is not None:
            self._progress(percent, what)

    def _cancelled(self, cancel_event):
        """Return ``True`` when the host or the cancel event requested a stop."""

        if cancel_event is not None and cancel_event.is_set():
            return True
        try:
            return self._is_cancelled()
        except Exception as exc:
            raise _ArtworkCancellationCheckError(str(exc)) from exc

    def scan(self, paths=None, source=None, only_types=None, resume=True,
             cancel_event=None):
        """Scan artwork folders under the shared scan lock.

        When another scan holds the lock, return at once with ``busy`` set.

        Args:
            paths: One root or a sequence of roots. Empty entries are skipped
                without changing the source assigned to later roots.
            source: Optional source name; by default the first root is
                ``progettosnaps`` and later roots are ``own_artwork``.
            only_types: Optional set of artwork types to scan.
            resume: Skip completed units whose directory mtime and umsa.db
                (size and mtime) are unchanged.
            cancel_event: Optional event that cancels the scan.

        Returns:
            Summary of discovered, processed, skipped and inserted units,
            units of software lists unknown to umsa.db (``unknown_lists``,
            not errors), errors, cancellation, abort, discovery completeness and lock state.
        """

        summary = {
            'discovered': 0,
            'processed': 0,
            'skipped': 0,
            'inserted': 0,
            'errors': 0,
            'unknown_lists': 0,
            'cancelled': False,
            'aborted': False,
            'discovery_incomplete': False,
            'busy': False,
            'log': None,
        }

        try:
            lock_ctx = ScanLockContext(scan_coordinator)
            lock_ctx.__enter__()
        except ScanBusyError:
            log("UMSA artwork scan: rejected, another scan is already running",
                level='warning')
            summary['busy'] = True
            return summary

        try:
            result = self._scan_locked(
                paths, source, only_types, resume, cancel_event)
            result['busy'] = False
            return result
        finally:
            lock_ctx.__exit__(None, None, None)

    def _scan_locked(self, paths=None, source=None, only_types=None, resume=True,
                     cancel_event=None):
        """Run the scan after the caller has acquired the shared scan lock."""

        return _ArtworkScanRun(
            self, paths, source, only_types, resume, cancel_event).execute()


class _ArtworkScanRun:
    """Run one artwork scan while the caller owns the shared scan lock."""

    def __init__(self, scanner, paths, source, only_types, resume, cancel_event):
        self._scanner = scanner
        if isinstance(paths, str):
            self._paths = [paths]
        elif paths is None:
            self._paths = []
        else:
            self._paths = list(paths)
        self._source = source
        self._only_types = only_types
        self._resume = resume
        self._cancel_event = cancel_event or threading.Event()
        self._summary = {
            'discovered': 0,
            'processed': 0,
            'skipped': 0,
            'inserted': 0,
            'errors': 0,
            'unknown_lists': 0,
            'cancelled': False,
            'aborted': False,
            'discovery_incomplete': False,
            'busy': False,
            'log': None,
        }
        self._units = []
        self._complete_roots = []
        self._configured_roots = []
        self._unavailable_types = {}
        self._errors = 0
        self._unknown_lists = {}
        self._discovery_incomplete = False
        self._aborted = False
        self._abort_reason = None
        self._cancelled = False
        self._total = 0
        self._last_progress = 0
        self._db_conn = None
        self._gdb = None
        self._dbc = None
        self._gdbc = None
        self._repo = None
        self._umsa_stamp = None
        self._started_at = time.monotonic()
        self._log_written = False

    def execute(self):
        """Open databases, discover and process units, then close resources."""

        log(f"UMSA artwork scan: start paths={self._paths} "
            f"source={self._source} resume={self._resume}")
        try:
            self._open_databases()
            self._report(0, 'discovering')
            self._discover()
            self._total = len(self._units)
            self._summary['discovered'] = self._total
            log(f"UMSA artwork scan: discovered {self._total} units")
            self._process_units()
            self._report(95, 'finalizing artwork')
            if not self._cancelled:
                self._scanner._remove_vanished_units(
                    self._repo, self._units, self._complete_roots,
                    self._only_types, self._unavailable_types)
                self._scanner._remove_old_roots(
                    self._repo, self._configured_roots, self._complete_roots)
            return self._finish()
        except _ArtworkScanResourceError as exc:
            self._aborted = True
            self._abort_reason = "the filesystem ran out of file handles"
            self._errors += 1
            log(f"UMSA artwork scan: aborted after listing {exc.what} "
                f"'{exc.path}' failed ({_format_os_error(exc.exc)}); "
                "completed units kept, unfinished unit not marked done",
                level='error')
            return self._finish()
        except _ArtworkCancellationCheckError as exc:
            self._aborted = True
            self._abort_reason = "the cancellation predicate failed"
            self._errors += 1
            log(f"UMSA artwork scan: cancellation predicate failed ({exc}); "
                "aborting without marking the unfinished unit done",
                level='error')
            return self._finish()
        finally:
            self._close_databases()
            if not self._log_written:
                self._aborted = True
                self._errors += 1
                self._finish()

    def _open_databases(self):
        """Open and initialize the artwork and UMSA databases."""

        db_paths = self._scanner._db_paths
        self._db_conn = connect_sqlite(
            db_paths.artwork_db, row_factory=sqlite3.Row)
        self._dbc = self._db_conn.cursor()
        self._gdb = connect_sqlite_readonly(db_paths.umsa_db)
        self._gdbc = self._gdb.cursor()
        self._umsa_stamp = _umsa_stamp(db_paths.umsa_db)
        self._scanner._initialize_tables(self._dbc)
        self._db_conn.commit()
        self._repo = ArtworkRepository(self._db_conn)

    def _close_databases(self):
        """Close opened cursors and connections without masking scan errors."""

        for resource, label in (
                (self._gdbc, "UMSA cursor"),
                (self._dbc, "artwork cursor"),
                (self._gdb, "UMSA connection"),
                (self._db_conn, "artwork connection")):
            if resource is None:
                continue
            try:
                resource.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                log(f"UMSA artwork scan: could not close {label}: {exc}",
                    level='error')

    def _report(self, percent=None, what=None):
        """Forward a monotone progress update, reserving 100% for completion."""

        if percent is not None:
            self._last_progress = max(
                self._last_progress, min(99, max(0, int(percent))))
            percent = self._last_progress
        self._scanner._report(percent, what)

    def _complete_progress(self):
        """Report 100% after the scan has finished."""

        self._last_progress = 100
        self._scanner._report(100, None)

    def _cancel_requested(self):
        """Return whether the host or event requested cancellation."""

        return self._scanner._cancelled(self._cancel_event)

    def _listing(self, path, what, classify_dirs=False):
        """Scan one directory with the existing bounded retry policy."""

        last_exc = None
        attempts = 0
        resource_retried = False
        max_attempts = _ART_LIST_ATTEMPTS + 1
        while attempts < max_attempts:
            attempts += 1
            try:
                with self._scanner._scandir(path) as entries:
                    result = []
                    for entry in entries:
                        if classify_dirs:
                            is_directory, error = _is_dir(entry)
                            result.append((entry.name, is_directory, error))
                        else:
                            result.append(entry.name)
                    return result
            except OSError as exc:
                last_exc = exc
                kind = _classify_listing_error(exc)
                if kind == "resource":
                    if resource_retried or attempts >= max_attempts:
                        log(f"UMSA artwork scan: aborting scan, file handles "
                            f"still exhausted listing {what} '{path}' "
                            f"({_format_os_error(exc)})", level='error')
                        raise _ArtworkScanResourceError(what, path, exc) from exc
                    resource_retried = True
                    log(f"UMSA artwork scan: file handles exhausted listing "
                        f"{what} '{path}' ({_format_os_error(exc)}); single "
                        f"recovery retry in "
                        f"{_ART_LIST_RESOURCE_RECOVERY_DELAY:.1f}s",
                        level='warning')
                    if self._cancel_event.wait(_ART_LIST_RESOURCE_RECOVERY_DELAY):
                        log(f"UMSA artwork scan: cancelled while waiting to "
                            f"retry listing {what} '{path}'", level='warning')
                        return None
                    continue
                if kind != "transient":
                    break
                if attempts >= _ART_LIST_ATTEMPTS:
                    break
                delay = _art_list_retry_delay(attempts - 1)
                log(f"UMSA artwork scan: transient error listing {what} "
                    f"'{path}' ({_format_os_error(exc)}); retry "
                    f"{attempts + 1}/{_ART_LIST_ATTEMPTS} in {delay:.1f}s",
                    level='warning')
                if self._cancel_event.wait(delay):
                    log(f"UMSA artwork scan: cancelled while waiting to "
                        f"retry listing {what} '{path}'", level='warning')
                    return None
            except Exception as exc:  # noqa: BLE001 - an unreadable folder is logged and skipped
                last_exc = exc
                break

        log(f"UMSA artwork scan: cannot list {what} '{path}' "
            f"({_format_os_error(last_exc)}); skipping", level='warning')
        return None

    def _discover(self):
        """Discover artwork units while tracking roots safe for cleanup."""

        if not self._paths:
            self._report(10, 'discovery complete')
            return
        for idx, path in enumerate(self._paths):
            self._discover_root(idx, path)
            self._report(
                (idx + 1) * 10 / len(self._paths),
                f"discovering roots ({idx + 1}/{len(self._paths)})")

    def _discover_root(self, idx, path):
        """Discover one configured root and its type/software-list units."""

        source_name = self._source or (
            'progettosnaps' if idx == 0 else 'own_artwork')
        if not path:
            log(f"UMSA artwork scan: empty path for source "
                f"'{source_name}', skipping", level='warning')
            return

        root_key = root_key_for_path(path)
        self._configured_roots.append((source_name, root_key))
        errors_before_root = self._errors
        entries = self._listing(path, 'root', classify_dirs=True)
        if entries is None:
            self._errors += 1
            self._discovery_incomplete = True
            log(f"UMSA artwork scan: root '{path}' for source "
                f"'{source_name}' could not be listed, skipping "
                "(existing artwork preserved)", level='error')
            return

        art_types = []
        for name, is_directory, error in entries:
            entry_path = os.path.join(path, name)
            if is_directory:
                art_types.append(name)
            elif error is not None:
                self._errors += 1
                self._discovery_incomplete = True
                log(f"UMSA artwork scan: could not determine whether "
                    f"'{entry_path}' is a directory for source "
                    f"'{source_name}' ({_format_os_error(error)}); "
                    "skipping entry", level='warning')
        art_types.sort()
        log(f"UMSA artwork scan: root '{path}' source '{source_name}' "
            f"key {root_key[:12]} types={art_types}")

        for art_type in art_types:
            if self._only_types and art_type not in self._only_types:
                continue
            if art_type == 'icons':
                continue
            self._discover_type(path, source_name, root_key, art_type)

        if self._errors == errors_before_root:
            self._complete_roots.append((source_name, root_key))
            self._note_unavailable_types(path, source_name, root_key, art_types)

    def _note_unavailable_types(self, path, source_name, root_key, art_types):
        """Record the stored artwork types of a root that listed no unit this time.

        A root without any relevant type folder, or a type folder without any
        unit folder, counts as unavailable while units of it are stored, not
        as "everything vanished": an unmounted share lists as an empty folder.
        A type folder that is gone from a root that lists other types was
        removed on purpose and is cleaned up.
        """

        try:
            stored = self._repo.list_scan_units(source_name, root_key)
        except sqlite3.Error as exc:
            log(f"UMSA artwork scan: cannot read the stored units of root "
                f"'{path}': {exc}; keeping them", level='warning')
            self._complete_roots.remove((source_name, root_key))
            return
        discovered = {urel.split('/', 1)[0] for src, rkey, _path, urel, _swl, _type
                      in self._units if (src, rkey) == (source_name, root_key)}
        # An empty root keeps every stored type; otherwise only type folders that exist.
        listed = [art_type for art_type in art_types if art_type != 'icons']
        missing = sorted({
            unit.split('/', 1)[0] for unit in stored
            if unit.split('/', 1)[0] not in discovered
            and (not listed or unit.split('/', 1)[0] in listed)
            and (not self._only_types or unit.split('/', 1)[0] in self._only_types)})
        if missing:
            self._unavailable_types[(source_name, root_key)] = set(missing)
            log(f"UMSA artwork scan: root '{path}' source '{source_name}' lists "
                f"nothing for the stored type(s) {missing}; treating them as "
                "unavailable, keeping their artwork", level='warning')

    def _discover_type(self, root_path, source_name, root_key, art_type):
        """Discover the software-list directories of one artwork type."""

        type_path = os.path.join(root_path, art_type)
        entries = self._listing(type_path, art_type, classify_dirs=True)
        if entries is None:
            self._errors += 1
            self._discovery_incomplete = True
            log(f"UMSA artwork scan: type directory '{type_path}' for source "
                f"'{source_name}' could not be listed, skipping",
                level='error')
            return

        subdirs = []
        for name, is_directory, error in sorted(entries, key=lambda item: item[0]):
            entry_path = os.path.join(type_path, name)
            if is_directory:
                subdirs.append(name)
            elif error is not None:
                self._errors += 1
                self._discovery_incomplete = True
                log(f"UMSA artwork scan: could not determine whether "
                    f"'{entry_path}' is a directory "
                    f"({_format_os_error(error)}); skipping entry",
                    level='warning')

        if art_type in subdirs:
            self._units.append((
                source_name, root_key, root_path,
                f"{art_type}/{art_type}", 'mame', art_type))
        for swl_name in subdirs:
            if swl_name != art_type:
                self._units.append((
                    source_name, root_key, root_path,
                    f"{art_type}/{swl_name}", swl_name, art_type))

    def _unit_percent(self, index, fraction):
        """Map one unit and its local file progress into the processing range."""

        if not self._total:
            return 95
        return 10 + 85 * (index + fraction) / self._total

    def _set_unit_error(self, source, root_key, unit, message):
        """Record a unit error without hiding the original scan failure."""

        try:
            self._repo.set_scan_unit_error(
                source, root_key, unit, message, db_cursor=self._dbc)
        except Exception as status_exc:  # noqa: BLE001 - error status is best effort
            log(f"UMSA artwork scan: could not record error status "
                f"for unit '{unit}': {status_exc}", level='error')

    def _process_units(self):
        """Resume, inventory and atomically replace discovered units."""

        cached_swl_name = None
        cached_softlist = (None, {})
        ordered_units = sorted(self._units, key=lambda unit: unit[4])
        self._total = len(ordered_units)
        self._summary['discovered'] = self._total

        for index, unit in enumerate(ordered_units):
            if self._cancel_requested():
                self._cancelled = True
                log("UMSA artwork scan: cancelled before unit")
                break

            source, root_key, root_path, relative, swl_name, art_type = unit
            self._report(
                self._unit_percent(index, 0),
                f"unit {index + 1}/{self._total}: {relative}")
            unit_path = os.path.join(root_path, relative)
            dir_mtime = self._scanner._unit_mtime(unit_path)
            if self._resume and dir_mtime is not None:
                status, done_mtime, done_stamp = self._repo.get_scan_unit_state(
                    source, root_key, relative)
                # a new umsa.db can know sets whose files were skipped before
                if (status == 'done' and done_mtime == dir_mtime
                        and done_stamp == self._umsa_stamp):
                    self._summary['skipped'] += 1
                    self._report(
                        self._unit_percent(index, 1),
                        f"{relative}: unchanged ({index + 1}/{self._total})")
                    continue

            if swl_name != cached_swl_name:
                cached_softlist = self._scanner._load_softlist(
                    self._gdbc, swl_name)
                cached_swl_name = swl_name
            swl_id, swl_dict = cached_softlist
            if swl_id is None:
                self._summary['unknown_lists'] += 1
                self._unknown_lists[swl_name] = (
                    self._unknown_lists.get(swl_name, 0) + 1)
                log(f"UMSA artwork scan: software list '{swl_name}' unknown "
                    f"to UMSA database, skipping unit '{relative}' "
                    f"(source '{source}'), preserving existing artwork",
                    level='debug')
                # a newer umsa.db may know the list: keep the unit retryable
                self._set_unit_error(
                    source, root_key, relative,
                    f"software list '{swl_name}' missing")
                self._report(
                    self._unit_percent(index, 1),
                    f"{relative}: software list unknown")
                continue

            try:
                self._repo.set_scan_unit_running(
                    source, root_key, relative, db_cursor=self._dbc)
            except Exception as status_exc:  # noqa: BLE001 - running marker is best effort
                log(f"UMSA artwork scan: could not mark unit '{relative}' as "
                    f"running: {status_exc}", level='warning')

            files = self._listing(unit_path, relative)
            if files is None:
                if self._cancel_requested():
                    self._cancelled = True
                    log(f"UMSA artwork scan: cancelled during unit '{relative}'")
                    break
                self._errors += 1
                log(f"UMSA artwork scan: skipping unit '{relative}' "
                    "(listing failed)", level='error')
                self._set_unit_error(
                    source, root_key, relative, 'listing failed')
                self._report(
                    self._unit_percent(index, 1),
                    f"{relative}: listing failed")
                continue

            matched_rows, interrupted = self._inventory_files(
                index, relative, files, swl_dict, source, root_key, art_type)
            if interrupted:
                self._cancelled = True
                log(f"UMSA artwork scan: cancelled during unit '{relative}'")
                break

            try:
                self._repo.replace_scan_unit(
                    source, root_key, relative, matched_rows,
                    dir_mtime=dir_mtime, umsa_stamp=self._umsa_stamp)
            except Exception as exc:  # noqa: BLE001 - failure is logged and scan continues
                self._errors += 1
                log(f"UMSA artwork scan: unit '{relative}' failed: {exc}",
                    level='error')
                self._set_unit_error(source, root_key, relative, str(exc))
                self._report(
                    self._unit_percent(index, 1),
                    f"{relative}: database update failed")
                continue

            self._summary['processed'] += 1
            self._summary['inserted'] += len(matched_rows)
            log(f"UMSA artwork scan: [{index + 1}/{self._total}] {relative} "
                f"swl={swl_name} files={len(files)} matched={len(matched_rows)}")
            self._report(
                self._unit_percent(index, 1),
                f"{relative}: complete ({len(files)}/{len(files)} files)")

    def _inventory_files(self, unit_index, relative, files, swl_dict,
                         source, root_key, art_type):
        """Match one unit's entry names to software sets and report counts."""

        total_files = len(files)
        matched_rows = []
        for index, entry in enumerate(files, start=1):
            if self._cancel_requested():
                return matched_rows, True
            name, ext = os.path.splitext(entry)
            ext_clean = ext[1:] if ext.startswith('.') else ext
            if ext_clean and name in swl_dict:
                matched_rows.append((
                    swl_dict[name], source, root_key, relative, art_type,
                    ext_clean, None, None))
            if index % PROGRESS_EVERY == 0 or index == total_files:
                self._report(
                    self._unit_percent(unit_index, index / total_files),
                    f"{relative}: checked {index}/{total_files} files")
        if not total_files:
            self._report(
                self._unit_percent(unit_index, 1),
                f"{relative}: checked 0/0 files")
        return matched_rows, False

    def _finish(self):
        """Log and return the final scan summary."""

        self._summary.update({
            'errors': self._errors,
            'cancelled': self._cancelled,
            'aborted': self._aborted,
            'discovery_incomplete': self._discovery_incomplete,
        })
        status = ('cancelled' if self._cancelled else
                  'aborted' if self._aborted else
                  'incomplete' if self._discovery_incomplete else
                  'completed with errors' if self._errors else 'completed')
        scan_log = ScanLog(
            self._scanner._db_paths.scan_log('art'), 'UMSA artwork scan',
            started_at=self._started_at)
        scan_log.line(f"Status: {status}")
        scan_log.line(f"Roots: {len(self._paths)}")
        scan_log.line(
            f"Units: discovered {self._summary['discovered']}, "
            f"processed {self._summary['processed']}, "
            f"skipped {self._summary['skipped']}, "
            f"inserted {self._summary['inserted']}, "
            f"unknown lists {self._summary['unknown_lists']}, "
            f"errors {self._errors}")
        if self._unknown_lists:
            scan_log.section(
                "software lists unknown to umsa.db",
                [f"{name}: {count} unit(s)"
                 for name, count in sorted(self._unknown_lists.items())],
                limit=12)
        if scan_log.write():
            self._summary['log'] = scan_log.path
        self._log_written = True
        self._complete_progress()
        log(f"UMSA artwork scan: finished units={self._total} "
            f"processed={self._summary['processed']} "
            f"skipped={self._summary['skipped']} "
            f"inserted={self._summary['inserted']} errors={self._errors} "
            f"cancelled={self._cancelled} aborted={self._aborted} "
            f"discovery_incomplete={self._discovery_incomplete}; "
            f"log: {self._summary['log']}")
        if self._aborted:
            log(f"UMSA artwork scan: scan aborted early because "
                f"{self._abort_reason or 'the scan could not continue'}; "
                "artwork already recorded is kept and the unfinished unit "
                "stays eligible for a later retry", level='error')
        elif self._discovery_incomplete:
            log("UMSA artwork scan: discovery was incomplete, some "
                "configured paths could not be listed; the scan result is "
                "not complete", level='error')
        elif self._errors and not self._cancelled:
            log(f"UMSA artwork scan: completed with {self._errors} error(s)",
                level='error')
        return self._summary
