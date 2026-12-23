"""Optional Kodi plugin bridges.

The YouTube plugin and the music decoder add-ons are optional dependencies: the
frontend must start when they are missing. The YouTube checks live here; which
music players are usable is decided only by the adapter's ``KodiMusicPlayers``.
"""

import xbmc
from umsa_core import browser
from umsa_core_kodi import KodiMusicPlayers

YOUTUBE_ADDON_ID = "plugin.video.youtube"
YOUTUBE_PLAY_URL = f"plugin://{YOUTUBE_ADDON_ID}/play/?video_id={{}}"
YOUTUBE_WATCH_URL = "https://www.youtube.com/watch?v={}"

YOUTUBE_PLUGIN = "plugin"
YOUTUBE_BROWSER = "browser"
YOUTUBE_NONE = None

_players = None


def _addon_enabled(addon_id):
    """Return whether the add-on is installed and enabled."""

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({addon_id}) + System.AddonIsEnabled({addon_id})"))


def youtube_available():
    """Return ``True`` when the YouTube plugin is installed and enabled.

    Checked at call time, so a plugin installed while UMSA runs is found.
    """

    return _addon_enabled(YOUTUBE_ADDON_ID)


def youtube_mode():
    """Return how YouTube videos are shown: ``YOUTUBE_PLUGIN``, ``YOUTUBE_BROWSER`` or ``YOUTUBE_NONE``.

    The add-on wins; without it a desktop browser opens the video. Checked at
    call time, like :func:`youtube_available`.
    """

    if youtube_available():
        return YOUTUBE_PLUGIN
    if browser.browser_available():
        return YOUTUBE_BROWSER
    return YOUTUBE_NONE


def music_players(settings):
    """Return the music player rules (``KodiMusicPlayers``) for the ``MusicSettings``.

    The instance is kept for the same settings object, so the adapter logs a
    missing GME add-on once and not at every call.
    """

    global _players
    if _players is None or _players[0] is not settings:
        _players = (settings, KodiMusicPlayers(lambda: settings))
    return _players[1]
