"""SID playback of the frontend: tune list, the two player backends and the ticker.

A SID plays through a command line player (setting ``sidplay_exe``) or
through Kodi's ``audiodecoder.sidplay``, which plays every tune for 4
minutes. The session ends a tune at its HVSC length (capped by
``vgm_max_duration``) and shows the same music info as a VGM track. With a
random source (:class:`RandomSidSource`) it goes on with the next random
tune whenever one ends on its own.
"""

from __future__ import annotations

import os
import random
import threading
from collections import deque
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core import log
from umsa_core.artwork import copies_media, local_media_path, resolve_artwork_path
from umsa_core.dat_repository import read_sid_lengths
from umsa_core.gb64_names import C64MUSIC_DIR
from umsa_core.music_process import KILL_GRACE_SECONDS
from umsa_core.sid_tunes import (
    format_sid_title,
    play_seconds,
    read_sid_header,
    tune_of_url,
    tune_url,
)
from umsa_core.vgm_header import SHORT_VGM_SECONDS, format_vgm_status

from . import error_notify, screensaver_vgm
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import KIND_SID_TUNES
from .strings import tr

# the start of the first tune can take a moment (file open, decoder start)
START_POLLS = 20
START_POLL_SECONDS = 0.25
TICK_SECONDS = 1.0
REAP_POLL_SECONDS = 0.1


@dataclass
class SidPlaybackCtx:
    """Services, settings and lists the SID workflows use.

    Attributes:
        gamelist: Context of the game list the tunes are shown in.
        music: Context of the music info (``screensaver_vgm``).
    """

    services: object = None
    settings: object = None
    gamelist: object = None
    music: object = None


@dataclass(frozen=True)
class SidTune:
    """One SID file with the data the list and the playback need.

    Attributes:
        sid_path: Path relative to ``C64Music``, as in dat.db ``sid_tune``.
        local_path: The file Kodi opens (a cache copy in media cache mode "always").
        lengths: Seconds per tune; may be shorter than ``songs`` or empty.
        name: Header name, else the file stem.
    """

    set_id: int
    sid_path: str
    local_path: str
    songs: int
    lengths: tuple
    name: str
    author: str
    gamename: str

    def length_of(self, tune):
        """Return the HVSC length of the 1-based ``tune`` in seconds, ``0`` when unknown."""

        if 0 < tune <= len(self.lengths):
            return self.lengths[tune - 1]
        return 0


def _header_fields(local_path, stem):
    """Return ``(songs, start tune, name, author)`` of the SID file at ``local_path``.

    Raises:
        OSError: The file cannot be read.
        ValueError: The header is invalid.
    """

    header = read_sid_header(local_path)
    return max(header.songs, 1), header.start_song, header.name or stem, header.author


def _tune_item(sid, tune):
    """Return the playlist item of one tune with its music info tag."""

    item = xbmcgui.ListItem(tr(S.SID_TUNE, tune), path=tune_url(sid.local_path, tune))
    tag = item.getMusicInfoTag()
    tag.setTitle(format_sid_title(sid.name, tune, sid.songs, sid.gamename))
    tag.setArtist(sid.author)
    length = sid.length_of(tune)
    if length:
        tag.setDuration(round(length))
    return item


class KodiSidBackend:
    """Play a SID through Kodi's player and ``audiodecoder.sidplay``.

    All tunes go into the music playlist, so Kodi's own keys move between
    them. The decoder plays every tune 4 minutes; the ticker of the session
    stops it earlier. Kodi's stop key ends its playback without the session
    asking for it (``external_stop``).
    """

    external_stop = True

    def __init__(self, player, playlist_factory):
        self._player = player
        self._playlist_factory = playlist_factory

    def start(self, sid, tune, max_seconds, single=False):
        """Fill the music playlist with every tune and play from ``tune`` on.

        With ``single`` (random playback) the playlist holds only ``tune``.
        """

        playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
        playlist.clear()
        numbers = [tune] if single else range(1, sid.songs + 1)
        for number in numbers:
            playlist.add(tune_url(sid.local_path, number), _tune_item(sid, number))
        self._player.play(playlist, startpos=0 if single else tune - 1)

    def playing_tune(self, sid):
        """Return the tune of ``sid`` that Kodi plays, ``None`` for any other file."""

        try:
            url = self._player.getPlayingFile()
        except RuntimeError:
            return None
        if not url or not url.startswith(sid.local_path):
            return None
        return tune_of_url(url)

    def elapsed(self):
        """Return the play time of the current tune in seconds."""

        return self._player.getTime()

    def is_playing(self):
        """Return whether Kodi plays audio."""

        return self._player.isPlayingAudio()

    def next(self, sid):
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


class ProcessSidBackend:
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

    def start(self, sid, tune, max_seconds, single=False):
        """Play ``tune`` for its HVSC length, capped by ``max_seconds``.

        Raises:
            ProcessLaunchError: The player cannot be started.
        """

        self._max_seconds = max_seconds
        self._player.play(self._exe_getter(), sid.local_path, tune,
                          play_seconds(sid.length_of(tune), max_seconds))

    def playing_tune(self, sid):
        """Return the tune of the running process, ``None`` when none runs."""

        return self._player.tune if self._player.running else None

    def elapsed(self):
        """Return the seconds since the tune started."""

        return self._player.elapsed()

    def is_playing(self):
        """Return whether the player process runs."""

        return self._player.running

    def next(self, sid):
        """Play the next tune of ``sid``; after the last one stop."""

        tune = self._player.tune
        if not tune:
            return
        if tune >= sid.songs:
            self._player.stop()
            return
        self.start(sid, tune + 1, self._max_seconds)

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


@dataclass(frozen=True)
class SidPick:
    """One random pick: the SID file and its 1-based tune."""

    sid: SidTune
    tune: int


class RandomSidSource:
    """Pick random SID tunes for a session or a mix.

    ``candidates()`` returns ``(row, tune)`` pairs: ``tune`` ``None`` lets the
    source choose one of the file, a number is a favourite tune. A pool is read
    once per batch; with ``reload`` (favourites) every pick asks again, so a
    favourite removed meanwhile is not played. ``open_file(row)`` returns the
    :class:`SidTune` of a row and raises when the file cannot be used. With
    ``skip_short`` a tune below ``SHORT_VGM_SECONDS`` is never chosen; an
    unknown length counts as long.

    After ``MAX_FAILURES`` unusable files or starts in a row the source gives
    up: ``next_pick`` returns ``None`` and ``failed`` is true. Safe to call
    from several threads one after the other.
    """

    MAX_FAILURES = 10
    MAX_SKIPS = 200

    def __init__(self, candidates, open_file, skip_short=False, reload=False):
        self._candidates = candidates
        self._open_file = open_file
        self._skip_short = skip_short
        self._reload = reload
        self._buffer = deque()
        self._last = None
        self._failures = 0
        self.failed = False

    def note_success(self):
        """Forget the failures in a row: a tune plays."""

        self._failures = 0

    def note_failure(self):
        """Count one failure in a row; the source gives up after ``MAX_FAILURES``."""

        self._failures += 1
        if self._failures >= self.MAX_FAILURES:
            self.failed = True

    def next_pick(self):
        """Return the next :class:`SidPick`, ``None`` when the source gave up or is empty."""

        skips = 0
        while not self.failed and skips < self.MAX_SKIPS:
            candidate = self._take()
            if candidate is None:
                return None
            row, tune = candidate
            try:
                sid = self._open_file(row)
            except Exception as error:  # noqa: BLE001 - one unusable file must not end the playback
                log(f"UMSA gui: random SID {row.get('relative_path')!r} skipped: {error}",
                    level='warning')
                self.note_failure()
                continue
            tune = tune or self._choose_tune(sid)
            if tune is None or not 1 <= tune <= sid.songs:
                skips += 1
                continue
            return SidPick(sid, tune)
        return None

    def _take(self):
        """Return the next ``(row, tune)`` candidate, ``None`` when there is none."""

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

    def _choose_tune(self, sid):
        """Return a random tune of ``sid`` that is no jingle, ``None`` when all are."""

        tunes = [tune for tune in range(1, sid.songs + 1)
                 if not (self._skip_short and 0 < sid.length_of(tune) < SHORT_VGM_SECONDS)]
        return random.choice(tunes) if tunes else None


@dataclass(frozen=True)
class _Run:
    """What the ticker of one started tune needs."""

    backend: object
    sid: SidTune
    source: object
    on_info: object
    max_seconds: float
    single: bool


class SidSession:
    """The SID playback of the frontend: one backend, one ticker thread.

    ``use_process()`` is evaluated at every start: true plays through the
    process backend, else through Kodi's player. A new start replaces the
    running one; the ``on_end`` callback of a replaced or stopped start is
    never called by its ticker.

    A start with a :class:`RandomSidSource` goes on with the next pick when a
    tune ends on its own (its length, the process, the ``next`` request); a
    stop, a foreign player or Kodi's stop key end the session. A ``single``
    start plays one tune of the file and leaves what follows to the caller.
    """

    def __init__(self, kodi_backend, monitor_factory, process_backend=None, use_process=None):
        self._kodi = kodi_backend
        self._process = process_backend
        self._use_process = use_process or (lambda: False)
        self._monitor_factory = monitor_factory
        self._backend = kodi_backend
        self._lock = threading.Lock()
        self._token = 0
        self._active = False
        self._current = None
        self._sid = None
        self._on_end = None
        self._single = False
        self._advancing = False
        self._stops = 0
        self._ended_naturally = False

    @property
    def active(self):
        """Return whether a SID of this session is started or plays."""

        return self._active

    @property
    def process_active(self):
        """Return whether the active SID plays through the command line player."""

        return self._active and self._backend is self._process

    @property
    def random_active(self):
        """Return whether the active SID is part of a random playback."""

        return self._active and self._single

    @property
    def current(self):
        """Return ``(SidTune, tune)`` of the tune that plays, ``None`` when none does."""

        return self._current

    @property
    def stop_count(self):
        """Return how often :meth:`stop` was called; a changed value means somebody stopped."""

        return self._stops

    @property
    def ended_naturally(self):
        """Return whether the last ``on_end`` came from a tune that ended on its own."""

        return self._ended_naturally

    def start(self, sid, tune, max_seconds, on_info, on_end, single=False):
        """Play ``sid`` from the 1-based ``tune`` on and start the ticker.

        ``on_info(text)`` gets the music info once per second, ``on_end()``
        once when the playback ended on its own or by a foreign player;
        ``max_seconds`` caps every tune. With ``single`` only ``tune`` is
        queued and ``next`` ends it (the caller starts what follows). An
        error of the backend propagates, the session is then not active.
        """

        self._begin(sid, tune, max_seconds, on_info, on_end, None, single)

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
                self._begin(pick.sid, pick.tune, max_seconds, on_info, on_end, source, True)
            except Exception as error:  # noqa: BLE001 - one unusable pick must not end the playback
                log(f"UMSA gui: random SID {pick.sid.sid_path} tune {pick.tune} "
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
        try:
            backend.stop()
        except Exception as error:  # noqa: BLE001 - player call; the info must still go
            log(f"UMSA gui: could not stop the SID playback: {error}", level='warning')
        if on_end is not None:
            on_end()

    def next(self):
        """Play the next tune when a SID plays; never waits (Kodi callbacks).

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
                self._backend.next(self._sid)
        except Exception as error:  # noqa: BLE001 - reported to the log, the key must not fail
            log(f"UMSA gui: could not play the next SID tune: {error}", level='warning')

    def _begin(self, sid, tune, max_seconds, on_info, on_end, source, single):
        """Take the session for a new start and play ``tune`` of ``sid``."""

        backend = self._process if self._use_process() else self._kodi
        run = _Run(backend, sid, source, on_info, max_seconds, single)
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
        self._sid = run.sid
        self._single = run.single
        self._advancing = False
        return self._token, previous

    def _launch(self, token, previous, run, tune):
        """Start ``tune`` of ``run`` and its ticker; the caller handles an error."""

        if previous is not None and previous is not run.backend:
            previous.stop()
        run.backend.start(run.sid, tune, run.max_seconds, single=run.single)
        threading.Thread(
            target=self._run, args=(token, run), name="umsa-sid-ticker",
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
                ended = self._tick(token, run, monitor)
            elif started is False and run.source is not None and token == self._token:
                # nothing played within the wait: an unusable pick
                run.source.note_failure()
                ended = True
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA gui: SID ticker failed: {error}", level='error')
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
                log(f"UMSA gui: SID player ended early:\n{note}", level='warning')
            run.backend.reap(monitor.waitForAbort)
        except Exception as error:  # noqa: BLE001 - cleanup of a ticker thread, logged
            log(f"UMSA gui: SID player cleanup failed: {error}", level='warning')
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
            log(f"UMSA gui: next random SID failed: {error}", level='error')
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
            pick = run.source.next_pick()
            if pick is None:
                return False
            next_run = _Run(
                run.backend, pick.sid, run.source, run.on_info, run.max_seconds, True)
            with self._lock:
                claim = self._claim(next_run, token)
            if claim is None:
                return True
            token, previous = claim
            try:
                self._launch(token, previous, next_run, pick.tune)
            except Exception as error:  # noqa: BLE001 - one unusable pick must not end the playback
                log(f"UMSA gui: random SID {pick.sid.sid_path} tune {pick.tune} "
                    f"failed: {error}", level='warning')
                run.source.note_failure()
                continue
            return True

    def _wait_for_start(self, token, run, monitor):
        """Wait until a tune of the run's SID plays.

        Returns ``True`` when it plays, ``False`` after the timeout and
        ``None`` on a new start or an abort.
        """

        for _ in range(START_POLLS):
            if token != self._token:
                return None
            if run.backend.is_playing() and run.backend.playing_tune(run.sid) is not None:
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

        backend, sid = run.backend, run.sid
        seen = None
        while token == self._token:
            tune = backend.playing_tune(sid)
            if tune is None:
                return self._advancing or (
                    not backend.external_stop and not backend.is_playing())
            remaining = (play_seconds(sid.length_of(tune), run.max_seconds)
                         - backend.elapsed())
            with self._lock:
                if token != self._token:
                    return False
                self._current = (sid, tune)
            title = format_sid_title(sid.name, tune, sid.songs, sid.gamename)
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


def _minutes(seconds):
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def relative_sid_path(art):
    """Return the path of a SID artwork row relative to ``C64Music``."""

    path = art['relative_path']
    prefix = f"{C64MUSIC_DIR}/"
    return path[len(prefix):] if path.startswith(prefix) else path


def load_random_sid(row, roots, cache, db_path):
    """Return the :class:`SidTune` of a row of ``random_sid_batch``.

    ``roots`` and ``cache`` resolve the file like a media row (a copy is made
    when the media cache mode asks for it). Runs in a thread that may wait.

    Raises:
        LookupError: The file of the row cannot be located.
        OSError: The file cannot be read.
        ValueError: The header is invalid.
    """

    sid_path = relative_sid_path(row)
    set_info = {'id': row['id'], 'name': row['name'], 'gamename': row['gamename']}
    if copies_media(cache, row):
        local_path = local_media_path(row, set_info, roots, cache)
    else:
        local_path = resolve_artwork_path(row, set_info, roots)
    if not local_path:
        raise LookupError(f"file of {sid_path}")
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, _start, name, author = _header_fields(local_path, stem)
    return SidTune(
        set_id=row['id'], sid_path=sid_path, local_path=local_path, songs=songs,
        lengths=tuple(read_sid_lengths(db_path, sid_path)), name=name, author=author,
        gamename=row['gamename'])


def open_sid(ctx, art, set_info, local_path):
    """Read the SID file, remember it and show its tune list.

    ``local_path`` is the file Kodi opens. An unreadable header gives a
    list of one tune and a notification; a file that cannot be read at all
    only the notification.

    Raises:
        Exception: Whatever the dat.db lookup of the lengths raises.
    """

    sid_path = relative_sid_path(art)
    stem = os.path.splitext(os.path.basename(sid_path))[0]
    songs, start, name, author = 1, 1, stem, ''
    try:
        songs, start, name, author = _header_fields(local_path, stem)
    except (OSError, ValueError) as error:
        log(f"UMSA gui: SID header of {local_path!r} unreadable: {error}", level='warning')
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)
        if isinstance(error, OSError):
            return
    lengths = ctx.services.ggdb.dats.get_sid_tune(sid_path) or ()
    listing = ctx.gamelist.listing
    listing.sid_tune = SidTune(
        set_id=set_info['id'], sid_path=sid_path, local_path=local_path,
        songs=songs, lengths=tuple(lengths), name=name, author=author,
        gamename=set_info['gamename'])
    listing.sid_start = start
    show_sid_tunes(ctx)


def _tune_label(sid, tune, start, favorite):
    """Return the list label of a tune: number, length, favourites in red."""

    label = tr(S.SID_TUNE_START, tune) if tune == start else tr(S.SID_TUNE, tune)
    length = sid.length_of(tune)
    if length:
        label = tr(S.VGM_TRACK_LENGTH, label, _minutes(length))
    return f"[COLOR red]{label}[/COLOR]" if favorite else label


def show_sid_tunes(ctx, pos=0):
    """Show the tunes of the remembered SID in the game list.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    listing = ctx.gamelist.listing
    sid = listing.sid_tune
    favorites = ctx.services.ggdb.status.get_sid_favorite_tunes(sid.set_id, sid.sid_path)
    rows = [{'id': f"sidtune::{tune}",
             'name': _tune_label(sid, tune, listing.sid_start, tune in favorites),
             'year': '', 'maker': ''}
            for tune in range(1, sid.songs + 1)]
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_SID_TUNES, f"{sid.name} - {sid.gamename}"),
        pos=pos, kind=KIND_SID_TUNES)


def play_sid_tune(ctx, tune):
    """Play the 1-based ``tune`` of the remembered SID.

    A VGM that plays or a random music playback refuses the start silently.
    A failure is reported with one notification.
    """

    emulation = ctx.services.emulation
    music = ctx.services.random_music
    if ((emulation is not None and (emulation.playvgm or emulation.playrandomvgm))
            or (music is not None and music.active)):
        log("UMSA gui: SID start refused, music plays", level='debug')
        return
    sid = ctx.gamelist.listing.sid_tune
    try:
        ctx.services.sid.start(
            sid, tune, ctx.settings.vgm_max_duration,
            on_info=lambda text: screensaver_vgm.show_vgm_info(ctx.music, text),
            on_end=lambda: screensaver_vgm.hide_vgm_info(ctx.music))
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: SID {sid.sid_path} tune {tune} failed: {error}", level='error')
        error_notify.notify_error(ctx.services.dialog, S.VGM_FAILED, error=error)


def toggle_sid_tune_favorite(ctx, tune):
    """Add the 1-based ``tune`` of the shown SID to the favourites, or remove it.

    The list is shown again at the same position with the new colour.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    sid = ctx.gamelist.listing.sid_tune
    ctx.services.ggdb.status.toggle_sid_favorite(sid.set_id, sid.sid_path, tune)
    show_sid_tunes(ctx, pos=tune - 1)
