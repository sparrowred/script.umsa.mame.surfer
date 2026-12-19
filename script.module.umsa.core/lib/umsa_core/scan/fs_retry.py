"""Folder listing with a bounded retry for transient filesystem errors.

An SMB share can drop out for a moment; the scans list a folder again a few
times before they give up. File-handle exhaustion is not a network timeout and
gets one short recovery attempt only.
"""

from __future__ import annotations

import errno
import os

from ..logging import log

# ``LIST_ATTEMPTS`` counts the first try; each entry of ``LIST_RETRY_DELAYS`` is
# the wait in seconds before a retry. Kept small so the UI stays responsive.
LIST_ATTEMPTS = 3
LIST_RETRY_DELAYS = (0.5, 1.0)

# Retrying EMFILE/ENFILE like a timeout would keep the process pinned at its
# descriptor limit.
RESOURCE_RECOVERY_DELAY = 0.5


def _errno_values(*names):
    """Return the errno values of ``names``, skipping names missing on this platform."""

    return frozenset(
        code for code in (getattr(errno, name, None) for name in names)
        if code is not None
    )


# Transient network/filesystem conditions: retried a few times.
_TRANSIENT_ERRNOS = _errno_values(
    "EAGAIN", "EWOULDBLOCK", "EINTR", "ETIMEDOUT",
    "ECONNRESET", "ECONNABORTED",
    "ENETRESET", "ENETDOWN", "ENETUNREACH",
    "EHOSTDOWN", "EHOSTUNREACH",
    "ESTALE", "EIO", "EREMOTEIO",
)

# Resource exhaustion: the process or the system is out of file handles. A
# single short recovery retry is allowed, then the scan aborts cleanly.
_RESOURCE_ERRNOS = _errno_values("EMFILE", "ENFILE")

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


class ListingCancelled(Exception):
    """Raised when the wait before a retry was cancelled."""


def classify_listing_error(exc):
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
        if err in _RESOURCE_ERRNOS:
            return "resource"
        if err in _TRANSIENT_ERRNOS:
            return "transient"

    return None


def format_os_error(exc):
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


def _retry_delay(attempt):
    """Return the delay in seconds before retry ``attempt`` (0-based, clamped)."""

    delays = LIST_RETRY_DELAYS
    if attempt < len(delays):
        return delays[attempt]
    return delays[-1]


def list_dir_with_retry(path, wait, *, scandir=os.scandir, what="folder",
                        log_prefix="UMSA scan"):
    """List ``path`` and return its ``os.DirEntry`` objects, retrying transient errors.

    A transient error (see :func:`classify_listing_error`) is retried after
    ``LIST_RETRY_DELAYS``; file-handle exhaustion gets one short recovery
    retry. Retries and the final resource failure are logged with
    ``log_prefix`` and ``what`` (the kind of folder); the caller logs the
    failure it ends up with.

    Args:
        path: Folder to list.
        wait: ``wait(seconds) -> bool`` that sleeps and returns ``True`` when
            the scan is cancelled or aborted meanwhile.
        scandir: Directory scan callable (default ``os.scandir``).
        what: Kind of folder for the log lines.
        log_prefix: Start of every log line.

    Raises:
        ListingCancelled: ``wait`` returned ``True`` before a retry.
        OSError: The last error when the retries are spent or the error is not
            retryable; any other exception of ``scandir`` is passed through.
    """

    attempts = 0
    resource_retried = False
    max_attempts = LIST_ATTEMPTS + 1
    while True:
        attempts += 1
        try:
            with scandir(path) as entries:
                return list(entries)
        except OSError as exc:
            kind = classify_listing_error(exc)
            if kind == "resource":
                if resource_retried or attempts >= max_attempts:
                    log(f"{log_prefix}: aborting scan, file handles "
                        f"still exhausted listing {what} '{path}' "
                        f"({format_os_error(exc)})", level='error')
                    raise
                resource_retried = True
                delay = RESOURCE_RECOVERY_DELAY
                log(f"{log_prefix}: file handles exhausted listing "
                    f"{what} '{path}' ({format_os_error(exc)}); single "
                    f"recovery retry in {delay:.1f}s", level='warning')
            elif kind == "transient" and attempts < LIST_ATTEMPTS:
                delay = _retry_delay(attempts - 1)
                log(f"{log_prefix}: transient error listing {what} "
                    f"'{path}' ({format_os_error(exc)}); retry "
                    f"{attempts + 1}/{LIST_ATTEMPTS} in {delay:.1f}s",
                    level='warning')
            else:
                raise
            if wait(delay):
                log(f"{log_prefix}: cancelled while waiting to "
                    f"retry listing {what} '{path}'", level='warning')
                raise ListingCancelled(path) from exc
