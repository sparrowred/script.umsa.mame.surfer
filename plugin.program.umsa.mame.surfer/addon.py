"""Kodi-managed frontend entry point."""

import os
import sys

import xbmc
import xbmcaddon
from umsa_core.window_properties import FRONTEND_ADDON_ID

xbmc.log(f"UMSA MAME surfer: startup - sys.argv: {sys.argv}")

COMMAND = sys.argv[1] if len(sys.argv) > 1 else None

if COMMAND in (None, "select_software"):
    addon = xbmcaddon.Addon(id=FRONTEND_ADDON_ID)
    sys.path.append(os.path.join(addon.getAddonInfo("path"), "resources", "lib"))
    import gui
    gui.main()
else:
    xbmc.log(f"UMSA MAME surfer: unknown action: {COMMAND}")
xbmc.log("UMSA MAME surfer: stopped")
