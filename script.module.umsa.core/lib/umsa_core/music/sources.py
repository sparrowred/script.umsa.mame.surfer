"""Random tune candidates of the playlist: the pool reader and the opening of one pick."""

from __future__ import annotations

import random
import threading
from collections import deque
from dataclasses import dataclass

from umsa_core.vgm_header import SHORT_VGM_SECONDS


def _row_key(row):
    """Return what tells two candidate rows apart: their values, else the object."""

    try:
        return tuple(sorted(row.items()))
    except (AttributeError, TypeError):
        return id(row)


@dataclass(frozen=True)
class TunePick:
    """One random pick: the tune collection and its 1-based tune."""

    collection: object
    tune: int
    row: object = None


class RandomTuneSource:
    """Candidates of random tunes for the playlist, and the opening of one.

    ``candidates()`` returns ``(row, tune)`` pairs: ``tune`` ``None`` lets the
    source choose one of the file, a number is a favourite tune. The pool is
    read once per batch. ``open_file(row)`` returns the tune collection of a
    row and raises when the file cannot be used. ``prepare_pick(row, tune)``
    opens a queued candidate at playback time. With ``skip_short`` a tune
    below ``SHORT_VGM_SECONDS`` is never chosen; an unknown length counts as
    long. ``choose_tune(collection, row)`` replaces the random choice: it
    returns the 1-based tune or ``None`` when the file has no usable one.

    After ``MAX_FAILURES`` unusable files or starts in a row (``note_failure``)
    ``failed`` is true. Safe to call from the refill, prefetch and playback
    threads; no lock is held while a file is opened.
    """

    MAX_FAILURES = 10
    DRY_READS = 3

    def __init__(self, candidates, open_file, skip_short=False, choose_tune=None):
        self._candidates = candidates
        self._open_file = open_file
        self._skip_short = skip_short
        self._choose_tune_hook = choose_tune
        self._buffer = deque()
        self._failures = 0
        self.failed = False
        self._lock = threading.RLock()

    def note_success(self):
        """Forget the failures in a row: a tune plays."""

        with self._lock:
            self._failures = 0

    def note_failure(self):
        """Count one failure in a row; the source gives up after ``MAX_FAILURES``."""

        with self._lock:
            self._failures += 1
            if self._failures >= self.MAX_FAILURES:
                self.failed = True

    def take_candidates(self, count):
        """Return up to ``count`` different ``(row, tune)`` candidates without opening a file.

        The pool is read again until ``count`` are found or ``DRY_READS``
        reads in a row bring nothing new: a pool smaller than ``count`` gives
        each of its candidates once per call, never twice in one batch.
        """

        candidates = []
        seen = set()
        dry = 0
        reads = 0
        while len(candidates) < count and dry < self.DRY_READS and reads < 2 * count:
            reads += 1
            new = 0
            for row, tune in self._read_pool():
                key = (_row_key(row), tune)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append((row, tune))
                new += 1
                if len(candidates) >= count:
                    break
            dry = 0 if new else dry + 1
        return candidates

    def _read_pool(self):
        """Return the buffered candidates, or a fresh read of the pool."""

        with self._lock:
            if not self._buffer:
                self._buffer.extend(self._candidates())
            pool = list(self._buffer)
            self._buffer.clear()
            return pool

    def prepare_pick(self, row, tune=None):
        """Open a queued row at playback time and return its :class:`TunePick`.

        ``tune`` ``None`` chooses a random one. The result is ``None`` when
        the file has no usable tune.
        """

        collection = self._open_file(row)
        return self._select(collection, row, tune)

    def _select(self, collection, row, tune):
        """Return the :class:`TunePick` of ``tune`` (chosen when ``None``) in ``collection``.

        ``None`` when no usable tune is left.
        """

        if not tune:
            tune = (self._choose_tune_hook(collection, row) if self._choose_tune_hook
                    else self._choose_tune(collection))
        elif self._skip_short and 0 < collection.length_of(tune) < SHORT_VGM_SECONDS:
            return None
        if tune is None or not 1 <= tune <= collection.songs:
            return None
        return TunePick(collection, tune, row)

    def _choose_tune(self, collection):
        """Return a random tune of ``collection`` that is no jingle, ``None`` when all are."""

        tunes = [tune for tune in range(1, collection.songs + 1)
                 if not (self._skip_short
                         and 0 < collection.length_of(tune) < SHORT_VGM_SECONDS)]
        return random.choice(tunes) if tunes else None
