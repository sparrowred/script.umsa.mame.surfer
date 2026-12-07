"""Kind-neutral music session: one backend, one ticker thread.

A session plays tunes of a tune collection (:class:`TuneCollection`: SID file,
SPC set or VGM) through Kodi's player or a command line player, ends a tune at
its play length and reports the same music info as a VGM track. What follows a
tune is up to the caller.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol

from umsa_core.abort import Wait
from umsa_core.logging import log
from umsa_core.sid_tunes import play_seconds
from umsa_core.vgm_header import format_vgm_status

# the start of the first tune can take a moment (file open, decoder start)
START_POLLS = 20
START_POLL_SECONDS = 0.25
TICK_SECONDS = 1.0
# a decoder that ends this close to the tune's end ended on its own, not by Kodi's stop key
END_SLACK_SECONDS = 3.0


class TuneCollection(Protocol):
    """The tunes a session plays (duck typed; tunes are numbered from 1).

    Attributes:
        songs: Number of tunes.
        artist: Artist of the Kodi music tag, may be empty.
        log_name: Short name for log lines.
        kind: ``'sid'``, ``'spc'`` or ``'vgm'``; picks the process backend.
    """

    songs: int
    artist: str
    log_name: str
    kind: str

    def length_of(self, tune: int) -> float:
        """Return the play length in seconds, ``0`` when unknown."""

    def title_of(self, tune: int) -> str:
        """Return the title of the music info."""

    def label_of(self, tune: int) -> str:
        """Return the label of the Kodi playlist item."""

    def kodi_url(self, tune: int) -> str:
        """Return what Kodi's player opens for ``tune``."""

    def tune_of_url(self, url: str) -> int | None:
        """Return the tune of ``url`` (inverse of ``kodi_url``), ``None`` for a foreign file."""

    def process_file(self, tune: int) -> str:
        """Return the file the command line player gets for ``tune``."""


def _ms(seconds):
    """Return ``seconds`` as whole milliseconds for a ``Wait``."""

    return int(seconds * 1000)


@dataclass(frozen=True)
class _Run:
    """What the ticker of one started tune needs."""

    backend: object
    collection: object
    on_info: object
    max_seconds: float
    single: bool


class MusicSession:
    """The music playback: one backend, one ticker thread.

    ``use_process(kind)`` is evaluated at every start: true plays through the
    process backend of the collection's kind (``process_backends``, kind ->
    backend), else through Kodi's player. A new start replaces the
    running one; the ``on_end`` callback of a replaced or stopped start is
    never called by its ticker. ``wait(milliseconds) -> bool``
    (:data:`umsa_core.abort.Wait`) is the sleep of the ticker; true (abort)
    ends it.

    A start that is not ``single`` plays on to the last tune of the
    collection. Its end (the last tune's length, the process, the ``next``
    request) ends the session and calls ``on_end`` (:attr:`ended_naturally`);
    a stop, a foreign player or Kodi's stop key end it too. A ``single``
    start plays one tune of the file and leaves what follows to the caller.
    """

    def __init__(self, kodi_backend, wait: Wait, process_backends=None, use_process=None):
        self._kodi = kodi_backend
        self._process_backends = dict(process_backends or {})
        self._use_process = use_process or (lambda kind: False)
        self._wait = wait
        self._backend = kodi_backend
        self._lock = threading.Lock()
        self._token = 0
        self._active = False
        self._current = None
        self._collection = None
        self._on_end = None
        self._single = False
        self._advancing = False
        self._ended_naturally = False

    @property
    def active(self):
        """Return whether a tune of this session is started or plays."""

        return self._active

    @property
    def process_active(self):
        """Return whether the active tune plays through a command line player."""

        return self._active and any(
            self._backend is backend for backend in self._process_backends.values())

    @property
    def current(self):
        """Return ``(collection, tune)`` of the tune that plays, ``None`` when none does."""

        return self._current

    @property
    def ended_naturally(self):
        """Return whether the last ``on_end`` came from a tune that ended on its own."""

        return self._ended_naturally

    def start(self, collection, tune, max_seconds, on_info, on_end, single=False):
        """Play ``collection`` from the 1-based ``tune`` on and start the ticker.

        ``on_info(text)`` gets the music info once per second, ``on_end()``
        once when the playback ended on its own or by a foreign player;
        ``max_seconds`` caps every tune. With ``single`` only ``tune`` is
        queued and ``next`` ends it (the caller starts what follows). An
        error of the backend propagates, the session is then not active.
        """

        self._begin(collection, tune, max_seconds, on_info, on_end, single)

    def stop(self):
        """Stop the playback and call ``on_end``; never waits (Kodi callbacks)."""

        with self._lock:
            if not self._active:
                return
            self._token += 1
            on_end = self._take_end()
            self._ended_naturally = False
            backend = self._backend
        try:
            backend.stop()
        except Exception as error:  # noqa: BLE001 - player call; the info must still go
            log(f"UMSA music: could not stop the music playback: {error}", level='warning')
        if on_end is not None:
            on_end()

    def next(self):
        """Play the next tune when music plays; never waits (Kodi callbacks).

        A ``single`` start only ends the tune: its ticker calls ``on_end`` and
        the caller starts what follows. After the last tune of the process
        backend the playback ends and the ticker calls ``on_end``.
        """

        if not self._active:
            return
        try:
            if self._single:
                self._advancing = True
                self._backend.stop()
            else:
                self._backend.next(self._collection)
        except Exception as error:  # noqa: BLE001 - reported to the log, the key must not fail
            log(f"UMSA music: could not play the next music tune: {error}", level='warning')

    def _begin(self, collection, tune, max_seconds, on_info, on_end, single):
        """Take the session for a new start and play ``tune`` of ``collection``."""

        process = self._process_backends.get(collection.kind)
        backend = process if process is not None and self._use_process(collection.kind) else self._kodi
        run = _Run(backend, collection, on_info, max_seconds, single)
        with self._lock:
            self._on_end = on_end
            token, previous = self._claim(run)
        try:
            self._launch(token, previous, run, tune)
        except Exception:
            self._deactivate(token)
            raise

    def _claim(self, run):
        """Make ``run`` the active start (lock held).

        Returns ``(token, previous backend or None)``.
        """

        self._token += 1
        previous = self._backend if self._active else None
        self._backend = run.backend
        self._active = True
        self._current = None
        self._collection = run.collection
        self._single = run.single
        self._advancing = False
        return self._token, previous

    def _launch(self, token, previous, run, tune):
        """Start ``tune`` of ``run`` and its ticker; the caller handles an error."""

        if previous is not None and previous is not run.backend:
            previous.stop()
        run.backend.start(run.collection, tune, run.max_seconds, single=run.single)
        threading.Thread(
            target=self._run, args=(token, run), name="umsa-music-ticker",
            daemon=True).start()

    def _take_end(self):
        """Mark the session as ended and return the ``on_end`` callback (lock held)."""

        on_end = self._on_end
        self._on_end = None
        self._active = False
        self._current = None
        return on_end

    def _deactivate(self, token):
        """Mark the session as ended when ``token`` is still the current start."""

        with self._lock:
            if token == self._token:
                self._take_end()

    def _run(self, token, run):
        """Ticker thread: show the info and stop the tune at its length."""

        ended = False
        try:
            started = self._wait_for_start(token, run)
            if started:
                ended = self._tick(token, run)
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA music: music ticker failed: {error}", level='error')
        finally:
            self._finish(token, run, ended)

    def _finish(self, token, run, ended):
        """End the tune of ``token`` and call its ``on_end``.

        A log note for a failed player and the reaping of stopped processes
        come first. ``ended`` says that the tune ended on its own.
        """

        with self._lock:
            current = token == self._token
            on_end = None
            if current:
                on_end = self._take_end()
                self._ended_naturally = ended
        try:
            note = run.backend.exit_note() if current else ''
            if note:
                log(f"UMSA music: music player ended early:\n{note}", level='warning')
            run.backend.reap(self._wait)
        except Exception as error:  # noqa: BLE001 - cleanup of a ticker thread, logged
            log(f"UMSA music: music player cleanup failed: {error}", level='warning')
        if on_end is not None:
            on_end()

    def _wait_for_start(self, token, run):
        """Wait until a tune of the run's collection plays.

        Returns ``True`` when it plays, ``False`` after the timeout and
        ``None`` on a new start or an abort.
        """

        for _ in range(START_POLLS):
            if token != self._token:
                return None
            if run.backend.is_playing() and run.backend.playing_tune(run.collection) is not None:
                return True
            if self._wait(_ms(START_POLL_SECONDS)):
                return None
        return False

    def _tick(self, token, run):
        """Update the info once per second until the run ends or something else plays.

        A run that is not ``single`` goes on with the next tune at a tune's
        length. Returns whether the run ended on its own (its length reached, a
        process that ended, a ``next`` request) and not by a stop, a foreign
        player or an abort.
        """

        backend, collection = run.backend, run.collection
        seen = None
        remaining = None
        while token == self._token:
            tune = backend.playing_tune(collection)
            if tune is None:
                ended = self._ended_on_its_own(backend, remaining)
                if not (ended and self._advance_process(run)):
                    return ended
                seen = remaining = None
                if self._wait(_ms(TICK_SECONDS)):
                    return False
                continue
            remaining = (play_seconds(collection.length_of(tune), run.max_seconds)
                         - backend.elapsed())
            with self._lock:
                if token != self._token:
                    return False
                self._current = (collection, tune)
            title = collection.title_of(tune)
            run.on_info(format_vgm_status(title, remaining))
            # right after a change of tune the time can still be the old one
            if remaining <= 0 and tune == seen:
                if run.single:
                    backend.stop()
                    return True
                # the process backend stops after the last tune, Kodi's playlist ends
                backend.next(collection)
            seen = tune
            backend.reap()
            if self._wait(_ms(TICK_SECONDS)):
                return False
        return False

    def _ended_on_its_own(self, backend, remaining):
        """Return whether a tune that no longer plays ended on its own (``remaining`` in seconds)."""

        # decoders without a fade (snesapu) end at the tag length, often
        # before the ticker gets there
        near_end = remaining is not None and remaining <= END_SLACK_SECONDS
        return self._advancing or near_end or (
            not backend.external_stop and not backend.is_playing())

    def _advance_process(self, run):
        """Start the next tune of a run that is not ``single`` after its process ended.

        Kodi's playlist goes on by itself; a command line player plays one
        tune per process. Returns whether a next tune plays.
        """

        backend = run.backend
        if run.single or backend.external_stop or backend.exit_note():
            return False
        backend.next(run.collection)
        return bool(backend.is_playing())
