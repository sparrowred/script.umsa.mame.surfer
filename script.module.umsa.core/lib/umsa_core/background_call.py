"""Run a blocking call in a worker thread while the caller keeps polling.

Lets a window thread wait for a slow network call without freezing: the wait
ends at once on a user cancel or a Kodi shutdown, and the worker is left to
finish on its own.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from .abort import ShutdownRequested, Wait


class CallCancelled(Exception):
    """The user cancelled the wait for a background call."""


def run_in_background(
    func: Callable[[], Any],
    wait: Wait,
    is_cancelled: Callable[[], bool] | None = None,
    poll_ms: int = 200,
) -> Any:
    """Run ``func()`` in a daemon thread and wait for its result.

    Returns the result or re-raises the exception of ``func``. Raises
    ``CallCancelled`` when ``is_cancelled()`` turns true and
    ``ShutdownRequested`` when ``wait(poll_ms)`` returns ``True``; the thread
    is then left to finish on its own and its result is dropped.
    """

    done = threading.Event()
    outcome: dict[str, Any] = {}

    def worker() -> None:
        try:
            outcome["result"] = func()
        except BaseException as error:  # noqa: BLE001 - handed to the caller
            outcome["error"] = error
        finally:
            done.set()

    threading.Thread(target=worker, name="umsa-background-call", daemon=True).start()
    while True:
        if done.is_set():
            break
        if is_cancelled is not None and is_cancelled():
            raise CallCancelled()
        if wait(poll_ms):
            raise ShutdownRequested()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")
