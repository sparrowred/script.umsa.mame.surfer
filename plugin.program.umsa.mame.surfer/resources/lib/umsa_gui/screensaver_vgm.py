"""Screensaver control and VGM information of the UMSA frontend.

The frontend can start and stop the standalone screensaver add-on and shows
the VGM information of the running playback.
"""

import traceback
from dataclasses import dataclass
from random import randint

import xbmc
import xbmcgui
from umsa_core.screensaver_request import REQUEST_MODE_ROTATION, encode_request
from umsa_core.vgm_player import (
    MIX_MODE_ALL,
    MIX_MODE_FAVORITES,
    SID_MODE_ALL,
    SID_MODE_FAVORITES,
    SID_MODE_SKIP_SHORT,
    SPC_MODE_ALL,
    SPC_MODE_FAVORITES,
    SPC_MODE_SKIP_SHORT,
    VGM_MODE_ALL,
    VGM_MODE_FAVORITES,
    VGM_MODE_SKIP_SHORT,
)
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
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
    MUSIC_INFO,
)
from .strings import tr

# optional dependency in addon.xml: check before every start
SCREENSAVER_ADDON_ID = "screensaver.umsa.mame.surfer"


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

    from .random_music import stop_current_music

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
    if replace_current:
        stop_current_music(ctx.services)
    _stop_video(ctx)
    return music.start_playlist(
        selected_formats, include_jingles=len(formats) in selected,
        favorites_only=len(formats) + 1 in selected)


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
    vgm_playing = ((emulation is not None and (emulation.playvgm or emulation.playrandomvgm))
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


def _count(ctx, counter):
    """Return the number a status.db counter gives, ``0`` when it fails."""

    try:
        return counter()
    except Exception as error:  # noqa: BLE001 - the choice still works
        xbmc.log(f"UMSA gui: favourites could not be counted: {error}", xbmc.LOGWARNING)
        return 0


def _random_music_entries(ctx):
    """Return ``(mode, label, size)`` of the random modes the available players offer.

    ``size`` is ``0`` for a favourites mode without favourites. The mix
    entries come last, when a SID or SPC player is available.
    """

    status = ctx.services.ggdb.status
    music = ctx.services.random_music
    favorites = _count(ctx, status.count_vgm_favorites)
    entries = [
        (VGM_MODE_SKIP_SHORT, tr(S.VGM_MODE_SKIP_SHORT), 1),
        (VGM_MODE_ALL, tr(S.VGM_MODE_ALL), 1),
        (VGM_MODE_FAVORITES, tr(S.VGM_MODE_FAVORITES, favorites), favorites),
    ]
    total = favorites
    if music.sid_playable():
        favorites = _count(ctx, status.count_sid_favorites)
        total += favorites
        entries += [
            (SID_MODE_SKIP_SHORT, tr(S.SID_MODE_SKIP_SHORT), 1),
            (SID_MODE_ALL, tr(S.SID_MODE_ALL), 1),
            (SID_MODE_FAVORITES, tr(S.SID_MODE_FAVORITES, favorites), favorites),
        ]
    if music.spc_playable():
        favorites = _count(ctx, status.count_spc_favorites)
        total += favorites
        entries += [
            (SPC_MODE_SKIP_SHORT, tr(S.SPC_MODE_SKIP_SHORT), 1),
            (SPC_MODE_ALL, tr(S.SPC_MODE_ALL), 1),
            (SPC_MODE_FAVORITES, tr(S.SPC_MODE_FAVORITES, favorites), favorites),
        ]
    if len(entries) > 3:
        entries += [
            (MIX_MODE_ALL, tr(S.MIX_MODE_ALL), 1),
            (MIX_MODE_FAVORITES, tr(S.MIX_MODE_FAVORITES, total), total),
        ]
    return entries


def choose_random_music(ctx):
    """Ask which random music to play (VGM, SID, SPC, a mix) and start it.

    The SID and SPC entries are offered only when a player for them is
    available. A running video is stopped before the start.
    Returns False when nothing was started (cancelled, no favourites, busy).
    """

    entries = _random_music_entries(ctx)
    ret = ctx.services.dialog.select(
        tr(S.RANDOM_MUSIC_TITLE), [label for _mode, label, _size in entries])
    if ret < 0:
        return False
    mode, _label, size = entries[ret]
    if size == 0:
        heading, message = {
            VGM_MODE_FAVORITES: (S.VGM_FAVORITES, S.VGM_FAVORITES_NONE),
            SPC_MODE_FAVORITES: (S.SPC_FAVORITES, S.RANDOM_FAVORITES_NONE),
        }.get(mode, (S.SID_FAVORITES, S.RANDOM_FAVORITES_NONE))
        ctx.services.dialog.notification(
            tr(heading), tr(message), xbmcgui.NOTIFICATION_INFO, 3000, False)
        return False
    _stop_video(ctx)
    return start_random_vgm(ctx, mode)


def start_random_vgm(ctx, mode=VGM_MODE_ALL):
    """Start the random music in ``mode``; False when a VGM or SID plays already.

    ``mode`` is one of the VGM, SID or mix modes of ``umsa_core.vgm_player``;
    the coordinator remembers it as the mode the screensaver key repeats.
    """

    return ctx.services.random_music.start(mode)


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
    elif action == VGM_ACTION_VOLUME_UP:
        xbmc.executebuiltin('Action(VolumeUp)')
    elif action == VGM_ACTION_VOLUME_DOWN:
        xbmc.executebuiltin('Action(VolumeDown)')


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
        start_random_vgm(ctx, ctx.services.random_music.last_mode)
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

    music = ctx.services.random_music
    if music is not None and music.toggle_favorite():
        return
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


def choose_screensaver(ctx):
    """Let the user pick a screensaver mode, the rotation, a MARP replay or random music and start it."""

    ret = ctx.services.dialog.select(
        tr(S.SAVER_WHICH_SHOW), [
            tr(S.SAVER_SHOW_VIDEOS),
            tr(S.SAVER_SHOW_CROSS),
            tr(S.SAVER_SHOW_SLIDE),
            tr(S.SAVER_SHOW_WALL),
            tr(S.SAVER_SHOW_ROTATION),
            tr(S.SAVER_SHOW_MARP),
            tr(S.SAVER_SHOW_VGM),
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
    elif ret == 6:
        choose_random_music(ctx)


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


def _on_sid_process_key(ctx, action_id):
    """Answer the player keys for a SID of the command line player: stop and next.

    Kodi's player does not play it, so Kodi ignores these keys. The player
    has no volume control; every other key does nothing.
    """

    if action_id in ACTION_STOP:
        ctx.services.music_session.stop()
    elif action_id in ACTION_PLAY_NEXTITEM:
        ctx.services.music_session.next()


def on_vgm_key(ctx, action_id):
    """Answer the player keys while VGM plays: stop, next track, volume, favourite.

    Stop also ends a random playback that sits between two tracks.
    """

    music = ctx.services.random_music
    if music is not None and music.active:
        music.handle_key(action_id)
        return
    if _music_process_plays(ctx):
        _on_sid_process_key(ctx, action_id)
        return
    emulation = ctx.services.emulation
    if action_id in ACTION_STOP and emulation.playrandomvgm and not emulation.playvgm:
        emulation.stop_vgm(timeout=0)
    if not emulation.playvgm:
        return
    if action_id in ACTION_STOP:
        # no waiting inside a window handler
        emulation.stop_vgm(timeout=0)
        _reset_music_label(ctx)
    # next track, the random playback goes on
    elif action_id in ACTION_PLAY_NEXTITEM:
        emulation.send_vgmaction(b'exit')
    elif action_id in ACTION_VOLUME_UP:
        emulation.send_vgmaction(b'volume_up')
    elif action_id in ACTION_VOLUME_DOWN:
        emulation.send_vgmaction(b'volume_down')
    elif action_id in ACTION_PLAYER_FORWARD:
        toggle_vgm_favorite(ctx)
