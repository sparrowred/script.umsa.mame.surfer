"""Kodi action dispatch of the screensaver window.

The context menu hands the shown software to the frontend. The image modes
forward volume/next/stop/favourite to a running VGM; without one, next-item
asks the frontend to start random VGM. The video mode advances the playlist;
under a running VGM (muted videos) only the right key does, the other player
keys go to the VGM like in the image modes.
"""

from umsa_core.window_properties import (
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_START_RANDOM,
    VGM_ACTION_STOP,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

from . import video_playlist
from .constants import (
    ACTION_CONTEXT,
    ACTION_MOVEMENT_RIGHT,
    ACTION_MUTE,
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
    IMAGE_MODES,
    MODE_NONE,
    MODE_VIDEOS,
)


def _stop_saver(saver):
    saver.parent.reallyDeactivateScreensaver()
    saver.running = MODE_NONE
    saver.close()


def _send_vgm_action(saver, action_id, kodi, send_vgm_action):
    """Send the VGM command of an action id.

    Returns ``True`` when a command was sent, ``False`` for any other
    action id, which stops the screensaver.
    """

    if action_id == ACTION_VOLUME_UP:
        saver.parent.vgmaction = True
        send_vgm_action(VGM_ACTION_VOLUME_UP)
        kodi.log("UMSA SSaver: sound volume + dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_VOLUME_DOWN:
        saver.parent.vgmaction = True
        send_vgm_action(VGM_ACTION_VOLUME_DOWN)
        kodi.log("UMSA SSaver: sound volume - dont end saver", kodi.LOGDEBUG)
    elif action_id in ACTION_PLAY_NEXTITEM+ACTION_MOVEMENT_RIGHT:
        saver.parent.vgmaction = True
        send_vgm_action(VGM_ACTION_NEXT)
        kodi.log("UMSA SSaver: next song - dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_STOP:
        saver.parent.vgmaction = True
        send_vgm_action(VGM_ACTION_STOP)
    elif action_id == ACTION_PLAYER_FORWARD:
        # the frontend saves (or in favourites mode removes) the random track
        saver.parent.vgmaction = True
        send_vgm_action(VGM_ACTION_FAVORITE)
        kodi.log("UMSA SSaver: VGM favourite - dont end saver", kodi.LOGDEBUG)
    else:
        return False
    return True


def _handle_video_action(saver, action_id, kodi, vgm_active, send_vgm_action):
    """Dispatch an action of the video mode."""

    if action_id in ACTION_MOVEMENT_RIGHT or (
            action_id in ACTION_PLAY_NEXTITEM and not vgm_active()):
        if not saver.add_video_to_playlist():
            saver.request_video_fallback()
            return
        saver.parent.player.playnext()
    elif action_id in ACTION_CONTEXT:
        s_id = video_playlist.read_software_id(saver.parent.player.getVideoInfoTag())
        if s_id is None:
            kodi.log("UMSA SSaver: no software id for video context", kodi.LOGWARNING)
        saver.open_software(s_id)
        saver.shutdown_video_mode()
        saver.running = MODE_NONE
        saver.close()
    elif vgm_active() and _send_vgm_action(saver, action_id, kodi, send_vgm_action):
        # The monitor keeps the video mode alive anyway; a flag left set would
        # swallow the next real wake-up after a switch to an image mode.
        saver.parent.vgmaction = False
    elif action_id in (ACTION_VOLUME_UP, ACTION_VOLUME_DOWN):
        # A volume change does not end the saver.
        pass
    else:
        saver.shutdown_video_mode()
        saver.running = MODE_NONE
        saver.close()


def handle_action(saver, action, kodi, vgm_active, send_vgm_action,
                  can_start_vgm=lambda: False):
    """Dispatch an action of the screensaver window.

    ``vgm_active`` tells whether a VGM track runs, ``send_vgm_action``
    forwards a command to it, ``can_start_vgm`` whether the frontend can
    start the random VGM playback. In the video mode next-item skips the
    video only without a VGM; the right key always does.
    """

    kodi.log(f"UMSA SSaver: onAction {saver.running}", kodi.LOGDEBUG)
    if saver.opening:
        kodi.log("UMSA SSaver: handoff already in progress, ignoring action", kodi.LOGDEBUG)
        return
    if action.getId() == ACTION_MUTE:
        # Kodi raises it itself when the silent videos mute or unmute.
        kodi.log("UMSA SSaver: mute changed, saver stays active", kodi.LOGDEBUG)
        return
    # The second key after Kodi's wake-up arrived; it decides alone.
    saver.wake_deadline = None
    if saver.running == MODE_VIDEOS:
        _handle_video_action(saver, action.getId(), kodi, vgm_active, send_vgm_action)
    elif saver.running in IMAGE_MODES:
        if action.getId() in ACTION_CONTEXT:
            saver.open_software(saver.current_software_id)
            saver.parent.reallyDeactivateScreensaver()
            saver.running = MODE_NONE
            saver.close()
        elif vgm_active():
            if not _send_vgm_action(saver, action.getId(), kodi, send_vgm_action):
                _stop_saver(saver)
        # Without a VGM only next-item, not the right key, starts the random playback.
        elif action.getId() in ACTION_PLAY_NEXTITEM and can_start_vgm():
            saver.parent.vgmaction = True
            send_vgm_action(VGM_ACTION_START_RANDOM)
            kodi.log("UMSA SSaver: start random vgm - dont end saver", kodi.LOGDEBUG)
        else:
            _stop_saver(saver)
