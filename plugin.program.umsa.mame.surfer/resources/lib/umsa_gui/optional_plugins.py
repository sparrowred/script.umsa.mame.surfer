"""Optional Kodi plugin bridges.

The PDF reader, the YouTube plugin and the SID decoder are optional add-on dependencies: the
frontend must start when they are missing.
"""

import xbmc

try:
    from pdf import play_pdf
    KODIPDF = True
except ImportError as error:
    xbmc.log(f'UMSA gui: PDF reader plugin not available: {error}', xbmc.LOGDEBUG)
    KODIPDF = False
    play_pdf = None
except Exception as error:  # noqa: BLE001 - a broken optional plugin must not stop the start
    xbmc.log(f'UMSA gui: PDF reader plugin failed to load: {error}', xbmc.LOGWARNING)
    KODIPDF = False
    play_pdf = None

YOUTUBE_ADDON_ID = "plugin.video.youtube"
SIDPLAY_ADDON_ID = "audiodecoder.sidplay"
YOUTUBE_PLAY_URL = f"plugin://{YOUTUBE_ADDON_ID}/play/?video_id={{}}"


def youtube_available():
    """Return ``True`` when the YouTube plugin is installed and enabled.

    Checked at call time, so a plugin installed while UMSA runs is found.
    """

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({YOUTUBE_ADDON_ID}) + System.AddonIsEnabled({YOUTUBE_ADDON_ID})"))


def sidplay_available():
    """Return ``True`` when the SID decoder add-on is installed and enabled.

    Checked at call time, like :func:`youtube_available`.
    """

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({SIDPLAY_ADDON_ID}) + System.AddonIsEnabled({SIDPLAY_ADDON_ID})"))


def sid_playable(settings):
    """Return ``True`` when SIDs can be played: a command line player is set or the add-on is there.

    The command line player (``sidplay_exe``) has priority over the add-on.
    """

    return bool(settings.sidplay_exe) or sidplay_available()
