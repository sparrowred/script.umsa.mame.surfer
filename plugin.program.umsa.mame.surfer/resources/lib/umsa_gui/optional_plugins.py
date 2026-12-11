"""Optional Kodi plugin bridges.

The YouTube plugin, the SID decoder, the GME decoder (SPC and VGM), the snesapu decoder
(SPC straight from an RSN) and Kodi's RAR VFS (``vfs.rar``, SPC archives) are optional
add-on dependencies: the frontend must start when they are missing. The ``vfs.rar``
check lives in the adapter (``umsa_core_kodi.rar_vfs_available``), which Core's SPC
unpacking reaches through ``KodiRarReader``.
"""

import xbmc
from umsa_core import browser
from umsa_core.settings import VGM_BACKEND_ADDON
from umsa_core_kodi import rar_vfs_available as rar_vfs_available

YOUTUBE_ADDON_ID = "plugin.video.youtube"
SIDPLAY_ADDON_ID = "audiodecoder.sidplay"
GME_ADDON_ID = "audiodecoder.gme"
SNESAPU_ADDON_ID = "audiodecoder.snesapu"
YOUTUBE_PLAY_URL = f"plugin://{YOUTUBE_ADDON_ID}/play/?video_id={{}}"
YOUTUBE_WATCH_URL = "https://www.youtube.com/watch?v={}"

YOUTUBE_PLUGIN = "plugin"
YOUTUBE_BROWSER = "browser"
YOUTUBE_NONE = None

_missing_gme_logged = False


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


def sidplay_available():
    """Return ``True`` when the SID decoder add-on is installed and enabled.

    Checked at call time, like :func:`youtube_available`.
    """

    return _addon_enabled(SIDPLAY_ADDON_ID)


def gme_available():
    """Return ``True`` when the GME decoder add-on (SPC, VGM) is installed and enabled.

    Checked at call time, like :func:`youtube_available`.
    """

    return _addon_enabled(GME_ADDON_ID)


def snesapu_available():
    """Return ``True`` when the snesapu decoder add-on (SPC) is installed and enabled.

    Checked at call time, like :func:`youtube_available`.
    """

    return _addon_enabled(SNESAPU_ADDON_ID)


def sid_playable(settings):
    """Return ``True`` when SIDs can be played: a command line player is set or the add-on is there.

    The command line player (``sidplay_exe``) has priority over the add-on.
    """

    return bool(settings.sidplay_exe) or sidplay_available()


def spc_playable(settings):
    """Return ``True`` when SPC music can be played: a command line player is set or an add-on is there.

    The command line player (``spcplay_exe``) has priority over the add-ons;
    the add-ons are snesapu and GME.
    """

    return bool(settings.spcplay_exe) or snesapu_available() or gme_available()


def spc_direct_rsn(settings):
    """Return whether random SPC titles play straight from the RSN through snesapu.

    The command line player needs local files, so it excludes the direct way.
    """

    return not settings.spcplay_exe and snesapu_available()


def vgm_addon_selected(settings):
    """Return whether the GME add-on is the effective VGM backend.

    The add-on setting selects GME when it is available. If MAME is selected,
    GME takes over only when neither a VGM player nor a MAME executable is
    set. A requested but missing add-on is logged once and leaves MAME
    selected.
    """

    global _missing_gme_logged
    if settings.vgm_backend == VGM_BACKEND_ADDON:
        if gme_available():
            return True
        if not _missing_gme_logged:
            _missing_gme_logged = True
            xbmc.log(
                f'UMSA gui: VGM backend is {GME_ADDON_ID}, but it is not installed: MAME plays',
                xbmc.LOGINFO)
        return False
    if settings.vgmplay_exe or settings.mame_exe:
        return False
    return gme_available()
