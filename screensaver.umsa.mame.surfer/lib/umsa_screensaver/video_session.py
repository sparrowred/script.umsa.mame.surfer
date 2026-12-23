"""The video mode of the screensaver.

One loop drives the video mode inside ``Saver.onInit`` and is the only place
that waits (``kodi.sleep``): Kodi delivers the player callbacks and actions
there. The callbacks only queue events; the loop takes them, feeds the
playlist, fades the labels and checks Kodi's abort request on every pass.
"""

from time import monotonic

from umsa_core import ShutdownRequested

from . import left_art
from . import strings as S
from .constants import INFO_DETAIL, INFO_LABEL, MODE_NONE, MODE_VIDEOS, PIC_MACHINE
from .strings import tr

# Milliseconds.
WAIT_POLL_INTERVAL = 250

# Seconds the label fading waits for the duration of a video.
VIDEO_STARTUP_TIMEOUT = 15.0

EVENT_STARTED = 'started'
EVENT_ENDED = 'ended'


def label_times(total_time, delay=0):
    """Return ``(show_at, hide_at)`` in seconds for a video length.

    The label appears a few seconds after the start (not before ``delay``
    seconds, but at least one second before ``hide_at``) and disappears
    shortly before the end.
    """

    if total_time > 28:
        show_at, hide_at = 10, total_time-10
    elif total_time > 16:
        show_at, hide_at = 8, total_time-2
    else:
        show_at, hide_at = 4, total_time-1
    return min(max(show_at, delay), hide_at-1), hide_at


class VideoLabels:
    """Fade the game info in and out while a video plays.

    A state machine ticked by the video loop: after ``start()`` it waits for
    the duration of the video, then sets the labels and fades them. A video
    that never reports a duration leaves the labels hidden.
    """

    IDLE = 'idle'
    WAITING = 'waiting'
    SHOWING = 'showing'

    def __init__(self, saver, player, kodi, clock=monotonic):
        self.saver = saver
        self.player = player
        self.kodi = kodi
        self._clock = clock
        self.state = self.IDLE
        self._instance = None
        self._since = 0.0
        self._show_at = 0
        self._hide_at = 0
        self._shown = False

    def start(self, instance):
        """Begin the labels of a new video: hide the old info at once."""

        self.saver.hide_label_now()
        self._instance = instance
        self._since = self._clock()
        self._shown = False
        self.state = self.WAITING

    def stop(self, instance):
        """End the labels of the video ``instance``; an older video is ignored."""

        if instance == self._instance:
            self.state = self.IDLE

    def _total_time(self):
        try:
            return int(self.player.getTotalTime())
        except (TypeError, ValueError, RuntimeError):
            # Kodi is not playing (anymore).
            return 0

    def _begin(self, total_time):
        """Set the labels of the playing video and start the fade times."""

        kodi = self.kodi
        saver = self.saver
        self._show_at, self._hide_at = label_times(
            total_time, self.saver.settings.get('info_delay', 0))
        kodi.log(
            f"UMSA SSaver Player: time: {total_time}, start {self._show_at}, "
            f"end {self._hide_at}", kodi.LOGINFO)
        try:
            tag = self.player.getVideoInfoTag()
            saver.overlay_control(INFO_LABEL).setLabel(tag.getTitle())
            saver.overlay_control(INFO_DETAIL).setLabel(' / '.join(tag.getGenres()))
            saver.overlay_control(PIC_MACHINE).setImage(tag.getTrailer())
            directors = tag.getDirectors()
            saver.show_left_art(directors[0] if directors else '', left_art.ARTWORK)
        except RuntimeError:
            self.state = self.IDLE
            return
        self._since = self._clock()
        self._shown = False
        self.state = self.SHOWING

    def tick(self):
        """Advance the labels; called on every pass of the video loop."""

        if self.state == self.WAITING:
            total_time = self._total_time()
            if total_time > 0:
                self._begin(total_time)
            elif self._clock() - self._since >= VIDEO_STARTUP_TIMEOUT:
                self.kodi.log(
                    "UMSA SSaver Player: no video duration after "
                    f"{int(VIDEO_STARTUP_TIMEOUT)} seconds, giving up",
                    self.kodi.LOGWARNING)
                self.state = self.IDLE
        elif self.state == self.SHOWING:
            elapsed = self._clock() - self._since
            if elapsed >= self._hide_at:
                self.saver.set_label_fade('1')
                self.state = self.IDLE
            elif not self._shown and elapsed >= self._show_at:
                self.saver.set_label_fade('0')
                self._shown = True


class VideoSession:
    """Drives the video mode of one screensaver session.

    ``run()`` returns when the saver was stopped, the timed mode switch
    continues with ``next_mode``, or the videos ran out and the saver
    already switched to an artwork mode (``next_mode`` stays ``None``).
    """

    def __init__(self, saver, kodi, clock=monotonic):
        self.saver = saver
        self.kodi = kodi
        self.next_mode = None
        self._labels = VideoLabels(saver, saver.parent.player, kodi, clock)

    def _start(self):
        """Queue two videos and start the playback.

        Returns ``False`` when no video was available at all.
        """

        saver = self.saver
        # A video mode entered by the timed mode switch must not replay old videos.
        saver.playlist.clear()
        saver._video_playlist_urls = []
        queued = 0
        while queued < 2 and self._queue_video():
            queued += 1
        if queued == 0:
            self.kodi.log("UMSA SSaver: no screensaver videos available", self.kodi.LOGWARNING)
            return False
        saver.own_video_playback()
        saver.mute_videos()
        saver.parent.player.play(saver.playlist)
        saver.mark_video_start()
        return True

    def _queue_video(self):
        """Queue a video, retrying unfiltered once the filtered batch fails."""

        if self.saver.add_video_to_playlist():
            return True
        if self.saver.rotate_modes and not self.saver.unfiltered_artwork:
            self.saver.use_unfiltered_artwork()
            self.kodi.log(
                "UMSA SSaver: no playable video with the filter; retrying without the filter",
                self.kodi.LOGWARNING)
            return self.saver.add_video_to_playlist()
        return False

    def _leave_failed_mode(self):
        """Continue with the next idle mode after this video mode failed."""

        saver = self.saver
        saver.stop_video_playback()
        saver.release_video_playback()
        saver.restore_video_sound()
        self.next_mode = saver.next_mode_after_artwork_failure()
        if self.next_mode is None:
            saver.notify_user(tr(S.NO_USABLE_ARTWORK))
            saver.parent.reallyDeactivateScreensaver()

    def _fall_back(self, message):
        """Notify the user and continue with an artwork mode; without artwork stop."""

        saver = self.saver
        saver.notify_user(message)
        new_mode = saver.prepare_artwork_mode()
        if new_mode is None:
            saver.notify_user(tr(S.NO_ARTWORK))
            saver.running = MODE_NONE
            return
        self.kodi.log(f"UMSA SSaver: continuing with the {new_mode} mode", self.kodi.LOGINFO)

    def _playback_ended(self, instance):
        """Handle the end of a video: the safe point of the mode switch."""

        saver = self.saver
        self._labels.stop(instance)
        if saver.video_teardown:
            return
        if saver.video_drain_done():
            self.next_mode = saver.end_video_drain()
            return
        if saver.video_mode_expired() and saver.start_video_drain():
            # Queue nothing: the video Kodi just started is the last.
            return
        self.kodi.log("UMSA SSaver Player: add video to playlist", self.kodi.LOGINFO)
        if not self._queue_video():
            if saver.rotate_modes:
                self._leave_failed_mode()
            else:
                self._fall_back(tr(S.NO_VIDEOS_FOUND))

    def _handle(self, event):
        kind, instance, _playing_file = event
        if kind == EVENT_STARTED:
            self._labels.start(instance)
        elif kind == EVENT_ENDED:
            self._playback_ended(instance)

    def _active(self):
        return self.saver.running == MODE_VIDEOS and self.next_mode is None

    def run(self):
        """Run the video mode until it is left."""

        saver = self.saver
        kodi = self.kodi
        player = saver.parent.player
        try:
            kodi.log("UMSA SSaver: screensaver: video", kodi.LOGDEBUG)
            player.take_events()
            saver.take_video_fallback_request()
            if not self._start():
                if saver.rotate_modes:
                    self._leave_failed_mode()
                else:
                    self._fall_back(tr(S.NO_VIDEOS))
                return
            while self._active():
                if saver.abort_requested():
                    saver.abort_screensaver('video')
                    break
                for event in player.take_events():
                    self._handle(event)
                    if not self._active():
                        break
                if not self._active():
                    break
                if saver.take_video_fallback_request():
                    self._fall_back(tr(S.NO_VIDEOS_FOUND))
                    break
                self._labels.tick()
                kodi.sleep(WAIT_POLL_INTERVAL)
        except ShutdownRequested:
            saver.abort_screensaver('video')
        except SystemExit as err:
            kodi.log(f"UMSA SSaver SystemExit in the video loop: {err}", kodi.LOGWARNING)
            saver.abort_screensaver('SystemExit')
