"""Add-on handle and paths shared by the UMSA frontend workflows.

The Kodi add-on handle is created once here so that the workflow modules and
``gui.py`` share a single instance (as before the split).
"""

import xbmcaddon
from umsa_core.window_properties import FRONTEND_ADDON_ID
from umsa_core_kodi import get_core_machine_pictures

ADDON = xbmcaddon.Addon(id=FRONTEND_ADDON_ID)
ADDON_PATH = ADDON.getAddonInfo("path")
MACHINE_PICTURES = get_core_machine_pictures()
