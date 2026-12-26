"""Work in a thread of its own, its result in the thread of the window."""

from __future__ import annotations

import queue
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal, Slot


class JobThread(QObject):
    """Runs one job after the other; created in the thread of the window."""

    _ended = Signal(object, object)

    def __init__(self, name: str, newest_only: bool = False) -> None:
        """Start the thread.

        Args:
            newest_only: Of several jobs that wait only the newest runs.
        """

        super().__init__()
        self._jobs: queue.Queue = queue.Queue()
        self._newest_only = newest_only
        self._closed = False
        # the signal comes from the other thread, so Qt queues it for this one
        self._ended.connect(self._deliver)
        self._thread = threading.Thread(target=self._work, name=name, daemon=True)
        self._thread.start()

    def run(self, work: Callable[[], Any], done: Callable[[Any], None],
            failed: Callable[[Exception], None]) -> None:
        """Run ``work()`` in the thread, then ``done(result)`` or ``failed(error)`` in this one."""

        self._jobs.put((work, done, failed))

    def idle(self) -> threading.Event:
        """Return an event that is set when the jobs up to now have ended.

        With ``newest_only`` the ones that still wait are dropped.
        """

        event = threading.Event()
        self.run(event.set, lambda _nothing: None, lambda _error: None)
        return event

    def close(self, timeout: float = 2.0) -> None:
        """End the thread and drop what is still to come; waits at most ``timeout`` seconds."""

        self._closed = True
        self._jobs.put(None)
        self._thread.join(timeout)

    @Slot(object, object)
    def _deliver(self, callback, value) -> None:
        if not self._closed:
            callback(value)

    def _next(self):
        job = self._jobs.get()
        while self._newest_only and job is not None:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
        return job

    def _work(self) -> None:
        while (job := self._next()) is not None and not self._closed:
            work, done, failed = job
            try:
                callback, value = done, work()
            except Exception as error:  # noqa: BLE001 - the window tells it
                callback, value = failed, error
            if not self._closed:
                self._ended.emit(callback, value)
