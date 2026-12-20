"""The music player of UMSA: the script of the Kodi favourite "UMSA Music Player".

Kodi runs a script favourite as ``RunScript("<path>")`` without arguments, so
this file does one thing only: it shows the music player dialog. Works without
the frontend; the music service of this add-on plays.
"""

import os
import sys

import xbmc
import xbmcaddon

ADDON = xbmcaddon.Addon(id="script.module.umsa.core")
sys.path.append(os.path.join(ADDON.getAddonInfo("path"), "lib"))

# Imported after the lib path is on sys.path.
from umsa_core import set_log  # noqa: E402
from umsa_core.music.controller import MusicSettings  # noqa: E402
from umsa_core.settings import resolve_mame_exe  # noqa: E402
from umsa_core_kodi import (  # noqa: E402
    get_core_data_paths,
    get_core_settings,
    make_abort_wait,
    run_music_player,
)

LOG_LEVELS = {"debug": xbmc.LOGDEBUG, "info": xbmc.LOGINFO,
              "warning": xbmc.LOGWARNING, "error": xbmc.LOGERROR}


def _log(*args, level="debug"):
    """Write a Core log line to the Kodi log."""

    xbmc.log(" ".join(map(str, args)), LOG_LEVELS.get(level, xbmc.LOGDEBUG))


def main():
    """Show the music player dialog with the current Core settings; waits for a new playlist."""

    set_log(_log)
    shared = get_core_settings()
    settings = MusicSettings()
    settings.apply(shared, get_core_data_paths().data_dir,
                   resolve_mame_exe(shared.mame_exe, platform=sys.platform))
    return run_music_player(settings, make_abort_wait(xbmc.Monitor()))


if __name__ == "__main__":
    main()
