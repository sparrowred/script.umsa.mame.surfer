"""Parameterized Kodi script entry point."""

import os
import sys

import xbmcaddon

addon = xbmcaddon.Addon('screensaver.umsa.mame.surfer')
sys.path.insert(0, os.path.join(addon.getAddonInfo('path'), 'lib'))

from umsa_screensaver.entry import run_script

if __name__ == "__main__":
    run_script(sys.argv[1:])
