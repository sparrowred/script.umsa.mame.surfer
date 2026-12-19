"""The shuffled random music playlist of the main menu (VGM, SID, SPC).

``MusicPlaylist`` queues 100 title candidates per selected format as database
rows only; a title is opened (an SPC member copied, a VGM track extracted) when
it is its turn, and the next one is prepared in a thread of its own while the
current one plays (``PREFETCH_DEPTH`` = 1). A SID or SPC track (and a VGM track
with the GME add-on as backend) plays through ``MusicSession``, a MAME VGM
through the VGM playback. Picking reads files and databases, so it runs in a
thread of its own; a caller on a Kodi callback only starts that thread.
"""

import random
import sqlite3
import threading
import time
from collections import deque
from zipfile import BadZipFile, ZipFile

from umsa_core import calculate_playback_plan, parse_vgm_header
from umsa_core.game_repository import (
    random_sid_batch,
    random_spc_batch,
    sid_set_ids,
    spc_set_ids,
)
from umsa_core.logging import log
from umsa_core.music.favorites import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_REMOVED,
    toggle_favorite,
)
from umsa_core.music.sid import load_random_sid, relative_sid_path
from umsa_core.music.sources import RandomTuneSource
from umsa_core.music.spc import (
    favorite_spc_candidates,
    load_random_spc,
    sets_with_archive,
    spc_member_tune,
)
from umsa_core.music.vgm_zip import load_random_vgm
from umsa_core.vgm_favorites import load_sid_favorites
from umsa_core.vgm_header import SHORT_VGM_SECONDS, format_vgm_title, is_short_vgm
from umsa_core.vgm_random import (
    VGM_MODE_ALL,
    VGM_MODE_FAVORITES,
    VGM_MODE_SKIP_SHORT,
    VgmPickState,
    choose_vgm_track,
    pick_vgm_candidate,
)
from umsa_core.window_properties import (
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_STOP,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

__all__ = (
    'KIND_SESSION',
    'KIND_SID',
    'KIND_SPC',
    'KIND_VGM',
    'NOTICE_FAVORITE_ADDED',
    'NOTICE_FAVORITE_EXISTS',
    'NOTICE_FAVORITE_FAILED',
    'NOTICE_FAVORITE_REMOVED',
    'NOTICE_NOTHING_FOUND',
    'NOTICE_NO_FAVORITES',
    'NOTICE_STARTING',
    'PLAYLIST_KINDS',
    'MusicPlaylist',
)

BATCH_SIZE = 100
# every SID row of a few favourite sets
FAVORITE_ROWS = 100000
# unusable items in a row after which the playlist gives up
MAX_FAILURES = 10
# MAME VGM picks in a row that bring no new track end a refill (a small
# favourite pool gives every track once)
DRY_PICKS = RandomTuneSource.DRY_READS
# The worker of the track that just ended may still be running for a moment,
# and Core refuses a start meanwhile.
VGM_START_TRIES = 10
VGM_RETRY_SECONDS = 0.1
PLAYLIST_REFILL_THRESHOLD = 20
# titles of the playlist prepared (opened) before their turn
PREFETCH_DEPTH = 1
# longest wait of a start for a title that is still being prepared, and the
# interval at which the wait looks for a stop
PREFETCH_WAIT_SECONDS = 10.0
PREFETCH_POLL_SECONDS = 0.5
# the formats of the playlist, in this order
KIND_VGM = 'vgm'
KIND_SID = 'sid'
KIND_SPC = 'spc'
PLAYLIST_KINDS = (KIND_VGM, KIND_SID, KIND_SPC)
# the events of ``notice(event, **data)`` and ``error(reason, error=None)``
NOTICE_STARTING = 'starting'
NOTICE_NO_FAVORITES = 'no_favorites'
NOTICE_NOTHING_FOUND = 'nothing_found'
NOTICE_FAVORITE_FAILED = 'favorite_failed'


# what plays now: a track of Core's MAME playback, or a tune of the session
KIND_SESSION = 'session'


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


def _is_short_member(archive, member):
    """Return whether ``member`` of the zip file ``archive`` is a jingle (see ``is_short_vgm``).

    Raises:
        BadZipFile, OSError: When the zip cannot be opened.
    """

    with ZipFile(archive) as zipped:
        return is_short_vgm(zipped, member)


class MusicPlaylist:
    """The shuffled random music playlist.

    A playlist is ``active`` from its start until it ends or is stopped;
    between two titles nothing plays but it stays active. The settings of
    the last playlist (formats, jingles, favourites only) are what
    :meth:`start_again` repeats.

    It reports through callbacks: ``show_info(text)`` and ``hide_info()``
    publish and clear the music info, ``notice(event, **data)`` tells
    ``NOTICE_STARTING``, ``NOTICE_NO_FAVORITES`` and the ``NOTICE_FAVORITE_*``
    events of ``umsa_core.music.favorites`` (with ``kind``, ``title``,
    ``set_id`` and the favourite key: ``member``, or ``path`` and ``tune`` of
    a SID), ``error(reason, error=None)`` tells ``NOTICE_NOTHING_FOUND`` and
    ``NOTICE_FAVORITE_FAILED``. Callbacks run on the calling thread or on a
    picking thread.
    """

    def __init__(  # noqa: PLR0913 - one parameter per collaborator
            self, settings, vgm, find_vgm_archive, session, archive_cache, wait,
            rar_reader, set_filter, show_info, hide_info, notice, error, sid_playable,
            spc_playable=None, vgm_addon=None, spc_direct_rsn=None, spawn=None):
        """Build the playlist; nothing is read until it starts.

        Args:
            settings: The settings (``settings_folder``, ``vgm_max_duration``,
                ``mame_exe``, ``vgmplay_exe``, ``spcsets_dir`` and
                ``artwork_source_roots()``).
            vgm: The MAME VGM playback (``play_vgm``, ``stop_vgm``,
                ``send_vgmaction``, ``playvgm``, ``vgm_stop_requested``).
            find_vgm_archive: ``find_vgm_archive(name)`` returns the path of
                the VGM zip of a set, ``None`` when it is missing.
            session: ``session()`` returns the ``MusicSession``; read at use
                time because the caller may create it later.
            archive_cache: ``archive_cache()`` returns the current
                ``ArchiveCache``; the caller replaces it on a settings change.
            wait: The abort-aware ``wait(ms)`` of long unpacks.
            rar_reader: The ``RarReader`` of the SPC sets, ``None`` without one.
            set_filter: ``set_filter()`` returns ``(join, where, params)`` of the
                active game filter, ``None`` when no filter applies; a filter
                given to :meth:`start_playlist` takes its place.
            sid_playable: ``sid_playable()`` says whether a SID player exists.
            spc_playable: ``spc_playable()`` says whether an SPC player exists.
            vgm_addon: ``vgm_addon()`` says whether the GME add-on plays the
                VGMs (read once per start).
            spc_direct_rsn: ``spc_direct_rsn()`` says whether an SPC track
                plays straight from its RSN (read per opened title).
            spawn: ``spawn(target, *args)`` runs picking work; default a daemon
                thread (a test passes a synchronous one).
        """

        self._settings = settings
        self._vgm = vgm
        self._find_vgm_archive = find_vgm_archive
        self._session = session
        self._archive_cache = archive_cache
        self._wait = wait
        self._rar_reader = rar_reader
        self._set_filter = set_filter
        self._show_info = show_info
        self._hide_info = hide_info
        self._notice = notice
        self._error = error
        self._spc_direct_rsn = spc_direct_rsn or (lambda: False)
        self.sid_playable = sid_playable
        self.spc_playable = spc_playable or (lambda: False)
        self._vgm_addon = vgm_addon or (lambda: False)
        self._spawn = spawn or _spawn_thread
        self._lock = threading.Lock()
        self._ahead = threading.Condition(self._lock)
        self._last_playlist = None
        self._last_filter = None
        self._start_filter = None
        self._active = False
        self._generation = 0
        # titles in a row that failed to play (MAME broke, a start timeout)
        self._play_failures = 0
        self._kind = None
        self._track = None
        self._starting = False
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
        """Return whether a playlist is started or plays (also between two titles)."""

        return self._active

    @property
    def playing_kind(self):
        """Return ``KIND_VGM`` for a MAME VGM track, ``KIND_SESSION`` for a tune of the session, else ``None``."""

        return self._kind

    def _vgm_playable(self):
        """Return whether a MAME, a VGM player or the GME add-on can play VGMs."""

        return bool(getattr(self._settings, "mame_exe", "")
                    or getattr(self._settings, "vgmplay_exe", "")
                    or self._vgm_addon())

    def any_kind_playable(self):
        """Return whether a player for any format exists, without a database query.

        Cheaper than :meth:`available_kinds`, which also looks for a SID row.
        """

        return bool(self._vgm_playable() or self.sid_playable() or self.spc_playable())

    def available_kinds(self):
        """Return the playable music formats in VGM, SID, SPC order."""

        kinds = []
        if self._vgm_playable():
            kinds.append(KIND_VGM)
        if (self.sid_playable()
                and random_sid_batch(self._settings.settings_folder, limit=1)):
            kinds.append(KIND_SID)
        if self.spc_playable():
            kinds.append(KIND_SPC)
        return tuple(kinds)

    def start_playlist(self, kinds, include_jingles=False, favorites_only=False,
                       set_filter=None):
        """Start a shuffled batch of random titles from the selected formats.

        ``set_filter`` is ``(join, where, params)`` of a game filter that
        limits the SID and SPC pools of this playlist; ``None`` asks the
        ``set_filter()`` callable of the constructor.
        """

        selected = tuple(dict.fromkeys(kinds))
        if (not selected or any(kind not in PLAYLIST_KINDS for kind in selected)
                or not set(selected).issubset(self.available_kinds()) or self.busy()):
            return False
        in_session = self._vgm_addon()
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._play_failures = 0
            self._active = True
            self._clear_playlist_locked()
            self._menu_kinds = selected
            self._menu_jingles = bool(include_jingles)
            self._menu_favorites = bool(favorites_only)
            self._kind = None
            self._track = None
            self._starting = False
            self._sources = {}
            self._vgm_in_session = in_session
            self._vgm_state = VgmPickState()
            self._set_ids = {}
            self._start_filter = set_filter
        self._last_playlist = (selected, bool(include_jingles), bool(favorites_only))
        self._last_filter = set_filter
        self._notice(NOTICE_STARTING)
        self._spawn(self._begin_playlist, generation)
        return True

    def start_again(self):
        """Start the last main-menu playlist again; without one every playable format.

        A format of the last playlist that cannot play any more is left out;
        when none is left every playable format plays. Without a last playlist
        jingles and the favourites restriction are off, as in the dialog. The
        filter given to the last :meth:`start_playlist` applies again.
        Returns ``False`` when something plays already or nothing can play.
        """

        if self.busy():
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
            kinds, include_jingles=include_jingles, favorites_only=favorites_only,
            set_filter=self._last_filter)

    def stop(self):
        """Stop the playlist; never waits (Kodi callbacks)."""

        with self._lock:
            self._active = False
            self._generation += 1
            self._kind = None
            self._clear_playlist_locked()
        sid = self._session()
        if sid.active:
            sid.stop()
        vgm = self._vgm
        if vgm.playvgm:
            vgm.stop_vgm(timeout=0)
        self._hide_info()

    def next(self):
        """End the title that plays; the playlist goes on with the next one."""

        kind = self._kind
        if not self._active:
            return
        if kind == KIND_VGM:
            self._vgm.send_vgmaction(b'exit')
        elif kind == KIND_SESSION:
            self._session().next()

    def toggle_favorite(self):
        """Save the playing title as favourite, or remove it; show the result.

        Returns ``False`` when no playlist is active. Runs on the window and
        on the monitor thread.
        """

        if not self._active:
            return False
        try:
            if self._kind == KIND_VGM:
                self._toggle_vgm_favorite(self._track)
            elif self._kind == KIND_SESSION:
                self._toggle_session_favorite()
        except (sqlite3.Error, OSError) as error:
            log(f"UMSA music: favourite could not be changed: {error}", level='error')
            self._error(NOTICE_FAVORITE_FAILED, error=error)
        return True

    def handle_action(self, action):
        """Run a control action of the screensaver; return whether the playlist took it."""

        if not self._active:
            return False
        if action == VGM_ACTION_STOP:
            self.stop()
        elif action == VGM_ACTION_NEXT:
            self.next()
        elif action == VGM_ACTION_FAVORITE:
            self.toggle_favorite()
        elif action in (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN):
            self.change_volume(action)
        return True

    def on_vgm_stopped(self):
        """Hook for the end of a VGM playback: go on with the playlist, else clear the info.

        Chained in front of the music info reset as the ``vgm_stopped_callback``
        of Core. It runs in the VGM worker thread, once per playback. A failed
        playback counts towards ``MAX_FAILURES``.
        """

        self._hide_info()
        with self._lock:
            if self._starting or not self._active or self._kind != KIND_VGM:
                return
            generation = self._generation
            self._kind = None
        if self._vgm.vgm_stop_requested:
            self._end(generation)
        else:
            self._after_title(generation, self._vgm.last_failed)

    # -- starting ---------------------------------------------------------

    def busy(self):
        """Return whether any VGM or music session runs or the playlist is active."""

        return bool(self._vgm.playvgm or self._active or self._session().active)

    def _begin_playlist(self, generation):
        """Thread: fill and start the shuffled playlist of the main menu."""

        try:
            # picking a MAME VGM track reads a zip directory: start with one title per format
            with self._lock:
                mame_vgm = KIND_VGM in (self._menu_kinds or ()) and not self._vgm_in_session
            limit = 1 if mame_vgm else BATCH_SIZE
            self._schedule_playlist_refill(generation, background=False, limit=limit)
            if self._current(generation):
                self._advance_playlist(generation)
        except Exception as error:  # noqa: BLE001 - picker thread reports failure
            log(f"UMSA music: random music playlist failed: {error}", level='error')
            self._fail(generation)

    def _source_of(self, kind):
        """Return the :class:`RandomTuneSource` of ``kind`` for the playlist, made on first use."""

        with self._lock:
            source = self._sources.get(kind)
            if source is None:
                if kind == KIND_VGM:
                    source = self._make_vgm_source(self._vgm_mode())
                else:
                    source = self._make_tune_source(
                        kind, self._menu_favorites, not self._menu_jingles)
                self._sources[kind] = source
            return source

    def _vgm_mode(self):
        """Return the ``VGM_MODE_*`` the playlist picks VGM tracks with."""

        if self._menu_favorites:
            return VGM_MODE_FAVORITES
        return VGM_MODE_ALL if self._menu_jingles else VGM_MODE_SKIP_SHORT

    def _make_tune_source(self, kind, favorites, skip_short):
        """Return the :class:`RandomTuneSource` of SIDs or SPC tracks (pool or favourites)."""

        settings = self._settings
        if kind == KIND_SPC:
            def open_file(row):
                return load_random_spc(
                    row, settings, self._archive_cache(), self._wait, skip_short=skip_short,
                    direct_rsn=self._spc_direct_rsn(), reader=self._rar_reader)

            def favorite_rows():
                return favorite_spc_candidates(settings.settings_folder, FAVORITE_ROWS)

            choose_tune = spc_member_tune
        else:
            def open_file(row):
                return load_random_sid(
                    row, settings.artwork_source_roots(), self._archive_cache(),
                    settings.settings_folder)

            favorite_rows = self._sid_favorite_candidates
            choose_tune = None
        if favorites:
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
        return RandomTuneSource(
            lambda: self._pool_candidates(kind), open_file, skip_short=skip_short)

    def _has_vgm_archive(self, row):
        return self._find_vgm_archive(row['name']) is not None

    def _make_vgm_source(self, mode):
        """Return the :class:`RandomTuneSource` of a VGM ``mode`` for the session.

        Every pick asks Core's helper for one candidate set, so a favourite
        removed meanwhile is not played; the track comes from the mode.
        """

        db_path = self._settings.settings_folder
        max_seconds = self._settings.vgm_max_duration
        state = VgmPickState()

        def candidates():
            candidate = pick_vgm_candidate(db_path, mode, state, self._has_vgm_archive)
            return [] if candidate is None else [(candidate, None)]

        def open_file(row):
            archive = self._find_vgm_archive(row['name'])
            if archive is None:
                raise LookupError(f"{row['name']}.zip")
            with ZipFile(archive) as zipped:
                members = zipped.namelist()
            number = choose_vgm_track(archive, members, mode, row)
            if number is None:
                raise LookupError(f"no usable track in {archive!r}")
            return load_random_vgm(
                row, self._find_vgm_archive,
                self._archive_cache(), max_seconds, member=members[number - 1])

        def choose_tune(collection, row):
            # only the member chosen in open_file was extracted
            number = next((tune for tune, url in enumerate(collection.urls, start=1) if url), None)
            try:
                if (number is not None and mode == VGM_MODE_FAVORITES
                        and not self._menu_jingles
                        and _is_short_member(collection.archive, collection.members[number - 1])):
                    return None
                return number
            except (BadZipFile, OSError) as error:
                log(f"UMSA music: random VGM {collection.set_name}.zip unreadable: {error}",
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

        active = self._start_filter if self._start_filter is not None else self._set_filter()
        if active is None:
            return set()
        join, where, params = active
        set_ids = spc_set_ids if kind == KIND_SPC else sid_set_ids
        ids = set_ids(self._settings.settings_folder, join, where, params)
        if not ids:
            log(f"UMSA music: random {kind}: the filter leaves none, using all", level='info')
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

    # -- the playlist -----------------------------------------------------

    def _schedule_playlist_refill(self, generation, background=True, limit=BATCH_SIZE):
        """Refill a playlist batch once; the initial batch runs in the caller.

        ``limit`` caps the titles of every format in the batch. The same cap
        for all keeps the formats in proportion: a small first batch of MAME
        VGM tracks (a read of the zip directory each) next to full batches of
        the other formats would hide the VGM tracks until the first refill.
        """

        with self._lock:
            if (generation != self._generation or not self._active
                    or self._menu_kinds is None or self._menu_refilling):
                return False
            self._menu_refilling = True
            self._menu_refill_event.clear()
        try:
            if background:
                self._spawn(self._fill_playlist_queue, generation, limit)
            else:
                self._fill_playlist_queue(generation, limit)
        except Exception as error:  # noqa: BLE001 - picker startup must be reported
            log(f"UMSA music: random music refill could not start: {error}", level='error')
            with self._lock:
                if generation == self._generation:
                    self._menu_refilling = False
                    self._menu_refill_event.set()
            self._fail(generation)
            return False
        return True

    def _fill_playlist_queue(self, generation, limit=BATCH_SIZE):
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
                    batch.extend(self._pick_vgm_titles(generation, limit))
                    continue
                source = self._source_of(kind)
                batch.extend((kind, candidate) for candidate in source.take_candidates(limit))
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
            log(f"UMSA music: random music refill failed: {error}", level='error')
            self._fail(generation)
        finally:
            with self._lock:
                if generation == self._generation:
                    self._menu_refilling = False
                    self._menu_refill_event.set()

    def _pick_vgm_titles(self, generation, limit):
        """Return up to ``limit`` different MAME VGM tracks as queue entries, ``[]`` when stopped meanwhile.

        Ends after ``MAX_FAILURES`` unusable or ``DRY_PICKS`` repeated picks in a row.
        """

        titles = []
        seen = set()
        failures = dry = 0
        while len(titles) < limit and failures < MAX_FAILURES and dry < DRY_PICKS:
            if not self._current(generation):
                return []
            pick = self._pick_vgm()
            if pick is None:
                failures += 1
                continue
            failures = 0
            if pick[0] in seen:
                dry += 1
                continue
            seen.add(pick[0])
            titles.append((KIND_VGM, pick))
            dry = 0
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

    def _prepare_entry(self, kind, item):
        """Open a queue entry and return what the start needs; ``None`` when it is unusable.

        A MAME VGM entry is ready as queued; any other kind is opened through
        its source (a file read, an unpack, a copy): call it without a lock.
        """

        if kind == KIND_VGM and not self._vgm_in_session:
            return item
        source = self._source_of(kind)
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
                    log(f"UMSA music: random {kind} prefetch failed: {error}", level='warning')
                    if kind in self._sources:
                        self._sources[kind].note_failure()
        finally:
            with self._ahead:
                if generation == self._generation and self._active:
                    if prepared is not None and prepared[1] is not None:
                        self._prefetched = prepared
                    self._prefetching = False
                    self._ahead.notify_all()
        self._queue_prefetched(generation)

    def _queue_prefetched(self, generation):
        """Append the title prepared ahead to Kodi's playlist behind the playing one.

        Only a title that plays in the session through Kodi's player is queued.
        Kodi then owns it: it moves on by itself, so the playlist neither starts
        it nor waits for the end of the title before it. Anything else stays
        prepared for the start after the end of the playing title.
        """

        with self._lock:
            entry = self._prefetched
            if (entry is None or generation != self._generation or not self._active
                    or self._kind != KIND_SESSION
                    or (entry[0] == KIND_VGM and not self._vgm_in_session)):
                return
            self._prefetched = None
        kind, pick = entry
        source = self._source_of(kind)
        session = self._session()
        queued = session.would_use_kodi(pick.collection.kind) and session.queue_next(
            pick.collection, pick.tune, lambda: self._queued_started(generation, source),
            lambda: self._session_ended(generation))
        if not queued:
            with self._lock:
                if generation == self._generation and self._active and self._prefetched is None:
                    self._prefetched = entry

    def _queued_started(self, generation, source):
        """Ticker thread: Kodi went on with the queued title; prepare the one after it."""

        with self._lock:
            if generation != self._generation or not self._active:
                return
            self._kind = KIND_SESSION
        source.note_success()
        self._prefetch_next(generation)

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
                        generation, self._source_of(kind), prepared)
            except Exception as error:  # noqa: BLE001 - one unusable title must not end playback
                log(f"UMSA music: random {kind} failed: {error}", level='warning')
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

    def _play_in_session(self, generation, source, pick):
        """Start the prepared ``pick`` of ``source`` in the session; return whether it started."""

        with self._lock:
            if generation != self._generation:
                return True
            self._kind = KIND_SESSION
            self._track = None
        try:
            self._session().start(
                pick.collection, pick.tune, self._settings.vgm_max_duration, self._show_info,
                lambda: self._session_ended(generation), single=True)
        except Exception as error:  # noqa: BLE001 - one unusable pick must not end the playlist
            log(f"UMSA music: random {pick.collection.kind} {pick.collection.log_name} "
                f"failed: {error}", level='warning')
            source.note_failure()
            with self._lock:
                self._kind = None
            return False
        source.note_success()
        return True

    def _play_vgm(self, generation, track):
        """Start the picked MAME VGM ``track``; return whether it started."""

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

        vgm_playback = self._vgm
        for attempt in range(VGM_START_TRIES):
            if vgm_playback.play_vgm(vgm, info=title, plan=plan):
                return True
            if attempt + 1 < VGM_START_TRIES:
                time.sleep(VGM_RETRY_SECONDS)
                if not self._current(generation):
                    return False
        return False

    def _pick_vgm(self):
        """Return ``(vgm, title, plan, track info)`` of the next VGM track, ``None`` when unusable."""

        db_path = self._settings.settings_folder
        mode = self._vgm_mode()
        candidate = pick_vgm_candidate(db_path, mode, self._vgm_state, self._has_vgm_archive)
        if candidate is None:
            return None
        archive = self._find_vgm_archive(candidate['name'])
        if archive is None:
            log(f"UMSA music: random VGM {candidate['name']}.zip not found", level='warning')
            return None
        try:
            with ZipFile(archive) as zipped:
                members = zipped.namelist()
        except (BadZipFile, OSError) as error:
            log(f"UMSA music: random VGM {candidate['name']}.zip unreadable: {error}",
                level='warning')
            return None
        number = choose_vgm_track(archive, members, mode, candidate)
        if number is None:
            return None
        member = members[number - 1]
        if mode == VGM_MODE_FAVORITES and not self._menu_jingles:
            try:
                if _is_short_member(archive, member):
                    return None
            except (BadZipFile, OSError) as error:
                log(f"UMSA music: random VGM {candidate['name']}.zip unreadable: {error}",
                    level='warning')
                return None
        header = parse_vgm_header(archive, member, logger=log)
        plan = calculate_playback_plan(header, max_seconds=self._settings.vgm_max_duration)
        title = format_vgm_title(member, candidate['gamename'])
        info = {'set_id': candidate['id'], 'member': member, 'title': title}
        return f"{candidate['name']}:{number:03d}", title, plan, info

    def _session_ended(self, generation):
        """End of a tune in the session (ticker thread or stop): go on or end the playlist.

        A tune that did not start counts towards ``MAX_FAILURES``.
        """

        self._hide_info()
        sid = self._session()
        with self._lock:
            if generation != self._generation or not self._active:
                return
            self._kind = None
        if sid.start_failed or sid.ended_naturally:
            self._after_title(generation, sid.start_failed)
        else:
            self._end(generation)

    def _after_title(self, generation, failed):
        """Go on with the next title; end with a notice after ``MAX_FAILURES`` failed in a row."""

        with self._lock:
            if generation != self._generation:
                return
            self._play_failures = self._play_failures + 1 if failed else 0
            failures = self._play_failures
        if failed:
            log(f"UMSA music: random title failed to play ({failures} in a row)", level='warning')
        if failures >= MAX_FAILURES:
            self._fail(generation)
        else:
            self._spawn(self._advance_playlist, generation)

    # -- the end ----------------------------------------------------------

    def _current(self, generation):
        """Return whether ``generation`` is still the running playback."""

        with self._lock:
            return generation == self._generation and self._active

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

        if self._menu_favorites and not self._gave_up():
            self._notice(NOTICE_NO_FAVORITES)
            return
        self._error(NOTICE_NOTHING_FOUND)

    # -- volume and favourites --------------------------------------------

    def change_volume(self, action):
        """Change the volume of a MAME VGM track.

        A tune of the session follows Kodi's own volume, which Kodi has
        already changed when the key arrives.
        """

        if self._kind == KIND_VGM:
            self._vgm.send_vgmaction(action.encode())

    def _toggle_session_favorite(self):
        """Save the tune of the session that plays as favourite, or remove it."""

        current = self._session().current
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
        """Save the VGM ``track`` (``{'set_id', 'member', 'title'}``), or remove it in a favourites-only playlist."""

        if track is None:
            return
        event = toggle_favorite(
            self._settings.settings_folder, KIND_VGM, track['set_id'], track['member'],
            remove=self._menu_favorites)
        if event == NOTICE_FAVORITE_REMOVED:
            self._drop_vgm_track(track['set_id'], track['member'])
        self._notice(event, kind=KIND_VGM, title=track['title'], set_id=track['set_id'],
                     member=track['member'])

    def _drop_vgm_track(self, set_id, member):
        """Drop the queued and the prepared MAME VGM entries of a removed favourite."""

        def is_track(entry):
            # a MAME track is (vgm, title, plan, info); the session's VGM entries differ
            if (entry is None or entry[0] != KIND_VGM or not isinstance(entry[1], tuple)
                    or len(entry[1]) != 4):
                return False
            info = entry[1][3]
            return (info.get('set_id'), info.get('member')) == (set_id, member)

        with self._lock:
            kept = [entry for entry in self._menu_queue if not is_track(entry)]
            self._menu_queue = deque(kept)
            if is_track(self._prefetched):
                self._prefetched = None

    def _toggle_sid_favorite(self, sid, tune):
        """Save the SID ``tune`` as favourite, or remove it."""

        event = toggle_favorite(
            self._settings.settings_folder, KIND_SID, sid.set_id, sid.sid_path, tune=tune)
        self._notice(event, kind=KIND_SID, title=sid.title_of(tune), set_id=sid.set_id,
                     path=sid.sid_path, tune=tune)

    def _toggle_spc_favorite(self, spc, tune):
        """Save the SPC track ``tune`` as favourite, or remove it."""

        member = spc.members[tune - 1]
        event = toggle_favorite(self._settings.settings_folder, KIND_SPC, spc.set_id, member)
        self._notice(event, kind=KIND_SPC, title=spc.title_of(tune), set_id=spc.set_id,
                     member=member)
