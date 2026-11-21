"""Kodi action dispatch of the screensaver window.

The context menu hands the shown software to the frontend, the video mode
advances the playlist and the image modes forward volume/next/stop/favourite
to a running VGM; without one, next-item asks the frontend to start random VGM.
"""

from .constants import (
    ACTION_CONTEXT,
    ACTION_MOVEMENT_RIGHT,
    ACTION_MUTE,
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
)

IMAGE_MODES = ('cross', 'wall', 'slide')


def _stop_saver(saver):
    saver.parent.reallyDeactivateScreensaver()
    saver.running = 'no'
    saver.close()


def _send_vgm_action(saver, action_id, kodi, send_vgm_action):
    """Send the VGM command of an action id.

    Returns ``True`` when a command was sent, ``False`` for any other
    action id, which stops the screensaver.
    """

    if action_id == ACTION_VOLUME_UP:
        saver.parent.vgmaction = True
        send_vgm_action('volume_up')
        kodi.log("UMSA SSaver: sound volume + dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_VOLUME_DOWN:
        saver.parent.vgmaction = True
        send_vgm_action('volume_down')
        kodi.log("UMSA SSaver: sound volume - dont end saver", kodi.LOGDEBUG)
    elif action_id in ACTION_PLAY_NEXTITEM+ACTION_MOVEMENT_RIGHT:
        saver.parent.vgmaction = True
        send_vgm_action('next')
        kodi.log("UMSA SSaver: next song - dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_STOP:
        saver.parent.vgmaction = True
        send_vgm_action('stop')
    elif action_id == ACTION_PLAYER_FORWARD:
        # the frontend saves (or in favourites mode removes) the random track
        saver.parent.vgmaction = True
        send_vgm_action('favorite')
        kodi.log("UMSA SSaver: VGM favourite - dont end saver", kodi.LOGDEBUG)
    else:
        return False
    return True


def handle_action(saver, action, kodi, vgm_active, send_vgm_action,
                  can_start_vgm=lambda: False):
    """Dispatch an action of the screensaver window.

    ``vgm_active`` tells whether a VGM track runs, ``send_vgm_action``
    forwards a command to it, ``can_start_vgm`` whether the frontend can
    start the random VGM playback.
    """

    kodi.log(f"UMSA SSaver: onAction {saver.running}", kodi.LOGDEBUG)
    if saver.opening:
        kodi.log("UMSA SSaver: handoff already in progress, ignoring action", kodi.LOGDEBUG)
        return
    if action.getId() == ACTION_MUTE:
        # Kodi raises it itself when the silent videos mute or unmute.
        kodi.log("UMSA SSaver: mute changed, saver stays active", kodi.LOGDEBUG)
        return
    if saver.running == 'videos':
        if action.getId() in ACTION_PLAY_NEXTITEM+ACTION_MOVEMENT_RIGHT:
            if not saver.add_video_to_playlist():
                saver.request_video_fallback()
                return
            saver.parent.player.playnext()
        elif action.getId() in ACTION_CONTEXT:
            # The software id travels in the votes label.
            s_id = None
            try:
                s_id = int(saver.parent.player.getVideoInfoTag().getVotes())
            except (TypeError, ValueError):
                kodi.log("UMSA SSaver: no software id for video context", kodi.LOGWARNING)
            saver.open_software(s_id)
            saver.shutdown_video_mode()
            saver.running = 'no'
            saver.close()
        elif action.getId() in (ACTION_VOLUME_UP, ACTION_VOLUME_DOWN):
            # A volume change does not end the saver.
            pass
        else:
            saver.shutdown_video_mode()
            saver.running = 'no'
            saver.close()
    elif saver.running in IMAGE_MODES:
        if action.getId() in ACTION_CONTEXT:
            saver.open_software(saver.current_software_id)
            saver.parent.reallyDeactivateScreensaver()
            saver.running = 'no'
            saver.close()
        elif vgm_active():
            if not _send_vgm_action(saver, action.getId(), kodi, send_vgm_action):
                _stop_saver(saver)
        # Without a VGM only next-item, not the right key, starts the random playback.
        elif action.getId() in ACTION_PLAY_NEXTITEM and can_start_vgm():
            saver.parent.vgmaction = True
            send_vgm_action('start_random')
            kodi.log("UMSA SSaver: start random vgm - dont end saver", kodi.LOGDEBUG)
        else:
            _stop_saver(saver)
