"""Kind-neutral music playback of the frontend: backends, candidate source and ticker.

A session plays tunes of a *tune collection* (SID file, SPC set or VGM)
through Kodi's player or a command line player. It ends a tune at its play
length and shows the same music info as a VGM track. What follows a tune
is up to the caller (the playlist, :class:`RandomTuneSource` supplies its
candidates).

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
# a decoder that ends this close to the tune's end ended on its own, not by Kodi's stop key
END_SLACK_SECONDS = 3.0
REAP_POLL_SECONDS = 0.1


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


@dataclass(frozen=True)
class _Run:
    """What the ticker of one started tune needs."""

    backend: object
    collection: object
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

    A tune that ends on its own (its length, the process, the ``next``
    request) ends the session and calls ``on_end`` (:attr:`ended_naturally`);
    a stop, a foreign player or Kodi's stop key end it too. A ``single``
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
            log(f"UMSA gui: could not stop the music playback: {error}", level='warning')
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
            log(f"UMSA gui: could not play the next music tune: {error}", level='warning')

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

        monitor = self._monitor_factory()
        ended = False
        try:
            started = self._wait_for_start(token, run, monitor)
            if started:
                ended = self._tick(token, run, monitor)
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA gui: music ticker failed: {error}", level='error')
        finally:
            self._finish(token, run, monitor, ended)

    def _finish(self, token, run, monitor, ended):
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
                log(f"UMSA gui: music player ended early:\n{note}", level='warning')
            run.backend.reap(monitor.waitForAbort)
        except Exception as error:  # noqa: BLE001 - cleanup of a ticker thread, logged
            log(f"UMSA gui: music player cleanup failed: {error}", level='warning')
        if on_end is not None:
            on_end()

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
        remaining = None
        while token == self._token:
            tune = backend.playing_tune(collection)
            if tune is None:
                # decoders without a fade (snesapu) end at the tag length, often
                # before the ticker gets there
                near_end = remaining is not None and remaining <= END_SLACK_SECONDS
                return self._advancing or near_end or (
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
