"""The music player dialog: the Kodi favourite "UMSA Music Player" and the frontend main menu.

While music plays it offers next title, favourite on/off, stop and a new
choice; without music it goes straight to the choice of a new playlist. The
music service plays; this module only sends its commands.
"""

from __future__ import annotations

import traceback
from typing import Callable

import xbmc
import xbmcgui
from umsa_core import log
from umsa_core.music.availability import available_kinds
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.player_menu import (
    CHOICE_FAVORITE,
    CHOICE_NEW,
    CHOICE_NEXT,
    CHOICE_STOP,
    OPTION_FAVORITES,
    OPTION_JINGLES,
    PlaylistChoice,
    playlist_choice,
    playlist_options,
    playlist_preselect,
    running_choices,
    wait_until_idle,
)
from umsa_core.music.threads import spawn_thread
from umsa_core.window_properties import MUSIC_COMMAND_STOP_ALL, VGM_ACTION_FAVORITE, VGM_ACTION_NEXT

from umsa_kodi.addon import tr
from umsa_kodi.music import KodiMusicPlayers, music_active, music_busy, play_playlist, send_music_command

S_MUSIC_FAILED = 30431
S_SEE_LOG = 30434
S_PLAY_MUSIC = 30438
S_NEXT = 30439
S_FAVORITE_TOGGLE = 30440
S_STOP = 30441
S_SELECT_NEW = 30442
S_RANDOM_MUSIC = 30443
S_FORMAT_VGM = 30444
S_FORMAT_SID = 30445
S_FORMAT_SPC = 30446
S_INCLUDE_JINGLES = 30447
S_FAVORITES_ONLY = 30448
S_STOP_FAILED = 30449
S_START_BUSY = 30450

_CHOICE_TEXTS = {CHOICE_NEXT: S_NEXT, CHOICE_FAVORITE: S_FAVORITE_TOGGLE,
                 CHOICE_STOP: S_STOP, CHOICE_NEW: S_SELECT_NEW}
_OPTION_TEXTS = {KIND_VGM: S_FORMAT_VGM, KIND_SID: S_FORMAT_SID, KIND_SPC: S_FORMAT_SPC,
                 OPTION_JINGLES: S_INCLUDE_JINGLES, OPTION_FAVORITES: S_FAVORITES_ONLY}
_CONTROL_COMMANDS = {CHOICE_NEXT: VGM_ACTION_NEXT, CHOICE_FAVORITE: VGM_ACTION_FAVORITE,
                     CHOICE_STOP: MUSIC_COMMAND_STOP_ALL}
NOTIFY_ERROR_MS = 6000


def run_music_player(settings, wait: Callable[[int], bool], *, dialog=None, player=None,
                     players=None, music_filter: dict | None = None,
                     on_video_stopped: Callable[[], None] | None = None,
                     background: bool = False) -> bool:
    """Show the music player dialog and send the chosen command to the music service.

    Never raises: a failure is logged and shown as one notification.

    Args:
        settings: ``MusicSettings`` or the frontend settings (players,
            ``settings_folder`` for the SID check).
        wait: Abort-aware ``wait(ms) -> bool`` (``make_abort_wait``).
        dialog: ``xbmcgui.Dialog``; a new one without.
        player: ``xbmc.Player`` that stops a video first; a new one without.
        players: ``KodiMusicPlayers``; new ones for ``settings`` without.
        music_filter: The filter selections of ``play_playlist``.
        on_video_stopped: Called after a running video was stopped.
        background: Start a playlist that waits for the old music in a daemon
            thread; a Kodi callback must not wait. A script waits itself, a
            thread would die with it.

    Returns:
        Whether a command was sent.
    """

    dialog = dialog or xbmcgui.Dialog()
    try:
        return _run(settings, wait, dialog, player, players, music_filter,
                    on_video_stopped, background)
    except Exception as error:  # noqa: BLE001 - reported for this user action
        log(f"UMSA music player: failed: {error}\n{traceback.format_exc()}", level='error')
        _notify_failed(dialog, S_MUSIC_FAILED)
        return False


def _run(settings, wait, dialog, player, players, music_filter, on_video_stopped, background):
    """Run the dialog; see :func:`run_music_player`."""

    replace_current = False
    choices = running_choices(music_active())
    if choices:
        selected = dialog.select(tr(S_PLAY_MUSIC), [tr(_CHOICE_TEXTS[key]) for key in choices])
        if selected < 0:
            return False
        key = choices[selected]
        if key in _CONTROL_COMMANDS:
            return _control(dialog, key)
        replace_current = True
    choice = _choose_playlist(dialog, settings, players)
    if choice is None:
        return False
    if replace_current:
        send_music_command(MUSIC_COMMAND_STOP_ALL)
    _stop_video(player, on_video_stopped)
    if not replace_current:
        return play_playlist(choice.kinds, choice.jingles, choice.favorites, music_filter)
    if background:
        # a MAME VGM needs a moment to end
        spawn_thread(_start_when_idle, dialog, wait, choice, music_filter,
                     name="umsa-start-music")
        return True
    return _start_when_idle(dialog, wait, choice, music_filter)


def _control(dialog, key):
    """Send the command of ``key`` to the running music; notify when Kodi refused it."""

    if send_music_command(_CONTROL_COMMANDS[key]):
        return True
    _notify_failed(dialog, S_STOP_FAILED if key == CHOICE_STOP else S_MUSIC_FAILED)
    return False


def _choose_playlist(dialog, settings, players) -> PlaylistChoice | None:
    """Let the user choose formats and switches; ``None`` for cancel or nothing playable."""

    if players is None:
        players = KodiMusicPlayers(lambda: settings)
    kinds = available_kinds(settings, players)
    if not kinds:
        log("UMSA music player: no music format can play", level='info')
        return None
    options = [tr(_OPTION_TEXTS[option]) for option in playlist_options(kinds)]
    selected = dialog.multiselect(tr(S_RANDOM_MUSIC), options,
                                  preselect=playlist_preselect(kinds))
    return playlist_choice(kinds, selected)


def _stop_video(player, on_video_stopped):
    """Stop a running video, also one that played before UMSA started."""

    player = player or xbmc.Player()
    if player.isPlayingVideo():
        player.stop()
        if on_video_stopped is not None:
            on_video_stopped()


def _start_when_idle(dialog, wait, choice, music_filter):
    """Ask for the playlist once the old music has ended; notify when it never does.

    Gives up silently on an abort of Kodi.
    """

    idle = wait_until_idle(music_busy, wait)
    if idle is None:
        return False
    if not idle:
        log("UMSA music player: the previous music did not end: no new playlist",
            level='warning')
        _notify_failed(dialog, S_MUSIC_FAILED, S_START_BUSY)
        return False
    return play_playlist(choice.kinds, choice.jingles, choice.favorites, music_filter)


def _notify_failed(dialog, heading, reason=S_SEE_LOG):
    """Show one error notification; a failing dialog is only logged."""

    try:
        dialog.notification(tr(heading), tr(reason), xbmcgui.NOTIFICATION_ERROR,
                            NOTIFY_ERROR_MS)
    except Exception as error:  # noqa: BLE001 - only a report
        log(f"UMSA music player: could not show the notification: {error}", level='warning')
