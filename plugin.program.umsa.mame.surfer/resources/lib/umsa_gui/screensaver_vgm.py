"""Screensaver control and VGM information of the UMSA frontend.

The frontend can start and stop the standalone screensaver add-on and shows
the VGM information of the running playback.
"""

import traceback
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core.screensaver_request import encode_request
from umsa_core.vgm_player import VGM_MODE_ALL, VGM_MODE_FAVORITES, VGM_MODE_SKIP_SHORT
from umsa_core.window_properties import (
    SCREENSAVER_MODE_PROPERTY,
    SHARED_WINDOW_ID,
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_START_RANDOM,
    VGM_ACTION_STOP,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)
from umsa_core_kodi import (
    clear_vgm_info,
    is_emulator_running,
    publish_vgm_info,
    set_screensaver_manual,
)

from . import error_notify
from . import strings as S
from .constants import MUSIC_INFO
from .strings import tr

# optional dependency in addon.xml: check before every start
SCREENSAVER_ADDON_ID = "screensaver.umsa.mame.surfer"


@dataclass
class ScreensaverCtx:
    """Music label, notifications, VGM playback and its settings."""

    view: object = None
    services: object = None
    settings: object = None


def screensaver_available():
    """True when the optional screensaver add-on is installed and enabled."""

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({SCREENSAVER_ADDON_ID}) + "
        f"System.AddonIsEnabled({SCREENSAVER_ADDON_ID})"))


def ensure_screensaver_available(ctx):
    """Return True if the screensaver add-on can be started, else notify."""

    if screensaver_available():
        return True
    xbmc.log(f"UMSA gui: screensaver add-on {SCREENSAVER_ADDON_ID} is not "
             "installed or disabled", xbmc.LOGWARNING)
    ctx.services.dialog.notification(
        tr(S.SCREENSAVER), tr(S.SAVER_NOT_AVAILABLE),
        xbmcgui.NOTIFICATION_WARNING, 5000)
    return False


def get_screensaver_mode():
    """Return the mode of the running standalone screensaver, ``"no"`` when none."""

    mode = xbmcgui.Window(SHARED_WINDOW_ID).getProperty(SCREENSAVER_MODE_PROPERTY)
    return mode or "no"


def start_screensaver(ctx, mode, art_types=None):
    """Launch the standalone screensaver with a validated request token.

    The screensaver itself owns the manual-screensaver inhibition (Kodi's
    idle screensaver must not compete with the explicitly started instance):
    it sets the reason once it really runs and clears it when it ends. The
    start is asynchronous, so a flag set here would stay behind whenever the
    screensaver refuses to start.
    Returns False (after a notification) when the optional screensaver add-on
    is missing or disabled; then nothing is started.
    """
    token = encode_request(mode, art_types)
    if not ensure_screensaver_available(ctx):
        return False
    xbmc.executebuiltin(f"RunScript({SCREENSAVER_ADDON_ID},{token})")
    return True


def stop_screensaver():
    """Close the standalone screensaver dialog if one is active.

    Also clears the manual-screensaver inhibition reason when the instance
    is stopped from the GUI.
    """
    if get_screensaver_mode() != "no":
        xbmc.executebuiltin("Action(Close)")
    set_screensaver_manual(False)


def show_vgm_info(ctx, message):
    """Publish VGM info to the shared window and to this window's label."""

    publish_vgm_info(message, show=ctx.settings.musicinfo)
    try:
        control = ctx.view.getControl(MUSIC_INFO)
        control.setLabel(message)
        control.setVisibleCondition('True')
    except Exception as error:
        xbmc.log(f"UMSA gui: could not update VGM label: {error}", xbmc.LOGDEBUG)


def hide_vgm_info(ctx):
    """Clear the shared VGM info and restore this window's music label."""

    clear_vgm_info()
    try:
        control = ctx.view.getControl(MUSIC_INFO)
        control.setVisibleCondition('Player.HasAudio')
        control.setLabel(
            "$INFO[MusicPlayer.Artist] - $INFO[MusicPlayer.Title] "
            "(-$INFO[MusicPlayer.TimeRemaining])"
        )
    except Exception as error:
        xbmc.log(f"UMSA gui: could not reset VGM label: {error}", xbmc.LOGDEBUG)


def choose_random_vgm(ctx):
    """Ask how to play random VGM (no intros, everything, favourites) and start it.

    Returns False when nothing was started (cancelled, no favourites, busy).
    """

    try:
        favorites = ctx.services.ggdb.status.count_vgm_favorites()
    except Exception as error:  # noqa: BLE001 - the choice still works
        xbmc.log(f"UMSA gui: VGM favourites could not be counted: {error}", xbmc.LOGWARNING)
        favorites = 0
    modes = (VGM_MODE_SKIP_SHORT, VGM_MODE_ALL, VGM_MODE_FAVORITES)
    ret = ctx.services.dialog.select(tr(S.VGM_RANDOM_TITLE), [
        tr(S.VGM_MODE_SKIP_SHORT),
        tr(S.VGM_MODE_ALL),
        tr(S.VGM_MODE_FAVORITES, favorites),
    ])
    if ret < 0:
        return False
    mode = modes[ret]
    if mode == VGM_MODE_FAVORITES and favorites == 0:
        ctx.services.dialog.notification(
            tr(S.VGM_FAVORITES), tr(S.VGM_FAVORITES_NONE),
            xbmcgui.NOTIFICATION_INFO, 3000, False)
        return False
    return start_random_vgm(ctx, mode)


def start_random_vgm(ctx, mode=VGM_MODE_ALL):
    """Start the random VGM playback in ``mode``; False when something plays already."""

    if ctx.services.emulation.playvgm or ctx.services.emulation.playrandomvgm:
        return False
    show_vgm_info(ctx, tr(S.VGM_RANDOM_STARTING))
    # the check above is no lock: Emulation refuses a start that lost the race
    # (or while a stopped playback still ends); take the info back then
    if ctx.services.emulation.play_random_vgm(
            None, ctx.settings.settings_folder, mode=mode):
        return True
    hide_vgm_info(ctx)
    return False


def handle_vgm_action(ctx, action):
    """Run a VGM control action requested by another add-on."""

    if action == VGM_ACTION_START_RANDOM:
        # the screensaver asks for music ("." without a running VGM)
        if is_emulator_running():
            return
        xbmc.log("UMSA gui: VGM action from screensaver: start_random", xbmc.LOGDEBUG)
        start_random_vgm(ctx)
        return
    # random playback stays active between two tracks (playvgm is off then);
    # a stop must still end it
    if not (ctx.services.emulation.playvgm or ctx.services.emulation.playrandomvgm):
        return
    xbmc.log(f"UMSA gui: VGM action from screensaver: {action}", xbmc.LOGDEBUG)
    if action == VGM_ACTION_STOP:
        clear_vgm_info()
        # no waiting inside a monitor callback
        ctx.services.emulation.stop_vgm(timeout=0)
    elif action == VGM_ACTION_NEXT:
        ctx.services.emulation.send_vgmaction(b'exit')
    elif action in (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN):
        ctx.services.emulation.send_vgmaction(action.encode())
    elif action == VGM_ACTION_FAVORITE:
        toggle_vgm_favorite(ctx)



def toggle_vgm_favorite(ctx):
    """Save the playing random track as favourite VGM, or remove it in favourites mode.

    Does nothing without a playing random track; the result is shown as a
    notification. Runs on the window and on the monitor thread.
    """

    try:
        outcome = ctx.services.emulation.toggle_vgm_favorite()
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: VGM favourite could not be changed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.FAVORITE_FAILED, error=error)
        return
    if outcome is None:
        xbmc.log("UMSA gui: VGM favourite: no random track plays", xbmc.LOGDEBUG)
        return
    result, title = outcome
    if result == 'added':
        message = tr(S.VGM_FAVORITE_ADDED, title)
    elif result == 'removed':
        message = tr(S.VGM_FAVORITE_REMOVED, title)
    else:
        message = tr(S.VGM_FAVORITE_EXISTS, title)
    ctx.services.dialog.notification(
        tr(S.VGM_FAVORITES), message, xbmcgui.NOTIFICATION_INFO, 3000, False)
