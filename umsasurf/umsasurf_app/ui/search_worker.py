"""The search in a thread of its own, so that typing and drawing go on."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass

from umsa_core.library import open_profile

from ..library.search import Found, search_games


@dataclass(frozen=True)
class Answer:
    """The result of one search: ``found``, or the reason why there is none."""

    text: str
    found: Found
    error: str = ''


class SearchWorker:
    """Searches one text after the other; of several that wait only the newest counts."""

    def __init__(self, paths) -> None:
        """Start the thread; ``paths`` are the ``CoreDataPaths`` of the profile."""

        self._paths = paths
        self._jobs: queue.Queue = queue.Queue()
        self._answers: queue.Queue = queue.Queue()
        # number of the newest search, and since when it runs
        self._number = 0
        self._since: float | None = None
        self._thread = threading.Thread(target=self._work, name='umsasurf-search', daemon=True)
        self._thread.start()

    @property
    def seconds(self) -> float:
        """How long the running search takes already, ``0`` without one."""

        return 0.0 if self._since is None else time.monotonic() - self._since

    def search(self, text: str, selections: dict | None) -> None:
        """Search ``text`` in the games of the filter ``selections`` (``None``: all games)."""

        self._number += 1
        self._since = time.monotonic()
        self._jobs.put((self._number, text, selections))

    def cancel(self) -> None:
        """Drop the answer of the running search."""

        self._number += 1
        self._since = None

    def answer(self) -> Answer | None:
        """Return the answer of the newest search once it is there; never waits."""

        while True:
            try:
                number, answer = self._answers.get_nowait()
            except queue.Empty:
                return None
            if number == self._number:
                self._since = None
                return answer

    def close(self) -> None:
        """End the thread; it may still finish the running search."""

        self.cancel()
        self._jobs.put(None)
        self._thread.join(timeout=2.0)

    def _work(self) -> None:
        # a connection belongs to its thread, and it remembers the words for similar names
        try:
            with open_profile(self._paths) as profile:
                defined = None

                def search(text, selections):
                    nonlocal defined
                    if selections != defined:
                        profile.gamelist.define_filter(selections or {})
                        defined = selections
                    return search_games(profile.gamelist, text)

                self._serve(search)
        except Exception as error:  # noqa: BLE001 - every search tells it, the UI goes on
            problem = error

            def fail(_text, _selections):
                raise problem

            self._serve(fail)

    def _serve(self, search) -> None:
        """Answer the searches until the end; ``search(text, selections)`` returns a ``Found``."""

        while (job := self._newest_job()) is not None:
            number, text, selections = job
            try:
                answer = Answer(text, search(text, selections))
            except Exception as error:  # noqa: BLE001 - the page shows it, the next search goes on
                answer = Answer(text, Found([]), str(error) or type(error).__name__)
            self._answers.put((number, answer))

    def _newest_job(self):
        """Wait for a search; return the newest one that waits, ``None`` at the end."""

        job = self._jobs.get()
        while job is not None:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
        return job
