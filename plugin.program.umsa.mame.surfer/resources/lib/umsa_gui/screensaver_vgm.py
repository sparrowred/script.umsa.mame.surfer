"""Screensaver control and music control of the UMSA frontend.

The frontend can start and stop the standalone screensaver add-on, shows the
music info of the running playback and turns the player keys into commands of
the music service (``music_client``).
"""

import threading
from dataclasses import dataclass
from random import randint

import xbmc
import xbmcaddon
import xbmcgui
from umsa_core.screensaver_request import REQUEST_MODE_ROTATION, encode_request
from umsa_core.window_properties import (
    MUSIC_ACTIVE_PROPERTY,
    SCREENSAVER_MODE_CROSS,
    SCREENSAVER_MODE_NONE,
    SCREENSAVER_MODE_PROPERTY,
    SCREENSAVER_MODE_SLIDE,
    SCREENSAVER_MODE_VIDEOS,
    SCREENSAVER_MODE_WALL,
    SHARED_WINDOW_ID,
)
from umsa_core_kodi import set_screensaver_manual

from . import emulator_setup, error_notify, music_client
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
    MUSIC_INFO_UMSA,
)
from .strings import tr

# optional dependency in addon.xml: check before every start
SCREENSAVER_ADDON_ID = "screensaver.umsa.mame.surfer"

# a new playlist waits up to START_WAIT_POLLS * START_WAIT_MS for the old music to end
START_WAIT_POLLS = 20
START_WAIT_MS = 100

# The skin shows the info of the music service while it plays, else Kodi's player label.
_UMSA_MUSIC_CONDITION = (
    f"String.IsEqual(Window({SHARED_WINDOW_ID}).Property({MUSIC_ACTIVE_PROPERTY}),true)")
_KODI_MUSIC_CONDITION = f"Player.HasAudio + !{_UMSA_MUSIC_CONDITION}"


@dataclass
class ScreensaverCtx:
    """Music label, notifications and the screensaver start.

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


def open_screensaver_settings(ctx):
    """Open the settings of the screensaver add-on; notify when it is missing.

    Blocks until the dialog is closed. The frontend reads none of these
    settings, so nothing has to be read again afterwards.
    """

    if not ensure_screensaver_available(ctx):
        return
    xbmcaddon.Addon(id=SCREENSAVER_ADDON_ID).openSettings()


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
    """Choose playable formats and ask the music service for a randomized playlist.

    Returns ``False`` when the dialog was cancelled or no format plays; the
    service reports a start that finds nothing itself.
    """

    formats = music_client.available_kinds(ctx.settings)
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
    ggdb = ctx.services.ggdb
    gamelist = ggdb.gamelist if ggdb is not None else None
    if replace_current:
        music_client.stop_all()
        _stop_video(ctx)
        # a MAME VGM needs a moment to end: no waiting inside a Kodi callback
        _spawn_thread(
            _start_when_idle, ctx, selected_formats, include_jingles, favorites_only,
            gamelist)
        return True
    _stop_video(ctx)
    return music_client.play_playlist(
        selected_formats, include_jingles, favorites_only, gamelist)


def _spawn_thread(target, *args):
    """Run ``target(*args)`` in a daemon thread."""

    threading.Thread(
        target=target, args=args, name="umsa-start-music", daemon=True).start()


def _start_when_idle(ctx, kinds, include_jingles, favorites_only, gamelist):
    """Ask for the playlist once the old music has ended; notify when it never does.

    Runs in a thread: polls the music state with the abort-aware wait and
    gives up silently on an abort of Kodi.
    """

    wait = ctx.services.abort_wait
    for _ in range(START_WAIT_POLLS):
        if not music_client.busy():
            break
        if wait(START_WAIT_MS):
            return
    if music_client.busy():
        xbmc.log("UMSA gui: the previous music did not end: no new playlist",
                 xbmc.LOGWARNING)
        error_notify.notify_error(
            ctx.services.dialog, S.VGM_FAILED, reason_id=S.REASON_MUSIC_START_BUSY)
        return
    music_client.play_playlist(kinds, include_jingles, favorites_only, gamelist)


def stop_screensaver():
    """Close the standalone screensaver dialog if one is active.

    Also clears the manual-screensaver inhibition reason when the instance
    is stopped from the GUI.
    """
    if get_screensaver_mode() != SCREENSAVER_MODE_NONE:
        xbmc.executebuiltin("Action(Close)")
    set_screensaver_manual(False)


def apply_music_info_setting(ctx):
    """Show or hide the music labels of this window after ``show_music_info`` was read.

    The label of the music service shows while it plays, Kodi's player label
    otherwise; the skin holds both texts, only the visibility follows the setting.
    """

    try:
        shown = bool(ctx.settings.musicinfo)
        ctx.view.getControl(MUSIC_INFO).setVisibleCondition(
            _KODI_MUSIC_CONDITION if shown else 'False')
        ctx.view.getControl(MUSIC_INFO_UMSA).setVisibleCondition(
            _UMSA_MUSIC_CONDITION if shown else 'False')
    except Exception as error:  # noqa: BLE001 - Kodi label that only shows music info
        xbmc.log(f"UMSA gui: could not apply the music info setting: {error}", xbmc.LOGDEBUG)


def choose_screensaver(ctx):
    """Let the user pick the rotation, a screensaver mode or a MARP replay and start it.

    Returns:
        True when the user chose the list of the last screensaver session;
        the caller shows it (this module cannot import the game list).
    """

    ret = ctx.services.dialog.select(
        tr(S.SAVER_WHICH_SHOW), [
            tr(S.SAVER_SHOW_ROTATION),
            tr(S.SAVER_SHOW_VIDEOS),
            tr(S.SAVER_SHOW_CROSS),
            tr(S.SAVER_SHOW_SLIDE),
            tr(S.SAVER_SHOW_WALL),
            tr(S.SAVER_SHOW_MARP),
            tr(S.MENU_SAVER_SESSION),
        ])
    if ret == 0:
        start_screensaver(ctx, REQUEST_MODE_ROTATION)
    elif ret == 1:
        start_screensaver(ctx, SCREENSAVER_MODE_VIDEOS)
    elif ret in (2, 3) and ensure_screensaver_available(ctx):
        art_types = ctx.services.ggdb.artwork.get_art_types()
        chosen = ctx.services.dialog.multiselect(tr(S.SAVER_WHICH_ARTWORK), art_types)
        if chosen:
            start_screensaver(
                ctx,
                SCREENSAVER_MODE_CROSS if ret == 2 else SCREENSAVER_MODE_SLIDE,
                [art_types[i] for i in chosen])
    elif ret == 4:
        start_screensaver(ctx, SCREENSAVER_MODE_WALL)
    elif ret == 5:
        emulator_setup.marp_replayer(ctx.emulator)
    return ret == 6


def start_random_screensaver(ctx):
    """Start the video screensaver, a random MARP replay or the snap crossfade."""

    pick = randint(1, 3)
    if pick == 1:
        start_screensaver(ctx, SCREENSAVER_MODE_VIDEOS)
    elif pick == 2:
        emulator_setup.marp_replayer(ctx.emulator, random=True)
    else:
        start_screensaver(ctx, SCREENSAVER_MODE_CROSS, ['snap'])


def on_vgm_key(ctx, action_id, list_focused=False):
    """Turn a player key into a command of the music service while music plays.

    Stop, next (Number1) and favourite (Number0) always apply. Next-item,
    fast forward and the volume keys belong to Kodi's player when the music
    plays there (``music_client.in_kodi_player``); the volume keys act on a
    MAME VGM only. With ``list_focused`` the scroll-down key (RB/RT) belongs to
    the list and is not "next title".
    """

    if list_focused and action_id in ACTION_SCROLL_DOWN:
        return
    if not music_client.active():
        return
    own_player = not music_client.in_kodi_player()
    if action_id in ACTION_STOP:
        music_client.stop_all()
    elif action_id in ACTION_MUSIC_NEXT or (own_player and action_id in ACTION_PLAY_NEXTITEM):
        music_client.next_title()
    elif action_id in ACTION_MUSIC_FAVORITE or (own_player and action_id in ACTION_PLAYER_FORWARD):
        music_client.toggle_current_favorite()
    elif own_player and action_id in ACTION_VOLUME_UP:
        music_client.volume(True)
    elif own_player and action_id in ACTION_VOLUME_DOWN:
        music_client.volume(False)
