"""Random music of the frontend: VGM, SID, SPC and the mix of them.

``RandomMusic`` starts, steers and stops the random modes. With MAME as VGM
backend the VGM modes run in Core (``Emulation.play_random_vgm``); the SID,
SPC and mix modes are driven from here, one item after the other: a SID or
SPC track through ``MusicSession``, a VGM track of a mix through
``Emulation.play_vgm``. A mix takes the kinds that can play in turn. With
the GME add-on as VGM backend every mode plays through ``MusicSession``.
The main-menu playlist queues 100 title candidates per selected format as
database rows only; a title is opened (an SPC member copied, a VGM track
extracted) when it is its turn, and the next one is prepared in a thread of
its own while the current one plays (``PREFETCH_DEPTH`` = 1). Picking reads
files and databases, so it runs in a thread of its own; a Kodi callback only
starts that thread.
"""

import random
import sqlite3
import threading
import time
from collections import deque
from zipfile import BadZipFile, ZipFile

import xbmc
import xbmcgui
from umsa_core import calculate_playback_plan, log, parse_vgm_header
from umsa_core.game_repository import (
    random_sid_batch,
    random_spc_batch,
    sid_set_ids,
    spc_set_ids,
)
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.vgm_favorites import (
    add_vgm_favorite,
    load_sid_favorites,
    remove_vgm_favorite,
    toggle_sid_favorite,
    toggle_spc_favorite,
)
from umsa_core.vgm_header import format_vgm_title, is_short_vgm
from umsa_core.vgm_player import (
    MIX_MODE_ALL,
    MIX_MODE_FAVORITES,
    MIX_MODES,
    SID_MODE_FAVORITES,
    SID_MODE_SKIP_SHORT,
    SID_MODES,
    SPC_MODE_FAVORITES,
    SPC_MODE_SKIP_SHORT,
    SPC_MODES,
    VGM_MODE_ALL,
    VGM_MODE_FAVORITES,
    VGM_MODE_SKIP_SHORT,
    VGM_MODES,
)
from umsa_core.vgm_random import VgmPickState, choose_vgm_track, pick_vgm_candidate
from umsa_core.window_properties import (
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_STOP,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

from . import error_notify
from . import strings as S
from .constants import (
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
)
from .music_session import (
    PREFETCH_POLL_SECONDS,
    PREFETCH_WAIT_SECONDS,
    SHORT_VGM_SECONDS,
    RandomTuneSource,
)
from .sid_playback import load_random_sid, relative_sid_path
from .spc_playback import (
    favorite_spc_candidates,
    load_random_spc,
    sets_with_archive,
    spc_member_tune,
)
from .strings import tr
from .vgm_addon_playback import load_random_vgm

BATCH_SIZE = 100
# every SID row of a few favourite sets
FAVORITE_ROWS = 100000
# unusable items in a row after which a mix gives up
MAX_FAILURES = 10
# The worker of the track that just ended may still be running for a moment,
# and Core refuses a start meanwhile.
VGM_START_TRIES = 10
VGM_RETRY_SECONDS = 0.1
PLAYLIST_REFILL_THRESHOLD = 20
# titles of the playlist prepared (opened) before their turn
PREFETCH_DEPTH = 1
# the kinds a mix takes in turn, in this order
KIND_VGM = 'vgm'
KIND_SID = 'sid'
KIND_SPC = 'spc'
MIX_KINDS = (KIND_VGM, KIND_SID, KIND_SPC)


def stop_current_music(services):
    """Stop random music, a music session and a Core VGM without waiting."""

    music = services.random_music
    if music is not None and music.active:
        music.stop()
        return
    session = services.music_session
    if session is not None and session.active:
        session.stop()
    emulation = services.emulation
    if emulation is not None and (emulation.playvgm or emulation.playrandomvgm):
        emulation.stop_vgm(timeout=0)


# what plays now: a track of Core's MAME playback, or a tune of the session
KIND_SESSION = 'session'
# heading and message of the notification for an empty favourites pool
_NO_FAVORITES = {
    VGM_MODE_FAVORITES: (S.VGM_FAVORITES, S.VGM_FAVORITES_NONE),
    SPC_MODE_FAVORITES: (S.SPC_FAVORITES, S.RANDOM_FAVORITES_NONE),
}
FAVORITE_MODES = (
    SID_MODE_FAVORITES, SPC_MODE_FAVORITES, MIX_MODE_FAVORITES, VGM_MODE_FAVORITES)


def _mode_kind(mode):
    """Return the kind (``KIND_*``) a pure random ``mode`` plays."""

    if mode in VGM_MODES:
        return KIND_VGM
    return KIND_SPC if mode in SPC_MODES else KIND_SID


def _spawn_thread(target, *args):
    """Run ``target(*args)`` in a daemon thread."""

    threading.Thread(
        target=target, args=args, name="umsa-random-music", daemon=True).start()


def _entry_key(entry):
    """Return what tells two playlist entries apart (kind plus row and tune, or the VGM track)."""

    kind, item = entry
    if kind == KIND_VGM and isinstance(item, tuple) and len(item) == 4:
        return kind, item[0]
    row, tune = item
    try:
        return kind, tuple(sorted(row.items())), tune
    except (AttributeError, TypeError):
        return kind, id(row), tune


class RandomMusic:
    """The random music playback of the window.

    A coordinated playback (a SID, SPC or mix mode) is ``active`` from its start
    until it ends or is stopped; between two items nothing plays but it stays
    active. The pure VGM modes run in Core and are only started from here.
    ``last_mode`` is the mode that was started last (memory only); the
    settings of the last main-menu playlist are what :meth:`start_again`
    repeats.

    ``show_info(text)`` and ``hide_info()`` publish and clear the music info.
    ``sid_playable()`` and ``spc_playable()`` say whether a SID or SPC player
    is available (a mix asks before every item), ``vgm_addon()`` whether the
    GME add-on plays the VGMs (read once per start). ``spawn(target, *args)``
    runs picking work in a thread (a test passes a synchronous one).
    """

    def __init__(self, services, settings, show_info, hide_info, sid_playable,
                 spawn=_spawn_thread, vgm_addon=None, spc_playable=None):
        self._services = services
        self._settings = settings
        self._show_info = show_info
        self._hide_info = hide_info
        self.sid_playable = sid_playable
        self.spc_playable = spc_playable or (lambda: False)
        self._vgm_addon = vgm_addon or (lambda: False)
        self._spawn = spawn
        self._lock = threading.Lock()
        self._ahead = threading.Condition(self._lock)
        self.last_mode = VGM_MODE_ALL
        self._last_playlist = None
        self._active = False
        self._mode = None
        self._generation = 0
        self._kind = None
        self._track = None
        self._starting = False
        self._sid_mark = 0
        self._mix_last = None
        self._sources = {}
        self._vgm_in_session = False
        self._vgm_state = VgmPickState()
        self._set_ids = {}
        self._menu_kinds = None
        self._menu_jingles = False
        self._menu_favorites = False
        self._menu_queue = deque()
        self._menu_batch_size = 0
        self._menu_last = None
        self._menu_refilling = False
        self._menu_refill_event = threading.Event()
        self._menu_refill_event.set()
        self._prefetched = None
        self._prefetching = False

    @property
    def active(self):
        """Return whether a coordinated playback is started or plays (also between two items)."""

        return self._active

    def available_kinds(self):
        """Return the playable music formats in VGM, SID, SPC order."""

        kinds = []
        if (getattr(self._settings, "mame_exe", "")
                or getattr(self._settings, "vgmplay_exe", "")
                or self._vgm_addon()):
            kinds.append(KIND_VGM)
        if (self.sid_playable()
                and random_sid_batch(self._settings.settings_folder, limit=1)):
            kinds.append(KIND_SID)
        if self.spc_playable():
            kinds.append(KIND_SPC)
        return tuple(kinds)

    def start(self, mode):
        """Start the random playback in ``mode``; ``False`` when something plays already.

        A VGM mode starts Core's playback unless the GME add-on plays the
        VGMs. Every other start returns at once and picks in a thread; a
        failure is reported by a notification.
        """

        if self._busy():
            return False
        in_session = self._vgm_addon()
        if mode in VGM_MODES and not in_session:
            return self._start_vgm(mode)
        if mode not in VGM_MODES + SID_MODES + SPC_MODES + MIX_MODES:
            return False
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._active = True
            self._mode = mode
            self._clear_playlist_locked()
            self._menu_jingles = False
            self._menu_favorites = False
            self._kind = None if mode in MIX_MODES else KIND_SESSION
            self._track = None
            self._starting = False
            self._sid_mark = self._services.music_session.stop_count
            self._mix_last = None
            self._sources = {}
            self._vgm_in_session = in_session
            self._vgm_state = VgmPickState()
            self._set_ids = {}
        self.last_mode = mode
        self._show_info(tr(S.VGM_RANDOM_STARTING))
        self._spawn(self._begin, generation)
        return True

    def start_playlist(self, kinds, include_jingles=False, favorites_only=False):
        """Start a shuffled batch of random titles from the selected formats."""

        selected = tuple(dict.fromkeys(kinds))
        if (not selected or any(kind not in MIX_KINDS for kind in selected)
                or not set(selected).issubset(self.available_kinds()) or self._busy()):
            return False
        in_session = self._vgm_addon()
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._active = True
            self._mode = MIX_MODE_ALL
            self._clear_playlist_locked()
            self._menu_kinds = selected
            self._menu_jingles = bool(include_jingles)
            self._menu_favorites = bool(favorites_only)
            self._kind = None
            self._track = None
            self._starting = False
            self._sid_mark = self._services.music_session.stop_count
            self._mix_last = None
            self._sources = {}
            self._vgm_in_session = in_session
            self._vgm_state = VgmPickState()
            self._set_ids = {}
        self.last_mode = MIX_MODE_FAVORITES if favorites_only else MIX_MODE_ALL
        self._last_playlist = (selected, bool(include_jingles), bool(favorites_only))
        self._show_info(tr(S.VGM_RANDOM_STARTING))
        self._spawn(self._begin_playlist, generation)
        return True

    def start_again(self):
        """Start the last main-menu playlist again; without one every playable format.

        A format of the last playlist that cannot play any more is left out;
        when none is left every playable format plays. Without a last playlist
        jingles and the favourites restriction are off, as in the dialog.
        Returns ``False`` when something plays already or nothing can play.
        """

        if self._busy():
            return False
        available = self.available_kinds()
        if self._last_playlist is None:
            kinds, include_jingles, favorites_only = available, False, False
        else:
            kinds, include_jingles, favorites_only = self._last_playlist
            kinds = tuple(kind for kind in kinds if kind in available) or available
        if not kinds:
            return False
        return self.start_playlist(
            kinds, include_jingles=include_jingles, favorites_only=favorites_only)

    def stop(self):
        """Stop a coordinated playback; never waits (Kodi callbacks)."""

        with self._lock:
            self._active = False
            self._generation += 1
            self._kind = None
            self._clear_playlist_locked()
        sid = self._services.music_session
        if sid.active:
            sid.stop()
        emulation = self._services.emulation
        if emulation.playvgm or emulation.playrandomvgm:
            emulation.stop_vgm(timeout=0)
        self._hide_info()

    def next(self):
        """End the item that plays; the playback goes on with the next one."""

        kind = self._kind
        if not self._active:
            return
        if kind == KIND_VGM:
            self._services.emulation.send_vgmaction(b'exit')
        elif kind == KIND_SESSION:
            self._services.music_session.next()

    def toggle_favorite(self):
        """Save the playing item as favourite, or remove it; show the result.

        Returns ``False`` when no coordinated playback is active (the caller
        asks Core's VGM playback instead). Runs on the window and on the
        monitor thread.
        """

        if not self._active:
            return False
        try:
            if self._kind == KIND_VGM:
                self._toggle_vgm_favorite(self._track)
            elif self._kind == KIND_SESSION:
                self._toggle_session_favorite()
        except (sqlite3.Error, OSError) as error:
            log(f"UMSA gui: favourite could not be changed: {error}", level='error')
            error_notify.notify_error(
                self._services.dialog, S.FAVORITE_FAILED, error=error)
        return True

    def handle_action(self, action):
        """Run a control action of the screensaver; return whether a playback took it."""

        if not self._active:
            return False
        if action == VGM_ACTION_STOP:
            self.stop()
        elif action == VGM_ACTION_NEXT:
            self.next()
        elif action == VGM_ACTION_FAVORITE:
            self.toggle_favorite()
        elif action in (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN):
            self._change_volume(action)
        return True

    def handle_key(self, action_id):
        """Answer a player key of the window: stop, next, volume, favourite.

        The favourite key (fast forward) works for a tune of the session only
        when the command line player plays it: Kodi uses the key itself for
        its own player.
        """

        if action_id in ACTION_STOP:
            self.stop()
        elif action_id in ACTION_PLAY_NEXTITEM:
            self.next()
        elif action_id in ACTION_VOLUME_UP:
            self._change_volume(VGM_ACTION_VOLUME_UP, builtin=False)
        elif action_id in ACTION_VOLUME_DOWN:
            self._change_volume(VGM_ACTION_VOLUME_DOWN, builtin=False)
        elif action_id in ACTION_PLAYER_FORWARD and (
                self._kind == KIND_VGM or self._services.music_session.process_active):
            self.toggle_favorite()

    def on_vgm_stopped(self):
        """Hook for the end of a VGM playback: go on with a mix, else clear the info.

        Chained in front of the music info reset as the ``vgm_stopped_callback``
        of Core. It runs in the VGM worker thread, once per playback.
        """

        self._hide_info()
        with self._lock:
            if self._starting or not self._active or self._kind != KIND_VGM:
                return
            generation = self._generation
            self._kind = None
        if self._services.emulation.vgm_stop_requested:
            self._end(generation)
        else:
            self._spawn(self._advance, generation)

    # -- starting ---------------------------------------------------------

    def _busy(self):
        """Return whether any VGM or SID playback runs or a coordinated one is active."""

        emulation = self._services.emulation
        return bool(emulation.playvgm or emulation.playrandomvgm or self._active
                    or self._services.music_session.active)

    def _start_vgm(self, mode):
        """Start Core's random VGM playback in ``mode``."""

        self._show_info(tr(S.VGM_RANDOM_STARTING))
        # the busy check is no lock: Emulation refuses a start that lost the
        # race (or while a stopped playback still ends); take the info back then
        if self._services.emulation.play_random_vgm(
                None, self._settings.settings_folder, mode=mode):
            self.last_mode = mode
            return True
        self._hide_info()
        return False

    def _begin(self, generation):
        """Thread: start the first item of the playback of ``generation``."""

        try:
            mode = self._mode
            if mode in MIX_MODES:
                self._advance(generation)
                return
            source = self._source_of(_mode_kind(mode), mode)
            started = self._services.music_session.start_random(
                source, self._settings.vgm_max_duration, self._show_info,
                lambda: self._sid_ended(generation))
            if not started and self._current(generation):
                self._fail(generation)
        except Exception as error:  # noqa: BLE001 - a picking thread must end quietly, logged
            log(f"UMSA gui: random music failed: {error}", level='error')
            self._fail(generation)

    def _begin_playlist(self, generation):
        """Thread: fill and start the shuffled playlist of the main menu."""

        try:
            self._schedule_playlist_refill(generation, background=False, vgm_limit=1)
            if self._current(generation):
                self._advance(generation)
        except Exception as error:  # noqa: BLE001 - picker thread reports failure
            log(f"UMSA gui: random music playlist failed: {error}", level='error')
            self._fail(generation)

    def _source_of(self, kind, mode, favorites=None, skip_short=None):
        """Return the :class:`RandomTuneSource` of ``kind`` for ``mode``, made on first use."""

        with self._lock:
            source = self._sources.get(kind)
            if source is None:
                if favorites is None:
                    favorites = mode in FAVORITE_MODES
                if skip_short is None:
                    skip_short = mode in (SID_MODE_SKIP_SHORT, SPC_MODE_SKIP_SHORT)
                if kind == KIND_VGM:
                    if mode in VGM_MODES:
                        vgm_mode = mode
                    elif favorites:
                        vgm_mode = VGM_MODE_FAVORITES
                    else:
                        vgm_mode = VGM_MODE_SKIP_SHORT if skip_short else VGM_MODE_ALL
                    source = self._make_vgm_source(vgm_mode)
                else:
                    source = self._make_tune_source(kind, favorites, skip_short)
                self._sources[kind] = source
            return source

    def _make_tune_source(self, kind, favorites, skip_short):
        """Return the :class:`RandomTuneSource` of SIDs or SPC tracks (pool or favourites)."""

        settings = self._settings
        services = self._services
        if kind == KIND_SPC:
            def open_file(row):
                return load_random_spc(
                    row, settings, services.archive_cache, services.abort_wait,
                    skip_short=skip_short)

            def favorite_rows():
                return favorite_spc_candidates(settings.settings_folder, FAVORITE_ROWS)

            choose_tune = spc_member_tune
        else:
            def open_file(row):
                return load_random_sid(
                    row, settings.artwork_source_roots(), services.archive_cache,
                    settings.settings_folder)

            favorite_rows = self._sid_favorite_candidates
            choose_tune = None
        if favorites:
            if self._menu_kinds is not None:
                if choose_tune is not None and skip_short:
                    choose = choose_tune

                    def choose_non_jingle(collection, row):
                        tune = choose(collection, row)
                        if (tune and 0 < collection.length_of(tune) < SHORT_VGM_SECONDS):
                            return None
                        return tune

                    choose_tune = choose_non_jingle

                def shuffled_favorites():
                    rows = favorite_rows()
                    random.shuffle(rows)
                    return rows

                return RandomTuneSource(
                    shuffled_favorites, open_file, skip_short=skip_short,
                    choose_tune=choose_tune)
            return RandomTuneSource(favorite_rows, open_file, reload=True, choose_tune=choose_tune)
        return RandomTuneSource(
            lambda: self._pool_candidates(kind), open_file, skip_short=skip_short)

    def _make_vgm_source(self, mode):
        """Return the :class:`RandomTuneSource` of a VGM ``mode`` for the session.

        Every pick asks Core's helper for one candidate set, so a favourite
        removed meanwhile is not played; the track comes from the mode.
        """

        db_path = self._settings.settings_folder
        services = self._services
        max_seconds = self._settings.vgm_max_duration
        state = VgmPickState()

        def candidates():
            candidate = pick_vgm_candidate(db_path, mode, state)
            return [] if candidate is None else [(candidate, None)]

        def open_file(row):
            archive = services.emulation.find_roms(VGMPLAY_LIST, row['name'])
            if archive is None:
                raise LookupError(f"{row['name']}.zip")
            with ZipFile(archive) as zipped:
                members = zipped.namelist()
            number = choose_vgm_track(archive, members, mode, row)
            if number is None:
                raise LookupError(f"no usable track in {archive!r}")
            return load_random_vgm(
                row, services.emulation, services.archive_cache, max_seconds,
                member=members[number - 1])

        def choose_tune(collection, row):
            # only the member chosen in open_file was extracted
            number = next((tune for tune, url in enumerate(collection.urls, start=1) if url), None)
            try:
                if (number is not None and mode == VGM_MODE_FAVORITES
                        and self._menu_kinds is not None and not self._menu_jingles
                        and is_short_vgm(collection.archive, collection.members[number - 1])):
                    return None
                return number
            except (BadZipFile, OSError) as error:
                log(f"UMSA gui: random VGM {collection.set_name}.zip unreadable: {error}",
                    level='warning')
                return None

        return RandomTuneSource(candidates, open_file, choose_tune=choose_tune)

    def _pool_candidates(self, kind):
        """Return a batch of ``(row, None)`` of the SIDs or SPC sets the default filter lets through."""

        if kind not in self._set_ids:
            self._set_ids[kind] = self._filtered_set_ids(kind)
        batch = random_spc_batch if kind == KIND_SPC else random_sid_batch
        rows = batch(self._settings.settings_folder, BATCH_SIZE, self._set_ids[kind] or None)
        if kind == KIND_SPC:
            rows = sets_with_archive(rows, self._settings.spcsets_dir)
        return [(row, None) for row in rows]

    def _filtered_set_ids(self, kind):
        """Return the set ids of ``kind`` the filter allows, empty when it is off or leaves none.

        An empty result means no restriction: the pool falls back to every set.
        """

        ggdb = self._services.ggdb
        if ggdb is None:
            return set()
        gamelist = ggdb.gamelist
        if not (gamelist.use_filter and gamelist.filter_where):
            return set()
        set_ids = spc_set_ids if kind == KIND_SPC else sid_set_ids
        ids = set_ids(
            self._settings.settings_folder, gamelist.filter_join,
            gamelist.filter_where, gamelist.filter_where_params)
        if not ids:
            log(f"UMSA gui: random {kind}: the filter leaves none, using all", level='info')
        return ids

    def _sid_favorite_candidates(self):
        """Return ``(row, tune)`` of every favourite SID tune whose file is still known."""

        db_path = self._settings.settings_folder
        favorites = load_sid_favorites(db_path)
        if not favorites:
            return []
        rows = random_sid_batch(db_path, FAVORITE_ROWS, {fav['set_id'] for fav in favorites})
        by_key = {(row['set_id'], relative_sid_path(row)): row for row in rows}
        return [(by_key[(fav['set_id'], fav['sid_path'])], fav['tune'])
                for fav in favorites if (fav['set_id'], fav['sid_path']) in by_key]

    # -- the mix ----------------------------------------------------------

    def _advance(self, generation):
        """Thread: play the next item of a mix; give up after ``MAX_FAILURES`` in a row."""

        if self._menu_kinds is not None:
            self._advance_playlist(generation)
            return
        failures = 0
        while True:
            with self._lock:
                if generation != self._generation or not self._active:
                    return
                previous = self._mix_last
                kind = self._next_mix_kind(previous)
                self._mix_last = kind
            if self._stopped_meanwhile(previous):
                self._end(generation)
                return
            try:
                started = self._play_kind(generation, kind)
            except Exception as error:  # noqa: BLE001 - one unusable item must not end the mix
                log(f"UMSA gui: random {kind} failed: {error}", level='warning')
                started = False
            if started:
                return
            failures += 1
            if failures >= MAX_FAILURES:
                self._fail(generation)
                return

    def _schedule_playlist_refill(self, generation, background=True, vgm_limit=BATCH_SIZE):
        """Refill a playlist batch once; the initial batch runs in the caller.

        ``vgm_limit`` caps the titles of a MAME VGM format, whose candidates
        cost a read of the zip directory each.
        """

        with self._lock:
            if (generation != self._generation or not self._active
                    or self._menu_kinds is None or self._menu_refilling):
                return False
            self._menu_refilling = True
            self._menu_refill_event.clear()
        try:
            if background:
                self._spawn(self._fill_playlist_queue, generation, vgm_limit)
            else:
                self._fill_playlist_queue(generation, vgm_limit)
        except Exception as error:  # noqa: BLE001 - picker startup must be reported
            log(f"UMSA gui: random music refill could not start: {error}", level='error')
            with self._lock:
                if generation == self._generation:
                    self._menu_refilling = False
                    self._menu_refill_event.set()
            self._fail(generation)
            return False
        return True

    def _fill_playlist_queue(self, generation, vgm_limit=BATCH_SIZE):
        """Append a shuffled batch of title candidates per selected format.

        Reads the database only: SID and SPC candidates are ``(row, tune)``
        pairs and a GME VGM candidate a row, each opened at its turn. A MAME
        VGM title is picked now (the zip directory is read, nothing is extracted).
        """

        try:
            with self._lock:
                if generation != self._generation or not self._active:
                    return
                kinds = self._menu_kinds
            if kinds is None:
                return
            batch = []
            for kind in kinds:
                if not self._current(generation):
                    return
                if kind == KIND_VGM and not self._vgm_in_session:
                    batch.extend(self._pick_vgm_titles(generation, vgm_limit))
                    continue
                source = self._playlist_source(kind)
                batch.extend((kind, candidate) for candidate in source.take_candidates(BATCH_SIZE))
            random.shuffle(batch)
            appended = False
            with self._lock:
                if generation == self._generation and self._active:
                    appended = bool(batch)
                    tail = self._menu_queue[-1] if self._menu_queue else self._menu_last
                    if len(batch) > 1 and tail is not None and _entry_key(batch[0]) == _entry_key(tail):
                        batch.append(batch.pop(0))
                    self._menu_queue.extend(batch)
                    self._menu_batch_size = len(batch)
                playing = self._kind is not None
            # the queue was empty when the title that plays started: prepare now
            if appended and playing:
                self._prefetch_next(generation)
        except Exception as error:  # noqa: BLE001 - a picker thread must report failure
            log(f"UMSA gui: random music refill failed: {error}", level='error')
            self._fail(generation)
        finally:
            with self._lock:
                if generation == self._generation:
                    self._menu_refilling = False
                    self._menu_refill_event.set()

    def _pick_vgm_titles(self, generation, limit):
        """Return up to ``limit`` queue entries of MAME VGM tracks, ``[]`` when stopped meanwhile."""

        titles = []
        failures = 0
        while len(titles) < limit and failures < MAX_FAILURES:
            if not self._current(generation):
                return []
            pick = self._pick_vgm()
            if pick is None:
                failures += 1
                continue
            titles.append((KIND_VGM, pick))
            failures = 0
        return titles

    def _pop_queue(self, generation):
        """Take the head of the queue and start a refill when it runs low.

        Returns ``None`` when the queue is empty.
        """

        with self._lock:
            entry = self._menu_queue.popleft() if self._menu_queue else None
            if entry is not None:
                self._menu_last = entry
            # a small pool refills late, so the queue never holds it many times over
            threshold = min(PLAYLIST_REFILL_THRESHOLD * len(self._menu_kinds or ()),
                            self._menu_batch_size // 2)
            refill = len(self._menu_queue) <= threshold and not self._menu_refilling
        if refill:
            self._schedule_playlist_refill(generation)
        return entry

    def _playlist_source(self, kind):
        """Return the source of ``kind`` for the main-menu playlist."""

        return self._source_of(
            kind, MIX_MODE_ALL, favorites=self._menu_favorites,
            skip_short=not self._menu_jingles)

    def _prepare_entry(self, kind, item):
        """Open a queue entry and return what the start needs; ``None`` when it is unusable.

        A MAME VGM entry is ready as queued; any other kind is opened through
        its source (a file read, an unpack, a copy): call it without a lock.
        """

        if kind == KIND_VGM and not self._vgm_in_session:
            return item
        source = self._playlist_source(kind)
        row, tune = item
        prepared = source.prepare_pick(row, tune)
        if prepared is None:
            source.note_failure()
        return prepared

    def _prefetch_next(self, generation):
        """Prepare the next queue entry in a thread while the current title plays."""

        with self._lock:
            ahead = int(self._prefetching or self._prefetched is not None)
            if (generation != self._generation or not self._active
                    or ahead >= PREFETCH_DEPTH or not self._menu_queue):
                return
            self._prefetching = True
        self._spawn(self._prefetch_entry, generation)

    def _prefetch_entry(self, generation):
        """Thread: take the head of the queue, prepare it and keep it for the next start.

        A stop or a new playback in the meantime drops the result. A title that
        cannot be prepared counts as a failure and is left out.
        """

        prepared = None
        try:
            entry = self._pop_queue(generation) if self._current(generation) else None
            if entry is not None:
                kind, item = entry
                try:
                    prepared = (kind, self._prepare_entry(kind, item))
                except Exception as error:  # noqa: BLE001 - one unusable title must not end playback
                    log(f"UMSA gui: random {kind} prefetch failed: {error}", level='warning')
                    if kind in self._sources:
                        self._sources[kind].note_failure()
        finally:
            with self._ahead:
                if generation == self._generation and self._active:
                    if prepared is not None and prepared[1] is not None:
                        self._prefetched = prepared
                    self._prefetching = False
                    self._ahead.notify_all()

    def _take_prefetched(self, generation):
        """Return ``(kind, prepared)`` of the title prepared ahead, ``None`` when there is none.

        Waits for a preparation that is still running (at most
        ``PREFETCH_WAIT_SECONDS``); a stop or a new playback ends the wait.
        """

        deadline = time.monotonic() + PREFETCH_WAIT_SECONDS
        with self._ahead:
            while (self._prefetching and generation == self._generation and self._active
                   and time.monotonic() < deadline):
                self._ahead.wait(PREFETCH_POLL_SECONDS)
            if generation != self._generation:
                return None
            prefetched, self._prefetched = self._prefetched, None
            return prefetched

    def _advance_playlist(self, generation):
        """Start the next shuffled title, then prepare the one after it while it plays."""

        failures = 0
        while self._current(generation):
            entry = self._take_prefetched(generation)
            if entry is None:
                queued = self._pop_queue(generation)
                if queued is None:
                    if self._menu_refill_event.wait(0.1):
                        with self._lock:
                            exhausted = (
                                generation == self._generation and self._active
                                and not self._menu_queue and not self._menu_refilling
                                and not self._prefetching)
                        if exhausted:
                            self._fail(generation)
                            return
                    continue
            else:
                queued = None
            kind = entry[0] if entry is not None else queued[0]
            try:
                prepared = entry[1] if entry is not None else self._prepare_entry(*queued)
                if prepared is None:
                    started = False
                elif kind == KIND_VGM and not self._vgm_in_session:
                    started = self._play_vgm(generation, prepared)
                else:
                    started = self._play_in_session(
                        generation, self._playlist_source(kind), prepared)
            except Exception as error:  # noqa: BLE001 - one unusable title must not end playback
                log(f"UMSA gui: random {kind} failed: {error}", level='warning')
                if kind in self._sources:
                    self._sources[kind].note_failure()
                started = False
            if started:
                self._prefetch_next(generation)
                return
            failures += 1
            if failures >= MAX_FAILURES:
                self._fail(generation)
                return

    def _next_mix_kind(self, previous):
        """Return the kind of the next item: the kinds that can play now take turns.

        The first item is a random one of them; a kind that cannot play any
        more (a player removed meanwhile) is left out of the turn.
        """

        kinds = [KIND_VGM]
        if self.sid_playable():
            kinds.append(KIND_SID)
        if self.spc_playable():
            kinds.append(KIND_SPC)
        if previous is None:
            return random.choice(tuple(kinds))
        later = [kind for kind in kinds if MIX_KINDS.index(kind) > MIX_KINDS.index(previous)]
        return (later or kinds)[0]

    def _play_kind(self, generation, kind):
        """Start one item of ``kind`` of the mix; return whether it started."""

        if kind == KIND_VGM and not self._vgm_in_session:
            return self._play_vgm(generation)
        return self._play_in_session(generation, self._source_of(kind, self._mode))

    def _stopped_meanwhile(self, previous):
        """Return whether somebody stopped the music while the mix was between two items.

        A stop request of Core counts only when the item before was a MAME VGM.
        """

        if self._services.music_session.stop_count != self._sid_mark:
            return True
        return (previous == KIND_VGM and not self._vgm_in_session
                and self._services.emulation.vgm_stop_requested)

    def _play_in_session(self, generation, source, pick=None):
        """Start one tune of the mix that ``source`` picks in the session; return whether it started."""

        if pick is None:
            pick = source.next_pick()
        if pick is None:
            return False
        with self._lock:
            if generation != self._generation:
                return True
            self._kind = KIND_SESSION
            self._track = None
        try:
            self._services.music_session.start(
                pick.collection, pick.tune, self._settings.vgm_max_duration, self._show_info,
                lambda: self._mix_session_ended(generation), single=True)
        except Exception as error:  # noqa: BLE001 - one unusable pick must not end the mix
            log(f"UMSA gui: random {pick.collection.kind} {pick.collection.log_name} "
                f"failed: {error}", level='warning')
            source.note_failure()
            with self._lock:
                self._kind = None
            return False
        source.note_success()
        return True

    def _play_vgm(self, generation, track=None):
        """Start one VGM track of the mix; return whether it started."""

        if track is None:
            track = self._pick_vgm()
        if track is None:
            return False
        vgm, title, plan, current = track
        with self._lock:
            if generation != self._generation:
                return True
            self._kind = KIND_VGM
            self._track = current
            self._starting = True
        try:
            started = self._start_vgm_track(generation, vgm, title, plan)
        finally:
            self._starting = False
        if not started:
            with self._lock:
                self._kind = None
        return bool(started)

    def _start_vgm_track(self, generation, vgm, title, plan):
        """Start the track, trying again while Core still ends the previous worker."""

        emulation = self._services.emulation
        for attempt in range(VGM_START_TRIES):
            if emulation.play_vgm(vgm, info=title, plan=plan):
                return True
            if attempt + 1 < VGM_START_TRIES:
                time.sleep(VGM_RETRY_SECONDS)
                if not self._current(generation):
                    return False
        return False

    def _pick_vgm(self):
        """Return ``(vgm, title, plan, track info)`` of the next VGM track, ``None`` when unusable."""

        db_path = self._settings.settings_folder
        if self._menu_kinds is not None:
            if self._menu_favorites:
                mode = VGM_MODE_FAVORITES
            else:
                mode = VGM_MODE_ALL if self._menu_jingles else VGM_MODE_SKIP_SHORT
        else:
            mode = VGM_MODE_FAVORITES if self._mode == MIX_MODE_FAVORITES else VGM_MODE_ALL
        candidate = pick_vgm_candidate(db_path, mode, self._vgm_state)
        if candidate is None:
            return None
        archive = self._services.emulation.find_roms(VGMPLAY_LIST, candidate['name'])
        if archive is None:
            log(f"UMSA gui: random VGM {candidate['name']}.zip not found", level='warning')
            return None
        try:
            with ZipFile(archive) as zipped:
                members = zipped.namelist()
        except (BadZipFile, OSError) as error:
            log(f"UMSA gui: random VGM {candidate['name']}.zip unreadable: {error}",
                level='warning')
            return None
        number = choose_vgm_track(archive, members, mode, candidate)
        if number is None:
            return None
        member = members[number - 1]
        if (mode == VGM_MODE_FAVORITES and self._menu_kinds is not None
                and not self._menu_jingles):
            try:
                if is_short_vgm(archive, member):
                    return None
            except (BadZipFile, OSError) as error:
                log(f"UMSA gui: random VGM {candidate['name']}.zip unreadable: {error}",
                    level='warning')
                return None
        header = parse_vgm_header(archive, member, logger=log)
        plan = calculate_playback_plan(header, max_seconds=self._settings.vgm_max_duration)
        title = format_vgm_title(member, candidate['gamename'])
        info = {'set_id': candidate['id'], 'member': member, 'title': title}
        return f"{candidate['name']}:{number:03d}", title, plan, info

    def _mix_session_ended(self, generation):
        """End of a tune of a mix in the session (ticker thread or stop): go on or end the mix."""

        self._hide_info()
        sid = self._services.music_session
        with self._lock:
            if generation != self._generation or not self._active:
                return
            self._kind = None
        if sid.ended_naturally:
            self._spawn(self._advance, generation)
        else:
            self._end(generation)

    # -- the end ----------------------------------------------------------

    def _current(self, generation):
        """Return whether ``generation`` is still the running playback."""

        with self._lock:
            return generation == self._generation and self._active

    def _sid_ended(self, generation):
        """End of a pure session playback (ticker thread or stop): clear the info.

        A source that gave up gets its notification from a thread of its own,
        never from the ticker.
        """

        self._hide_info()
        with self._lock:
            if generation != self._generation or not self._active:
                return
            self._active = False
            self._kind = None
            self._clear_playlist_locked()
        if self._gave_up():
            self._spawn(self._notify_nothing)

    def _end(self, generation):
        """Finish the playback of ``generation`` without a notification."""

        with self._lock:
            if generation != self._generation:
                return
            self._active = False
            self._kind = None
            self._clear_playlist_locked()
        self._hide_info()

    def _fail(self, generation):
        """Finish the playback of ``generation`` that could not start or go on, and tell the user."""

        with self._lock:
            if generation != self._generation:
                return
            self._active = False
            self._kind = None
            self._clear_playlist_locked()
        self._hide_info()
        self._notify_nothing()

    def _clear_playlist_locked(self):
        """Drop the main-menu queue and the title prepared ahead; the caller holds ``_lock``."""

        self._menu_kinds = None
        self._menu_queue.clear()
        self._menu_batch_size = 0
        self._menu_last = None
        self._menu_refilling = False
        self._menu_refill_event.set()
        self._prefetched = None
        self._prefetching = False
        self._ahead.notify_all()

    def _gave_up(self):
        """Return whether a source of the playback gave up after too many unusable files."""

        return any(source.failed for source in self._sources.values())

    def _notify_nothing(self):
        """Tell the user that nothing could be played (or that there are no favourites)."""

        dialog = self._services.dialog
        if (self._mode == MIX_MODE_ALL and self._menu_favorites
                and not self._gave_up()):
            dialog.notification(
                tr(S.VGM_FAVORITES), tr(S.RANDOM_FAVORITES_NONE),
                xbmcgui.NOTIFICATION_INFO, 3000, False)
            return
        if self._mode in FAVORITE_MODES and not self._gave_up():
            heading, message = _NO_FAVORITES.get(
                self._mode, (S.SID_FAVORITES, S.RANDOM_FAVORITES_NONE))
            dialog.notification(
                tr(heading), tr(message), xbmcgui.NOTIFICATION_INFO, 3000, False)
            return
        error_notify.notify_error(dialog, S.VGM_FAILED, reason_id=S.REASON_NOTHING_FOUND)

    # -- keys and favourites ----------------------------------------------

    def _change_volume(self, action, builtin=True):
        """Change the volume of a VGM track; a tune of the session follows Kodi's volume (``builtin``)."""

        if self._kind == KIND_VGM:
            self._services.emulation.send_vgmaction(action.encode())
        elif self._kind == KIND_SESSION and builtin:
            xbmc.executebuiltin(
                'Action(VolumeUp)' if action == VGM_ACTION_VOLUME_UP else 'Action(VolumeDown)')

    def _toggle_session_favorite(self):
        """Save the tune of the session that plays as favourite, or remove it."""

        current = self._services.music_session.current
        if current is None:
            return
        collection, tune = current
        if collection.kind == KIND_VGM:
            self._toggle_vgm_favorite({
                'set_id': collection.set_id, 'member': collection.members[tune - 1],
                'title': collection.title_of(tune)})
        elif collection.kind == KIND_SPC:
            self._toggle_spc_favorite(collection, tune)
        else:
            self._toggle_sid_favorite(collection, tune)

    def _toggle_vgm_favorite(self, track):
        """Save the VGM ``track`` (``{'set_id', 'member', 'title'}``), or remove it in a favourites mode."""

        if track is None:
            return
        db_path = self._settings.settings_folder
        if self._mode in (MIX_MODE_FAVORITES, VGM_MODE_FAVORITES):
            remove_vgm_favorite(db_path, track['set_id'], track['member'])
            message = tr(S.VGM_FAVORITE_REMOVED, track['title'])
        elif add_vgm_favorite(db_path, track['set_id'], track['member']):
            message = tr(S.VGM_FAVORITE_ADDED, track['title'])
        else:
            message = tr(S.VGM_FAVORITE_EXISTS, track['title'])
        self._services.dialog.notification(
            tr(S.VGM_FAVORITES), message, xbmcgui.NOTIFICATION_INFO, 3000, False)

    def _toggle_sid_favorite(self, sid, tune):
        """Save the SID ``tune`` as favourite, or remove it."""

        added = toggle_sid_favorite(
            self._settings.settings_folder, sid.set_id, sid.sid_path, tune)
        self._notify_favorite(S.SID_FAVORITES, sid.title_of(tune), added)

    def _toggle_spc_favorite(self, spc, tune):
        """Save the SPC track ``tune`` as favourite, or remove it."""

        added = toggle_spc_favorite(
            self._settings.settings_folder, spc.set_id, spc.members[tune - 1])
        self._notify_favorite(S.SPC_FAVORITES, spc.title_of(tune), added)

    def _notify_favorite(self, heading, title, added):
        """Show that ``title`` was added to or removed from the favourites."""

        message = (tr(S.VGM_FAVORITE_ADDED, title) if added
                   else tr(S.VGM_FAVORITE_REMOVED, title))
        self._services.dialog.notification(
            tr(heading), message, xbmcgui.NOTIFICATION_INFO, 3000, False)
