"""Kodi adapter of Core: profile paths, settings, shared window properties, notifications, music.

The only module of the Core add-on that imports Kodi.
"""

import dataclasses
import os
from typing import Callable, List, Optional
from urllib.parse import quote

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from umsa_core import CoreDataPaths, SharedSettings, ShutdownRequested, log
from umsa_core.abort import Wait
from umsa_core.archive_cache import ArchiveCache
from umsa_core.spc_tunes import spc_members
from umsa_core.window_properties import (
    EMULATOR_RUNNING_PROPERTY,
    FRONTEND_RUNNING_PROPERTY,
    FRONTEND_WINDOW_PROPERTY,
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
VGM_ACTION_METHOD = "UMSA.VGM.Action"

SOFTWARE_OPEN_METHOD = "UMSA.Software.Open"
FRONTEND_CLOSE_METHOD = "UMSA.Frontend.Close"

# Used for extracted ROMs/CHDs when the rom_temp_dir setting is empty.
DEFAULT_ROM_TEMP_DIR = "special://temp/umsa"

# Folder of the archive cache (images, manuals and videos extracted from archives).
MEDIA_CACHE_DIR = "special://temp/umsa_media/"

VFSRAR_ADDON_ID = "vfs.rar"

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
    inhibited. The frontend calls this once when it starts - no UMSA
    screensaver is alive then (its dialogs are modal and take every input).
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
        mode=settings.media_cache_mode, publish=_publish_through_kodi)


def _publish_through_kodi(part: str, target: str) -> None:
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


def vgm_in_kodi_player() -> bool:
    """Return whether the published music runs in Kodi's own player."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(VGM_KODI_PLAYER_PROPERTY) == "true"


def send_vgm_action(action: str) -> None:
    """Ask the add-on owning the VGM process to run a control action.

    ``NotifyAll(sender, message)`` announces the message as
    ``Other.<message>``, so the action is appended to the method name and
    parsed back with :func:`parse_vgm_action_method`.
    """

    xbmc.executebuiltin(f"NotifyAll({VGM_SENDER},{VGM_ACTION_METHOD}.{action})")


def parse_vgm_action_method(method: str):
    """Return the VGM action of an ``onNotification`` method, else ``None``."""

    marker = f"{VGM_ACTION_METHOD}."
    index = method.find(marker)
    if index < 0:
        return None
    return method[index + len(marker):]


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

    def start(self, collection, tune: int, max_seconds: float, single: bool = False) -> None:
        """Fill the music playlist with every tune and play from ``tune`` on.

        With ``single`` the playlist holds only ``tune``.
        """

        playlist = self._playlist_factory(xbmc.PLAYLIST_MUSIC)
        playlist.clear()
        numbers = [tune] if single else range(1, collection.songs + 1)
        for number in numbers:
            playlist.add(collection.kodi_url(number), _tune_item(collection, number))
        self._player.play(playlist, startpos=0 if single else tune - 1)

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
        """Return the play time of the current tune in seconds."""

        return self._player.getTime()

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

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({VFSRAR_ADDON_ID}) + System.AddonIsEnabled({VFSRAR_ADDON_ID})"))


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

    def read_member_head(self, archive: str, member: str, size: int) -> Optional[bytes]:
        """Return the first ``size`` bytes of ``member`` read through ``vfs.rar``."""

        handle = xbmcvfs.File(f"{_rar_url(archive)}{member}")
        try:
            return bytes(handle.readBytes(size))
        finally:
            handle.close()
