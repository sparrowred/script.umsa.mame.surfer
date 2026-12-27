"""Work in a thread while the UI goes on; its results are taken between two drawings."""

from __future__ import annotations

import queue
import threading


class Background:
    """Runs functions in a thread, one after the other.

    Everything but the functions belongs to the main thread. A connection to a
    database belongs to its thread, so a function opens its own ones.
    """

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._results: queue.Queue = queue.Queue()
        self._open = 0
        self._thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        """Whether a result is still to come."""

        return self._open > 0

    def run(self, work, done, failed) -> None:
        """Run ``work()`` in the thread; :meth:`tick` calls ``done(result)`` or ``failed(error)``."""

        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name='umsasurf-ui', daemon=True)
            self._thread.start()
        self._open += 1
        self._jobs.put((work, done, failed))

    def tick(self) -> None:
        """Hand over the results that are there; never waits."""

        while True:
            try:
                take, value = self._results.get_nowait()
            except queue.Empty:
                return
            self._open -= 1
            take(value)

    def close(self, seconds: float) -> None:
        """Drop everything that waits and give the running function ``seconds`` to end."""

        if self._thread is None:
            return
        while not self._jobs.empty():
            self._jobs.get()
        self._jobs.put(None)
        self._thread.join(seconds)

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            work, done, failed = job
            try:
                self._results.put((done, work()))
            except Exception as error:  # noqa: BLE001 - the page that asked for it tells it
                self._results.put((failed, error))
