"""Kind-neutral music playback of the frontend: backends, random source and ticker.

A session plays tunes of a *tune collection* (SID file, SPC set or VGM)
through Kodi's player or a command line player. It ends a tune at its play
length and shows the same music info as a VGM track. With a random source
(:class:`RandomTuneSource`) it goes on with the next random tune whenever one
ends on its own.

A tune collection is any object with these members (duck typed):

``songs``
    Number of tunes (1-based numbering).
``length_of(n)``
    Play length in seconds, ``0`` when unknown.
``title_of(n)``
    Title of the music info.
``label_of(n)``
    Label of the Kodi playlist item.
``artist``
    Artist of the Kodi music tag, may be empty.
``kodi_url(n)``
    What Kodi's player opens for tune ``n``.
``tune_of_url(url)``
    Inverse of ``kodi_url``; ``None`` for a foreign file.
``process_file(n)``
    The file the command line player gets for tune ``n``.
``log_name``
    Short name for log lines.
``kind``
    ``'sid'``, ``'spc'`` or ``'vgm'``; picks the process backend.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core import log
from umsa_core.music_process import KILL_GRACE_SECONDS
from umsa_core.sid_tunes import play_seconds
from umsa_core.vgm_header import SHORT_VGM_SECONDS, format_vgm_status

# the start of the first tune can take a moment (file open, decoder start)
START_POLLS = 20
START_POLL_SECONDS = 0.25
TICK_SECONDS = 1.0
REAP_POLL_SECONDS = 0.1
# Longest a tune that ended waits for the pick that is prepared ahead; after
# that the next pick is prepared at once (a slow share must not stop the music).
PREFETCH_WAIT_SECONDS = 10.0
PREFETCH_POLL_SECONDS = 0.5


def _spawn_prefetch(target):
    """Run ``target()`` in the daemon thread of a prepared-ahead pick."""

    threading.Thread(target=target, name="umsa-music-prefetch", daemon=True).start()


def _tune_item(collection, tune):
    """Return the playlist item of one tune with its music info tag."""

    item = xbmcgui.ListItem(collection.label_of(tune), path=collection.kodi_url(tune))
    tag = item.getMusicInfoTag()
    tag.setTitle(collection.title_of(tune))
    tag.setArtist(collection.artist)
    length = collection.length_of(tune)
    if length:
        tag.setDuration(round(length))
    return item


class KodiMusicBackend:
    """Play tunes through Kodi's player (for a SID: ``audiodecoder.sidplay``).

    All tunes go into the music playlist, so Kodi's own keys move between
    them. The decoder plays every tune 4 minutes; the ticker of the session
    stops it earlier. Kodi's stop key ends its playback without the session
    asking for it (``external_stop``).
    """

    external_stop = True

    def __init__(self, player, playlist_factory):
        self._player = player
        self._playlist_factory = playlist_factory

    def start(self, collection, tune, max_seconds, single=False):
        """Fill the music playlist with every tune and play from ``tune`` on.

        With ``single`` the playlist holds only ``tune``.
        """

        playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
        playlist.clear()
        numbers = [tune] if single else range(1, collection.songs + 1)
        for number in numbers:
            playlist.add(collection.kodi_url(number), _tune_item(collection, number))
        self._player.play(playlist, startpos=0 if single else tune - 1)

    def playing_tune(self, collection):
        """Return the tune of ``collection`` that Kodi plays, ``None`` for any other file."""

        try:
            url = self._player.getPlayingFile()
        except RuntimeError:
            return None
        if not url:
            return None
        return collection.tune_of_url(url)

    def elapsed(self):
        """Return the play time of the current tune in seconds."""

        return self._player.getTime()

    def is_playing(self):
        """Return whether Kodi plays audio."""

        return self._player.isPlayingAudio()

    def next(self, collection):
        """Let Kodi play the next playlist item."""

        self._player.playnext()

    def stop(self):
        """Stop Kodi's player."""

        self._player.stop()

    def exit_note(self):
        """Return no exit note: Kodi's player has no exit code."""

        return ''

    def reap(self, wait=None):
        """Do nothing: Kodi owns its player."""


class ProcessMusicBackend:
    """Play one tune at a time through a command line player.

    Every tune is its own process that ends at its play length; the player
    has no volume control and no playlist, so ``next`` starts the next tune.
    Only the session stops it (``external_stop`` is off).
    """

    external_stop = False

    def __init__(self, process_player, exe_getter):
        self._player = process_player
        self._exe_getter = exe_getter
        self._max_seconds = 0

    def start(self, collection, tune, max_seconds, single=False):
        """Play ``tune`` for its play length, capped by ``max_seconds``.

        Raises:
            ProcessLaunchError: The player cannot be started.
        """

        self._max_seconds = max_seconds
        self._player.play(self._exe_getter(), collection.process_file(tune), tune,
                          play_seconds(collection.length_of(tune), max_seconds))

    def playing_tune(self, collection):
        """Return the tune of the running process, ``None`` when none runs."""

        return self._player.tune if self._player.running else None

    def elapsed(self):
        """Return the seconds since the tune started."""

        return self._player.elapsed()

    def is_playing(self):
        """Return whether the player process runs."""

        return self._player.running

    def next(self, collection):
        """Play the next tune of ``collection``; after the last one stop."""

        tune = self._player.tune
        if not tune:
            return
        if tune >= collection.songs:
            self._player.stop()
            return
        self.start(collection, tune + 1, self._max_seconds)

    def stop(self):
        """Ask the player process to end; never waits."""

        self._player.stop()

    def exit_note(self):
        """Return the output tail of a process that failed, else an empty text."""

        return self._player.exit_tail()

    def reap(self, wait=None):
        """Kill stopped processes that did not end in time.

        With ``wait(seconds) -> bool`` (the abort-aware wait of a thread that
        may block) the grace time is waited for first.
        """

        if wait is not None:
            for _ in range(int(KILL_GRACE_SECONDS / REAP_POLL_SECONDS)):
                if not self._player.kill_if_alive() or wait(REAP_POLL_SECONDS):
                    break
        self._player.kill_if_alive(force=wait is not None)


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
    """Pick random tunes for a session or a mix.

    ``candidates()`` returns ``(row, tune)`` pairs: ``tune`` ``None`` lets the
    source choose one of the file, a number is a favourite tune. A pool is read
    once per batch; with ``reload`` (favourites) every pick asks again, so a
    favourite removed meanwhile is not played. ``open_file(row)`` returns the
    tune collection of a row and raises when the file cannot be used.
    ``prepare_pick(row, tune)`` opens a queued candidate at playback time.
    With ``skip_short`` a tune below ``SHORT_VGM_SECONDS`` is never chosen;
    an unknown length counts as long. ``choose_tune(collection, row)``
    replaces the random choice: it returns the 1-based tune or ``None`` when
    the file has no usable one.

    After ``MAX_FAILURES`` unusable files or starts in a row the source gives
    up: ``next_pick`` returns ``None`` and ``failed`` is true. Safe to call
    from the refill, prefetch and playback threads; no lock is held while a
    file is opened.

    :meth:`prefetch` prepares one pick ahead in a thread of its own, so the
    next tune does not wait for its file.
    """

    MAX_FAILURES = 10
    MAX_SKIPS = 200
    DRY_READS = 3

    def __init__(self, candidates, open_file, skip_short=False, reload=False, choose_tune=None):
        self._candidates = candidates
        self._open_file = open_file
        self._skip_short = skip_short
        self._reload = reload
        self._choose_tune_hook = choose_tune
        self._buffer = deque()
        self._last = None
        self._failures = 0
        self.failed = False
        self._lock = threading.RLock()
        self._ahead = threading.Condition(self._lock)
        self._ahead_pick = None
        self._ahead_running = False
        self._ahead_generation = 0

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

    def next_pick(self):
        """Return the next :class:`TunePick`, ``None`` when the source gave up or is empty."""

        skips = 0
        while not self.failed and skips < self.MAX_SKIPS:
            candidate = self._take()
            if candidate is None:
                return None
            row, tune = candidate
            try:
                collection = self._open_file(row)
            except Exception as error:  # noqa: BLE001 - one unusable file must not end the playback
                log(f"UMSA gui: random music {row.get('relative_path') or row.get('name')!r} "
                    f"skipped: {error}", level='warning')
                self.note_failure()
                continue
            pick = self._select(collection, row, tune)
            if pick is None:
                skips += 1
                continue
            return pick
        return None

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
        """Return the buffered candidates, or a fresh read of the pool (shuffled with ``reload``)."""

        with self._lock:
            if self._reload:
                pool = list(self._candidates())
                random.shuffle(pool)
                return pool
            if not self._buffer:
                self._buffer.extend(self._candidates())
            pool = list(self._buffer)
            self._buffer.clear()
            return pool

    def prepare_pick(self, row, tune=None):
        """Open a queued row at playback time and return its :class:`TunePick`.

        ``tune`` ``None`` chooses like :meth:`next_pick`. The result is
        ``None`` when the file has no usable tune.
        """

        collection = self._open_file(row)
        return self._select(collection, row, tune)

    def prefetch(self, spawn=_spawn_prefetch):
        """Prepare the next pick in a thread; at most one runs or waits at a time.

        ``spawn(target)`` runs ``target()`` (a test passes a synchronous one).
        A failure only counts as a failure; the next :meth:`next_pick` tries
        again.
        """

        with self._lock:
            if self.failed or self._ahead_running or self._ahead_pick is not None:
                return
            self._ahead_running = True
            generation = self._ahead_generation
        spawn(lambda: self._prefetch_run(generation))

    def take_prefetched(self):
        """Return the pick prepared ahead and forget it; ``None`` when there is none.

        Waits for a preparation that is still running, at most
        ``PREFETCH_WAIT_SECONDS``; a :meth:`discard` ends the wait.
        """

        deadline = time.monotonic() + PREFETCH_WAIT_SECONDS
        with self._ahead:
            generation = self._ahead_generation
            while (self._ahead_running and generation == self._ahead_generation
                   and time.monotonic() < deadline):
                self._ahead.wait(PREFETCH_POLL_SECONDS)
            pick, self._ahead_pick = self._ahead_pick, None
            return pick

    def discard(self):
        """Drop the pick prepared ahead and let a running preparation end unused."""

        with self._ahead:
            self._ahead_generation += 1
            self._ahead_pick = None
            self._ahead_running = False
            self._ahead.notify_all()

    def _prefetch_run(self, generation):
        """Thread: prepare the next pick unless :meth:`discard` came first."""

        pick = None
        try:
            pick = self.next_pick()
        except Exception as error:  # noqa: BLE001 - a prefetch must end quietly, logged
            log(f"UMSA gui: random music prefetch failed: {error}", level='warning')
            self.note_failure()
        with self._ahead:
            if generation == self._ahead_generation:
                self._ahead_pick = pick
                self._ahead_running = False
                self._ahead.notify_all()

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

    def _take(self):
        """Return the next ``(row, tune)`` candidate, ``None`` when there is none."""

        with self._lock:
            if self._reload:
                options = [item for item in self._candidates()
                           if (item[0].get('art_id'), item[1]) != self._last]
                pool = options or self._candidates()
                if not pool:
                    return None
                row, tune = random.choice(pool)
                self._last = (row.get('art_id'), tune)
                return row, tune
            if not self._buffer:
                self._buffer.extend(self._candidates())
            return self._buffer.popleft() if self._buffer else None

    def _choose_tune(self, collection):
        """Return a random tune of ``collection`` that is no jingle, ``None`` when all are."""

        tunes = [tune for tune in range(1, collection.songs + 1)
                 if not (self._skip_short
                         and 0 < collection.length_of(tune) < SHORT_VGM_SECONDS)]
        return random.choice(tunes) if tunes else None


@dataclass(frozen=True)
class _Run:
    """What the ticker of one started tune needs."""

    backend: object
    collection: object
    source: object
    on_info: object
    max_seconds: float
    single: bool


class MusicSession:
    """The music playback of the frontend: one backend, one ticker thread.

    ``use_process(kind)`` is evaluated at every start: true plays through the
    process backend of the collection's kind (``process_backends``, kind ->
    backend), else through Kodi's player. A new start replaces the
    running one; the ``on_end`` callback of a replaced or stopped start is
    never called by its ticker.

    A start with a :class:`RandomTuneSource` goes on with the next pick when a
    tune ends on its own (its length, the process, the ``next`` request); the
    source prepares that pick while the tune plays. A
    stop, a foreign player or Kodi's stop key end the session. A ``single``
    start plays one tune of the file and leaves what follows to the caller.
    """

    def __init__(self, kodi_backend, monitor_factory, process_backends=None, use_process=None):
        self._kodi = kodi_backend
        self._process_backends = dict(process_backends or {})
        self._use_process = use_process or (lambda kind: False)
        self._monitor_factory = monitor_factory
        self._backend = kodi_backend
        self._lock = threading.Lock()
        self._token = 0
        self._active = False
        self._current = None
        self._collection = None
        self._source = None
        self._on_end = None
        self._single = False
        self._advancing = False
        self._stops = 0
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
    def random_active(self):
        """Return whether the active tune is part of a random playback."""

        return self._active and self._single

    @property
    def current(self):
        """Return ``(collection, tune)`` of the tune that plays, ``None`` when none does."""

        return self._current

    @property
    def stop_count(self):
        """Return how often :meth:`stop` was called; a changed value means somebody stopped."""

        return self._stops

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

        self._begin(collection, tune, max_seconds, on_info, on_end, None, single)

    def start_random(self, source, max_seconds, on_info, on_end):
        """Play the picks of ``source`` one after the other; return whether one started.

        Unusable picks are skipped. ``False`` means the source gave up or is
        empty, the session is not active then. May read files: call it from
        a thread that may wait.
        """

        while True:
            pick = source.next_pick()
            if pick is None:
                return False
            try:
                self._begin(pick.collection, pick.tune, max_seconds, on_info, on_end, source, True)
            except Exception as error:  # noqa: BLE001 - one unusable pick must not end the playback
                log(f"UMSA gui: random music {pick.collection.log_name} tune {pick.tune} "
                    f"failed: {error}", level='warning')
                source.note_failure()
                continue
            return True

    def stop(self):
        """Stop the playback and call ``on_end``; never waits (Kodi callbacks)."""

        with self._lock:
            self._stops += 1
            if not self._active:
                return
            self._token += 1
            on_end = self._take_end()
            self._ended_naturally = False
            backend = self._backend
            source, self._source = self._source, None
        if source is not None:
            source.discard()
        try:
            backend.stop()
        except Exception as error:  # noqa: BLE001 - player call; the info must still go
            log(f"UMSA gui: could not stop the music playback: {error}", level='warning')
        if on_end is not None:
            on_end()

    def next(self):
        """Play the next tune when music plays; never waits (Kodi callbacks).

        A random playback only ends the tune: its ticker starts the next
        pick. After the last tune of the process backend the playback ends and
        the ticker calls ``on_end``.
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
            log(f"UMSA gui: could not play the next music tune: {error}", level='warning')

    def _begin(self, collection, tune, max_seconds, on_info, on_end, source, single):
        """Take the session for a new start and play ``tune`` of ``collection``."""

        process = self._process_backends.get(collection.kind)
        backend = process if process is not None and self._use_process(collection.kind) else self._kodi
        run = _Run(backend, collection, source, on_info, max_seconds, single)
        with self._lock:
            self._on_end = on_end
            token, previous = self._claim(run, None)
        try:
            self._launch(token, previous, run, tune)
        except Exception:
            self._deactivate(token)
            raise

    def _claim(self, run, expect):
        """Make ``run`` the active start (lock held).

        Returns ``(token, previous backend or None)``, or ``None`` when
        ``expect`` is given and no longer the current token.
        """

        if expect is not None and expect != self._token:
            return None
        self._token += 1
        previous = self._backend if self._active else None
        self._backend = run.backend
        self._active = True
        self._current = None
        self._collection = run.collection
        if self._source is not None and self._source is not run.source:
            self._source.discard()
        self._source = run.source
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

        monitor = self._monitor_factory()
        ended = False
        try:
            started = self._wait_for_start(token, run, monitor)
            if started:
                if run.source is not None:
                    run.source.note_success()
                    run.source.prefetch()
                ended = self._tick(token, run, monitor)
            elif started is False and run.source is not None and token == self._token:
                # nothing played within the wait: an unusable pick
                run.source.note_failure()
                ended = True
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA gui: music ticker failed: {error}", level='error')
        finally:
            self._finish(token, run, monitor, ended)

    def _finish(self, token, run, monitor, ended):
        """End the tune of ``token``: go on with the next pick, or end the session.

        A log note for a failed player and the reaping of stopped processes
        come first. ``ended`` says that the tune ended on its own.
        """

        with self._lock:
            current = token == self._token
            resume = current and ended and run.source is not None
            on_end = None
            if current and not resume:
                on_end = self._take_end()
                self._ended_naturally = ended
        try:
            note = run.backend.exit_note() if current else ''
            if note:
                log(f"UMSA gui: music player ended early:\n{note}", level='warning')
            run.backend.reap(monitor.waitForAbort)
        except Exception as error:  # noqa: BLE001 - cleanup of a ticker thread, logged
            log(f"UMSA gui: music player cleanup failed: {error}", level='warning')
        if resume:
            self._resume(token, run)
        elif on_end is not None:
            on_end()

    def _resume(self, token, run):
        """Start the next pick of the random source; end the session when there is none."""

        try:
            if self._start_next(token, run):
                return
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA gui: next random music failed: {error}", level='error')
        with self._lock:
            if self._token != token:
                return
            on_end = self._take_end()
            self._ended_naturally = False
        if on_end is not None:
            on_end()

    def _start_next(self, token, run):
        """Pick and start tunes until one starts.

        Returns ``False`` when the source gave up, ``True`` when a tune
        started or the session was stopped meanwhile (``token`` is no longer
        the current start).
        """

        while True:
            pick = run.source.take_prefetched() or run.source.next_pick()
            if pick is None:
                return False
            next_run = _Run(
                run.backend, pick.collection, run.source, run.on_info, run.max_seconds, True)
            with self._lock:
                claim = self._claim(next_run, token)
            if claim is None:
                return True
            token, previous = claim
            try:
                self._launch(token, previous, next_run, pick.tune)
            except Exception as error:  # noqa: BLE001 - one unusable pick must not end the playback
                log(f"UMSA gui: random music {pick.collection.log_name} tune {pick.tune} "
                    f"failed: {error}", level='warning')
                run.source.note_failure()
                continue
            return True

    def _wait_for_start(self, token, run, monitor):
        """Wait until a tune of the run's collection plays.

        Returns ``True`` when it plays, ``False`` after the timeout and
        ``None`` on a new start or an abort.
        """

        for _ in range(START_POLLS):
            if token != self._token:
                return None
            if run.backend.is_playing() and run.backend.playing_tune(run.collection) is not None:
                return True
            if monitor.waitForAbort(START_POLL_SECONDS):
                return None
        return False

    def _tick(self, token, run, monitor):
        """Update the info once per second until the tune ends or something else plays.

        Returns whether the tune ended on its own (its length reached, a
        process that ended, a ``next`` request) and not by a stop, a foreign
        player or an abort.
        """

        backend, collection = run.backend, run.collection
        seen = None
        while token == self._token:
            tune = backend.playing_tune(collection)
            if tune is None:
                return self._advancing or (
                    not backend.external_stop and not backend.is_playing())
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
                backend.stop()
                return True
            seen = tune
            backend.reap()
            if monitor.waitForAbort(TICK_SECONDS):
                return False
        return False
