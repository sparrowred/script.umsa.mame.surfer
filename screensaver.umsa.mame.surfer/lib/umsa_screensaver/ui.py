"""Kodi windows of the screensaver: saver, overlay, player and monitor.

They own the Kodi lifecycle (window callbacks, playlist, controls); the
work is delegated to the focused modules next to them.
"""

from __future__ import annotations

import sqlite3
import zipfile
from collections import deque
from os import path
from random import choice
from time import monotonic

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from umsa_core import ShutdownRequested
from umsa_core.artwork import archive_location
from umsa_core.window_properties import VGM_ACTION_STOP
from umsa_core_kodi import (
    execute_jsonrpc,
    get_core_settings,
    is_emulator_running,
    music_active,
    send_music_command,
    set_screensaver_manual,
    vgm_in_kodi_player,
)

from . import (
    actions,
    artwork_selector,
    availability,
    history,
    image_validator,
    left_art,
    rendering,
    temp_video,
    video_mute,
    video_playlist,
    video_session,
    wall_layout,
)
from . import settings as screensaver_settings
from . import strings as S
from .constants import (
    ACTION_CONTEXT,
    ACTION_MOVEMENT_RIGHT,
    ACTION_PLAY_NEXTITEM,
    BACKG,
    IMAGE,
    IMAGE_MODES,
    INFO_DETAIL,
    INFO_LABEL,
    KODI_SCREENSAVER_STOP_ALARM,
    LEAVE_WINDOW_SECONDS,
    LEFT_ART,
    MODE_NONE,
    MODE_PROPERTY,
    MODE_VIDEOS,
    OVERLAY_XML,
    PIC_MACHINE,
    SAME_KEY_SECONDS,
    SAVER_XML,
    SKIN_NAME,
    SKIN_RESOLUTION,
    VIDEO_PAUSED_CONDITION,
    VIDEO_PLAYS_CONDITION,
    WINDOW_ID,
)
from .image_validator import PIL
from .strings import tr
from .video_playlist import (
    read_set_id,
    read_software_id,
)

__all__ = [
    'ACTION_CONTEXT',
    'ACTION_MOVEMENT_RIGHT',
    'ACTION_PLAY_NEXTITEM',
    'BACKG',
    'IMAGE',
    'INFO_DETAIL',
    'INFO_LABEL',
    'LEFT_ART',
    'MEDIA_FOLDER',
    'PIC_MACHINE',
    'PIL',
    'Monitor',
    'Overlay',
    'Player',
    'Saver',
    'read_set_id',
]

__addon__ = xbmcaddon.Addon(id='screensaver.umsa.mame.surfer')

MEDIA_FOLDER = xbmcvfs.translatePath(path.join(
    __addon__.getAddonInfo('path'), 'resources', 'skins', 'default', 'media'))

_LOG_LEVELS = {
    'debug': xbmc.LOGDEBUG,
    'info': xbmc.LOGINFO,
    'warning': xbmc.LOGWARNING,
    'error': xbmc.LOGERROR,
}


def _log(message, level='debug'):
    xbmc.log(message, _LOG_LEVELS.get(level, xbmc.LOGDEBUG))


def notify_user(message):
    """Show a screensaver notification with the add-on heading."""
    xbmcgui.Dialog().notification(
        tr(S.NOTIFICATION_HEADING), message, xbmcgui.NOTIFICATION_INFO, 3000)


def _read_or(default, what, read, *args):
    """Return ``read(*args)``, ``default`` after a failed database read (logged)."""

    try:
        return read(*args)
    except sqlite3.Error as error:
        xbmc.log(f"UMSA SSaver: could not read {what}: {error}", xbmc.LOGWARNING)
        return default


def _display_off_seconds():
    """Return the idle time after which Kodi switches the display off, 0 for never."""

    result = execute_jsonrpc(
        "Settings.GetSettingValue", {"setting": "powermanagement.displaysoff"}).get("result")
    minutes = result.get("value") if isinstance(result, dict) else None
    return minutes * 60 if isinstance(minutes, int) else 0


def _kodi_music_plays(player):
    """Return whether music plays in Kodi's player, which a video would end.

    Between two tracks of the frontend's music in Kodi's player
    ``isPlayingAudio`` is briefly ``False``; the shared flag covers that gap.
    """

    return player.isPlayingAudio() or vgm_in_kodi_player()


class Overlay(xbmcgui.WindowXMLDialog):
    """Transparent foreground window above the screensaver window.

    Kodi hands the input to the topmost dialog, so every action is
    forwarded to the saver - the overlay never handles input itself.
    """

    def __init__(self, *args, **kwargs):
        self.saver = kwargs['saver']

    def onAction(self, action):
        """Forward the action to the screensaver window.

        ``super().onAction`` is not called on purpose: Kodi's default
        would close only the overlay on a back action.
        """

        xbmc.log(
            f"UMSA SSaver overlay: forwarding action {action.getId()}",
            xbmc.LOGDEBUG)
        self.saver.onAction(action)


class Saver(xbmcgui.WindowXMLDialog):
    """Screensaver window with its own skin.

    As soon as a video plays, Kodi deactivates its screensaver mode, so this
    window must keep feeding the playlist and wait for user input to stop.
    """

    def __init__(self, *args, **kwargs):
        self.parent = kwargs['itself']
        self.__addon__ = xbmcaddon.Addon(id='screensaver.umsa.mame.surfer')
        self.playlist = xbmc.PlayList(xbmc.PLAYLIST_VIDEO)
        self.running = MODE_NONE
        self.art_types: list | None = []
        self.wall = {}
        self.settings = {}
        self.current_software_id = None
        # Guards against dispatching one ContextMenu twice.
        self.opening = False
        self._dynamic_controls = []
        self._wall_created = False
        self._video_playlist_urls = []
        self.video_teardown = False
        self._playback_owned = False
        # The list of known broken images depends on the Pillow support.
        self.bad_image_list = list(image_validator.bad_image_list(PIL))
        self.rotate_modes = False
        # Start of the current video mode on the monotonic clock.
        self._video_started = None
        self._pending_mode = None
        self._video_fallback_requested = False
        self._aborting = False
        self._unfiltered_artwork = False
        self._automatic_mode_candidates = []
        self._failed_modes = set()
        # Monotonic time of the last key that was no command.
        self._leave_key_at = None
        # Seconds without a key after which a woken saver ends, and the
        # monotonic end of them (None = never).
        self._quiet_seconds = 0
        self.quiet_deadline = None
        self._video_mute = video_mute.VideoMute(xbmc.executeJSONRPC, _log)
        self._video_volume = video_mute.VideoVolume(xbmc.executeJSONRPC, _log)
        self._overlay = Overlay(
            OVERLAY_XML, self.__addon__.getAddonInfo('path'),
            SKIN_NAME, SKIN_RESOLUTION, saver=self)
        self._overlay_shown = False

        self.read_settings()

    def onInit(self):
        """Kodi onInit."""

        xbmc.log("UMSA SSaver: onInit", xbmc.LOGDEBUG)
        # The render loop runs inside onInit and fills the overlay controls.
        self.show_overlay()
        self.get_art_and_call_saver()

    def onAction(self, action):
        """Kodi onAction."""

        try:
            actions.handle_action(
                self, action, kodi=xbmc,
                music_active=music_active,
                send_music_command=send_music_command,
                can_start_vgm=self.can_start_vgm,
                music_in_kodi_player=vgm_in_kodi_player)
        except ShutdownRequested:
            self.abort_screensaver('action')

    def leave_key(self):
        """Take a key that is no command of an image mode.

        With ``ssaver_wake_second_key`` the first one only shows a hint and
        the second one within ``LEAVE_WINDOW_SECONDS`` ends the screensaver.

        Returns:
            ``True`` when the screensaver has to end.
        """

        if not self.settings.get('wake_second_key'):
            return True
        now = monotonic()
        last, self._leave_key_at = self._leave_key_at, now
        if last is None or now - last > LEAVE_WINDOW_SECONDS:
            self.notify_user(tr(S.PRESS_AGAIN))
            return False
        return now - last >= SAME_KEY_SECONDS

    def forget_leave_key(self):
        """Let the next key that is no command count as the first one."""

        self._leave_key_at = None

    def start_quiet_time(self):
        """End the woken saver when no key follows for the display time of Kodi."""

        self._quiet_seconds = _display_off_seconds()
        self.key_pressed()

    def key_pressed(self):
        """Start the quiet time anew; without one the saver goes on for good."""

        if self._quiet_seconds:
            self.quiet_deadline = monotonic() + self._quiet_seconds

    def can_start_vgm(self):
        """Return whether the screensaver may ask the music service for random music.

        Not while an emulator runs, not on top of Kodi's own music and not
        over a paused video, which a tune in Kodi's player would end.
        """

        return (not is_emulator_running() and not self.parent.player.isPlayingAudio()
                and not self.user_video_paused())

    def user_video_paused(self):
        """Return whether a paused video waits that the screensaver did not start."""

        return not self._playback_owned and bool(xbmc.getCondVisibility(VIDEO_PAUSED_CONDITION))

    def user_video_plays(self):
        """Return whether a video runs that the screensaver did not start."""

        return not self._playback_owned and bool(xbmc.getCondVisibility(VIDEO_PLAYS_CONDITION))

    def show_overlay(self):
        """Show the foreground overlay once per window session."""

        if self._overlay_shown:
            return
        try:
            self._overlay.show()
            self._overlay_shown = True
            self.apply_overlay_settings()
        except Exception as error:  # noqa: BLE001 - logged, the render loop reports the missing controls
            xbmc.log(
                f"UMSA SSaver: could not show the overlay: {error}",
                xbmc.LOGERROR)

    def apply_overlay_settings(self):
        """Hide the overlay parts the user switched off.

        ``ssaver_info`` hides the game info, ``ssaver_music_info`` the music
        line (Kodi music and VGM).
        """

        hidden = {
            'GameInfo.Hidden': not self.settings.get('info', True),
            'MusicInfo.Hidden': not self.settings.get('music_info', True),
        }
        for name, value in hidden.items():
            self._overlay.setProperty(name, 'true' if value else 'false')

    def close_overlay(self):
        """Close the foreground overlay; repeated calls are safe."""

        if not self._overlay_shown:
            return
        self._overlay_shown = False
        try:
            self._overlay.close()
        except Exception as error:  # noqa: BLE001 - the cleanup must not raise
            xbmc.log(
                f"UMSA SSaver: could not close the overlay: {error}",
                xbmc.LOGWARNING)

    def overlay_control(self, control_id):
        """Return a control of the overlay, which holds the game info."""

        return self._overlay.getControl(control_id)

    def show_left_art(self, filename, kind=left_art.ARTWORK, display=None, use_cache=True):
        """Show the small artwork in the bottom left corner of the overlay.

        A game screen (``left_art.SCREEN``) gets the ratio ``display``
        (``None``: the one of its file), other artwork keeps its file proportions.
        An empty ``filename`` clears the picture.
        """

        control = self.overlay_control(LEFT_ART)
        if not filename:
            control.setImage('')
            return
        aspect = left_art.target_aspect(
            kind, display, image_validator.image_size(filename))
        pos_x, pos_y, width, height = left_art.fit_rect(
            aspect, self.settings['ar_norm'], self.settings['ar_x'])
        control.setPosition(pos_x, pos_y)
        control.setWidth(width)
        control.setHeight(height)
        control.setImage(filename, use_cache)

    def set_label_fade(self, value):
        """Fade the game info of the overlay in (``'0'``) or out (``'1'``)."""

        self._overlay.setProperty('LabelView.Fade', value)

    def hide_label_now(self):
        """Hide the game info at once, without the fade-out.

        Called before new content is set, so a running fade-out does not
        show it for a moment. The skin fades only for ``'1'``.
        """

        self._overlay.setProperty('LabelView.Fade', '')

    def close(self):
        """Close the overlay first, then the window."""

        self.close_overlay()
        super().close()

    def addControl(self, control):
        """Add a control to the window and track it for the cleanup."""

        super().addControl(control)
        if control not in self._dynamic_controls:
            self._dynamic_controls.append(control)

    def removeControl(self, control):
        super().removeControl(control)
        if control in self._dynamic_controls:
            self._dynamic_controls.remove(control)

    def remove_dynamic_controls(self):
        """Remove every dynamically created control, also after a failed mode."""

        for control in list(self._dynamic_controls):
            try:
                self.removeControl(control)
            except Exception as error:  # noqa: BLE001 - the cleanup must not raise
                xbmc.log(
                    f"UMSA SSaver: could not remove control: {error}",
                    xbmc.LOGWARNING)
        self._dynamic_controls = []

    def remember_art(self, art):
        self.current_software_id = art['s_id'] if art else None

    def record_display(self, art):
        """Record the displayed set in the shared screensaver history.

        A missing or invalid ``set_id`` is ignored; database failures are
        logged and never break rendering. Returns ``True`` only when the
        history write succeeded.
        """

        return history.record_display(self.parent.umsa.ggdb, art, kodi=xbmc)

    def open_software(self, software_id):
        """Hand the displayed software to the frontend.

        A missing or invalid id is logged and ignored.
        """

        self.opening = True
        if software_id is None:
            xbmc.log("UMSA SSaver: no displayed software for context handoff", xbmc.LOGWARNING)
            return
        try:
            self.parent.umsa.open_software(int(software_id))
        except (TypeError, ValueError):
            xbmc.log(
                f"UMSA SSaver: invalid software id for handoff: {software_id!r}",
                xbmc.LOGWARNING,
            )
        except Exception as error:  # noqa: BLE001 - never break screensaver dismissal
            xbmc.log(f"UMSA SSaver: software handoff failed: {error}", xbmc.LOGERROR)

    def read_settings(self):
        """Read shared Core settings and screensaver-specific settings."""

        core_settings = get_core_settings()
        parsed = screensaver_settings.ScreensaverSettings.from_addon(
            self.__addon__, core_settings)
        self.settings = parsed.as_legacy_dict()

    def get_random_art(self, art_types, use_filter=True):
        """Return random artwork with the active filter temporarily enabled or disabled.

        ``None`` when nothing was found or the database could not be read.
        """

        ggdb = self.parent.umsa.ggdb
        gamelist = ggdb.gamelist
        previous = gamelist.use_filter
        if previous != use_filter:
            gamelist.set_filter_enabled(use_filter)
        try:
            return _read_or(
                None, "random artwork", ggdb.art_queries.get_random_art, art_types)
        finally:
            if gamelist.use_filter != previous:
                gamelist.set_filter_enabled(previous)

    @property
    def unfiltered_artwork(self):
        """Whether the current mode already ignores the artwork filter."""

        return self._unfiltered_artwork

    def use_unfiltered_artwork(self):
        """Ignore the artwork filter for the rest of the current mode."""

        self._unfiltered_artwork = True

    def own_video_playback(self):
        """Mark the running video playback as started by the screensaver."""

        self._playback_owned = True

    def release_video_playback(self):
        """Forget the playback ownership without stopping the player."""

        self._playback_owned = False

    def next_mode_after_artwork_failure(self):
        """Return the next untried idle mode, or ``None`` when all candidates failed.

        The caller reports ``None`` to the user and stops the screensaver.
        """

        self._failed_modes.add(self.running)
        candidates = [
            mode for mode in self._automatic_mode_candidates
            if mode not in self._failed_modes
        ]
        if MODE_VIDEOS in candidates and not self._videos_may_rotate():
            candidates.remove(MODE_VIDEOS)
        mode = availability.next_rotation_mode(self.running, candidates)
        if mode is not None:
            xbmc.log(
                f"UMSA SSaver: {self.running} failed with and without the filter; "
                f"trying {mode}",
                xbmc.LOGWARNING)
            return mode
        xbmc.log(
            "UMSA SSaver: no usable artwork in any enabled mode", xbmc.LOGERROR)
        return None

    def notify_user(self, message):
        notify_user(message)

    def set_mode_property(self, mode):
        xbmcgui.Window(WINDOW_ID).setProperty(MODE_PROPERTY, mode)

    def check_snapshot(self, snapshot):
        """Return whether the snapshot is not a known bad image and not one color."""

        return image_validator.check_snapshot(
            snapshot,
            bad_images=self.bad_image_list,
            pil_available=PIL,
            kodi=xbmc)

    def get_machine_pic(self, use_set):
        """Return the path of the machine picture of ``use_set``.

        Scanned cabinets come first (own artwork before progettosnaps), then
        the internal pictures for pinballs, reels and arcade. ``''`` when
        there is none or the database could not be read.
        """

        umsa = self.parent.umsa
        return _read_or(
            '', "the machine picture", artwork_selector.machine_picture,
            use_set, umsa.ggdb, umsa.artwork_roots, MEDIA_FOLDER)

    def get_set_artwork(self, art, art_type, source_roots):
        """Return an artwork of the set of ``art``, ``''`` when none is found.

        The set itself first, else its parent, else another clone; own
        artwork first. Also ``''`` when the database could not be read.
        """

        return _read_or(
            '', f"the {art_type} artwork", self.parent.umsa.ggdb.art_queries.get_set_artwork,
            art['id'], art_type, source_roots)

    def resolve_art_path(self, art, source_roots):
        return artwork_selector.resolve_art_path(
            art, source_roots, self.parent.umsa.archive_cache)

    def local_video_path(self, art, source_roots):
        """Return the path of a video to queue; the media cache mode may copy it first."""

        cache = self.parent.umsa.archive_cache
        if cache is None:
            return self.resolve_art_path(art, source_roots)
        return artwork_selector.local_video_path(art, source_roots, cache, self.abort_wait)

    def _extract_archive_video(self, art, source_roots):
        """Extract an eXoDOS videosnap from its ZIP archive into the archive cache.

        Returns:
            The extracted path, or ``None`` when extraction failed or the
            videosnap is not archive-backed.
        """

        if not temp_video.is_archive_videosnap(art):
            return None
        location = archive_location(art, source_roots)
        if location is None:
            xbmc.log(
                f"UMSA SSaver: invalid archive location of video {art.get('archive_member')}",
                xbmc.LOGERROR)
            return None
        try:
            return self.parent.umsa.archive_cache.extract(*location, wait=self.abort_wait)
        except (OSError, KeyError, zipfile.BadZipFile) as error:
            xbmc.log(
                f"UMSA SSaver: failed to extract {location[1]} from {location[0]}: {error}",
                xbmc.LOGERROR)
            return None

    def add_video_to_playlist(self):
        """Add a random video to the playlist.

        Candidates that cannot be played (e.g. failed eXoDOS extraction) are
        skipped, with a bounded number of attempts.

        Returns:
            ``True`` when a video was queued, ``False`` when none was found.

        Raises:
            ShutdownRequested: Kodi asked the script to end; nothing was queued.
        """

        xbmc.log("UMSA SSaver: add video to playlist", xbmc.LOGDEBUG)
        source_roots = self.parent.umsa.artwork_roots

        for _attempt in range(10):
            if self.abort_requested():
                raise ShutdownRequested("shutdown during the search for a video")
            rand_vid = self.get_random_art(
                ['videosnaps'], use_filter=not self._unfiltered_artwork)
            if not rand_vid:
                xbmc.log("UMSA SSaver: did not find any videos", xbmc.LOGWARNING)
                return False

            # An eXoDOS archive video is always extracted, never played from a zip://
            # URL (a playlist cannot play one); when the extraction fails the candidate
            # is rejected. Other videos are copied when the media cache mode asks for it.
            if temp_video.is_archive_videosnap(rand_vid):
                filename = self._extract_archive_video(rand_vid, source_roots)
                if filename is None:
                    xbmc.log(
                        f"UMSA SSaver: required extraction failed for eXoDOS video "
                        f"(set_id={rand_vid.get('id')}, member={rand_vid.get('archive_member')}), "
                        "trying next candidate",
                        xbmc.LOGWARNING)
                    continue
            else:
                filename = self.local_video_path(rand_vid, source_roots)
                if not filename:
                    xbmc.log("UMSA SSaver: no playable video file found, trying next candidate", xbmc.LOGWARNING)
                    continue

            xbmc.log(f"UMSA SSaver: videoadd: added {filename}", xbmc.LOGDEBUG)
            machine_pic = self.get_machine_pic(rand_vid)
            # eXoDOS and GB64 rows bring their flyer/cover along.
            snapshot = rand_vid.get('left_pic') or self.get_set_artwork(
                rand_vid, artwork_selector.left_picture_type(rand_vid), source_roots)
            xbmc.log(f"UMSA SSaver {snapshot}", xbmc.LOGDEBUG)
            video_item = video_playlist.build_video_item(
                rand_vid, machine_pic, snapshot, xbmcgui)
            self.playlist.add(url=filename, listitem=video_item)
            self._video_playlist_urls.append(filename)
            xbmc.log(f"UMSA SSaver: playlist size {self.playlist.size()}, pos {self.playlist.getposition()}",
                     xbmc.LOGDEBUG)
            return True

        xbmc.log("UMSA SSaver: exhausted candidate attempts, no playable video found", xbmc.LOGWARNING)
        return False

    def next_video_queued(self):
        """Return whether a video waits behind the playing one."""

        return 0 <= self.playlist.getposition() < self.playlist.size() - 1

    def stop_video_playback(self):
        """Stop the video playback, but only when the screensaver started it."""

        if not self._playback_owned:
            return
        player = getattr(self.parent, 'player', None)
        if player is None:
            return
        try:
            player.stop()
        except Exception as error:  # noqa: BLE001 - stopping must never raise
            xbmc.log(
                f"UMSA SSaver: could not stop the video playback: {error}",
                xbmc.LOGWARNING)

    def rotating(self):
        """Return whether this session switches the image modes on a timer."""

        return bool(self.rotate_modes and (self.settings.get('mode_switch_minutes') or 0) > 0)

    def videos_muted(self, rotating=None):
        """Return whether the videos start without sound.

        That is the case with a video volume of 0 or, in a rotating session,
        with "start muted in rotation". ``rotating`` overrides the state of
        the running session (the monitor asks before the session starts).
        """

        if rotating is None:
            rotating = self.rotating()
        return (self.settings.get('video_volume', 100) == 0
                or bool(rotating and self.settings.get('video_mute_rotation')))

    def mute_videos(self):
        """Prepare the sound before the videos start.

        Muted videos mute Kodi and leave a running VGM alone. Videos with
        sound stop a running VGM, because they would play on top of it, and
        play at ``ssaver_video_volume`` percent of the current Kodi volume.
        """

        if self.videos_muted():
            self._video_mute.mute()
            return
        if music_active():
            xbmc.log("UMSA SSaver: videos with sound, stopping the VGM playback",
                     xbmc.LOGINFO)
            send_music_command(VGM_ACTION_STOP)
        percent = self.settings.get('video_volume', 100)
        if percent < 100:
            self._video_volume.apply(percent)

    def restore_video_sound(self):
        """Give Kodi its sound back when the screensaver changed it; repeated calls are safe."""

        self._video_mute.restore()
        self._video_volume.restore()

    def shutdown_video_mode(self):
        """Stop the video playback and restore the sound.

        The entries of the video mode stay in the Kodi video playlist, which
        the start of the mode had replaced. Repeated calls are safe.
        """

        if self.video_teardown:
            return
        self.video_teardown = True
        xbmc.log("UMSA SSaver: shutting the video mode down", xbmc.LOGDEBUG)
        self.stop_video_playback()
        self._playback_owned = False
        self.restore_video_sound()

    def reset_render_state(self):
        """Drop the artwork and the controls of the previous mode."""

        self.remove_dynamic_controls()
        self.wall = {}
        self._wall_created = False
        self.art_types = None
        self.current_software_id = None
        self._unfiltered_artwork = False

    def prepare_artwork_mode(self):
        """Stop the video playback, reset the previous mode and select an artwork mode.

        The configured image modes come first.

        Returns:
            The new mode, or ``None`` when no artwork is available or the
            availability check failed.
        """

        xbmc.log("UMSA SSaver: preparing an artwork mode", xbmc.LOGDEBUG)
        self.stop_video_playback()
        self._playback_owned = False
        self.restore_video_sound()
        try:
            candidates = availability.image_fallback_modes(
                self.parent.umsa.ggdb, list(self.settings.get('type') or []))
        except availability.AvailabilityError as error:
            xbmc.log(
                f"UMSA SSaver: artwork mode check failed: {error}", xbmc.LOGWARNING)
            return None
        if not candidates:
            xbmc.log(
                "UMSA SSaver: no artwork mode with available artwork",
                xbmc.LOGWARNING)
            return None
        mode = screensaver_settings.choose_mode(candidates)
        self.reset_render_state()
        self.running = mode
        self.art_types = None
        self.set_mode_property(mode)
        xbmc.log(f"UMSA SSaver: switched to the {mode} mode", xbmc.LOGINFO)
        return mode

    def request_video_fallback(self):
        """Ask the video loop to leave the video mode: no video was found.

        Called from an action. Only a flag is set, so no render loop starts
        inside a Kodi callback.
        """

        xbmc.log(
            "UMSA SSaver: no screensaver video found while running",
            xbmc.LOGWARNING)
        self._video_fallback_requested = True

    def take_video_fallback_request(self):
        requested = getattr(self, '_video_fallback_requested', False)
        self._video_fallback_requested = False
        return requested

    def abort_requested(self):
        """Return whether Kodi asked this script to end.

        Kodi kills the script 5 s after the abort flag is set; open modal
        dialogs and a running playback would hang Kodi then. A parent without
        the abort flag counts as no request.
        """

        try:
            return bool(self.parent.abortRequested())
        except AttributeError:
            # Test stand-ins of the monitor have no abort flag.
            return False

    def abort_wait(self, _milliseconds):
        """Tell a Core copy at once whether to stop (``umsa_core.abort.Wait``).

        Never waits: Kodi delivers keys while a script waits, and one of them
        could start a second search for a video inside the copy.
        """

        return self.abort_requested()

    def abort_screensaver(self, reason):
        """End the screensaver because Kodi asked the script to end.

        The running loop sees ``running == 'no'`` and ends;
        ``get_art_and_call_saver`` closes the windows in its ``finally``.
        Repeated calls are safe.
        """

        if self._aborting:
            return
        self._aborting = True
        xbmc.log(f"UMSA SSaver: Kodi asked to stop ({reason}), shutting down", xbmc.LOGWARNING)
        self.parent.reallyDeactivateScreensaver()

    def finish_screensaver(self):
        """Release the screensaver resources and close the window."""

        self.shutdown_video_mode()
        self.remove_dynamic_controls()
        self.close()
        xbmc.log("UMSA SSaver - call screensaver deactivate", xbmc.LOGINFO)
        self.parent.reallyDeactivateScreensaver()

    def _reset_session_state(self):
        """Clear the session state: the Monitor reuses one Saver for every doModal()."""

        self.video_teardown = False
        self._playback_owned = False
        self._video_playlist_urls = []
        self.running = MODE_NONE
        self.art_types = None
        self.current_software_id = None
        self.opening = False
        self._video_started = None
        self._pending_mode = None
        self._video_fallback_requested = False
        self._aborting = False
        self._unfiltered_artwork = False
        self._automatic_mode_candidates = []
        self._failed_modes = set()
        self._leave_key_at = None
        self._quiet_seconds = 0
        self.quiet_deadline = None

    def next_rotation_mode(self):
        """Return the image mode the timed mode switch continues with.

        ``None`` keeps the current mode (no other image mode has artwork, or
        the availability check failed).
        """

        configured = list(self.settings.get('type') or [])
        try:
            candidates = availability.rotation_candidates(
                self.parent.umsa.ggdb, configured,
                include_videos=self._videos_may_rotate())
        except availability.AvailabilityError as error:
            xbmc.log(
                f"UMSA SSaver: mode switch check failed, keeping {self.running}: {error}",
                xbmc.LOGWARNING)
            return None
        candidates = [mode for mode in candidates if mode not in self._failed_modes]
        mode = availability.next_rotation_mode(self.running, candidates)
        if mode is None:
            xbmc.log(
                f"UMSA SSaver: no other mode with artwork, keeping {self.running}",
                xbmc.LOGINFO)
        return mode

    def _videos_may_rotate(self):
        """Return whether the video mode may join the timed mode switch.

        Never while Kodi music plays or a video of the user is paused: a
        starting video would stop it. A VGM track plays on under muted
        videos; videos with sound would stop it.
        """

        if self.user_video_paused() or _kodi_music_plays(self.parent.player):
            return False
        return self.videos_muted() or not music_active()

    def mark_video_start(self):
        self._video_started = monotonic()

    def video_mode_expired(self):
        """Return whether the video mode ran for its mode time.

        Only an automatically started screensaver rotates.
        """

        minutes = self.settings.get('mode_switch_minutes') or 0
        if minutes <= 0 or not self.rotate_modes or self._video_started is None:
            return False
        return monotonic() - self._video_started >= minutes * 60

    def start_video_drain(self):
        """Let the video mode run out when its mode time is up.

        Called at the end of a video. No further video is queued: the one
        Kodi just started is the last. When it ends, Kodi resets its
        playlist player, which the next fullscreen start needs; stopping
        that video early would leave the reset out and every later video
        would play in the small video window of the skin.

        Returns:
            ``False`` when no other mode is available: the videos continue
            and their mode time starts again.
        """

        next_mode = self.next_rotation_mode()
        if next_mode is None or next_mode == MODE_VIDEOS:
            self.mark_video_start()
            return False
        self._pending_mode = next_mode
        xbmc.log(
            f"UMSA SSaver: video time is up, {next_mode} follows after the last queued video",
            xbmc.LOGINFO)
        return True

    def video_drain_done(self):
        return self._pending_mode is not None

    def end_video_drain(self):
        """Finish the run-out video mode and return the waiting mode.

        Called at the end of the last queued video. Stops a video the user
        started with "next" and restores the sound.
        """

        next_mode = self._pending_mode
        self._pending_mode = None
        self.stop_video_playback()
        self._playback_owned = False
        self.restore_video_sound()
        self._video_started = None
        return next_mode

    def enter_next_mode(self, mode):
        """Switch from the finished mode to ``mode`` and reset its leftovers."""

        xbmc.log(
            f"UMSA SSaver: mode time is up, switching from {self.running} to {mode}",
            xbmc.LOGINFO)
        self.reset_render_state()
        for name in ('SlideView.Slide1', 'SlideView.Slide2',
                     'SlideView.Fade11', 'SlideView.Fade12'):
            self.clearProperty(name)
        self.hide_label_now()
        self._unfiltered_artwork = False
        self.running = mode
        self.set_mode_property(mode)

    def run_render_sessions(self):
        """Run one session per mode until the screensaver stops.

        A mode switch or a video fallback starts the next mode in a new
        session: no recursion and no loop inside a Kodi player callback.
        """

        while self.running != MODE_NONE:
            mode = self.running
            if mode == MODE_VIDEOS:
                session = video_session.VideoSession(self, kodi=xbmc)
            else:
                session = rendering.RenderSession(self, gui=xbmcgui, kodi=xbmc)
            session.run()
            if self.running == MODE_NONE:
                return
            if session.next_mode is not None:
                self.enter_next_mode(session.next_mode)
            elif self.running == mode:
                return

    def get_art_and_call_saver(self):
        """Run the mode sessions and always finish the screensaver."""

        try:
            self.run_render_sessions()
        finally:
            # Also runs when a session raises: video teardown and window close.
            self.finish_screensaver()

    def _available_wall_art_types(self):
        """Return the wall artwork types the artwork database holds.

        A failed availability check counts as "everything available".
        """

        ggdb = self.parent.umsa.ggdb
        try:
            return [
                art_type for art_type in wall_layout.WALL_ART_TYPES
                if availability.has_artwork(ggdb, [art_type])]
        except availability.AvailabilityError as error:
            xbmc.log(
                f"UMSA SSaver: wall artwork check failed: {error}",
                xbmc.LOGWARNING)
            return list(wall_layout.WALL_ART_TYPES)

    def create_wall(self):
        """Create the wall controls once per wall session; a second call does nothing."""

        if self._wall_created:
            xbmc.log("UMSA SSaver: wall already created", xbmc.LOGDEBUG)
            return
        rows, art_types, known = wall_layout.resolve_wall(
            self.settings['wall'], self._available_wall_art_types())
        if not known:
            xbmc.log(
                "UMSA SSaver: unknown wall titles mode "
                f"{self.settings['wall']['titles']!r}, showing snaps",
                xbmc.LOGWARNING)
        self.wall['art_types'] = art_types
        grid = wall_layout.compute_grid(
            rows, self.settings['ar_norm'], self.settings['ar_x'])
        self.wall['width'] = grid['width']
        self.wall['height'] = grid['height']
        self.wall['vert_width'] = grid['vert_width']
        self.wall['vert_x'] = grid['vert_x']
        self.wall['pics'] = grid['pics']
        self.wall['pos'] = list(range(self.wall['pics']))
        # One stretch and one keep control per cell, reused for every picture.
        self.wall['cells'] = wall_layout.cell_positions(
            rows, grid['cols'], grid['width'], grid['height'], grid['evspace'])
        self.wall['slots'] = []
        for pos_x, pos_y in self.wall['cells']:
            slot = {
                wall_layout.STRETCH: xbmcgui.ControlImage(
                    pos_x, pos_y, self.wall['width'], self.wall['height'], ''),
                wall_layout.KEEP: xbmcgui.ControlImage(
                    pos_x, pos_y, self.wall['width'], self.wall['height'], '', 2),
            }
            for control in slot.values():
                self.addControl(control)
            self.wall['slots'].append(slot)

        wall_layout.shuffle_positions(self.wall['pos'])
        if self.settings['wall']['free'] == 0:
            self.wall['free'] = 0
        else:
            self.wall['free'] = wall_layout.free_slot_count(
                self.wall['pics'], self.settings['wall']['free'])
            self.wall['freelist'] = []

        self._wall_created = True


class Player(xbmc.Player):
    """Kodi player of the video mode.

    The callbacks stay short: start and end of a playback only queue an
    event in ``events``, which ``video_session.VideoSession`` takes. Kodi
    delivers the callbacks inside the ``sleep`` of that loop, so a callback
    that waited itself would nest the following ones.

    History is recorded only in ``onAVStarted``: ``onPlayBackStarted`` may
    fire before a stream exists.
    """

    # Events nobody takes (playback outside the video mode) must not pile up.
    MAX_EVENTS = 64

    def __init__(self, **kwargs):
        self.parent = kwargs['itself']
        # The guard identifies the playlist item whose history was already recorded or skipped.
        self._playback_instance = 0
        self._history = history.PlaybackHistoryGuard()
        # Ended, Stopped and Error may all fire for one playback; instance
        # numbers only grow, so the last finalised one is enough.
        self._finalized_instance = None
        # Tuples of (kind, playback instance, playing file).
        self.events = deque(maxlen=self.MAX_EVENTS)

    def take_events(self):
        events = list(self.events)
        self.events.clear()
        return events

    def get_playing_file(self):
        """Return the file that is playing, or ``None``."""

        try:
            return self.getPlayingFile()
        except RuntimeError:
            return None

    def onAVStarted(self):
        """Record the displayed video once a stream is available.

        Once per playback instance and only in video mode; a video of the
        user ends an image mode. Missing ``umsa_set_id`` metadata and
        database failures are logged; no exception escapes this callback.
        """

        try:
            self._end_image_mode_for_video()
            history.record_video_playback(
                self, self._history, kodi=xbmc,
                read_set_id=read_set_id,
                read_software_id=read_software_id)
        except SystemExit:
            self.parent.saver.abort_screensaver('SystemExit')
        except Exception as err:  # noqa: BLE001 - a history failure must never escape into Kodi's player callback
            xbmc.log(
                f"UMSA SSaver Player: onAVStarted history recording failed: {err}",
                xbmc.LOGWARNING)

    def onPlayBackResumed(self):
        self._end_image_mode_for_video()

    def _end_image_mode_for_video(self):
        """Stop an image mode when a video of the user plays under it."""

        # The monitor creates the player before the window.
        saver = getattr(self.parent, 'saver', None)
        if saver is not None and saver.running in IMAGE_MODES and saver.user_video_plays():
            xbmc.log("UMSA SSaver Player: a video plays, stopping the screensaver", xbmc.LOGINFO)
            self.parent.reallyDeactivateScreensaver()

    def onPlayBackStarted(self):
        """Queue a start event; history is written by ``onAVStarted``."""

        self._playback_instance += 1
        try:
            xbmc.log("UMSA SSaver Player: onPlayBackStarted", xbmc.LOGINFO)
            self.events.append((
                video_session.EVENT_STARTED, self._playback_instance,
                self.get_playing_file()))
        except SystemExit as err:
            xbmc.log(f"UMSA SSaver SystemExit onPlayBackStarted: {err}", xbmc.LOGWARNING)
            self.parent.saver.abort_screensaver('SystemExit')

    def onPlayBackEnded(self):
        self._handle_playback_stopped()

    def onPlayBackStopped(self):
        self._handle_playback_stopped()

    def onPlayBackError(self):
        self._handle_playback_stopped()

    def _handle_playback_stopped(self):
        """Queue one end event per playback instance.

        Later callbacks of the same instance (e.g. error followed by
        stopped) are ignored.
        """

        instance = self._playback_instance
        if instance == self._finalized_instance:
            xbmc.log(
                f"UMSA SSaver Player: duplicate playback finalization for "
                f"instance {instance}, ignoring",
                xbmc.LOGDEBUG)
            return
        self._finalized_instance = instance

        try:
            xbmc.log("UMSA SSaver Player: playback stopped/ended/error", xbmc.LOGINFO)
            self.events.append((video_session.EVENT_ENDED, instance, None))
        except SystemExit as err:
            xbmc.log(f"UMSA SystemExit onPlayBackStopped: {err}", xbmc.LOGWARNING)
            self.parent.saver.abort_screensaver('SystemExit')


class Monitor(xbmc.Monitor):
    """Kodi monitor that owns the player and the saver window."""

    def __init__(self, **kwargs):
        self.umsa = kwargs['itself']
        self.inhibits_kodi_screensaver = False
        __addon__ = xbmcaddon.Addon(id='screensaver.umsa.mame.surfer')
        self.player = Player(itself=self)
        self.vgmaction = False
        self.saver = Saver(
            SAVER_XML, __addon__.getAddonInfo('path'), SKIN_NAME, SKIN_RESOLUTION, itself=self)

    def _mode_candidates(self, configured, rotating=False):
        """Return the modes that may be selected.

        A starting video ends the music in Kodi's player and a paused video
        of the user, so the video mode is left out then. A VGM track only
        excludes it when the videos would have sound (``rotating`` tells
        whether the session rotates). When it is the only configured mode,
        the image modes are added temporarily; the settings stay.
        """

        candidates = list(configured)
        if MODE_VIDEOS not in candidates:
            return candidates
        if self.saver.user_video_paused():
            xbmc.log("UMSA SSaver Monitor: a video is paused, no video mode", xbmc.LOGINFO)
            return [mode for mode in candidates if mode != MODE_VIDEOS] or list(IMAGE_MODES)
        audio = _kodi_music_plays(self.player)
        if not (audio or music_active()):
            return candidates
        if not audio and self.saver.videos_muted(rotating):
            return candidates
        others = [mode for mode in candidates if mode != MODE_VIDEOS]
        if not others:
            xbmc.log(
                "UMSA SSaver Monitor: video mode is not possible while music plays",
                xbmc.LOGINFO)
            self.saver.notify_user(tr(S.NO_VIDEO_MODE_WITH_MUSIC))
            candidates = candidates + list(IMAGE_MODES)
        return [mode for mode in candidates if mode != MODE_VIDEOS]

    def report_no_content(self, plan):
        """Log and notify that there is nothing to show."""

        xbmc.log(
            f"UMSA SSaver Monitor: no screensaver content available ({plan.reason})",
            xbmc.LOGWARNING)
        if plan.reason == availability.REASON_NO_VIDEOS:
            self.saver.notify_user(tr(S.NO_VIDEOS))
        if plan.reason != availability.REASON_NO_MODES:
            self.saver.notify_user(tr(S.NO_ARTWORK))

    def startme(self):
        """Start the screensaver unless it is already running."""

        xbmc.log("UMSA SSaver Monitor: screensaver activated", xbmc.LOGINFO)
        if self.saver.running == MODE_NONE:
            self.start_planned()
        xbmc.log("UMSA SSaver Monitor: onScreensaverActivated routine stop", xbmc.LOGINFO)

    def start_planned(self, rotate=False):
        """Pick a mode like the idle start does and run the screensaver in it.

        The session rotates the image modes when ``ssaver_rotation`` is on;
        ``rotate`` forces the rotation (with the stored minutes) even when
        the setting is off. Over a paused video the cross mode comes first.
        Returns when the screensaver ended or could not start.
        """

        saver = self.saver
        configured = list(saver.settings.get('type') or [])
        if not configured:
            xbmc.log("UMSA SSaver Monitor: no screensaver mode active, can't start.", xbmc.LOGWARNING)
            return
        if rotate:
            saver.settings['rotation'] = True
            saver.settings['mode_switch_minutes'] = max(
                1, saver.settings.get('rotation_minutes') or 1)
        rotating = (saver.settings.get('mode_switch_minutes') or 0) > 0
        candidates = self._mode_candidates(configured, rotating)
        chooser = availability.choose_over_video if saver.user_video_paused() else choice
        try:
            plan = availability.plan_start(
                self.umsa.ggdb, candidates, configured=configured, chooser=chooser)
        except availability.AvailabilityError as error:
            xbmc.log(
                f"UMSA SSaver Monitor: artwork check failed: {error}",
                xbmc.LOGERROR)
            saver.notify_user(tr(S.ARTWORK_CHECK_FAILED))
            return
        if not plan.ok:
            self.report_no_content(plan)
            return
        if plan.reason == availability.REASON_NO_VIDEOS:
            saver.notify_user(tr(S.NO_VIDEOS))
        saver._reset_session_state()
        # An explicit script request keeps its mode and does not rotate.
        saver.rotate_modes = True
        saver._automatic_mode_candidates = [
            mode for mode in plan.candidates if mode in configured
        ]
        if plan.mode not in saver._automatic_mode_candidates:
            saver._automatic_mode_candidates.append(plan.mode)
        saver.running = plan.mode
        saver.art_types = None
        saver.set_mode_property(plan.mode)
        xbmc.log(f"UMSA SSaver Monitor: starting {saver.running} saver", xbmc.LOGINFO)
        saver.doModal()

    def keep_script_running(self):
        """Keep the script alive after Kodi woke it.

        The saver stays active on purpose (video mode, VGM commands), but
        Kodi stops the script in two ways, and each forced stop hung Kodi:

        - waking a Python screensaver (a starting video counts) schedules
          ``StopScript`` 15 s later; the alarm is cancelled here;
        - when the idle time passes again, Kodi activates its screensaver
          anew and stops the running script first; the manual screensaver
          state inhibits that until this instance ends.
        """

        xbmc.log("UMSA SSaver Monitor: cancelling Kodi's screensaver script stop", xbmc.LOGDEBUG)
        xbmc.executebuiltin(f'CancelAlarm({KODI_SCREENSAVER_STOP_ALARM},true)')
        if not self.inhibits_kodi_screensaver:
            xbmc.log("UMSA SSaver Monitor: inhibiting Kodi's idle screensaver", xbmc.LOGINFO)
            set_screensaver_manual(True)
            self.inhibits_kodi_screensaver = True

    def onScreensaverDeactivated(self):
        """Stop the screensaver, except for the video mode, VGM and the wake key.

        Kodi also wakes its screensaver when a paused video plays again; an
        image mode then always stops.

        Kodi swallows the key that wakes its screensaver. With
        ``ssaver_wake_second_key`` it is the first of the two keys that end
        an image mode; the saver goes on and gets every further key in
        ``onAction``.
        """

        xbmc.log("UMSA SSaver Monitor: screensaver deactivated", xbmc.LOGINFO)
        saver = self.saver
        if saver.running in IMAGE_MODES and saver.user_video_plays():
            xbmc.log("UMSA SSaver Monitor: a video plays, stopping screensaver", xbmc.LOGINFO)
            self.vgmaction = False
            self.reallyDeactivateScreensaver()
        elif saver.running == MODE_VIDEOS:
            xbmc.log("UMSA SSaver Monitor: video screensaver stays active", xbmc.LOGINFO)
            self.keep_script_running()
        elif self.vgmaction:
            xbmc.log("UMSA SSaver Monitor: only vgm command send, screensaver stays active", xbmc.LOGDEBUG)
            self.vgmaction = False
            self.keep_script_running()
        elif saver.running in IMAGE_MODES and saver.settings.get('wake_second_key'):
            xbmc.log("UMSA SSaver Monitor: woken, a second key ends the screensaver", xbmc.LOGINFO)
            self.keep_script_running()
            saver.leave_key()
            saver.start_quiet_time()
        elif music_active():
            xbmc.log("UMSA SSaver Monitor: dont stop as random vgm plays and it could be a command", xbmc.LOGDEBUG)
            self.keep_script_running()
        else:
            xbmc.log("UMSA SSaver Monitor: no vgm playing, stopping screensaver", xbmc.LOGDEBUG)
            self.reallyDeactivateScreensaver()

    def reallyDeactivateScreensaver(self):
        """Signal the active saver to stop.

        Setting ``running`` to ``no`` ends the loops and lets ``doModal``
        return; the video playback is stopped with it.
        """

        xbmc.log("UMSA SSaver Monitor: now really deactive screensaver", xbmc.LOGINFO)
        self.saver.running = MODE_NONE
        self.saver.shutdown_video_mode()
        xbmcgui.Window(WINDOW_ID).setProperty(MODE_PROPERTY, MODE_NONE)

    def onDPMSActivated(self):
        """Stop the screensaver when the display goes to sleep, whatever runs.

        Kodi ends its own screensaver right after this callback; a saver that
        stayed would keep reading the share for a dark display. A VGM track
        belongs to the frontend and keeps playing.
        """

        xbmc.log("UMSA SSaver Monitor: display sleeps, stopping screensaver", xbmc.LOGINFO)
        self.vgmaction = False
        self.reallyDeactivateScreensaver()
