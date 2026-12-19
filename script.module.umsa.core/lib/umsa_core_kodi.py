"""Kodi adapter of Core: profile paths, settings, shared window properties, notifications, music.

The only module of the Core add-on that imports Kodi.
"""

import dataclasses
import json
import os
import threading
from typing import Callable, List, Optional, Tuple
from urllib.parse import quote

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from umsa_core import CoreDataPaths, SharedSettings, ShutdownRequested, log
from umsa_core.abort import Wait
from umsa_core.archive_cache import ArchiveCache
from umsa_core.music.controller import (
    NOTICE_EMULATOR_RUNNING,
    NOTICE_FAVORITE_CHANGED,
    NOTICE_PLAY_FAILED,
)
from umsa_core.music.favorites import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_REMOVED,
)
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.playlist import (
    NOTICE_FAVORITE_FAILED,
    NOTICE_NO_FAVORITES,
    NOTICE_NOTHING_FOUND,
    NOTICE_STARTING,
)
from umsa_core.settings import VGM_BACKEND_ADDON
from umsa_core.spc_tunes import spc_members
from umsa_core.window_properties import (
    EMULATOR_RUNNING_PROPERTY,
    FRONTEND_RUNNING_PROPERTY,
    FRONTEND_WINDOW_PROPERTY,
    MUSIC_ACTIVE_PROPERTY,
    MUSIC_COMMAND_METHOD,
    MUSIC_EVENT_FAVORITE_CHANGED,
    MUSIC_EVENT_METHOD,
    MUSIC_KIND_PROPERTY,
    SCREENSAVER_MANUAL_PROPERTY,
    SCREENSAVER_MODE_PROPERTY,
    SCREENSAVER_RUNNING_PROPERTY,
    SHARED_WINDOW_ID,
    VGM_INFO_PROPERTY,
    VGM_KODI_PLAYER_PROPERTY,
    VGM_PLAYING_PROPERTY,
)

CORE_ADDON_ID = "script.module.umsa.core"

VGM_SENDER = CORE_ADDON_ID

SOFTWARE_OPEN_METHOD = "UMSA.Software.Open"
FRONTEND_CLOSE_METHOD = "UMSA.Frontend.Close"

# Used for extracted ROMs/CHDs when the rom_temp_dir setting is empty.
DEFAULT_ROM_TEMP_DIR = "special://temp/umsa"

# Folder of the archive cache (images, manuals and videos extracted from archives).
MEDIA_CACHE_DIR = "special://temp/umsa_media/"

VFSRAR_ADDON_ID = "vfs.rar"
SIDPLAY_ADDON_ID = "audiodecoder.sidplay"
GME_ADDON_ID = "audiodecoder.gme"
SNESAPU_ADDON_ID = "audiodecoder.snesapu"

# Script command of maintenance.py that stops all music (the Kodi favourite runs stop_music.py).
STOP_MUSIC_COMMAND = "stop_music"
# What the monitor of the music service queues for a settings change.
MUSIC_SETTINGS_CHANGED = ("", None)

# Core strings.po ids of the music service.
S_STOP_MUSIC_TITLE = 30421
S_VGM_FAVORITES = 30424
S_SID_FAVORITES = 30425
S_SPC_FAVORITES = 30426
S_FAVORITE_ADDED = 30427
S_FAVORITE_REMOVED = 30428
S_FAVORITE_EXISTS = 30429
S_NO_FAVORITES = 30430
S_MUSIC_FAILED = 30431
S_NOTHING_FOUND = 30432
S_FAVORITE_FAILED = 30433
S_SEE_LOG = 30434
S_EMULATOR_RUNNING = 30435
S_MUSIC_STARTING = 30436
S_MUSIC_FAVORITES = 30437

_FAVORITE_HEADINGS = {KIND_VGM: S_VGM_FAVORITES, KIND_SID: S_SID_FAVORITES,
                      KIND_SPC: S_SPC_FAVORITES}
_FAVORITE_MESSAGES = {NOTICE_FAVORITE_ADDED: S_FAVORITE_ADDED,
                      NOTICE_FAVORITE_REMOVED: S_FAVORITE_REMOVED,
                      NOTICE_FAVORITE_EXISTS: S_FAVORITE_EXISTS}
# event -> (heading, message, xbmcgui icon name, milliseconds)
_MUSIC_NOTICES = {
    NOTICE_NOTHING_FOUND: (S_MUSIC_FAILED, S_NOTHING_FOUND, "NOTIFICATION_ERROR", 6000),
    NOTICE_FAVORITE_FAILED: (S_FAVORITE_FAILED, S_SEE_LOG, "NOTIFICATION_ERROR", 6000),
    NOTICE_EMULATOR_RUNNING: (S_MUSIC_FAILED, S_EMULATOR_RUNNING, "NOTIFICATION_WARNING", 4000),
    NOTICE_PLAY_FAILED: (S_MUSIC_FAILED, S_SEE_LOG, "NOTIFICATION_ERROR", 6000),
}

# Kodi's ZipManager reads ZIP64 archives since 22 (Piers).
FIRST_KODI_WITH_ZIP64 = 22


def _recompute_screensaver_inhibition() -> None:
    """Inhibit Kodi's screensaver while an emulator or a manual UMSA screensaver runs.

    ``InhibitScreensaver(false)`` is sent only when no reason remains.
    """
    window = xbmcgui.Window(SHARED_WINDOW_ID)
    emulator_active = window.getProperty(EMULATOR_RUNNING_PROPERTY) == "true"
    screensaver_manual_active = window.getProperty(SCREENSAVER_MANUAL_PROPERTY) == "true"

    if emulator_active or screensaver_manual_active:
        xbmc.executebuiltin("InhibitScreensaver(true)")
    else:
        xbmc.executebuiltin("InhibitScreensaver(false)")


def set_emulator_running(running: bool) -> None:
    """Set or clear the emulator-running property and recompute the inhibition."""
    window = xbmcgui.Window(SHARED_WINDOW_ID)
    if running:
        window.setProperty(EMULATOR_RUNNING_PROPERTY, "true")
    else:
        window.clearProperty(EMULATOR_RUNNING_PROPERTY)
    _recompute_screensaver_inhibition()


def is_emulator_running() -> bool:
    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(EMULATOR_RUNNING_PROPERTY) == "true"


def set_screensaver_manual(manual: bool) -> None:
    """Set or clear the manual-screensaver property and recompute the inhibition.

    Manual means started by the user via ``RunScript``, not Kodi's idle
    screensaver. Only the screensaver itself sets it.
    """
    window = xbmcgui.Window(SHARED_WINDOW_ID)
    if manual:
        window.setProperty(SCREENSAVER_MANUAL_PROPERTY, "true")
    else:
        window.clearProperty(SCREENSAVER_MANUAL_PROPERTY)
    _recompute_screensaver_inhibition()


def clear_stale_screensaver_state() -> None:
    """Drop screensaver window properties a killed screensaver left behind.

    The screensaver clears ``Running``, ``Mode`` and ``Manual`` when it ends.
    After a hard kill they stay set until Kodi restarts: every later start
    reports another active instance and Kodi's idle screensaver stays
    inhibited. The frontend calls this once when it starts. A screensaver
    that starts the frontend clears its flags first; a flag found here
    belongs to a killed screensaver.
    """
    window = xbmcgui.Window(SHARED_WINDOW_ID)
    names = (
        SCREENSAVER_RUNNING_PROPERTY,
        SCREENSAVER_MODE_PROPERTY,
        SCREENSAVER_MANUAL_PROPERTY,
    )
    stale = [name for name in names if window.getProperty(name)]
    if not stale:
        return
    xbmc.log(
        f"UMSA core: clearing stale screensaver state: {', '.join(stale)}",
        xbmc.LOGWARNING,
    )
    for name in stale:
        window.clearProperty(name)
    _recompute_screensaver_inhibition()


def get_core_data_paths(create: bool = True) -> CoreDataPaths:
    addon = xbmcaddon.Addon(id=CORE_ADDON_ID)
    profile_path = xbmcvfs.translatePath(addon.getAddonInfo("profile"))
    return CoreDataPaths(profile_path, create=create)


def get_core_vgmplay_script() -> str:
    addon = xbmcaddon.Addon(id=CORE_ADDON_ID)
    addon_path = xbmcvfs.translatePath(addon.getAddonInfo("path"))
    return os.path.join(addon_path, "resources", "vgmplay.lua")


def get_core_settings() -> SharedSettings:
    """Return all UMSA settings (they are owned by the Core add-on).

    An empty ``rom_temp_dir`` is replaced by the Kodi temp folder.
    """

    values = xbmcaddon.Addon(id=CORE_ADDON_ID).getSettings()
    settings = SharedSettings.from_settings(
        values.getBool, values.getInt, values.getString)
    if not settings.rom_temp_dir:
        settings = dataclasses.replace(
            settings, rom_temp_dir=xbmcvfs.translatePath(DEFAULT_ROM_TEMP_DIR))
    return settings


def get_archive_cache(settings: Optional[SharedSettings] = None) -> ArchiveCache:
    """Return the archive cache in Kodi's temp folder.

    The size limit is the setting ``media_cache_mb``, the mode ``media_cache_mode``; ``settings`` defaults to
    :func:`get_core_settings`. The cache knows whether this Kodi reads ZIP64
    archives. The caller closes the cache (``close()``).
    """

    if settings is None:
        settings = get_core_settings()
    return ArchiveCache(
        xbmcvfs.translatePath(MEDIA_CACHE_DIR), settings.media_cache_mb * 2**20,
        kodi_reads_zip64=kodi_major_version() >= FIRST_KODI_WITH_ZIP64,
        mode=settings.media_cache_mode, publish=publish_through_kodi)


def publish_through_kodi(part: str, target: str) -> None:
    """Move a finished cache file to ``target`` through Kodi's VFS, else with ``os.replace``.

    Raises:
        OSError: Neither move worked.
    """

    # Kodi caches the listing of a folder it has read (playing a video from
    # umsa_media does) and then fails to open any file missing from that
    # listing; only its own rename adds the new file to it. A rename onto an
    # existing file can fail on Windows: os.replace overwrites.
    if not xbmcvfs.rename(part, target):
        os.replace(part, target)


def kodi_major_version() -> int:
    """Return the major version of the running Kodi, ``0`` when it is unknown."""

    # System.BuildVersion looks like "21.2 (21.2.0) Git:..." or "22.0-RC2 (...)".
    label = xbmc.getInfoLabel("System.BuildVersion")
    digits = ""
    for char in label.strip():
        if not char.isdigit():
            break
        digits += char
    return int(digits) if digits else 0


def open_core_settings() -> None:
    """Open the UMSA settings dialog and return when it is closed.

    Blocking, so a caller (the frontend) can read the settings again
    afterwards.
    """

    xbmcaddon.Addon(id=CORE_ADDON_ID).openSettings()


def set_frontend_running(running: bool) -> None:
    """Mark the frontend window as open/closed for the maintenance script."""

    window = xbmcgui.Window(SHARED_WINDOW_ID)
    if running:
        window.setProperty(FRONTEND_RUNNING_PROPERTY, "true")
    else:
        window.clearProperty(FRONTEND_RUNNING_PROPERTY)


def is_frontend_running() -> bool:
    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(
        FRONTEND_RUNNING_PROPERTY) == "true"


def set_frontend_window(window_id: int) -> None:
    """Publish the id of the open frontend window; ``0`` clears it."""

    window = xbmcgui.Window(SHARED_WINDOW_ID)
    if window_id:
        window.setProperty(FRONTEND_WINDOW_PROPERTY, str(int(window_id)))
    else:
        window.clearProperty(FRONTEND_WINDOW_PROPERTY)


def get_frontend_window() -> int:
    """Return the published frontend window id, ``0`` when unset or invalid."""

    value = xbmcgui.Window(SHARED_WINDOW_ID).getProperty(FRONTEND_WINDOW_PROPERTY)
    try:
        return max(int(value), 0)
    except ValueError:
        return 0


def is_screensaver_running() -> bool:
    return bool(xbmcgui.Window(SHARED_WINDOW_ID).getProperty(
        SCREENSAVER_RUNNING_PROPERTY))


def request_frontend_close() -> None:
    xbmc.executebuiltin(f"NotifyAll({VGM_SENDER},{FRONTEND_CLOSE_METHOD})")


def is_frontend_close_method(method: str) -> bool:
    return method.endswith(FRONTEND_CLOSE_METHOD)


def publish_vgm_info(text: str, show: bool = True, kodi_player: bool = False) -> None:
    """Publish the VGM info text and the playing flags on the shared window.

    The playing flag is always set, so the screensaver reacts to the VGM
    control keys also when the setting hides the text. ``kodi_player`` says
    that the music runs in Kodi's own player, which a video would end.
    """

    window = xbmcgui.Window(SHARED_WINDOW_ID)
    window.setProperty(VGM_PLAYING_PROPERTY, "true")
    if kodi_player:
        window.setProperty(VGM_KODI_PLAYER_PROPERTY, "true")
    else:
        window.clearProperty(VGM_KODI_PLAYER_PROPERTY)
    if show and text:
        window.setProperty(VGM_INFO_PROPERTY, text)
    else:
        window.clearProperty(VGM_INFO_PROPERTY)


def clear_vgm_info() -> None:
    window = xbmcgui.Window(SHARED_WINDOW_ID)
    window.clearProperty(VGM_INFO_PROPERTY)
    window.clearProperty(VGM_PLAYING_PROPERTY)
    window.clearProperty(VGM_KODI_PLAYER_PROPERTY)


def vgm_active() -> bool:
    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(VGM_PLAYING_PROPERTY) == "true"


def music_active() -> bool:
    """Return whether the music service publishes music (``UMSA.Music.Active``)."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(MUSIC_ACTIVE_PROPERTY) == "true"


def music_kind() -> str:
    """Return the kind of the music that plays (``vgm``, ``sid``, ``spc``), ``''`` for none."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(MUSIC_KIND_PROPERTY)


def vgm_in_kodi_player() -> bool:
    """Return whether the published music runs in Kodi's own player."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(VGM_KODI_PLAYER_PROPERTY) == "true"


def send_software_open(software_id: int) -> None:
    """Ask a running frontend to select and display a software item.

    Announced as ``Other.<method>.<id>`` and parsed back with
    :func:`parse_software_open_method`.
    """

    xbmc.executebuiltin(
        f"NotifyAll({VGM_SENDER},{SOFTWARE_OPEN_METHOD}.{int(software_id)})")


def parse_software_open_method(method: str):
    """Return the software id of an ``onNotification`` method, else ``None``."""

    marker = f"{SOFTWARE_OPEN_METHOD}."
    index = method.find(marker)
    if index < 0:
        return None
    value = method[index + len(marker):]
    try:
        return int(value)
    except ValueError:
        return None


def make_abort_wait(monitor=None):
    """Return an abort-aware ``wait(milliseconds) -> bool`` for Core loops.

    Positive durations wait through ``Monitor.waitForAbort``; zero or negative
    durations poll ``Monitor.abortRequested``. Pass the caller's own monitor;
    without one a new ``xbmc.Monitor`` is used.
    """

    if monitor is None:
        monitor = xbmc.Monitor()

    def wait(milliseconds):
        if milliseconds <= 0:
            return bool(monitor.abortRequested())
        return bool(monitor.waitForAbort(max(0, milliseconds) / 1000.0))

    return wait


def _tune_item(collection, tune: int) -> "xbmcgui.ListItem":
    """Return the playlist item of one tune with its music info tag."""

    item = xbmcgui.ListItem(collection.label_of(tune), path=collection.kodi_url(tune))
    tag = item.getMusicInfoTag()
    tag.setTitle(collection.title_of(tune))
    tag.setArtist(collection.artist)
    length = collection.length_of(tune)
    if length:
        tag.setDuration(round(length))
    return item


# JSON-RPC id of Kodi's music playlist (``xbmc.PLAYLIST_MUSIC``).
_MUSIC_PLAYLIST_ID = 0


def _remove_music_playlist_item(position: int) -> bool:
    """Remove the item at ``position`` of the music playlist; return whether Kodi did.

    JSON-RPC ``Playlist.Remove`` goes through Kodi's playlist player, which
    moves its current position along and never removes the playing item;
    ``xbmc.PlayList.remove`` would leave the position pointing one item too far.
    """

    answer = _execute_jsonrpc(
        "Playlist.Remove", {"playlistid": _MUSIC_PLAYLIST_ID, "position": position})
    if answer.get("result") == "OK":
        return True
    log(f"UMSA kodi: music playlist item {position} not removed: {answer.get('error')}",
        level='warning')
    return False


class KodiMusicBackend:
    """Play tunes of the music session through Kodi's player (for a SID: ``audiodecoder.sidplay``).

    All tunes go into the music playlist, so Kodi's own keys move between
    them. The decoder plays every tune 4 minutes; the ticker of the session
    stops it earlier. Kodi's stop key ends its playback without the session
    asking for it (``external_stop``).
    """

    external_stop = True

    def __init__(self, player: "xbmc.Player", playlist_factory: Callable[[int], "xbmc.PlayList"]):
        self._player = player
        self._playlist_factory = playlist_factory
        # start() refills the playlist that append() extends (ticker thread).
        self._lock = threading.Lock()

    def start(self, collection, tune: int, max_seconds: float, single: bool = False) -> None:
        """Fill the music playlist with every tune and play from ``tune`` on.

        With ``single`` the playlist holds only ``tune``.
        """

        with self._lock:
            playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
            playlist.clear()
            numbers = [tune] if single else range(1, collection.songs + 1)
            for number in numbers:
                playlist.add(collection.kodi_url(number), _tune_item(collection, number))
            self._player.play(playlist, startpos=0 if single else tune - 1)

    def append(self, collection, tune: int) -> None:
        """Add ``tune`` to the end of the music playlist; the playing item goes on.

        The items before the playing one are removed first, so the playlist
        holds only the playing and the queued tune: a skip back plays no old
        title the session no longer knows.
        """

        with self._lock:
            playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
            for _ in range(max(0, playlist.getposition())):
                if not _remove_music_playlist_item(0):
                    break
            playlist.add(collection.kodi_url(tune), _tune_item(collection, tune))

    def playing_tune(self, collection) -> Optional[int]:
        """Return the tune of ``collection`` that Kodi plays, ``None`` for any other file."""

        try:
            url = self._player.getPlayingFile()
        except RuntimeError:
            return None
        if not url:
            return None
        return collection.tune_of_url(url)

    def elapsed(self) -> float:
        """Return the play time of the current tune in seconds, ``0.0`` when Kodi plays nothing."""

        try:
            return self._player.getTime()
        except RuntimeError:
            # Kodi raises when nothing plays (the tune ended since playing_tune).
            return 0.0

    def is_playing(self) -> bool:
        """Return whether Kodi plays audio."""

        return self._player.isPlayingAudio()

    def next(self, collection) -> None:
        """Let Kodi play the next playlist item."""

        self._player.playnext()

    def stop(self) -> None:
        """Stop Kodi's player."""

        self._player.stop()

    def exit_note(self) -> str:
        """Return no exit note: Kodi's player has no exit code."""

        return ''

    def reap(self, wait=None) -> None:
        """Do nothing: Kodi owns its player."""


def rar_vfs_available() -> bool:
    """Return whether Kodi's RAR VFS (``vfs.rar``) is installed and enabled; checked at call time."""

    return _addon_enabled(VFSRAR_ADDON_ID)


def _rar_url(archive: str) -> str:
    """Return the ``rar://`` URL of the root of ``archive`` (Kodi encodes the archive path)."""

    return f"rar://{quote(archive, safe='')}/"


class KodiRarReader:
    """The RAR reader of ``umsa_core.music.spc`` through Kodi's ``vfs.rar``.

    Implements ``umsa_core.music.spc.RarReader``; a failing Kodi call raises
    and the caller falls back to the archive program.
    """

    def available(self) -> bool:
        return rar_vfs_available()

    def list_members(self, archive: str) -> Optional[List[str]]:
        """Return the ``.spc`` names of the archive root in ``vfs.rar`` order.

        ``None`` for sub-folders or no ``.spc`` member.
        """

        folders, files = xbmcvfs.listdir(_rar_url(archive))
        if folders:
            return None
        return [name for name in files if name.lower().endswith('.spc')] or None

    def copy_all(self, archive: str, target: str, wait: Optional[Wait]) -> bool:
        """Copy the ``.spc`` files of ``archive`` below ``target``; return whether any arrived.

        Folders inside the archive are recreated below ``target``. A copy that
        fails or gives an empty file is dropped.

        Raises:
            ShutdownRequested: ``wait(0)`` reports that Kodi shuts down.
        """

        copied = 0
        pending = [('', _rar_url(archive))]
        while pending:
            relative, url = pending.pop()
            folders, files = xbmcvfs.listdir(url)
            pending.extend((os.path.join(relative, name), f"{url}{name}/") for name in folders)
            for name in spc_members(files):
                if wait is not None and wait(0):
                    raise ShutdownRequested()
                destination = os.path.join(target, relative, name)
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                if xbmcvfs.copy(f"{url}{name}", destination) and os.path.getsize(destination) > 0:
                    copied += 1
                else:
                    log(f"UMSA kodi: vfs.rar could not copy {url}{name}", level='debug')
                    if os.path.exists(destination):
                        os.remove(destination)
        return copied > 0

    def copy_member(self, archive: str, member: str, target: str, wait: Optional[Wait]) -> bool:
        """Copy the one ``member`` of ``archive`` to ``target/member``.

        Returns:
            Whether a non-empty file arrived; an empty or failed copy is removed.

        Raises:
            ShutdownRequested: ``wait(0)`` reports that Kodi shuts down.
        """

        if wait is not None and wait(0):
            raise ShutdownRequested()
        url = f"{_rar_url(archive)}{member.replace(os.sep, '/')}"
        destination = os.path.join(target, member)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        if xbmcvfs.copy(url, destination) and os.path.getsize(destination) > 0:
            return True
        log(f"UMSA kodi: vfs.rar could not copy {url}", level='debug')
        if os.path.exists(destination):
            os.remove(destination)
        return False

    def read_member_head(self, archive: str, member: str, size: int) -> bytes:
        """Return the first ``size`` bytes of ``member`` read through ``vfs.rar``.

        Fewer bytes for a shorter member, ``b''`` when ``vfs.rar`` cannot read it.
        """

        handle = xbmcvfs.File(f"{_rar_url(archive)}{member}")
        try:
            return bytes(handle.readBytes(size))
        finally:
            handle.close()


# -- music service --------------------------------------------------------


def _tr(string_id: int, *args) -> str:
    """Return the Core text ``string_id`` with ``args`` filled in; a broken text stays unfilled."""

    text = xbmcaddon.Addon(id=CORE_ADDON_ID).getLocalizedString(string_id)
    try:
        return text.format(*args) if args else text
    except (IndexError, KeyError, ValueError):
        return text


def _execute_jsonrpc(method: str, params: dict) -> dict:
    """Run one JSON-RPC request through Kodi; return the answer, ``{}`` when unreadable."""

    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    answer = xbmc.executeJSONRPC(json.dumps(request))
    try:
        result = json.loads(answer)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def _notify_all(message: str, data: dict) -> bool:
    """Announce ``message`` with the JSON object ``data`` to every add-on; return whether Kodi took it.

    The builtin ``NotifyAll(sender,message,data)`` splits its arguments at
    every comma outside double quotes, so a JSON object would need Kodi's
    quoting rules. ``JSONRPC.NotifyAll`` carries ``data`` as JSON as it is
    (Kodi 21 schema: ``sender`` string, ``message`` string, ``data`` any).
    Python monitors receive it as ``onNotification(sender, "Other.<message>",
    <data as JSON>)``.
    """

    answer = _execute_jsonrpc(
        "JSONRPC.NotifyAll", {"sender": VGM_SENDER, "message": message, "data": data})
    if answer.get("result") == "OK":
        return True
    log(f"UMSA kodi: NotifyAll {message} failed: {answer.get('error')}", level='warning')
    return False


def send_music_command(name: str, data: Optional[dict] = None) -> bool:
    """Send the command ``name`` with the JSON object ``data`` to the music service.

    Sent through ``JSONRPC.NotifyAll`` (see :func:`_notify_all`), so commas,
    quotes and any unicode in ``data`` arrive unchanged; parsed back by
    :func:`parse_music_command`. There is no reply.
    """

    return _notify_all(f"{MUSIC_COMMAND_METHOD}.{name}", dict(data or {}))


def send_music_event(name: str, data: dict) -> bool:
    """Announce the event ``name`` of the music service (``UMSA.Music.Event.<name>``)."""

    return _notify_all(f"{MUSIC_EVENT_METHOD}.{name}", dict(data))


def is_music_favorite_changed(method: str) -> bool:
    """Return whether an ``onNotification`` method is the favourite event of the music service."""

    return method.endswith(f"{MUSIC_EVENT_METHOD}.{MUSIC_EVENT_FAVORITE_CHANGED}")


def parse_music_command(method: str, data: str) -> Optional[Tuple[str, dict]]:
    """Return ``(name, data)`` of a music command notification, else ``None``.

    Only ``UMSA.Music.Command.<name>`` counts. ``data`` is the JSON text of
    ``onNotification``; ``null`` or an empty text give ``{}``, anything but a
    JSON object drops the command.
    """

    marker = f"{MUSIC_COMMAND_METHOD}."
    index = method.find(marker)
    name = method[index + len(marker):] if index >= 0 else ""
    if not name:
        return None
    try:
        value = json.loads(data) if data else None
    except ValueError:
        log(f"UMSA kodi: music command {name} with broken data {data!r}", level='warning')
        return None
    if value is None:
        return name, {}
    if not isinstance(value, dict):
        log(f"UMSA kodi: music command {name} with data {data!r}, no object", level='warning')
        return None
    return name, value


def publish_music_state(state) -> None:
    """Publish a ``MusicState`` on the shared window: ``UMSA.Music.Active/Kind`` and the VGM info.

    The info and the Kodi-player flag go through :func:`publish_vgm_info`; an
    empty info or an inactive state clears them (:func:`clear_vgm_info`), so a
    late info of an ended playback does not show again.
    """

    window = xbmcgui.Window(SHARED_WINDOW_ID)
    if state.active:
        window.setProperty(MUSIC_ACTIVE_PROPERTY, "true")
    else:
        window.clearProperty(MUSIC_ACTIVE_PROPERTY)
    if state.kind:
        window.setProperty(MUSIC_KIND_PROPERTY, state.kind)
    else:
        window.clearProperty(MUSIC_KIND_PROPERTY)
    if state.active and state.info:
        publish_vgm_info(state.info, kodi_player=state.kodi_player)
    else:
        clear_vgm_info()


def clear_music_state() -> None:
    """Clear ``UMSA.Music.Active/Kind`` and the VGM info (start and end of the service)."""

    window = xbmcgui.Window(SHARED_WINDOW_ID)
    window.clearProperty(MUSIC_ACTIVE_PROPERTY)
    window.clearProperty(MUSIC_KIND_PROPERTY)
    clear_vgm_info()


def notify_music(event: str, **data) -> None:
    """Show an event of the music controller as a Kodi notification.

    ``NOTICE_FAVORITE_CHANGED`` becomes the event ``UMSA.Music.Event.favorite_changed``
    (no notification), ``NOTICE_STARTING`` the music info "Starting...".
    Runs on any thread: Kodi accepts notifications from every Python thread.
    """

    if event == NOTICE_FAVORITE_CHANGED:
        send_music_event(event, data)
        return
    if event == NOTICE_STARTING:
        publish_vgm_info(_tr(S_MUSIC_STARTING))
        return
    if event in _FAVORITE_MESSAGES or event == NOTICE_NO_FAVORITES:
        heading = _FAVORITE_HEADINGS.get(data.get("kind"), S_MUSIC_FAVORITES)
        message = _FAVORITE_MESSAGES.get(event, S_NO_FAVORITES)
        notice = (heading, message, "NOTIFICATION_INFO", 3000)
    else:
        notice = _MUSIC_NOTICES.get(event)
    if notice is None:
        log(f"UMSA kodi: music event {event} has no notification", level='debug')
        return
    heading, message, icon, milliseconds = notice
    xbmcgui.Dialog().notification(
        _tr(heading), _tr(message, data.get("title", "")), getattr(xbmcgui, icon),
        milliseconds, False)


class MusicServiceMonitor(xbmc.Monitor):
    """The monitor of the music service: queues the commands and settings changes.

    Kodi calls ``onNotification`` and ``onSettingsChanged`` inside the wait of
    the service loop, so they only put ``(name, data)`` of a music command or
    :data:`MUSIC_SETTINGS_CHANGED` into ``requests`` (a ``queue.Queue``); the
    loop runs them.
    """

    def __init__(self, requests):
        super().__init__()
        self.requests = requests

    def onNotification(self, sender, method, data):
        """Queue a music command; everything else is ignored."""

        command = parse_music_command(method, data)
        if command is not None:
            self.requests.put(command)

    def onSettingsChanged(self):
        """Queue a reload of the settings."""

        self.requests.put(MUSIC_SETTINGS_CHANGED)


def _addon_enabled(addon_id: str) -> bool:
    """Return whether the add-on is installed and enabled; checked at call time."""

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({addon_id}) + System.AddonIsEnabled({addon_id})"))


class KodiMusicPlayers:
    """The music players the service can use, checked at call time.

    ``settings()`` returns the current ``MusicSettings`` of the controller. A
    set command line player has priority over the decoder add-ons; GME plays
    the VGMs when it is chosen, or when neither a VGM player nor MAME is set.
    """

    def __init__(self, settings: Callable[[], object]):
        self._settings = settings
        self._missing_gme_logged = False

    def sid_playable(self) -> bool:
        return bool(self._settings().sidplay_exe) or _addon_enabled(SIDPLAY_ADDON_ID)

    def spc_playable(self) -> bool:
        return (bool(self._settings().spcplay_exe) or _addon_enabled(SNESAPU_ADDON_ID)
                or _addon_enabled(GME_ADDON_ID))

    def spc_direct_rsn(self) -> bool:
        return not self._settings().spcplay_exe and _addon_enabled(SNESAPU_ADDON_ID)

    def vgm_addon(self) -> bool:
        """Return whether the GME add-on plays the VGMs instead of MAME.

        A chosen but missing add-on is logged once per instance and leaves
        MAME selected.
        """

        settings = self._settings()
        if settings.vgm_backend == VGM_BACKEND_ADDON:
            if _addon_enabled(GME_ADDON_ID):
                return True
            if not self._missing_gme_logged:
                self._missing_gme_logged = True
                log(f"UMSA kodi: VGM backend is {GME_ADDON_ID}, but it is not installed: MAME plays",
                    level='info')
            return False
        if settings.vgmplay_exe or settings.mame_exe:
            return False
        return _addon_enabled(GME_ADDON_ID)


STOP_MUSIC_SCRIPT = "stop_music.py"


def stop_music_script_path() -> str:
    return os.path.join(xbmcvfs.translatePath(xbmcaddon.Addon(id=CORE_ADDON_ID).getAddonInfo("path")),
                        STOP_MUSIC_SCRIPT)


def _has_favourite(title: str, script: str) -> bool:
    """Return whether Kodi has a favourite named ``title`` that runs ``script``.

    Kodi reports the path of a script favourite as the parameter of its
    ``RunScript``, possibly with a ``script://`` prefix.
    """

    answer = _execute_jsonrpc("Favourites.GetFavourites", {"properties": ["path"]})
    favourites = (answer.get("result") or {}).get("favourites") or []
    return any(entry.get("title") == title and str(entry.get("path") or "").endswith(script)
               for entry in favourites)


def add_stop_music_favourite() -> bool:
    """Add the Kodi favourite "UMSA: Stop music" that runs the Core script ``stop_music.py``.

    Kodi turns a ``"script"`` favourite into ``RunScript("<path>")`` with the
    whole path as one quoted parameter, so a script argument would not
    survive; the script file needs none. ``Favourites.AddFavourite`` adds or
    *removes* (Kodi toggles a favourite that exists), so an existing
    favourite of that title and script is kept and counts as success::

        {"title": "UMSA: Stop music", "type": "script",
         "path": "/storage/.kodi/addons/script.module.umsa.core/stop_music.py"}

    Returns:
        Whether the favourite exists afterwards.
    """

    title = _tr(S_STOP_MUSIC_TITLE)
    script = stop_music_script_path()
    if _has_favourite(title, script):
        return True
    answer = _execute_jsonrpc("Favourites.AddFavourite",
                              {"title": title, "type": "script", "path": script})
    if answer.get("result") == "OK":
        return True
    log(f"UMSA kodi: favourite not added: {answer.get('error')}", level='warning')
    return False
