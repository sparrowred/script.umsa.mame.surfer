"""Screensaver control and VGM information of the UMSA frontend.

The frontend can start and stop the standalone screensaver add-on and shows
the VGM information of the running playback.
"""

import threading
from dataclasses import dataclass
from random import randint

import xbmc
import xbmcgui
from umsa_core.screensaver_request import REQUEST_MODE_ROTATION, encode_request
from umsa_core.window_properties import (
    SCREENSAVER_MODE_CROSS,
    SCREENSAVER_MODE_NONE,
    SCREENSAVER_MODE_PROPERTY,
    SCREENSAVER_MODE_SLIDE,
    SCREENSAVER_MODE_VIDEOS,
    SCREENSAVER_MODE_WALL,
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

from . import emulator_setup, error_notify
from . import strings as S
from .constants import (
    ACTION_MUSIC_FAVORITE,
    ACTION_MUSIC_NEXT,
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_SCROLL_DOWN,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
    MUSIC_INFO,
)
from .music_control import stop_current_music
from .strings import tr

# optional dependency in addon.xml: check before every start
SCREENSAVER_ADDON_ID = "screensaver.umsa.mame.surfer"

# a new playlist waits up to START_WAIT_POLLS * START_WAIT_MS for the old music to end
START_WAIT_POLLS = 20
START_WAIT_MS = 100


@dataclass
class ScreensaverCtx:
    """Music label, notifications, VGM playback and its settings.

    Attributes:
        software: Shared software state (``already_playing`` is cleared when
            a manual start stops the video).
        emulator: Context of the emulator setup (MARP replays).
    """

    view: object = None
    services: object = None
    settings: object = None
    software: object = None
    emulator: object = None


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
    return mode or SCREENSAVER_MODE_NONE


def start_screensaver(ctx, mode, art_types=None):
    """Launch the standalone screensaver with a validated request token.

    The screensaver itself owns the manual-screensaver inhibition (Kodi's
    idle screensaver must not compete with the explicitly started instance):
    it sets the reason once it really runs and clears it when it ends. The
    start is asynchronous, so a flag set here would stay behind whenever the
    screensaver refuses to start.
    A running video is stopped first, also one that played before UMSA started.
    Returns False (after a notification) when the optional screensaver add-on
    is missing or disabled; then nothing is started.
    """
    token = encode_request(mode, art_types)
    if not ensure_screensaver_available(ctx):
        return False
    _stop_video(ctx)
    xbmc.executebuiltin(f"RunScript({SCREENSAVER_ADDON_ID},{token})")
    return True


def _stop_video(ctx):
    """Stop a running video, also one that played before UMSA started."""

    if ctx.services.player.isPlayingVideo():
        ctx.services.player.stop()
        ctx.software.already_playing = False


def choose_playlist_music(ctx, replace_current=False):
    """Choose playable formats and start a randomized playlist from the main menu."""

    music = ctx.services.random_music
    formats = music.available_kinds()
    if not formats:
        return False
    labels = {
        "vgm": tr(S.MUSIC_FORMAT_VGM),
        "sid": tr(S.MUSIC_FORMAT_SID),
        "spc": tr(S.MUSIC_FORMAT_SPC),
    }
    options = [labels[kind] for kind in formats]
    options.extend((tr(S.MUSIC_INCLUDE_JINGLES), tr(S.MUSIC_FAVORITES_ONLY)))
    selected = ctx.services.dialog.multiselect(
        tr(S.RANDOM_MUSIC_TITLE), options,
        preselect=list(range(len(formats))))
    if selected is None:
        return False
    selected = set(selected)
    if len(formats) == 1:
        selected.add(0)
    selected_formats = tuple(
        kind for index, kind in enumerate(formats) if index in selected)
    if not selected_formats:
        return False
    include_jingles = len(formats) in selected
    favorites_only = len(formats) + 1 in selected
    if replace_current:
        stop_current_music(ctx.services)
        _stop_video(ctx)
        # a MAME VGM needs a moment to end: no waiting inside a Kodi callback
        _spawn_thread(
            _start_when_idle, ctx, selected_formats, include_jingles, favorites_only)
        return True
    _stop_video(ctx)
    return music.start_playlist(
        selected_formats, include_jingles=include_jingles,
        favorites_only=favorites_only)


def _spawn_thread(target, *args):
    """Run ``target(*args)`` in a daemon thread."""

    threading.Thread(
        target=target, args=args, name="umsa-start-music", daemon=True).start()


def _start_when_idle(ctx, kinds, include_jingles, favorites_only):
    """Start the playlist once the old music has ended; notify when it never does.

    Runs in a thread: polls ``RandomMusic.busy`` with the abort-aware wait and
    gives up silently on an abort of Kodi.
    """

    music = ctx.services.random_music
    wait = ctx.services.abort_wait
    for _ in range(START_WAIT_POLLS):
        if not music.busy():
            break
        if wait(START_WAIT_MS):
            return
    if music.busy():
        xbmc.log("UMSA gui: the previous music did not end: no new playlist",
                 xbmc.LOGWARNING)
        error_notify.notify_error(
            ctx.services.dialog, S.VGM_FAILED, reason_id=S.REASON_MUSIC_START_BUSY)
        return
    if not music.start_playlist(
            kinds, include_jingles=include_jingles, favorites_only=favorites_only):
        error_notify.notify_error(
            ctx.services.dialog, S.VGM_FAILED, reason_id=S.REASON_NOTHING_FOUND)


def stop_screensaver():
    """Close the standalone screensaver dialog if one is active.

    Also clears the manual-screensaver inhibition reason when the instance
    is stopped from the GUI.
    """
    if get_screensaver_mode() != SCREENSAVER_MODE_NONE:
        xbmc.executebuiltin("Action(Close)")
    set_screensaver_manual(False)


def show_vgm_info(ctx, message):
    """Publish VGM info to the shared window and to this window's label.

    The shared text is always published: the screensaver has its own switch
    for its music line. A tune in Kodi's player is flagged, because a
    screensaver video would end it.
    """

    session = ctx.services.music_session
    kodi_player = session is not None and session.active and not session.process_active
    publish_vgm_info(message, show=True, kodi_player=kodi_player)
    try:
        control = ctx.view.getControl(MUSIC_INFO)
        control.setLabel(message)
        control.setVisibleCondition(_music_condition(ctx, 'True'))
    except Exception as error:  # noqa: BLE001 - Kodi label that only shows music info
        xbmc.log(f"UMSA gui: could not update VGM label: {error}", xbmc.LOGDEBUG)


def _music_condition(ctx, condition):
    """Return ``condition``, or ``'False'`` when ``show_music_info`` is off."""

    return condition if ctx.settings.musicinfo else 'False'


def _reset_music_label(ctx):
    """Give this window's music label back to Kodi's music player."""

    control = ctx.view.getControl(MUSIC_INFO)
    control.setVisibleCondition(_music_condition(ctx, 'Player.HasAudio'))
    control.setLabel(
        "$INFO[MusicPlayer.Artist] - $INFO[MusicPlayer.Title] "
        "(-$INFO[MusicPlayer.TimeRemaining])"
    )


def apply_music_info_setting(ctx):
    """Show or hide this window's music label after ``show_music_info`` was read.

    A running VGM keeps its text; only the visibility follows the setting.
    """

    emulation = ctx.services.emulation
    vgm_playing = ((emulation is not None and emulation.playvgm)
                   or _music_plays(ctx))
    try:
        control = ctx.view.getControl(MUSIC_INFO)
        control.setVisibleCondition(
            _music_condition(ctx, 'True' if vgm_playing else 'Player.HasAudio'))
    except Exception as error:  # noqa: BLE001 - Kodi label that only shows music info
        xbmc.log(f"UMSA gui: could not apply the music info setting: {error}", xbmc.LOGDEBUG)


def _music_plays(ctx):
    """Return whether the music session of the window plays."""

    return ctx.services.music_session is not None and ctx.services.music_session.active


def hide_vgm_info(ctx):
    """Clear the shared VGM info and restore this window's music label."""

    clear_vgm_info()
    try:
        _reset_music_label(ctx)
    except Exception as error:  # noqa: BLE001 - Kodi label that only shows music info
        xbmc.log(f"UMSA gui: could not reset VGM label: {error}", xbmc.LOGDEBUG)


def start_random_music(ctx):
    """Start the random music the screensaver key asks for; ``False`` when nothing started.

    Repeats the last main-menu playlist; before the first one every playable
    format plays (``RandomMusic.start_again``).
    """

    return ctx.services.random_music.start_again()


def _handle_music_action(ctx, action):
    """Run a control action of the screensaver on the playing music.

    ``favorite`` does nothing (a single tune has no random playback) and a
    random start is refused.
    """

    session = ctx.services.music_session
    if action == VGM_ACTION_STOP:
        session.stop()
        clear_vgm_info()
    elif action == VGM_ACTION_NEXT:
        session.next()


def handle_vgm_action(ctx, action):
    """Run a VGM control action requested by another add-on."""

    music = ctx.services.random_music
    if music is not None and music.handle_action(action):
        xbmc.log(f"UMSA gui: random music action from screensaver: {action}", xbmc.LOGDEBUG)
        return
    if _music_plays(ctx):
        xbmc.log(f"UMSA gui: SID action from screensaver: {action}", xbmc.LOGDEBUG)
        _handle_music_action(ctx, action)
        return
    if action == VGM_ACTION_START_RANDOM:
        # the screensaver asks for music ("." without a running VGM)
        if is_emulator_running():
            return
        xbmc.log("UMSA gui: VGM action from screensaver: start_random", xbmc.LOGDEBUG)
        start_random_music(ctx)
        return
    if not ctx.services.emulation.playvgm:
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
    """Save the title of the playlist as favourite, or remove it in a favourites-only playlist.

    Does nothing without an active playlist; the result is shown as a
    notification by ``RandomMusic``. Runs on the window and on the monitor
    thread.
    """

    music = ctx.services.random_music
    if music is None or not music.toggle_favorite():
        xbmc.log("UMSA gui: VGM favourite: no playlist plays", xbmc.LOGDEBUG)


def choose_screensaver(ctx):
    """Let the user pick a screensaver mode, the rotation or a MARP replay and start it."""

    ret = ctx.services.dialog.select(
        tr(S.SAVER_WHICH_SHOW), [
            tr(S.SAVER_SHOW_VIDEOS),
            tr(S.SAVER_SHOW_CROSS),
            tr(S.SAVER_SHOW_SLIDE),
            tr(S.SAVER_SHOW_WALL),
            tr(S.SAVER_SHOW_ROTATION),
            tr(S.SAVER_SHOW_MARP),
        ])
    if ret == 0:
        start_screensaver(ctx, SCREENSAVER_MODE_VIDEOS)
    elif ret in (1, 2) and ensure_screensaver_available(ctx):
        art_types = ctx.services.ggdb.artwork.get_art_types()
        chosen = ctx.services.dialog.multiselect(tr(S.SAVER_WHICH_ARTWORK), art_types)
        if chosen:
            start_screensaver(
                ctx,
                SCREENSAVER_MODE_CROSS if ret == 1 else SCREENSAVER_MODE_SLIDE,
                [art_types[i] for i in chosen])
    elif ret == 3:
        start_screensaver(ctx, SCREENSAVER_MODE_WALL)
    elif ret == 4:
        start_screensaver(ctx, REQUEST_MODE_ROTATION)
    elif ret == 5:
        emulator_setup.marp_replayer(ctx.emulator)


def start_random_screensaver(ctx):
    """Start the video screensaver, a random MARP replay or the snap crossfade."""

    pick = randint(1, 3)
    if pick == 1:
        start_screensaver(ctx, SCREENSAVER_MODE_VIDEOS)
    elif pick == 2:
        emulator_setup.marp_replayer(ctx.emulator, random=True)
    else:
        start_screensaver(ctx, SCREENSAVER_MODE_CROSS, ['snap'])


def _music_process_plays(ctx):
    """Return whether music plays through a command line player."""

    return (ctx.services.music_session is not None
            and ctx.services.music_session.process_active)


def _on_session_key(ctx, action_id):
    """Answer the player keys for a tune of the music session outside the playlist.

    Number1 skips the tune whatever plays it. Stop and next-item only act
    for the command line player: Kodi handles them itself for its own
    player, which has no volume control here either. A single tune has no
    favourite (Number0 only logs).
    """

    session = ctx.services.music_session
    if action_id in ACTION_MUSIC_NEXT:
        session.next()
    elif action_id in ACTION_MUSIC_FAVORITE:
        xbmc.log("UMSA gui: music favourite: the tune is not part of a playlist", xbmc.LOGDEBUG)
    elif _music_process_plays(ctx):
        if action_id in ACTION_STOP:
            session.stop()
        elif action_id in ACTION_PLAY_NEXTITEM:
            session.next()


def on_vgm_key(ctx, action_id, list_focused=False):
    """Answer the player keys while music plays: stop, next, volume, favourite.

    With ``list_focused`` the scroll-down key (RB/RT) belongs to the list
    and is not "next title".
    """

    if list_focused and action_id in ACTION_SCROLL_DOWN:
        return
    music = ctx.services.random_music
    if music is not None and music.active:
        music.handle_key(action_id)
        return
    session = ctx.services.music_session
    if session is not None and session.active:
        _on_session_key(ctx, action_id)
        return
    emulation = ctx.services.emulation
    if not emulation.playvgm:
        return
    if action_id in ACTION_STOP:
        # no waiting inside a window handler
        emulation.stop_vgm(timeout=0)
        _reset_music_label(ctx)
    # next track
    elif action_id in ACTION_PLAY_NEXTITEM + ACTION_MUSIC_NEXT:
        emulation.send_vgmaction(b'exit')
    elif action_id in ACTION_VOLUME_UP:
        emulation.send_vgmaction(b'volume_up')
    elif action_id in ACTION_VOLUME_DOWN:
        emulation.send_vgmaction(b'volume_down')
    elif action_id in ACTION_PLAYER_FORWARD + ACTION_MUSIC_FAVORITE:
        toggle_vgm_favorite(ctx)
