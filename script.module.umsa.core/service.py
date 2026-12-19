"""Music service of UMSA: the ``xbmc.service`` of the Core add-on, started at login.

Owns the music playback of the Kodi session (MAME VGM, SID, SPC, the random
playlist). Commands arrive as ``NotifyAll`` notifications
``UMSA.Music.Command.<name>``; the monitor only queues them and this loop runs
them on the Kodi-free ``MusicController``. No database is opened before the
first command.
"""

import os
import queue
import sys

import xbmc
import xbmcaddon

ADDON = xbmcaddon.Addon(id="script.module.umsa.core")
sys.path.append(os.path.join(ADDON.getAddonInfo("path"), "lib"))

# Imported after the lib path is on sys.path.
from umsa_core import set_log  # noqa: E402
from umsa_core.music import MusicSession, ProcessMusicBackend  # noqa: E402
from umsa_core.music.controller import MusicController, vgm_playback_settings  # noqa: E402
from umsa_core.music.process_player import MusicProcessPlayer, sidplay_command, spcplay_command  # noqa: E402
from umsa_core.music.vgm.playback import VgmPlayback  # noqa: E402
from umsa_core_kodi import (  # noqa: E402
    MUSIC_SETTINGS_CHANGED,
    KodiMusicBackend,
    KodiMusicPlayers,
    KodiRarReader,
    MusicServiceMonitor,
    clear_music_state,
    get_archive_cache,
    get_core_data_paths,
    get_core_settings,
    get_core_vgmplay_script,
    is_emulator_running,
    make_abort_wait,
    notify_music,
    publish_music_state,
)

# Seconds between two looks at the command queue.
POLL_SECONDS = 0.2
# Seconds the VGM worker gets to end when Kodi quits.
SHUTDOWN_TIMEOUT = 2.0
LOG_LEVELS = {"debug": xbmc.LOGDEBUG, "info": xbmc.LOGINFO,
              "warning": xbmc.LOGWARNING, "error": xbmc.LOGERROR}


def _log(*args, level="debug"):
    """Write a Core log line to the Kodi log."""

    xbmc.log(" ".join(map(str, args)), LOG_LEVELS.get(level, xbmc.LOGDEBUG))


class MusicService:
    """The objects of the service and the loop that runs the queued commands."""

    def __init__(self):
        """Build the playback objects from the Core settings; nothing plays yet."""

        self.requests = queue.Queue()
        self.monitor = MusicServiceMonitor(self.requests)
        self.settings = get_core_settings()
        self.cache = get_archive_cache(self.settings)
        wait = make_abort_wait(self.monitor)
        self.vgm = VgmPlayback(vgmlua_script=get_core_vgmplay_script(),
                               **vgm_playback_settings(self.settings))
        process_backends = {
            "sid": ProcessMusicBackend(
                MusicProcessPlayer(sidplay_command), lambda: self.settings.sidplay_exe),
            "spc": ProcessMusicBackend(
                MusicProcessPlayer(spcplay_command), lambda: self.settings.spcplay_exe)}
        session = MusicSession(
            KodiMusicBackend(xbmc.Player(), xbmc.PlayList), wait,
            process_backends=process_backends, use_process=self._use_process_player)
        players = KodiMusicPlayers(lambda: self.controller.settings)
        self.controller = MusicController(
            self.settings, get_core_data_paths(create=True), self.vgm, session,
            lambda: self.cache, KodiRarReader(), wait, publish_music_state, notify_music,
            is_emulator_running, sid_playable=players.sid_playable,
            spc_playable=players.spc_playable, vgm_addon=players.vgm_addon,
            spc_direct_rsn=players.spc_direct_rsn, process_backends=process_backends)

    def _use_process_player(self, kind):
        """Return whether music of ``kind`` plays through its command line player."""

        if kind == "sid":
            return bool(self.settings.sidplay_exe)
        if kind == "spc":
            return bool(self.settings.spcplay_exe)
        return False

    def run(self):
        """Run the queued commands until Kodi quits, then stop all music."""

        clear_music_state()
        _log("UMSA music service: started", level="info")
        try:
            while not self.monitor.waitForAbort(POLL_SECONDS):
                self._drain()
        finally:
            self.controller.shutdown(timeout=SHUTDOWN_TIMEOUT)
            clear_music_state()
            self.cache.close()
            _log("UMSA music service: stopped", level="info")

    def _drain(self):
        """Run every queued command and settings reload."""

        while True:
            try:
                request = self.requests.get_nowait()
            except queue.Empty:
                return
            try:
                if request is MUSIC_SETTINGS_CHANGED:
                    self._reload_settings()
                else:
                    self.controller.handle(*request)
            except Exception as error:  # noqa: BLE001 - one failed command must not end the service
                _log(f"UMSA music service: {request[0] or 'settings'} failed: {error}",
                     level="error")

    def _reload_settings(self):
        """Read the Core settings again; they apply from the next title.

        The controller takes them first, so a failure leaves service and
        controller on the old settings.
        """

        settings = get_core_settings()
        self.controller.apply_settings(settings)
        self.settings = settings
        old_cache, self.cache = self.cache, get_archive_cache(settings)
        old_cache.close()


if __name__ == "__main__":
    set_log(_log)
    MusicService().run()
