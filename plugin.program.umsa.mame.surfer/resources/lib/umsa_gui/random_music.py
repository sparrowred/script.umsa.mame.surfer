"""Random music of the frontend: VGM, SID and the mix of both.

``RandomMusic`` starts, steers and stops the random modes. The VGM modes
run in Core (``Emulation.play_random_vgm``); the SID and mix modes are
driven from here, one item after the other: a SID through ``MusicSession``
(``sid_playback``), a VGM track of a mix through ``Emulation.play_vgm``.
Picking reads files and databases, so it runs in a thread of its own; a Kodi
callback only starts that thread.
"""

import random
import sqlite3
import threading
import time
from zipfile import BadZipFile, ZipFile

import xbmc
import xbmcgui
from umsa_core import calculate_playback_plan, log, parse_vgm_header
from umsa_core.game_repository import random_sid_batch, random_vgm_batch, sid_set_ids
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.sid_tunes import format_sid_title
from umsa_core.vgm_favorites import (
    add_vgm_favorite,
    load_sid_favorites,
    load_vgm_favorites,
    remove_vgm_favorite,
    toggle_sid_favorite,
)
from umsa_core.vgm_header import format_vgm_title
from umsa_core.vgm_player import (
    MIX_MODE_FAVORITES,
    MIX_MODES,
    SID_MODE_FAVORITES,
    SID_MODE_SKIP_SHORT,
    SID_MODES,
    VGM_MODE_ALL,
    VGM_MODES,
)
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
from .music_session import RandomTuneSource
from .sid_playback import load_random_sid, relative_sid_path
from .strings import tr

BATCH_SIZE = 100
# every SID row of a few favourite sets
FAVORITE_ROWS = 100000
# unusable items in a row after which a mix gives up
MAX_FAILURES = 10
# The worker of the track that just ended may still be running for a moment,
# and Core refuses a start meanwhile.
VGM_START_TRIES = 10
VGM_RETRY_SECONDS = 0.1
KIND_VGM = 'vgm'
KIND_SID = 'sid'
FAVORITE_MODES = (SID_MODE_FAVORITES, MIX_MODE_FAVORITES)


def _spawn_thread(target, *args):
    """Run ``target(*args)`` in a daemon thread."""

    threading.Thread(
        target=target, args=args, name="umsa-random-music", daemon=True).start()


class RandomMusic:
    """The random music playback of the window.

    A coordinated playback (a SID or mix mode) is ``active`` from its start
    until it ends or is stopped; between two items nothing plays but it stays
    active. The pure VGM modes run in Core and are only started from here.
    ``last_mode`` is the mode that was started last (memory only).

    ``show_info(text)`` and ``hide_info()`` publish and clear the music info.
    ``sid_playable()`` says whether a SID player is available. ``spawn(target,
    *args)`` runs picking work in a thread (a test passes a synchronous one).
    """

    def __init__(self, services, settings, show_info, hide_info, sid_playable,
                 spawn=_spawn_thread):
        self._services = services
        self._settings = settings
        self._show_info = show_info
        self._hide_info = hide_info
        self.sid_playable = sid_playable
        self._spawn = spawn
        self._lock = threading.Lock()
        self.last_mode = VGM_MODE_ALL
        self._active = False
        self._mode = None
        self._generation = 0
        self._kind = None
        self._track = None
        self._starting = False
        self._sid_mark = 0
        self._next_kind = KIND_VGM
        self._source = None
        self._vgm_candidates = []
        self._last_vgm = None
        self._set_ids = None

    @property
    def active(self):
        """Return whether a SID or mix playback is started or plays (also between two items)."""

        return self._active

    def start(self, mode):
        """Start the random playback in ``mode``; ``False`` when something plays already.

        The VGM modes start Core's playback. A SID or mix mode returns at
        once and picks in a thread; a failure is reported by a notification.
        """

        if self._busy():
            return False
        if mode in VGM_MODES:
            return self._start_vgm(mode)
        if mode not in SID_MODES and mode not in MIX_MODES:
            return False
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._active = True
            self._mode = mode
            self._kind = None
            self._track = None
            self._starting = False
            self._sid_mark = self._services.music_session.stop_count
            self._next_kind = random.choice((KIND_VGM, KIND_SID))
            self._source = None
            self._vgm_candidates = []
            self._last_vgm = None
            self._set_ids = None
        self.last_mode = mode
        self._show_info(tr(S.VGM_RANDOM_STARTING))
        self._spawn(self._begin, generation)
        return True

    def stop(self):
        """Stop a coordinated playback; never waits (Kodi callbacks)."""

        with self._lock:
            self._active = False
            self._generation += 1
            self._kind = None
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
        elif kind == KIND_SID:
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
                self._toggle_vgm_favorite()
            elif self._kind == KIND_SID:
                self._toggle_sid_favorite()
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

        The favourite key (fast forward) works for a SID only when the
        command line player plays it: Kodi uses the key itself for its own
        player.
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
                self._source = self._make_source(favorites=mode == MIX_MODE_FAVORITES)
                self._advance(generation)
                return
            source = self._make_source(
                favorites=mode == SID_MODE_FAVORITES, skip_short=mode == SID_MODE_SKIP_SHORT)
            self._source = source
            started = self._services.music_session.start_random(
                source, self._settings.vgm_max_duration, self._show_info,
                lambda: self._sid_ended(generation))
            if not started and self._current(generation):
                self._fail(generation)
        except Exception as error:  # noqa: BLE001 - a picking thread must end quietly, logged
            log(f"UMSA gui: random music failed: {error}", level='error')
            self._fail(generation)

    def _make_source(self, favorites, skip_short=False):
        """Return the :class:`RandomTuneSource` of the mode (pool or favourites)."""

        db_path = self._settings.settings_folder
        services = self._services

        def open_file(row):
            return load_random_sid(
                row, self._settings.artwork_source_roots(), services.archive_cache, db_path)

        if favorites:
            return RandomTuneSource(self._favorite_candidates, open_file, reload=True)
        return RandomTuneSource(self._pool_candidates, open_file, skip_short=skip_short)

    def _pool_candidates(self):
        """Return a batch of ``(row, None)`` of the SIDs the default filter lets through."""

        if self._set_ids is None:
            self._set_ids = self._filtered_set_ids()
        rows = random_sid_batch(self._settings.settings_folder, BATCH_SIZE, self._set_ids or None)
        return [(row, None) for row in rows]

    def _filtered_set_ids(self):
        """Return the set ids the filter allows, empty when it is off or leaves no SID.

        An empty result means no restriction: the pool falls back to every set.
        """

        ggdb = self._services.ggdb
        if ggdb is None:
            return set()
        gamelist = ggdb.gamelist
        if not (gamelist.use_filter and gamelist.filter_where):
            return set()
        ids = sid_set_ids(
            self._settings.settings_folder, gamelist.filter_join,
            gamelist.filter_where, gamelist.filter_where_params)
        if not ids:
            log("UMSA gui: random SID: the filter leaves no SID, using all", level='info')
        return ids

    def _favorite_candidates(self):
        """Return ``(row, tune)`` of every favourite tune whose file is still known."""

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

        failures = 0
        while True:
            with self._lock:
                if generation != self._generation or not self._active:
                    return
                kind = self._next_kind
                self._next_kind = KIND_SID if kind == KIND_VGM else KIND_VGM
            if self._stopped_meanwhile(kind):
                self._end(generation)
                return
            try:
                started = (self._play_sid(generation) if kind == KIND_SID
                           else self._play_vgm(generation))
            except Exception as error:  # noqa: BLE001 - one unusable item must not end the mix
                log(f"UMSA gui: random {kind} failed: {error}", level='warning')
                started = False
            if started:
                return
            failures += 1
            if failures >= MAX_FAILURES:
                self._fail(generation)
                return

    def _stopped_meanwhile(self, kind):
        """Return whether somebody stopped the music while the mix was between two items."""

        if self._services.music_session.stop_count != self._sid_mark:
            return True
        return kind == KIND_SID and self._services.emulation.vgm_stop_requested

    def _play_sid(self, generation):
        """Start one SID tune of the mix; return whether it started."""

        source = self._source
        pick = source.next_pick()
        if pick is None:
            return False
        with self._lock:
            if generation != self._generation:
                return True
            self._kind = KIND_SID
            self._track = None
        try:
            self._services.music_session.start(
                pick.collection, pick.tune, self._settings.vgm_max_duration, self._show_info,
                lambda: self._mix_sid_ended(generation), single=True)
        except Exception as error:  # noqa: BLE001 - one unusable pick must not end the mix
            log(f"UMSA gui: random SID {pick.collection.sid_path} failed: {error}", level='warning')
            source.note_failure()
            with self._lock:
                self._kind = None
            return False
        source.note_success()
        return True

    def _play_vgm(self, generation):
        """Start one VGM track of the mix; return whether it started."""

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
        if self._mode == MIX_MODE_FAVORITES:
            favorites = load_vgm_favorites(db_path)
            others = [fav for fav in favorites
                      if (fav['id'], fav['member']) != self._last_vgm]
            pool = others or favorites
            if not pool:
                return None
            candidate = random.choice(pool)
            self._last_vgm = (candidate['id'], candidate['member'])
        else:
            if not self._vgm_candidates:
                self._vgm_candidates = random_vgm_batch(db_path, BATCH_SIZE)
            if not self._vgm_candidates:
                return None
            candidate = self._vgm_candidates.pop()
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
        member = candidate.get('member')
        if member is not None:
            if member not in members:
                return None
        elif members:
            member = random.choice(members)
        else:
            return None
        header = parse_vgm_header(archive, member, logger=log)
        plan = calculate_playback_plan(header, max_seconds=self._settings.vgm_max_duration)
        title = format_vgm_title(member, candidate['gamename'])
        number = members.index(member) + 1
        info = {'set_id': candidate['id'], 'member': member, 'title': title}
        return f"{candidate['name']}:{number:03d}", title, plan, info

    def _mix_sid_ended(self, generation):
        """End of a SID tune of a mix (ticker thread or stop): go on or end the mix."""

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
        """End of a pure SID playback (ticker thread or stop): clear the info.

        A source that gave up gets its notification from a thread of its own,
        never from the ticker.
        """

        self._hide_info()
        with self._lock:
            if generation != self._generation or not self._active:
                return
            self._active = False
            self._kind = None
        source = self._source
        if source is not None and source.failed:
            self._spawn(self._notify_nothing)

    def _end(self, generation):
        """Finish the playback of ``generation`` without a notification."""

        with self._lock:
            if generation != self._generation:
                return
            self._active = False
            self._kind = None
        self._hide_info()

    def _fail(self, generation):
        """Finish the playback of ``generation`` that could not start or go on, and tell the user."""

        with self._lock:
            if generation != self._generation:
                return
            self._active = False
            self._kind = None
        self._hide_info()
        self._notify_nothing()

    def _notify_nothing(self):
        """Tell the user that nothing could be played (or that there are no favourites)."""

        dialog = self._services.dialog
        if self._mode in FAVORITE_MODES and not (self._source and self._source.failed):
            dialog.notification(
                tr(S.SID_FAVORITES), tr(S.RANDOM_FAVORITES_NONE),
                xbmcgui.NOTIFICATION_INFO, 3000, False)
            return
        error_notify.notify_error(dialog, S.VGM_FAILED, reason_id=S.REASON_NOTHING_FOUND)

    # -- keys and favourites ----------------------------------------------

    def _change_volume(self, action, builtin=True):
        """Change the volume of a VGM track; a SID follows Kodi's volume (``builtin``)."""

        if self._kind == KIND_VGM:
            self._services.emulation.send_vgmaction(action.encode())
        elif self._kind == KIND_SID and builtin:
            xbmc.executebuiltin(
                'Action(VolumeUp)' if action == VGM_ACTION_VOLUME_UP else 'Action(VolumeDown)')

    def _toggle_vgm_favorite(self):
        """Save the VGM track of the mix, or remove it in the favourites mix."""

        track = self._track
        if track is None:
            return
        db_path = self._settings.settings_folder
        if self._mode == MIX_MODE_FAVORITES:
            remove_vgm_favorite(db_path, track['set_id'], track['member'])
            message = tr(S.VGM_FAVORITE_REMOVED, track['title'])
        elif add_vgm_favorite(db_path, track['set_id'], track['member']):
            message = tr(S.VGM_FAVORITE_ADDED, track['title'])
        else:
            message = tr(S.VGM_FAVORITE_EXISTS, track['title'])
        self._services.dialog.notification(
            tr(S.VGM_FAVORITES), message, xbmcgui.NOTIFICATION_INFO, 3000, False)

    def _toggle_sid_favorite(self):
        """Save the playing SID tune as favourite, or remove it."""

        current = self._services.music_session.current
        if current is None:
            return
        sid, tune = current
        added = toggle_sid_favorite(
            self._settings.settings_folder, sid.set_id, sid.sid_path, tune)
        title = format_sid_title(sid.name, tune, sid.songs, sid.gamename)
        message = (tr(S.VGM_FAVORITE_ADDED, title) if added
                   else tr(S.VGM_FAVORITE_REMOVED, title))
        self._services.dialog.notification(
            tr(S.SID_FAVORITES), message, xbmcgui.NOTIFICATION_INFO, 3000, False)
