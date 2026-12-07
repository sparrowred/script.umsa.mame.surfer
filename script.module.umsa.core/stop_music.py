"""Stop all music of the UMSA music service: the script of the Kodi favourite "UMSA: Stop music".

Kodi runs a script favourite as ``RunScript("<path>")`` without arguments, so
this file does one thing only.
"""

import os
import sys

import xbmcaddon

ADDON = xbmcaddon.Addon(id="script.module.umsa.core")
sys.path.append(os.path.join(ADDON.getAddonInfo("path"), "lib"))

# Imported after the lib path is on sys.path.
from umsa_core.window_properties import MUSIC_COMMAND_STOP_ALL  # noqa: E402
from umsa_core_kodi import send_music_command  # noqa: E402

if __name__ == "__main__":
    send_music_command(MUSIC_COMMAND_STOP_ALL)
