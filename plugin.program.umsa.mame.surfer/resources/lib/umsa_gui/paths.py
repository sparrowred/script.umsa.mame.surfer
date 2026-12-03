"""Add-on handle and paths shared by the UMSA frontend workflows.

The Kodi add-on handle is created once here so that the workflow modules and
``gui.py`` share a single instance (as before the split).
"""

import os

import xbmcaddon
from umsa_core.window_properties import FRONTEND_ADDON_ID

ADDON = xbmcaddon.Addon(id=FRONTEND_ADDON_ID)
ADDON_PATH = ADDON.getAddonInfo("path")
SKIN_MEDIA_FOLDER = os.path.join(ADDON_PATH, "resources", "skins", "default", "media")
