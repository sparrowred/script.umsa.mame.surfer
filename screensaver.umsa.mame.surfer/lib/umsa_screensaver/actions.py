"""Kodi action dispatch of the screensaver window.

The context menu hands the shown software to the frontend. While music plays,
Up is next title and Down is favourite on/off in every mode. The image modes
also forward volume/next/stop/favourite to the VGM; without one, next-item asks
the frontend to start random VGM. The video mode keeps the right key and
Kodi's own transport keys for the video: next-item only refills the playlist
after Kodi's skip and fast forward is not a music key. Music in Kodi's own
player handles volume, skip and fast forward itself: those keys only keep the
saver alive.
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
    ACTION_MOVEMENT_DOWN,
    ACTION_MOVEMENT_RIGHT,
    ACTION_MOVEMENT_UP,
    ACTION_MUSIC_FAVORITE,
    ACTION_MUSIC_NEXT,
    ACTION_MUTE,
    ACTION_NONE,
    ACTION_NOOP,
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


def _send_music_arrow(saver, action_id, kodi, send_music_command):
    """Send next title (Up) or favourite (Down) to the running music.

    Returns ``True`` when the action was one of the two arrows.
    """

    if action_id in ACTION_MOVEMENT_UP:
        command = VGM_ACTION_NEXT
    elif action_id in ACTION_MOVEMENT_DOWN:
        command = VGM_ACTION_FAVORITE
    else:
        return False
    saver.parent.vgmaction = True
    send_music_command(command)
    kodi.log("UMSA SSaver: music arrow - dont end saver", kodi.LOGDEBUG)
    return True


def _send_music_key(saver, action_id, kodi, send_music_command, music_in_kodi_player):
    """Send the music command of an action id.

    Returns ``True`` when the action belongs to the music (a command was
    sent, or Kodi's player handles the key itself), ``False`` for any other
    action id, which stops the screensaver.
    """

    kodi_plays = music_in_kodi_player()
    if action_id in (ACTION_VOLUME_UP, ACTION_VOLUME_DOWN):
        saver.parent.vgmaction = True
        if not kodi_plays:
            send_music_command(
                VGM_ACTION_VOLUME_UP if action_id == ACTION_VOLUME_UP else VGM_ACTION_VOLUME_DOWN)
        kodi.log("UMSA SSaver: sound volume - dont end saver", kodi.LOGDEBUG)
    elif action_id in ACTION_PLAY_NEXTITEM or action_id == ACTION_PLAYER_FORWARD:
        # Kodi skips and fast-forwards its own player itself.
        saver.parent.vgmaction = True
        if not kodi_plays:
            send_music_command(
                VGM_ACTION_NEXT if action_id in ACTION_PLAY_NEXTITEM else VGM_ACTION_FAVORITE)
        kodi.log("UMSA SSaver: player key - dont end saver", kodi.LOGDEBUG)
    elif action_id in ACTION_MOVEMENT_RIGHT or action_id == ACTION_MUSIC_NEXT:
        saver.parent.vgmaction = True
        send_music_command(VGM_ACTION_NEXT)
        kodi.log("UMSA SSaver: next song - dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_MUSIC_FAVORITE:
        saver.parent.vgmaction = True
        send_music_command(VGM_ACTION_FAVORITE)
        kodi.log("UMSA SSaver: VGM favourite - dont end saver", kodi.LOGDEBUG)
    elif action_id == ACTION_STOP:
        saver.parent.vgmaction = True
        send_music_command(VGM_ACTION_STOP)
    else:
        return False
    return True


def _start_random_music(saver, kodi, send_music_command):
    saver.parent.vgmaction = True
    send_music_command(VGM_ACTION_START_RANDOM)
    kodi.log("UMSA SSaver: start random music - dont end saver", kodi.LOGDEBUG)


def _handle_video_action(saver, action_id, kodi, music_active, send_music_command,
                         music_in_kodi_player, can_start_vgm):
    """Dispatch an action of the video mode.

    Kodi skips, fast-forwards and stops the video itself, so next-item only
    refills the playlist (112 is ignored by Kodi's player: it also skips) and
    fast forward is no music key. Stop is still sent to the music; the saver
    then falls back as at any video end. Without music Number1 starts the
    random music.
    """

    music = music_active()
    if music and _send_music_arrow(saver, action_id, kodi, send_music_command):
        # The monitor keeps the video mode alive anyway; a flag left set would
        # swallow the next real wake-up after a switch to an image mode.
        saver.parent.vgmaction = False
    elif action_id in ACTION_MOVEMENT_RIGHT or action_id == ACTION_PLAY_NEXTITEM[1]:
        # Fetching a video may take long, so a waiting one starts before that.
        queued = saver.next_video_queued()
        if queued:
            saver.parent.player.playnext()
        if not saver.add_video_to_playlist():
            saver.request_video_fallback()
        elif not queued:
            saver.parent.player.playnext()
    elif action_id == ACTION_PLAY_NEXTITEM[0]:
        if not saver.add_video_to_playlist():
            saver.request_video_fallback()
    elif action_id in ACTION_CONTEXT:
        s_id = video_playlist.read_software_id(saver.parent.player.getVideoInfoTag())
        if s_id is None:
            kodi.log("UMSA SSaver: no software id for video context", kodi.LOGWARNING)
        saver.open_software(s_id)
        saver.shutdown_video_mode()
        saver.running = MODE_NONE
        saver.close()
    elif music and action_id == ACTION_PLAYER_FORWARD:
        # Kodi fast-forwards the video; the music is not touched.
        pass
    elif music and _send_music_key(
            saver, action_id, kodi, send_music_command, music_in_kodi_player):
        saver.parent.vgmaction = False
    elif action_id in (ACTION_VOLUME_UP, ACTION_VOLUME_DOWN):
        # A volume change does not end the saver.
        pass
    elif not music and action_id == ACTION_MUSIC_NEXT and can_start_vgm():
        _start_random_music(saver, kodi, send_music_command)
    else:
        saver.shutdown_video_mode()
        saver.running = MODE_NONE
        saver.close()


def _handle_image_action(saver, action_id, kodi, music_active, send_music_command,
                         music_in_kodi_player, can_start_vgm):
    """Dispatch a command of the image modes.

    Returns ``False`` when the action is no command, so it may end the saver.
    """

    if action_id in ACTION_CONTEXT:
        saver.open_software(saver.current_software_id)
        _stop_saver(saver)
        return True
    if music_active():
        return (_send_music_arrow(saver, action_id, kodi, send_music_command)
                or _send_music_key(
                    saver, action_id, kodi, send_music_command, music_in_kodi_player))
    # Without music only next-item and Number1, not the right key, start the random playback.
    if (action_id in ACTION_PLAY_NEXTITEM or action_id == ACTION_MUSIC_NEXT) and can_start_vgm():
        _start_random_music(saver, kodi, send_music_command)
        return True
    return False


def handle_action(saver, action, kodi, music_active, send_music_command,
                  can_start_vgm=lambda: False, music_in_kodi_player=lambda: False):
    """Dispatch an action of the screensaver window.

    ``music_active`` tells whether the music service plays, ``send_music_command``
    sends it a command, ``can_start_vgm`` whether it may start the random
    playlist (no emulator runs), ``music_in_kodi_player`` whether the
    music plays in Kodi's player. While music plays Up sends next title and
    Down favourite. In the video mode the right key skips the video, next-item
    only refills the playlist and the other transport keys belong to Kodi;
    in the image modes next-item, Right and Number1 send next title, fast
    forward and Number0 favourite. Without music next-item (image modes) and
    Number1 (all modes) start the random playlist. Any other key ends the
    video mode; ``saver.leave_key`` decides whether it ends an image mode.
    """

    kodi.log(f"UMSA SSaver: onAction {saver.running}", kodi.LOGDEBUG)
    if saver.opening:
        kodi.log("UMSA SSaver: handoff already in progress, ignoring action", kodi.LOGDEBUG)
        return
    if action.getId() in (ACTION_NONE, ACTION_NOOP):
        # The frontend's deferred reload (Action(noop)) can land on the top window.
        kodi.log("UMSA SSaver: no-op action, saver stays active", kodi.LOGDEBUG)
        return
    if action.getId() == ACTION_MUTE:
        # Kodi raises it itself when the silent videos mute or unmute.
        kodi.log("UMSA SSaver: mute changed, saver stays active", kodi.LOGDEBUG)
        return
    saver.key_pressed()
    if saver.running == MODE_VIDEOS:
        _handle_video_action(
            saver, action.getId(), kodi, music_active, send_music_command, music_in_kodi_player,
            can_start_vgm)
    elif saver.running in IMAGE_MODES:
        if _handle_image_action(
                saver, action.getId(), kodi, music_active, send_music_command,
                music_in_kodi_player, can_start_vgm):
            saver.forget_leave_key()
        elif saver.leave_key():
            _stop_saver(saver)
