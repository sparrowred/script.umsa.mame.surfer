"""One process-wide lock that serializes the DAT, artwork, GB64 and eXoDOS scans.

Acquisition is non-blocking (a scan that cannot take it returns ``busy``) and
re-entrant per thread; only the outermost release frees it. The lock does not
coordinate separate processes. The cancellation check shared by the scanners
lives here too.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable, Iterator


class ScanCoordinator:
    """Process-wide, thread-owned, re-entrant scan lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owner_ident: int | None = None
        self._depth = 0

    def acquire(self) -> bool:
        """Take the lock without blocking; ``False`` when another thread owns it."""

        ident = threading.get_ident()
        if self._owner_ident == ident:
            self._depth += 1
            return True

        if self._lock.acquire(False):
            self._owner_ident = ident
            self._depth = 1
            return True
        return False

    def release(self) -> None:
        """Release one acquisition if the current thread owns the lock.

        Only the outermost release frees the lock, so a nested helper never
        frees the outer scan.
        """

        ident = threading.get_ident()
        if self._owner_ident != ident:
            return
        self._depth -= 1
        if self._depth == 0:
            self._owner_ident = None
            self._lock.release()

    def owned_by_current_thread(self) -> bool:
        return self._owner_ident == threading.get_ident()

    def is_locked(self) -> bool:
        return self._owner_ident is not None


# The shared coordinator of every scan.
scan_coordinator = ScanCoordinator()


class ScanBusyError(Exception):
    """Raised when a scan cannot start because another scan is active."""

    def __init__(self, message: str = "Another scan is already running"):
        super().__init__(message)
        self.message = message


@contextmanager
def try_scan_lock(coordinator: ScanCoordinator | None = None) -> Iterator[bool]:
    """Try to take the scan lock for the block; yield whether it was taken.

    Yields ``False`` (and never raises :class:`ScanBusyError`) when another
    thread owns the lock. Re-entrant per thread; the lock is released on exit,
    also when the block raises.
    """

    held = coordinator or scan_coordinator
    if not held.acquire():
        yield False
        return
    try:
        yield True
    finally:
        held.release()


class CancellationCheckError(Exception):
    """Raised when the host cancellation predicate itself fails."""


def is_cancelled(
    cancel_event: threading.Event | None,
    predicate: Callable[[], object],
    on_error: Callable[[Exception], None] | None = None,
) -> bool:
    """Return whether the cancel event or the host predicate asks the scan to stop.

    Args:
        cancel_event: Optional event; a set event wins without asking ``predicate``.
        predicate: Host predicate; a truthy result cancels.
        on_error: Called with the exception when ``predicate`` raises, so the
            scanner can log it in its own words.

    Raises:
        CancellationCheckError: When ``predicate`` raises.
    """

    if cancel_event is not None and cancel_event.is_set():
        return True
    try:
        return bool(predicate())
    except Exception as exc:
        if on_error is not None:
            on_error(exc)
        raise CancellationCheckError(str(exc)) from exc
