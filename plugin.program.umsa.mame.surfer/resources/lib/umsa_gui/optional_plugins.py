"""Optional Kodi plugin bridges.

The PDF reader and the YouTube plugin are optional add-on dependencies: the
frontend must start when they are missing.
"""

import xbmc

try:
    from pdf import play_pdf
    KODIPDF = True
except Exception:  # noqa: BLE001 - a broken optional plugin must not stop the start
    KODIPDF = False
    play_pdf = None

YOUTUBE_ADDON_ID = "plugin.video.youtube"
YOUTUBE_PLAY_URL = f"plugin://{YOUTUBE_ADDON_ID}/play/?video_id={{}}"


def youtube_available():
    """Return ``True`` when the YouTube plugin is installed and enabled.

    Checked at call time, so a plugin installed while UMSA runs is found.
    """

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({YOUTUBE_ADDON_ID}) + System.AddonIsEnabled({YOUTUBE_ADDON_ID})"))
