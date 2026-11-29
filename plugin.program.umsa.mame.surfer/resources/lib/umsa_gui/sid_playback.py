"""SID playback of the frontend: tune list, Kodi playlist and the ticker that ends a tune.

Kodi's ``audiodecoder.sidplay`` plays every tune for 4 minutes, so the
session stops a tune at its HVSC length (capped by ``vgm_max_duration``) and
shows the same music info as a VGM track.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core import log
from umsa_core.gb64_names import C64MUSIC_DIR
from umsa_core.sid_tunes import (
    format_sid_title,
    play_seconds,
    read_sid_header,
    tune_of_url,
    tune_url,
)
from umsa_core.vgm_header import format_vgm_status

from . import error_notify, screensaver_vgm
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import KIND_SID_TUNES
from .strings import tr

# the start of the first tune can take a moment (file open, decoder start)
START_POLLS = 20
START_POLL_SECONDS = 0.25
TICK_SECONDS = 1.0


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


class SidSession:
    """The SID playback of the frontend: one playlist, one ticker thread.

    A new start replaces the running one; the ``on_end`` callback of a
    replaced or stopped start is never called by its ticker.
    """

    def __init__(self, player, playlist_factory, monitor_factory):
        self._player = player
        self._playlist_factory = playlist_factory
        self._monitor_factory = monitor_factory
        self._lock = threading.Lock()
        self._token = 0
        self._active = False
        self._current = None
        self._on_end = None

    @property
    def active(self):
        """Return whether a SID of this session is started or plays."""

        return self._active

    @property
    def current(self):
        """Return ``(SidTune, tune)`` of the tune that plays, ``None`` when none does."""

        return self._current

    def start(self, sid, tune, max_seconds, on_info, on_end):
        """Play ``sid`` from the 1-based ``tune`` on and start the ticker.

        All tunes go into Kodi's music playlist, so Kodi's own keys move
        between them. ``on_info(text)`` gets the music info once per second,
        ``on_end()`` once when the playback ended on its own or by a foreign
        player; ``max_seconds`` caps every tune. An error of Kodi's playlist
        or player propagates, the session is then not active.
        """

        with self._lock:
            self._token += 1
            token = self._token
            self._active = True
            self._current = None
            self._on_end = on_end
        try:
            playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
            playlist.clear()
            for number in range(1, sid.songs + 1):
                playlist.add(tune_url(sid.local_path, number), _tune_item(sid, number))
            self._player.play(playlist, startpos=tune - 1)
        except Exception:
            self._deactivate(token)
            raise
        threading.Thread(
            target=self._run, args=(token, sid, max_seconds, on_info),
            name="umsa-sid-ticker", daemon=True).start()

    def stop(self):
        """Stop the playback and call ``on_end``; never waits (Kodi callbacks)."""

        with self._lock:
            if not self._active:
                return
            self._token += 1
            on_end = self._take_end()
        try:
            self._player.stop()
        except Exception as error:  # noqa: BLE001 - Kodi player call; the info must still go
            log(f"UMSA gui: could not stop the SID playback: {error}", level='warning')
        if on_end is not None:
            on_end()

    def next(self):
        """Play the next tune of the playlist when a SID plays."""

        if self._active:
            self._player.playnext()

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

    def _playing_tune(self, sid):
        """Return the tune of ``sid`` that Kodi plays, ``None`` for any other file."""

        try:
            url = self._player.getPlayingFile()
        except RuntimeError:
            return None
        if not url or not url.startswith(sid.local_path):
            return None
        return tune_of_url(url)

    def _run(self, token, sid, max_seconds, on_info):
        """Ticker thread: show the info and stop the tune at its length."""

        monitor = self._monitor_factory()
        try:
            if self._wait_for_start(token, sid, monitor):
                self._tick(token, sid, max_seconds, on_info, monitor)
        except Exception as error:  # noqa: BLE001 - a ticker thread must end quietly, logged
            log(f"UMSA gui: SID ticker failed: {error}", level='error')
        finally:
            with self._lock:
                on_end = self._take_end() if token == self._token else None
            if on_end is not None:
                on_end()

    def _wait_for_start(self, token, sid, monitor):
        """Wait until a tune of ``sid`` plays; ``False`` on a new start, abort or timeout."""

        for _ in range(START_POLLS):
            if token != self._token:
                return False
            if self._player.isPlayingAudio() and self._playing_tune(sid) is not None:
                return True
            if monitor.waitForAbort(START_POLL_SECONDS):
                return False
        return False

    def _tick(self, token, sid, max_seconds, on_info, monitor):
        """Update the info once per second until the tune ends or something else plays."""

        seen = None
        while token == self._token:
            tune = self._playing_tune(sid)
            if tune is None:
                return
            remaining = (play_seconds(sid.length_of(tune), max_seconds)
                         - self._player.getTime())
            with self._lock:
                if token != self._token:
                    return
                self._current = (sid, tune)
            title = format_sid_title(sid.name, tune, sid.songs, sid.gamename)
            on_info(format_vgm_status(title, remaining))
            # right after a change of tune the time can still be the old one
            if remaining <= 0 and tune == seen:
                self._player.stop()
                return
            seen = tune
            if monitor.waitForAbort(TICK_SECONDS):
                return


def _minutes(seconds):
    seconds = round(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def relative_sid_path(art):
    """Return the path of a SID artwork row relative to ``C64Music``."""

    path = art['relative_path']
    prefix = f"{C64MUSIC_DIR}/"
    return path[len(prefix):] if path.startswith(prefix) else path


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
        header = read_sid_header(local_path)
        songs, start = max(header.songs, 1), header.start_song
        name, author = header.name or stem, header.author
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

    A VGM that plays refuses the start silently. A failure is reported with
    one notification.
    """

    emulation = ctx.services.emulation
    if emulation is not None and (emulation.playvgm or emulation.playrandomvgm):
        log("UMSA gui: SID start refused, a VGM plays", level='debug')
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
