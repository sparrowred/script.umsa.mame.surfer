"""Random music of the frontend: the shuffled playlist of the main menu.

``RandomMusic`` wraps ``umsa_core.music.playlist.MusicPlaylist``: it hands
the playlist the window's services, answers the player keys of the window
and turns the events of the playlist into notifications. The playlist of the
main-menu entry *Play music* starts with :meth:`RandomMusic.start_playlist`,
the screensaver key that repeats it with :meth:`RandomMusic.start_again`.
"""

import xbmcgui
from umsa_core.music.playlist import (
    KIND_SID,
    KIND_SPC,
    KIND_VGM,
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_FAILED,
    NOTICE_FAVORITE_REMOVED,
    NOTICE_NO_FAVORITES,
    NOTICE_NOTHING_FOUND,
    NOTICE_STARTING,
    MusicPlaylist,
)
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.window_properties import VGM_ACTION_VOLUME_DOWN, VGM_ACTION_VOLUME_UP
from umsa_core_kodi import KodiRarReader

from . import error_notify, optional_plugins
from . import strings as S
from .constants import (
    ACTION_MUSIC_FAVORITE,
    ACTION_MUSIC_NEXT,
    ACTION_PLAY_NEXTITEM,
    ACTION_PLAYER_FORWARD,
    ACTION_STOP,
    ACTION_VOLUME_DOWN,
    ACTION_VOLUME_UP,
)
from .strings import tr

FAVORITE_HEADINGS = {KIND_VGM: S.VGM_FAVORITES, KIND_SID: S.SID_FAVORITES,
                     KIND_SPC: S.SPC_FAVORITES}


class RandomMusic:
    """The random music playlist of the window.

    ``show_info(text)`` and ``hide_info()`` publish and clear the music info.
    ``sid_playable()`` and ``spc_playable()`` say whether a SID or SPC player
    is available, ``vgm_addon()`` whether the GME add-on plays the VGMs (read
    once per start). ``spawn(target, *args)`` runs picking work in a thread (a
    test passes a synchronous one). The services are read when they are used:
    the window creates the music session and replaces the archive cache and
    the database later.
    """

    def __init__(self, services, settings, show_info, hide_info, sid_playable,
                 spawn=None, vgm_addon=None, spc_playable=None):
        self._services = services
        self._show_info = show_info
        self._playlist = MusicPlaylist(
            settings, services.emulation,
            lambda name: services.emulation.find_roms(VGMPLAY_LIST, name),
            lambda: services.music_session, lambda: services.archive_cache,
            lambda milliseconds: services.abort_wait(milliseconds), KodiRarReader(),
            self._game_filter, show_info, hide_info, self._notice, self._error,
            sid_playable, spc_playable=spc_playable, vgm_addon=vgm_addon,
            spc_direct_rsn=lambda: optional_plugins.spc_direct_rsn(settings), spawn=spawn)

    @property
    def active(self):
        """Return whether a playlist is started or plays (also between two titles)."""

        return self._playlist.active

    def any_kind_playable(self):
        """Return whether a player for any format exists, without a database query."""

        return self._playlist.any_kind_playable()

    def available_kinds(self):
        """Return the playable music formats in VGM, SID, SPC order."""

        return self._playlist.available_kinds()

    def start_playlist(self, kinds, include_jingles=False, favorites_only=False):
        """Start a shuffled batch of random titles from the selected formats."""

        return self._playlist.start_playlist(
            kinds, include_jingles=include_jingles, favorites_only=favorites_only)

    def start_again(self):
        """Start the last main-menu playlist again; without one every playable format."""

        return self._playlist.start_again()

    def stop(self):
        """Stop the playlist; never waits (Kodi callbacks)."""

        self._playlist.stop()

    def next(self):
        """End the title that plays; the playlist goes on with the next one."""

        self._playlist.next()

    def toggle_favorite(self):
        """Save the playing title as favourite, or remove it; ``False`` without a playlist."""

        return self._playlist.toggle_favorite()

    def handle_action(self, action):
        """Run a control action of the screensaver; return whether the playlist took it."""

        return self._playlist.handle_action(action)

    def handle_key(self, action_id):
        """Answer a player key of the window: stop, next, volume, favourite.

        The favourite key (fast forward) works for a tune of the session only
        when the command line player plays it: Kodi uses the key itself for
        its own player. The digit keys Number0 (favourite) and Number1 (next)
        work for every kind of playback.
        """

        playlist = self._playlist
        if action_id in ACTION_STOP:
            playlist.stop()
        elif action_id in ACTION_PLAY_NEXTITEM + ACTION_MUSIC_NEXT:
            playlist.next()
        elif action_id in ACTION_MUSIC_FAVORITE:
            playlist.toggle_favorite()
        elif action_id in ACTION_VOLUME_UP:
            playlist.change_volume(VGM_ACTION_VOLUME_UP)
        elif action_id in ACTION_VOLUME_DOWN:
            playlist.change_volume(VGM_ACTION_VOLUME_DOWN)
        elif action_id in ACTION_PLAYER_FORWARD and (
                playlist.playing_kind == KIND_VGM
                or self._services.music_session.process_active):
            playlist.toggle_favorite()

    def on_vgm_stopped(self):
        """Hook for the end of a VGM playback: go on with the playlist, else clear the info.

        Runs in the VGM worker thread, once per playback.
        """

        self._playlist.on_vgm_stopped()

    def busy(self):
        """Return whether any VGM or music session runs or the playlist is active."""

        return self._playlist.busy()

    def _game_filter(self):
        """Return ``(join, where, params)`` of the active game filter, ``None`` when it is off."""

        ggdb = self._services.ggdb
        if ggdb is None:
            return None
        gamelist = ggdb.gamelist
        if not (gamelist.use_filter and gamelist.filter_where):
            return None
        return gamelist.filter_join, gamelist.filter_where, gamelist.filter_where_params

    def _notice(self, event, kind=KIND_VGM, title="", **_favorite_key):
        """Show an event of the playlist as the notification it stands for.

        The favourite key of a favourite event (``set_id``, ``member`` or
        ``path`` and ``tune``) is not shown.
        """

        if event == NOTICE_STARTING:
            self._show_info(tr(S.VGM_RANDOM_STARTING))
        elif event == NOTICE_NO_FAVORITES:
            self._services.dialog.notification(
                tr(S.VGM_FAVORITES), tr(S.RANDOM_FAVORITES_NONE),
                xbmcgui.NOTIFICATION_INFO, 3000, False)
        elif event in (NOTICE_FAVORITE_ADDED, NOTICE_FAVORITE_REMOVED, NOTICE_FAVORITE_EXISTS):
            if event == NOTICE_FAVORITE_ADDED:
                message = tr(S.VGM_FAVORITE_ADDED, title)
            elif event == NOTICE_FAVORITE_REMOVED:
                message = tr(S.VGM_FAVORITE_REMOVED, title)
            else:
                message = tr(S.VGM_FAVORITE_EXISTS, title)
            self._services.dialog.notification(
                tr(FAVORITE_HEADINGS[kind]), message, xbmcgui.NOTIFICATION_INFO, 3000, False)

    def _error(self, reason, error=None):
        """Show a failure of the playlist as one error notification."""

        dialog = self._services.dialog
        if reason == NOTICE_FAVORITE_FAILED:
            error_notify.notify_error(dialog, S.FAVORITE_FAILED, error=error)
        elif reason == NOTICE_NOTHING_FOUND:
            error_notify.notify_error(dialog, S.VGM_FAILED, reason_id=S.REASON_NOTHING_FOUND)
