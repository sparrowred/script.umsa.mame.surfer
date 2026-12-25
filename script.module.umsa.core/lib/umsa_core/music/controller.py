"""Kodi-free orchestration of the music playback for the music service (and ``umsasurf``).

:class:`MusicController` runs the commands of the protocol
``UMSA.Music.Command.<name>`` (names in ``umsa_core.window_properties``) on one
``MusicPlaylist``, one ``MusicSession`` and one ``VgmPlayback``, and reports what
plays as a :class:`MusicState`. ``handle`` never waits: picking and opening run
in threads of the playlist or of its own.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable
from zipfile import BadZipFile, ZipFile

from umsa_core import calculate_playback_plan, parse_vgm_header
from umsa_core.history_repository import FILTER_CATEGORY_ORDER
from umsa_core.launch.emurun import EmuRun
from umsa_core.launch.rom_finder import find_roms
from umsa_core.logging import log
from umsa_core.mame_ini import load_mame_options
from umsa_core.music.db import random_sid_batch
from umsa_core.music.favorites import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_REMOVED,
    toggle_favorite,
)
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.playlist import (
    FAVORITE_ROWS,
    NOTICE_FAVORITE_FAILED,
    NOTICE_STARTING,
    VGM_RETRY_SECONDS,
    VGM_START_TRIES,
    MusicPlaylist,
)
from umsa_core.music.sid import load_random_sid, relative_sid_path
from umsa_core.music.spc import prepare_spc_set
from umsa_core.music.threads import spawn_thread
from umsa_core.music.vgm_favorites import is_favorite
from umsa_core.music.vgm_zip import load_vgm_zip_set
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.settings import VGM_BACKEND_MAME, resolve_mame_exe, resolve_mame_setup
from umsa_core.vgm_header import format_vgm_title, track_member
from umsa_core.window_properties import (
    MUSIC_COMMAND_PLAY_PLAYLIST,
    MUSIC_COMMAND_PLAY_TUNES,
    MUSIC_COMMAND_PLAY_VGM,
    MUSIC_COMMAND_PLAY_VGM_ALBUM,
    MUSIC_COMMAND_RESUME,
    MUSIC_COMMAND_STOP_ALL,
    MUSIC_COMMAND_SUSPEND,
    MUSIC_COMMAND_TOGGLE_FAVORITE,
    MUSIC_EVENT_FAVORITE_CHANGED,
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_START_RANDOM,
    VGM_ACTION_STOP,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

# the notices of ``notice(event, **data)`` besides the playlist's
NOTICE_FAVORITE_CHANGED = MUSIC_EVENT_FAVORITE_CHANGED
NOTICE_EMULATOR_RUNNING = 'emulator_running'
# a title the user chose (track list, VGM, album track) could not start
NOTICE_PLAY_FAILED = 'play_failed'
TUNE_KINDS = (KIND_SID, KIND_SPC, KIND_VGM)
VOLUME_ACTIONS = (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN)


@dataclass(frozen=True)
class MusicState:
    """What the music playback does, as the service publishes it.

    Attributes:
        active: A playlist runs (also between two titles), a tune or a MAME VGM plays.
        kind: ``'vgm'``, ``'sid'``, ``'spc'`` or ``''`` while nothing plays.
        info: The music info line, ``''`` without one.
        kodi_player: The music runs in Kodi's own player (a video would end it).
        favorite: The title of ``info`` is a favourite; never in a playlist
            of favourites only, where every title is one.
    """

    active: bool
    kind: str
    info: str
    kodi_player: bool
    favorite: bool = False


@dataclass
class MusicSettings:
    """The settings the playlist and the controller read, refilled by :meth:`apply`.

    The playlist keeps this one object, so a refill applies from the next title.

    Attributes:
        settings_folder: The Core data directory (``umsa.db``, ``status.db``).
        mame_exe: The resolved MAME executable, ``''`` without one.
    """

    settings_folder: str = ''
    vgm_max_duration: int = 180
    vgm_intro_duration: int = 0
    vgm_backend: int = VGM_BACKEND_MAME
    mame_exe: str = ''
    vgmplay_exe: str = ''
    sidplay_exe: str = ''
    spcplay_exe: str = ''
    spcsets_dir: str = ''
    archiver_exe: str = ''
    roots: dict = field(default_factory=dict)

    def apply(self, settings, data_dir, mame_exe) -> None:
        """Take over the values of ``SharedSettings``, the data folder and the resolved MAME."""

        self.settings_folder = str(data_dir)
        self.vgm_max_duration = settings.vgm_max_duration
        self.vgm_intro_duration = settings.vgm_intro_duration
        self.vgm_backend = settings.vgm_backend
        self.mame_exe = mame_exe
        self.vgmplay_exe = settings.vgmplay_exe
        self.sidplay_exe = settings.sidplay_exe
        self.spcplay_exe = settings.spcplay_exe
        self.spcsets_dir = settings.spcsets_dir
        self.archiver_exe = settings.archiver_exe
        self.roots = settings.artwork_roots()

    def artwork_source_roots(self) -> dict:
        return self.roots


@dataclass(frozen=True)
class _VgmPlan:
    """The two values of a ``PlaybackPlan`` that a MAME VGM start reads, from JSON data."""

    seconds_to_run: float
    fade_out: bool = True


@dataclass
class _VgmAlbum:
    """The MAME VGM album that plays: its start token, the set and the track that plays last."""

    token: int
    name: str
    gamename: str
    track: int = 0
    set_id: int = 0


def vgm_playback_settings(settings, platform: str = sys.platform,
                          home: str | None = None) -> dict:
    """Return the keyword arguments of ``VgmPlayback.apply_settings`` for ``SharedSettings``.

    MAME is resolved like for a game launch; the ROM folders come from the
    ``rompath`` of its mame.ini (MAME's default ``roms`` without one).
    """

    mame_exe = resolve_mame_exe(settings.mame_exe, platform=platform)
    mame_ini, mame_dir = resolve_mame_setup(
        mame_exe, settings.mame_ini, settings.mame_working_dir, platform=platform,
        home=os.path.expanduser("~") if home is None else home)
    options = load_mame_options(mame_ini, mame_dir)
    return {
        'mame_exe': mame_exe, 'mame_dir': mame_dir, 'vgmplay_exe': settings.vgmplay_exe,
        'rom_paths': options.get('rompath', []),
        'max_vgm_duration': settings.vgm_max_duration, 'vgm_port': settings.vgm_port,
    }


def _single_vgm_member(archive, request):
    """Return the member of the zip ``archive`` that a single ``play_tunes`` request names.

    That is ``request['member']``, else the member at the 1-based ``tune``.

    Raises:
        LookupError: ``tune`` is out of range.
        BadZipFile, OSError: The zip cannot be read.
    """

    if request['member']:
        return request['member']
    with ZipFile(archive) as zipped:
        members = zipped.namelist()
    if not 0 < request['tune'] <= len(members):
        raise LookupError(f"track {request['tune']} in {request['name']}")
    return members[request['tune'] - 1]


def _plan_of(value):
    """Return the plan of a ``play_vgm`` command: ``None``, a ``PlaybackPlan`` or a JSON dict."""

    if value is None or hasattr(value, 'seconds_to_run'):
        return value
    return _VgmPlan(float(value['seconds_to_run']), bool(value.get('fade_out', True)))


def _filter_of(value):
    """Return the selections of the ``filter`` of ``play_playlist``, ``None`` without one.

    Raises:
        ValueError: It is not ``{filter category: [ids]}``.
    """

    if value is None:
        return None
    if (not isinstance(value, dict) or not set(value).issubset(FILTER_CATEGORY_ORDER)
            or not all(isinstance(ids, (list, tuple)) for ids in value.values())):
        raise ValueError("the filter holds no selections of filter categories")
    return {category: [str(entry) for entry in ids] for category, ids in value.items()}


class MusicController:
    """Run the music commands of the service on the playlist, the session and the MAME VGM.

    ``publish(state)`` gets a :class:`MusicState` whenever the music info or
    the playing state changes; ``notice(event, **data)`` the events of the
    playlist (``umsa_core.music.playlist.NOTICE_*``), ``NOTICE_EMULATOR_RUNNING``
    for a refused start and ``NOTICE_FAVORITE_CHANGED`` (``kind``, ``set_id``,
    ``member`` or ``path`` and ``tune``, ``added``) for every changed favourite.
    Both run on the calling thread or on a worker thread. Without the Kodi
    player checks a kind plays only through its command line player.
    """

    def __init__(  # noqa: PLR0913 - one parameter per collaborator
            self, settings, paths, vgm, session, archive_cache, rar_reader, wait, publish,
            notice, emulator_running, *, find_vgm_archive=None, sid_playable=None,
            spc_playable=None, vgm_addon=None, spc_direct_rsn=None, process_backends=None,
            spawn=None):
        """Build the controller; nothing is read until the first command.

        Args:
            settings: The ``SharedSettings``.
            paths: The ``CoreDataPaths`` (``data_dir``).
            vgm: The ``VgmPlayback``; its info and stopped callbacks are set here.
            session: The ``MusicSession``.
            archive_cache: ``archive_cache()`` returns the current ``ArchiveCache``.
            rar_reader: The ``RarReader`` of the SPC sets, ``None`` without one.
            wait: The abort-aware ``wait(ms) -> bool`` of long unpacks and reaping.
            emulator_running: ``emulator_running()`` says whether a game runs.
            find_vgm_archive: ``find_vgm_archive(name)``; default the ROM folders of ``vgm``.
            sid_playable: ``sid_playable()``; default: ``sidplay_exe`` is set.
            spc_playable: ``spc_playable()``; default: ``spcplay_exe`` is set.
            vgm_addon: ``vgm_addon()`` says whether the GME add-on plays the VGMs.
            spc_direct_rsn: ``spc_direct_rsn()`` says whether SPC plays straight from the RSN.
            process_backends: The process backends of ``session`` (kind -> backend),
                reaped by :meth:`shutdown`.
            spawn: ``spawn(target, *args)`` runs a worker; default a daemon thread.
        """

        self._paths = paths
        self._vgm = vgm
        self._session = session
        self._archive_cache = archive_cache
        self._rar_reader = rar_reader
        self._wait = wait
        self._publish = publish
        self._notice = notice
        self._emulator_running = emulator_running
        self._process_backends = dict(process_backends or {})
        self._spawn = spawn or partial(spawn_thread, name="umsa-music-command")
        self._lock = threading.Lock()
        self._tunes_token = 0
        self._album: _VgmAlbum | None = None
        # (token, request) of the track list tunes the session got last
        self._tunes: tuple[int, dict] | None = None
        # (set id, member) of the MAME VGM started last without the playlist, if it is known
        self._vgm_track: tuple[int, str] | None = None
        # a change counts up, so a favourite read before it is not used any more
        self._favorite_changes = 0
        # (changes, title, favourite) of the title that plays, read once per title
        self._known_favorite: tuple[int, tuple, bool] | None = None
        # (token, action) of the suspended music; any other start or stop changes the token
        self._suspended: tuple[int, Callable[[], bool]] | None = None
        self.settings = MusicSettings()
        self._take_settings(settings)
        self._find_vgm_archive = find_vgm_archive or self._vgm_archive
        self._playlist = MusicPlaylist(
            self.settings, vgm, self._find_vgm_archive, lambda: session, archive_cache, wait,
            rar_reader, self._show_info, self._hide_info, self._on_notice,
            self._on_error, sid_playable or (lambda: bool(self.settings.sidplay_exe)),
            spc_playable=spc_playable or (lambda: bool(self.settings.spcplay_exe)),
            vgm_addon=vgm_addon, spc_direct_rsn=spc_direct_rsn, spawn=spawn)
        vgm.player.vgm_info_callback = self._show_info
        vgm.player.vgm_stopped_callback = self._on_vgm_stopped
        self._handlers: dict[str, Callable[[dict], bool]] = {
            MUSIC_COMMAND_PLAY_PLAYLIST: self._play_playlist,
            VGM_ACTION_START_RANDOM: self._start_random,
            MUSIC_COMMAND_PLAY_TUNES: self._play_tunes,
            MUSIC_COMMAND_PLAY_VGM: self._play_vgm,
            MUSIC_COMMAND_PLAY_VGM_ALBUM: self._play_vgm_album,
            MUSIC_COMMAND_STOP_ALL: self._stop_all,
            VGM_ACTION_STOP: self._stop_all,
            MUSIC_COMMAND_SUSPEND: self._suspend,
            MUSIC_COMMAND_RESUME: self._resume,
            VGM_ACTION_NEXT: self._next,
            VGM_ACTION_FAVORITE: self._favorite,
            VGM_ACTION_VOLUME_UP: lambda data: self._volume(VGM_ACTION_VOLUME_UP),
            VGM_ACTION_VOLUME_DOWN: lambda data: self._volume(VGM_ACTION_VOLUME_DOWN),
            MUSIC_COMMAND_TOGGLE_FAVORITE: self._toggle_favorite,
        }

    @property
    def playlist(self):
        """Return the ``MusicPlaylist`` of the controller."""

        return self._playlist

    def find_vgm_archive(self, name: str) -> str | None:
        """Return the zip of the VGM set ``name``, ``None`` when it is missing."""

        return self._find_vgm_archive(name)

    def playing_title(self) -> tuple | None:
        """Return the favourite key ``(kind, set id, member or SID path, tune)`` of the playing title.

        ``None`` when nothing plays, for an intro and for a MAME VGM that
        came without its set id. ``tune`` is ``None`` except for a SID.
        """

        session = self._session
        return self._playing_title(session.current if session.active else None)

    def handle(self, name: str, data: dict | None = None) -> bool:
        """Run the command ``name`` with its JSON object ``data``; never waits.

        Returns:
            Whether the command was carried out; ``False`` for an unknown
            name, unusable data, a refused start or nothing to act on.
        """

        handler = self._handlers.get(name)
        if handler is None:
            log(f"UMSA music: unknown command {name!r}", level='warning')
            return False
        try:
            return bool(handler(dict(data or {})))
        except (KeyError, TypeError, ValueError) as error:
            log(f"UMSA music: command {name} with unusable data {data!r}: {error}",
                level='warning')
            return False

    def apply_settings(self, settings) -> None:
        """Take over changed ``SharedSettings``; they apply from the next title."""

        self._vgm.apply_settings(**self._take_settings(settings))

    def _take_settings(self, settings) -> dict:
        """Refill :attr:`settings`; return the settings of the VGM playback."""

        vgm_settings = vgm_playback_settings(settings)
        self.settings.apply(settings, self._paths.data_dir, vgm_settings['mame_exe'])
        return vgm_settings

    def shutdown(self, timeout: float) -> None:
        """Stop everything, wait at most ``timeout`` seconds for the VGM worker, reap the players."""

        with self._lock:
            self._tunes_token += 1
        self._playlist.stop()
        self._session.stop()
        self._vgm.stop_vgm(timeout=timeout)
        for backend in self._process_backends.values():
            try:
                # on Kodi's abort the ticker may end the session first and leave the
                # process running; gme-pulse has no play length and would play on
                backend.stop()
                backend.reap(self._wait)
            except Exception as error:  # noqa: BLE001 - shutdown must go on with the others
                log(f"UMSA music: could not stop a music player: {error}", level='warning')
        self._hide_info()

    # -- state ------------------------------------------------------------

    def _state(self, info: str) -> MusicState:
        """Return the state of the playback with the music info ``info``."""

        session = self._session
        current = session.current if session.active else None
        if current is not None:
            kind = current[0].kind
        elif self._vgm.playvgm:
            kind = KIND_VGM
        else:
            kind = ''
        active = bool(self._playlist.active or session.active or self._vgm.playvgm
                      or self._album_current())
        return MusicState(active, kind, info,
                          bool(session.active and not session.process_active),
                          bool(info) and self._plays_favorite(current))

    def _plays_favorite(self, current):
        """Return whether to mark the playing title as favourite; reads status.db once per title.

        ``current`` is ``(collection, tune)`` of the session, ``None`` without a tune.
        """

        title = None if self._playlist.favorites_only else self._playing_title(current)
        if title is None:
            return False
        changes = self._favorite_changes
        known = self._known_favorite
        if known is None or known[:2] != (changes, title):
            known = (changes, title, is_favorite(self.settings.settings_folder, *title))
            self._known_favorite = known
        return known[2]

    def _playing_title(self, current):
        """Return :meth:`playing_title` for the tune ``current`` of the session (``None`` without one)."""

        if current is not None:
            collection, tune = current
            if collection.kind == KIND_SID:
                return KIND_SID, collection.set_id, collection.sid_path, tune
            return collection.kind, collection.set_id, collection.members[tune - 1], None
        if not self._vgm.playvgm:
            return None
        track = self._playlist.vgm_track if self._playlist.active else self._vgm_track
        return None if track is None else (KIND_VGM, *track, None)

    def _show_info(self, text: str) -> None:
        self._publish(self._state(text))

    def _hide_info(self) -> None:
        self._publish(self._state(''))

    def _on_notice(self, event, **data):
        """Pass an event of the playlist on; a changed favourite also as ``NOTICE_FAVORITE_CHANGED``."""

        if event == NOTICE_STARTING:
            self._hide_info()
        self._notice(event, **data)
        if event in (NOTICE_FAVORITE_ADDED, NOTICE_FAVORITE_REMOVED) and 'set_id' in data:
            self._favorite_changed(event, data)

    def _on_error(self, reason, error=None):
        self._notice(reason)

    def _favorite_changed(self, event, data):
        """Send ``NOTICE_FAVORITE_CHANGED`` with the favourite key of ``data``."""

        changed = {key: data[key] for key in ('kind', 'set_id', 'member', 'path', 'tune')
                   if key in data}
        changed['added'] = event == NOTICE_FAVORITE_ADDED
        self._favorite_changes += 1
        self._notice(NOTICE_FAVORITE_CHANGED, **changed)

    def _refuse_start(self, name: str) -> bool:
        """Return ``True`` and tell it when a start must wait for the running emulator."""

        if not self._emulator_running():
            return False
        log(f"UMSA music: {name} refused, an emulator runs", level='info')
        self._notice(NOTICE_EMULATOR_RUNNING)
        return True

    # -- the commands -----------------------------------------------------

    def _play_playlist(self, data):
        """``play_playlist {kinds, jingles, favorites, filter?}``."""

        # unusable data must not cancel a title that is just starting
        kinds, set_filter = tuple(data['kinds']), _filter_of(data.get('filter'))
        if self._refuse_start(MUSIC_COMMAND_PLAY_PLAYLIST) or self._album_plays():
            return False
        with self._lock:
            self._tunes_token += 1
        return self._playlist.start_playlist(
            kinds, include_jingles=bool(data.get('jingles')),
            favorites_only=bool(data.get('favorites')), set_filter=set_filter)

    def _start_random(self, data):
        """``start_random``: the last playlist again, without one every playable kind."""

        if self._refuse_start(VGM_ACTION_START_RANDOM) or self._album_plays():
            return False
        with self._lock:
            self._tunes_token += 1
        return self._playlist.start_again()

    def _play_vgm(self, data):
        """``play_vgm {vgm, info, plan?, intro?, set_id?, member?}``: one MAME VGM track.

        An intro runs ``vgm_intro_duration``. ``set_id`` and ``member`` let
        the music info mark a favourite.

        A track replaces whatever plays and starts in a worker; an intro is
        refused while music plays, it must not end the user's music, and else
        starts in a worker too.
        """

        if self._refuse_start(MUSIC_COMMAND_PLAY_VGM):
            return False
        options = {'info': data.get('info') or None, 'plan': _plan_of(data.get('plan'))}
        if data.get('intro'):
            if self._playlist.active or self._session.active or self._album_current():
                log("UMSA music: VGM intro refused, music plays", level='debug')
                return False
            options.update(sec2run=self.settings.vgm_intro_duration, intro=True)
            with self._lock:
                token = self._tunes_token
            # the intro of the software shown before may still end
            self._spawn(self._start_vgm, token, str(data['vgm']), options)
            return True
        track = None
        if data.get('set_id') and data.get('member'):
            track = (int(data['set_id']), str(data['member']))
        token = self._replace_music(stop_session=True)
        self._spawn(self._start_vgm, token, str(data['vgm']), options, track)
        return True

    def _play_vgm_album(self, data):
        """``play_vgm_album {name, gamename, track?, set_id?}``: a vgmplay set from ``track`` on.

        Replaces whatever plays; every track gets the playback plan of its
        header and starts after the natural end of the one before.
        """

        if self._refuse_start(MUSIC_COMMAND_PLAY_VGM_ALBUM):
            return False
        name = str(data['name'])
        if not name:
            raise ValueError("a VGM album needs its set name")
        track = int(data.get('track', 1))
        set_id = int(data.get('set_id') or 0)
        token = self._replace_music(stop_session=True)
        with self._lock:
            self._album = _VgmAlbum(
                token, name, str(data.get('gamename', '')), track - 1, set_id)
        self._spawn(self._play_album_track, token, track)
        return True

    def _replace_music(self, stop_session):
        """End the playlist, a MAME VGM and an album (with ``stop_session`` the tune too).

        Returns:
            The token of the start that replaces them; never waits.
        """

        with self._lock:
            self._tunes_token += 1
            token = self._tunes_token
        if self._playlist.active:
            self._playlist.stop()
        if stop_session:
            self._session.stop()
        if self._vgm.playvgm:
            self._vgm.stop_vgm(timeout=0)
        return token

    def _token_current(self, token):
        with self._lock:
            return token == self._tunes_token

    def _start_vgm(self, token, vgm, options, track=None):
        """Worker: start a MAME VGM track, trying again while the previous worker still ends.

        Giving up sends ``NOTICE_PLAY_FAILED`` (not for an intro); a newer
        start ends it quietly. A started intro is published: without an info
        line nothing else does, and the frontend stops an intro only when it
        sees it. ``track`` is the ``(set id, member)`` of a known track.
        """

        intro = options.get('intro', False)
        for attempt in range(VGM_START_TRIES):
            if not self._token_current(token):
                return False
            # the start publishes the first info already
            self._vgm_track = track
            if self._vgm.play_vgm(vgm, **options):
                if intro:
                    self._hide_info()
                return True
            if attempt + 1 < VGM_START_TRIES and self._wait(int(VGM_RETRY_SECONDS * 1000)):
                return False
        log(f"UMSA music: VGM {vgm} could not start (playback busy or VGM port in use)",
            level='warning')
        if self._token_current(token) and not intro:
            self._notice(NOTICE_PLAY_FAILED)
        return False

    def _album_current(self):
        album = self._album
        return album is not None and album.token == self._tunes_token

    def _album_plays(self):
        """Return ``True`` and log it while an album plays: like a VGM it refuses the playlist."""

        if not self._album_current():
            return False
        log("UMSA music: playlist refused, a VGM album plays", level='debug')
        return True

    def _play_album_track(self, token, track):
        """Worker: start ``track`` of the album of ``token``; after the last track the album ends."""

        album = self._album
        if album is None or album.token != token:
            return
        try:
            archive = self._find_vgm_archive(album.name)
            if archive is None:
                raise LookupError(f"{album.name}.zip")
            member = track_member(archive, track)
        except IndexError:
            log(f"UMSA music: VGM album {album.name} ended", level='debug')
            self._end_album(token)
            return
        except (LookupError, BadZipFile, OSError) as error:
            log(f"UMSA music: VGM album {album.name} could not go on: {error}", level='warning')
            self._end_album(token)
            return
        header = parse_vgm_header(archive, member, logger=log)
        plan = calculate_playback_plan(header, max_seconds=self.settings.vgm_max_duration)
        album.track = track
        options = {'info': format_vgm_title(member, album.gamename), 'plan': plan}
        known = (album.set_id, member) if album.set_id else None
        if not self._start_vgm(token, f"{album.name}:{track:03d}", options, known):
            self._end_album(token)

    def _end_album(self, token):
        """Drop the album of ``token`` and publish that nothing plays any more."""

        with self._lock:
            if self._album is None or self._album.token != token:
                return
            self._album = None
        self._hide_info()

    def _on_vgm_stopped(self):
        """End of a MAME VGM playback (VGM worker thread): the playlist, then the album goes on.

        The album goes on only after a natural end (also ``next``); a stop or
        a new start changed the token already. The end is published for every
        playback, an intro too.
        """

        self._hide_info()
        self._playlist.on_vgm_stopped()
        with self._lock:
            album = self._album
            if album is None or album.token != self._tunes_token:
                return
        if self._vgm.vgm_stop_requested:
            # Every stop of the controller changes the token, so this is the
            # end of the playback the album start replaced: the worker
            # reports it only after the album became current, and the first
            # track starts once that worker has ended.
            return
        self._spawn(self._play_album_track, album.token, album.track + 1)

    def _play_tunes(self, data):
        """``play_tunes {kind, set_id, tune, path|member, album?}``: a tune of a track list.

        A SID is found by its ``path`` (relative to ``C64Music``); an SPC set
        or a VGM zip needs ``name`` and ``gamename`` of the set as well, its
        track is ``member`` (else ``tune``). Only that tune plays; ``album``
        plays on to the last one. It replaces whatever plays and is opened
        in a worker thread.
        """

        if self._refuse_start(MUSIC_COMMAND_PLAY_TUNES):
            return False
        kind = data['kind']
        if kind not in TUNE_KINDS:
            raise ValueError(f"no tunes of kind {kind!r}")
        request = {'kind': kind, 'set_id': int(data['set_id']), 'tune': int(data.get('tune', 1)),
                   'path': data.get('path', ''), 'member': data.get('member', ''),
                   'name': data.get('name', ''), 'gamename': data.get('gamename', ''),
                   'album': bool(data.get('album'))}
        if kind == KIND_SID and not request['path']:
            raise ValueError("a SID needs its path")
        if kind != KIND_SID and not request['name']:
            raise ValueError(f"a {kind} set needs its name")
        # the session replaces its own tune when the new one starts
        token = self._replace_music(stop_session=False)
        self._spawn(self._open_and_play, token, request)
        return True

    def _open_and_play(self, token, request):
        """Worker: open the collection of ``request`` and start its tune unless superseded.

        A failure sends ``NOTICE_PLAY_FAILED``.
        """

        try:
            collection, tune = self._open_tunes(request)
        except Exception as error:  # noqa: BLE001 - a worker reports the failure, the service goes on
            log(f"UMSA music: {request['kind']} of set {request['set_id']} could not be "
                f"opened: {error}", level='warning')
            if self._token_current(token):
                self._notice(NOTICE_PLAY_FAILED)
            return
        if not self._token_current(token):
            return
        self._tunes = (token, {**request, 'tune': tune, 'member': ''})
        try:
            self._session.start(collection, tune, self.settings.vgm_max_duration,
                                self._show_info, self._hide_info, single=not request['album'])
        except Exception as error:  # noqa: BLE001 - a player that cannot start is only logged
            log(f"UMSA music: {collection.log_name} could not start: {error}", level='warning')
            self._hide_info()
            self._notice(NOTICE_PLAY_FAILED)

    def _open_tunes(self, request):
        """Return ``(collection, tune)`` of a ``play_tunes`` request; may read and unpack files.

        A single (non-album) VGM tune extracts only its member; an album
        loads the whole zip.

        Raises:
            LookupError: The SID, the set or the track is not found.
        """

        settings = self.settings
        set_info = {'id': request['set_id'], 'name': request['name'],
                    'gamename': request['gamename']}
        if request['kind'] == KIND_SID:
            rows = random_sid_batch(settings.settings_folder, FAVORITE_ROWS, {request['set_id']})
            row = next((row for row in rows if relative_sid_path(row) == request['path']), None)
            if row is None:
                raise LookupError(f"SID {request['path']} of set {request['set_id']}")
            return (load_random_sid(row, settings.artwork_source_roots(), self._archive_cache(),
                                    settings.settings_folder), request['tune'])
        if request['kind'] == KIND_SPC:
            collection = prepare_spc_set(
                set_info, settings, self._archive_cache(), self._wait, self._rar_reader)
        else:
            archive = self._find_vgm_archive(request['name'])
            if archive is None:
                raise LookupError(f"{request['name']}.zip")
            collection = load_vgm_zip_set(
                request['set_id'], request['name'], request['gamename'], archive,
                self._archive_cache(), settings.vgm_max_duration,
                member=None if request['album'] else _single_vgm_member(archive, request))
        tune = request['tune']
        if request['member']:
            if request['member'] not in collection.members:
                raise LookupError(f"{request['member']} in {request['name']}")
            tune = collection.members.index(request['member']) + 1
        return collection, tune

    def _stop_all(self, data):
        """``stop``/``stop_all``: end the playlist, the tune and a MAME VGM; never waits."""

        with self._lock:
            self._tunes_token += 1
        self._playlist.stop()
        self._session.stop()
        if self._vgm.playvgm:
            self._vgm.stop_vgm(timeout=0)
        self._hide_info()
        return True

    def _suspend(self, data):
        """``suspend {kodi_player?}``: end the music before an emulator, ``resume`` goes on with the next title.

        A title that plays in Kodi's own player is left alone, the caller
        pauses it; with ``kodi_player`` it ends too. A single tune has no next
        title and an intro never goes on. Never waits.
        """

        session = self._session
        # a title that is not heard yet cannot be paused and would start into the game
        if (session.active and not session.process_active and session.current is not None
                and not data.get('kodi_player')):
            return False
        if self._suspended is not None and not self._state('').active:
            # a second launch while the first one's music still waits
            return self._token_current(self._suspended[0])
        go_on = self._next_after_suspend()
        self._stop_all(data)
        self._suspended = None if go_on is None else (self._tunes_token, go_on)
        return True

    def _next_after_suspend(self):
        """Return the action that goes on with the music that plays, ``None`` when nothing follows.

        A playlist is suspended here already, an album is only read.
        """

        kept = self._playlist.suspend()
        if kept is not None:
            return partial(self._playlist.resume, kept)
        album = self._album
        if album is not None and self._album_current():
            return partial(self._play_vgm_album, {
                'name': album.name, 'gamename': album.gamename, 'track': album.track + 1,
                'set_id': album.set_id})
        if self._tunes is None or not self._session.active:
            return None
        token, request = self._tunes
        if not request['album'] or not self._token_current(token):
            return None
        current = self._session.current
        if current is None:
            # started, but not heard yet
            return partial(self._play_tunes, request)
        collection, tune = current
        if tune >= collection.songs:
            return None
        return partial(self._play_tunes, {**request, 'tune': tune + 1})

    def _resume(self, data):
        """``resume``: go on after ``suspend``; nothing when music was started or stopped since."""

        suspended, self._suspended = self._suspended, None
        if suspended is None or not self._token_current(suspended[0]):
            log("UMSA music: nothing to resume", level='debug')
            return False
        return suspended[1]()

    def _next(self, data):
        """``next``: the next title of the playlist, else the next tune or the end of a MAME VGM.

        The end of a MAME VGM of an album counts as natural: the album goes on.
        """

        if self._playlist.active:
            self._playlist.next()
        elif self._session.active:
            self._session.next()
        elif self._vgm.playvgm:
            self._vgm.send_vgmaction(b'exit')
        else:
            return False
        return True

    def _favorite(self, data):
        """``favorite``: toggle the playing title of the playlist; nothing outside a playlist."""

        if not self._playlist.active:
            log("UMSA music: favourite: no playlist plays", level='debug')
            return False
        return self._playlist.toggle_favorite()

    def _volume(self, action):
        """Change the volume of a MAME VGM track; a tune follows Kodi's own volume."""

        if self._playlist.active:
            self._playlist.change_volume(action)
        elif self._vgm.playvgm and not self._session.active:
            self._vgm.send_vgmaction(action.encode())
        else:
            return False
        return True

    def _toggle_favorite(self, data):
        """``toggle_favorite {kind, set_id, path|member, tune, title?}``: any tune, playing or not."""

        kind = data['kind']
        if kind not in TUNE_KINDS:
            raise ValueError(f"no favourites of kind {kind!r}")
        key = data['path'] if kind == KIND_SID else data['member']
        request = (kind, int(data['set_id']), str(key), data.get('tune'), data.get('title', ''))
        self._spawn(self._write_favorite, *request)
        return True

    def _write_favorite(self, kind, set_id, key, tune, title):
        """Worker: toggle one favourite in status.db and report it."""

        try:
            if kind == KIND_VGM:
                # a track list toggles: remove a VGM track that is a favourite already
                event = toggle_favorite(self.settings.settings_folder, kind, set_id, key)
                if event != NOTICE_FAVORITE_ADDED:
                    event = toggle_favorite(
                        self.settings.settings_folder, kind, set_id, key, remove=True)
            else:
                event = toggle_favorite(self.settings.settings_folder, kind, set_id, key,
                                        tune=tune)
        except (sqlite3.Error, OSError) as error:
            log(f"UMSA music: favourite could not be changed: {error}", level='error')
            self._on_error(NOTICE_FAVORITE_FAILED, error=error)
            return
        data: dict[str, Any] = {'kind': kind, 'title': title, 'set_id': set_id}
        if kind == KIND_SID:
            data.update(path=key, tune=tune)
        else:
            data['member'] = key
        self._on_notice(event, **data)

    def _vgm_archive(self, name):
        """Return the VGM zip of the set ``name`` in the ROM folders of the VGM playback."""

        return find_roms(EmuRun(swl_name=VGMPLAY_LIST, set_name=name), self._vgm.player.rom_paths)


__all__ = ('NOTICE_EMULATOR_RUNNING', 'NOTICE_FAVORITE_CHANGED', 'NOTICE_PLAY_FAILED',
           'MusicController', 'MusicSettings', 'MusicState', 'vgm_playback_settings')
