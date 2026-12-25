"""Kind-neutral music session: one backend, one ticker thread.

A session plays tunes of a tune collection (:class:`TuneCollection`: SID file,
SPC set or VGM) through Kodi's player or a command line player, ends a tune at
its play length and reports the same music info as a VGM track. What follows a
tune is up to the caller.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from time import monotonic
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
# a command line player that fails later than this was heard, its tune did play
HEARD_SECONDS = 10.0
# ticks to wait for Kodi to leave a tune after ``next`` before asking again; a second
# ``playnext`` right away would skip the following item while Kodi still opens it
NEXT_RETRY_TICKS = 5
# Kodi plays nothing for a moment while it changes to the queued tune, and the change can
# fall between two looks at the playing file; only after these polls the run has ended
CHANGE_POLLS = 8
CHANGE_POLL_SECONDS = 0.25
# Kodi asks for the next item 5 s before the end of a tune; one that is appended later is
# started after the end and dropped at once, so the caller has to start it
QUEUE_LEAD_SECONDS = 7.0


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


def tune_of_url_in(paths, url):
    """Return the 1-based tune whose path equals ``url`` or is its prefix followed by ``/``.

    A decoder with track support may report a track path below the file; that
    counts as the file. Empty paths (a tune that was not made local) never match.
    """

    for tune, path in enumerate(paths, start=1):
        if path and (url == path or url.startswith(path + '/')):
            return tune
    return None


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


@dataclass(frozen=True)
class _Queued:
    """The tune appended to Kodi's playlist behind the playing one."""

    collection: object
    tune: int
    on_advance: object
    on_end: object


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
    Through Kodi's player the caller can append the following tune ahead of
    time (:meth:`queue_next`): Kodi then moves on by itself and the ticker
    follows it without an end of the session.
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
        self._start_failed = False
        self._queued = None
        # the play length of the tune of a single run and when it began
        self._length = 0.0
        self._began = 0.0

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

    @property
    def start_failed(self):
        """Return whether the last tune did not start to play or its player failed at once.

        "At once" is within ``HEARD_SECONDS``: a player without a sound device
        runs for a moment before it gives up.
        """

        return self._start_failed

    def start(self, collection, tune, max_seconds, on_info, on_end, single=False):
        """Play ``collection`` from the 1-based ``tune`` on and start the ticker.

        ``on_info(text)`` gets the music info once per second, ``on_end()``
        once when the playback ended on its own or by a foreign player;
        ``max_seconds`` caps every tune. With ``single`` only ``tune`` is
        queued and ``next`` ends it (the caller starts what follows). An
        error of the backend propagates, the session is then not active.
        """

        self._begin(collection, tune, max_seconds, on_info, on_end, single)

    def would_use_kodi(self, kind):
        """Return whether a start of a ``kind`` collection plays through Kodi's player now."""

        process = self._process_backends.get(kind)
        return process is None or not self._use_process(kind)

    def queue_next(self, collection, tune, on_advance, on_end):
        """Append ``tune`` of ``collection`` to Kodi's playlist behind the playing tune.

        Only a ``single`` run in Kodi's player takes one tune ahead. When Kodi
        reaches it (its own end, its skip key or :meth:`next`) the run goes on
        with it: ``on_advance()`` is called by the ticker instead of ``on_end``
        and ``on_end`` replaces the callback of the run. Returns ``False``
        when nothing was queued, also when the playing tune is about to end;
        the caller then starts the tune after the end of the run.
        """

        with self._lock:
            if not (self._active and self._backend is self._kodi and self._single
                    and self._queued is None and not self._same_file(collection, tune)):
                return False
            token = self._token
            length, began = self._length, self._began
        # right after a change of tune Kodi can still report the time of the old one
        if length - min(self._kodi.elapsed(), monotonic() - began) < QUEUE_LEAD_SECONDS:
            return False
        try:
            self._kodi.append(collection, tune)
        except Exception as error:  # noqa: BLE001 - player call; the caller starts the tune itself
            log(f"UMSA music: could not queue the next music tune: {error}", level='warning')
            return False
        with self._lock:
            if token != self._token:
                return False
            self._queued = _Queued(collection, tune, on_advance, on_end)
        return True

    def stop(self):
        """Stop the playback and call ``on_end``; never waits (Kodi callbacks)."""

        with self._lock:
            if not self._active:
                return
            self._token += 1
            on_end = self._take_end()
            self._ended_naturally = False
            self._start_failed = False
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
        the caller starts what follows, unless a tune is queued: Kodi then
        plays it. After the last tune of the process backend the playback ends
        and the ticker calls ``on_end``.
        """

        if not self._active:
            return
        try:
            if self._single and self._queued is None:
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
        self._queued = None
        return self._token, previous

    def _begin_tune(self, collection, tune, max_seconds):
        """Note length and begin of the tune a single run plays now (lock held)."""

        self._length = play_seconds(collection.length_of(tune), max_seconds)
        self._began = monotonic()

    def _launch(self, token, previous, run, tune):
        """Start ``tune`` of ``run`` and its ticker; the caller handles an error."""

        if previous is not None and previous is not run.backend:
            previous.stop()
        with self._lock:
            self._begin_tune(run.collection, tune, run.max_seconds)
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
        self._queued = None
        return on_end

    def _deactivate(self, token):
        """Mark the session as ended when ``token`` is still the current start."""

        with self._lock:
            if token == self._token:
                self._take_end()

    def _run(self, token, run):
        """Ticker thread: show the info and end the tune at its length."""

        ended = False
        started = None
        try:
            started = self._wait_for_start(token, run)
            if started:
                ended = self._tick(token, run)
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA music: music ticker failed: {error}", level='error')
        finally:
            self._finish(token, run, ended, failed=started is False)

    def _finish(self, token, run, ended, failed=False):
        """End the tune of ``token`` and call its ``on_end``.

        A log note for a failed player and the reaping of stopped processes
        come first. ``ended`` says that the tune ended on its own, ``failed``
        that it never started to play.
        """

        with self._lock:
            current = token == self._token
            on_end = None
            if current:
                on_end = self._take_end()
                self._ended_naturally = ended
                self._start_failed = failed
        try:
            note = run.backend.exit_note() if current else ''
            if note:
                log(f"UMSA music: music player ended early: {note}", level='warning')
                if run.backend.elapsed() < HEARD_SECONDS:
                    self._mark_failed(token)
            run.backend.reap(self._wait)
        except Exception as error:  # noqa: BLE001 - cleanup of a ticker thread, logged
            log(f"UMSA music: music player cleanup failed: {error}", level='warning')
        if on_end is not None:
            on_end()

    def _mark_failed(self, token):
        """Turn the end of ``token`` into a failed start, unless something new was started."""

        with self._lock:
            if token == self._token:
                self._ended_naturally = False
                self._start_failed = True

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
        length; a backend that ends a tune by itself gets ``end_grace``
        seconds more for it. Returns whether the run ended on its own (its
        length reached, a process that ended, a ``next`` request) and not by a
        stop, a foreign player or an abort.
        """

        backend, collection = run.backend, run.collection
        seen = None
        remaining = None
        # tune for which ``next`` was asked, and the ticks since
        asked, waited = None, 0
        silent = 0
        while token == self._token:
            followed = self._follow_queued(token, run)
            if followed is not None:
                run, collection = followed, followed.collection
                seen = remaining = asked = None
            tune = backend.playing_tune(collection)
            if tune is None and self._queued is not None and silent < CHANGE_POLLS:
                silent += 1
                if self._wait(_ms(CHANGE_POLL_SECONDS)):
                    return False
                continue
            silent = 0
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
            info = format_vgm_status(collection.title_of(tune), remaining)
            # The token is checked as late as possible; on_info runs outside
            # the lock (it publishes on Kodi's window), so a stop can still
            # come in between: the adapter drops the info of an inactive state.
            with self._lock:
                if token != self._token:
                    return False
                self._current = (collection, tune)
            run.on_info(info)
            # right after a change of tune the time can still be the old one
            if remaining <= -backend.end_grace and tune == seen:
                if run.single and self._queued is None:
                    backend.stop()
                    return True
                # the process backend stops after the last tune, Kodi's playlist ends
                # unless a tune is queued behind this one
                if asked != tune or waited >= NEXT_RETRY_TICKS:
                    backend.next(collection)
                    asked, waited = tune, 0
                else:
                    waited += 1
            seen = tune
            backend.reap()
            if self._wait(_ms(TICK_SECONDS)):
                return False
        return False

    def _same_file(self, collection, tune):
        """Return whether Kodi plays ``tune`` of ``collection`` already (lock held)."""

        current = self._current
        return current is not None and (
            current[0].kodi_url(current[1]) == collection.kodi_url(tune))

    def _follow_queued(self, token, run):
        """Switch to the queued tune once Kodi plays it.

        Returns the new run, ``None`` while the run goes on. ``on_advance`` is
        called outside the lock.
        """

        queued = self._queued
        if queued is None or run.backend.playing_tune(queued.collection) != queued.tune:
            return None
        with self._lock:
            if token != self._token or self._queued is not queued:
                return None
            self._queued = None
            self._on_end = queued.on_end
            self._collection = queued.collection
            self._current = (queued.collection, queued.tune)
            self._begin_tune(queued.collection, queued.tune, run.max_seconds)
        queued.on_advance()
        return _Run(run.backend, queued.collection, run.on_info, run.max_seconds, True)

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
