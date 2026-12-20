"""Rendering of the screensaver artwork.

Render loop of the cross, slide and wall modes (the video mode lives in
``video_session``). It drives the window only through ``Saver`` methods, so
the window stays the single owner of the Kodi controls.
"""

from random import randint
from time import monotonic

from . import left_art
from . import strings as S
from .artwork_selector import (
    art_types_for_mode,
    aspect_for,
    display_for,
    left_picture_type,
    needs_snapshot_check,
)
from .constants import (
    BACKG,
    IMAGE,
    IMAGE_MODES,
    INFO_DETAIL,
    INFO_LABEL,
    MODE_CROSS,
    MODE_NONE,
    MODE_SLIDE,
    MODE_WALL,
    PIC_MACHINE,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
)
from .strings import tr
from .wall_layout import KEEP, STRETCH, cell_geometry, next_position

CROSS_MAX_X = SCREEN_WIDTH
CROSS_MAX_Y = SCREEN_HEIGHT

# Rows that show a game screen; their left picture is the flyer/cover.
SCREEN_ROW_TYPES = ('snap', 'titles', 'videosnaps')

CROSS_MAX_PICTURES = 60

# Consecutive artwork failures before the screensaver stops.
MAX_ARTWORK_FAILURES = 10

# Milliseconds.
ARTWORK_RETRY_DELAY = 500
WAIT_POLL_INTERVAL = 250

# Milliseconds between two pictures of the cross prefill: short, but the
# sleep lets Kodi deliver pending actions (stop, volume) to the saver.
CROSS_PREFILL_PAUSE = 100


# Seconds the game info (with the left picture) shows before its fade-out,
# the 1 s fade-in of the skin included; the fade-out takes one more second.
INFO_MIN_SECONDS = 2


def info_show_at(delay, wait_time):
    """Return the second of a picture at which its game info fades in.

    ``delay`` is the "wait for game info" setting; a long one is shortened so
    that the info shows ``INFO_MIN_SECONDS`` (fade-in included) before the
    fade-out at ``wait_time - 1``.
    """

    return max(0, min(delay, wait_time - 1 - INFO_MIN_SECONDS))


class RenderContext:
    """State of one screensaver render loop."""

    def __init__(self, saver, gui, kodi):
        self.saver = saver
        self.gui = gui
        self.kodi = kodi
        # The two image/background controls are flipped on every iteration.
        self.order = [0, 1]
        self.lastpos = None
        # Cross pictures as (variant, control), oldest first.
        self.piclist = []
        # Controls that left the window and wait for reuse, per variant.
        self.spare = {STRETCH: [], KEEP: []}
        # Wall pictures shown so far (for the wall prefill).
        self.wall_pictures = 0


def cross_geometry(aspect, x_axis, y_axis):
    """Return ``(variant, x, y, width, height)`` of a cross picture.

    ``x_axis``/``y_axis`` is the random center of the picture. A
    ``NotScaled`` picture needs the ``KEEP`` variant, every other one ``STRETCH``.
    """

    if aspect == 'Vertical':
        return STRETCH, x_axis-180, y_axis-240, 360, 480
    if aspect == 'NotScaled':
        return KEEP, x_axis-270, y_axis-270, 540, 540
    return STRETCH, x_axis-270, y_axis-202, 540, 405


def render_cross(ctx, filename, aspect):
    """Show one picture at a random position (cross mode).

    At most ``CROSS_MAX_PICTURES`` controls are in the window. When it is
    full, the oldest control is reused: it gets the new picture and comes
    back on top; the others keep their state.
    """

    saver = ctx.saver
    variant, pos_x, pos_y, width, height = cross_geometry(
        aspect, randint(0, CROSS_MAX_X), randint(0, CROSS_MAX_Y))
    if len(ctx.piclist) >= CROSS_MAX_PICTURES:
        old_variant, oldest = ctx.piclist.pop(0)
        saver.removeControl(oldest)
        ctx.spare[old_variant].append(oldest)
    if ctx.spare[variant]:
        # Re-adding puts the control on top of the window.
        control = ctx.spare[variant].pop()
        control.setImage(filename)
        control.setPosition(pos_x, pos_y)
        control.setWidth(width)
        control.setHeight(height)
    elif variant == KEEP:
        control = ctx.gui.ControlImage(pos_x, pos_y, width, height, filename, 2)
    else:
        control = ctx.gui.ControlImage(pos_x, pos_y, width, height, filename)
    ctx.piclist.append((variant, control))
    saver.addControl(control)


def render_slide(ctx, filename, aspect):
    """Show one picture in the slide view (slide mode)."""

    saver = ctx.saver
    order = ctx.order
    saver.getControl(IMAGE[order[0]]).setImage(filename)
    saver.setProperty(f'SlideView.Slide{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Slide{order[1]+1}', '1')
    saver.setProperty(f'SlideView.Fade1{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Fade1{order[1]+1}', '1')
    saver.getControl(BACKG[order[0]]).setImage(filename)


def render_wall(ctx, filename, aspect, background=True):
    """Show one picture in the wall (wall mode).

    The controls of the cell are reused: only the picture, the position and
    the size change, no control is created or removed. Without
    ``background`` (wall prefill) the background picture stays as it is.
    """

    saver = ctx.saver
    wall = saver.wall
    order = ctx.order
    lastpos = next_position(wall, ctx.lastpos)
    ctx.lastpos = lastpos

    if wall['free'] != 0:
        wall['freelist'].append(lastpos)
        if len(wall['freelist']) == wall['free']:
            tofree = wall['freelist'].pop(
                randint(0, round(len(wall['freelist'])/2)))
            wall['pos'].insert(0, tofree)
            for control in wall['slots'][tofree].values():
                control.setImage('')

    variant, pos_x, pos_y, width, height = cell_geometry(
        wall['cells'][lastpos], aspect, wall)
    slot = wall['slots'][lastpos]
    for name, control in slot.items():
        if name != variant:
            control.setImage('')
    control = slot[variant]
    control.setPosition(pos_x, pos_y)
    control.setWidth(width)
    control.setHeight(height)
    control.setImage(filename, False)
    if not background:
        return
    saver.getControl(BACKG[order[0]]).setImage(filename)
    saver.setProperty(f'SlideView.Fade1{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Fade1{order[1]+1}', '1')


def render_left_picture(ctx, art, roots):
    """Show the left picture of the artwork in the overlay.

    A snap/title/video row gets the flyer or cover of the set, every other
    row the snap. eXoDOS/GB64 rows bring ``left_pic`` along; the others use
    the clone/parent fallback of ``ArtworkQueries.get_set_artwork``.
    """

    saver = ctx.saver
    if art['type'] in SCREEN_ROW_TYPES:
        if 'left_pic' in art:  # noqa: SIM108 - readability
            snapshot = art['left_pic']
        else:
            snapshot = saver.get_set_artwork(art, left_picture_type(art), roots)
        saver.show_left_art(snapshot, left_art.ARTWORK, use_cache=False)
    elif 'left_pic' in art:
        saver.show_left_art(
            art['left_pic'], left_art.SCREEN, display_for(art), use_cache=False)
    else:
        snapshot = saver.get_set_artwork(art, 'snap', roots)
        if snapshot and saver.check_snapshot(snapshot):
            saver.show_left_art(
                snapshot, left_art.SCREEN, display_for(art), use_cache=False)
        else:
            saver.show_left_art('')


class RenderSession:
    """Drives the render loop of one screensaver session."""

    def __init__(self, saver, gui, kodi, clock=monotonic):
        self.saver = saver
        self.gui = gui
        self.kodi = kodi
        self._failures = 0
        self._use_filter = True
        self._clock = clock
        self._mode_started = None
        # The image mode the screensaver continues with after this session.
        self.next_mode = None
        self._mode = None

    def _wait_time(self):
        """Return the seconds a picture of the running mode stays."""

        settings = self.saver.settings
        return settings.get('mode_times', {}).get(self.saver.running, settings['time'])

    def _cleanup(self, ctx):
        """Clear the images of the mode captured at the start of the loop."""

        saver = self.saver
        if self._mode == MODE_SLIDE:
            saver.getControl(IMAGE[0]).setImage('')
            saver.getControl(IMAGE[1]).setImage('')
            saver.getControl(BACKG[0]).setImage('')
            saver.getControl(BACKG[1]).setImage('')
        elif self._mode == MODE_CROSS:
            ctx.piclist.reverse()
            for _variant, control in ctx.piclist:
                saver.removeControl(control)
        elif self._mode == MODE_WALL:
            for slot in saver.wall.get('slots', []):
                for control in slot.values():
                    saver.removeControl(control)
            saver.getControl(BACKG[0]).setImage('')
            saver.getControl(BACKG[1]).setImage('')

    def _abort_requested(self):
        """Stop the screensaver when Kodi asked the script to end.

        Returns ``True`` when the render loop has to end.
        """

        if not self.saver.abort_requested():
            return False
        self.kodi.log("UMSA SSaver: Kodi asked to stop, ending the render loop", self.kodi.LOGWARNING)
        self._stop_saver()
        return True

    def _wake_window_expired(self):
        """Stop the screensaver when no second key followed Kodi's wake-up.

        Returns ``True`` when the render loop has to end.
        """

        deadline = getattr(self.saver, 'wake_deadline', None)
        if deadline is None or self._clock() < deadline:
            return False
        self.saver.wake_deadline = None
        self.kodi.log("UMSA SSaver: no second key after the wake-up, stopping", self.kodi.LOGINFO)
        self._stop_saver()
        return True

    def _must_end(self):
        """Return whether Kodi's abort or the expired wake window ends the loop."""

        return self._abort_requested() or self._wake_window_expired()

    def _stop_saver(self):
        parent = getattr(self.saver, 'parent', None)
        deactivate = getattr(parent, 'reallyDeactivateScreensaver', None)
        if callable(deactivate):
            deactivate()
        else:
            self.saver.running = MODE_NONE

    def _mode_expired(self):
        """Return whether the image mode ran for its mode time.

        Only an automatically started screensaver rotates; ``0`` minutes
        switches the rotation off.
        """

        minutes = self.saver.settings.get('mode_switch_minutes') or 0
        if minutes <= 0 or self._mode_started is None:
            return False
        if self.saver.running not in IMAGE_MODES or not self.saver.rotate_modes:
            return False
        return self._clock() - self._mode_started >= minutes * 60

    def _switch_mode(self):
        """Handle an expired image mode.

        Returns:
            ``True`` when the session ends because ``next_mode`` follows;
            without another mode the current one keeps running and its
            time starts again.
        """

        next_mode = self.saver.next_rotation_mode()
        if next_mode is None:
            self._mode_started = self._clock()
            return False
        self.next_mode = next_mode
        return True

    def _cross_prefill(self, ctx):
        """Return whether the cross prefill still fills the screen.

        The first pictures of a cross session follow each other without
        the ``ssaver_time`` pause until ``CROSS_MAX_PICTURES`` are shown.
        """

        saver = self.saver
        return (saver.running == MODE_CROSS
                and bool(saver.settings.get('cross_prefill'))
                and len(ctx.piclist) < CROSS_MAX_PICTURES)

    def _wall_prefill(self, ctx):
        """Return whether the wall prefill still fills the wall.

        The first pictures of a wall session follow each other without the
        picture time pause until every tile that stays occupied has one.
        """

        saver = self.saver
        if saver.running != MODE_WALL or not saver.settings.get('wall_prefill'):
            return False
        wall = saver.wall
        # With free tiles only ``free`` tiles are occupied at the same time.
        target = wall['free'] or len(wall['cells'])
        return ctx.wall_pictures < target

    def _wait_before_retry(self):
        """Wait before the next artwork attempt; a stop ends the wait at once."""

        remaining = ARTWORK_RETRY_DELAY
        while remaining > 0:
            if self.saver.running == MODE_NONE or self._must_end():
                return
            step = min(WAIT_POLL_INTERVAL, remaining)
            self.kodi.sleep(step)
            remaining -= step

    def _artwork_failure(self):
        """Handle one failed artwork attempt.

        Returns:
            ``False`` when the render loop has to end, ``True`` when the
            next attempt may follow. A normal shutdown is not a failure.
        """

        if self.saver.running == MODE_NONE:
            return False
        self._failures += 1
        if self._failures >= MAX_ARTWORK_FAILURES:
            if self._use_filter and self.saver.rotate_modes:
                self.kodi.log(
                    f"UMSA SSaver: no usable artwork with the filter after "
                    f"{self._failures} attempts in {self.saver.running}; "
                    "retrying without the filter",
                    self.kodi.LOGWARNING)
                self._use_filter = False
                self._failures = 0
                return True
            if self.saver.rotate_modes:
                self.kodi.log(
                    f"UMSA SSaver: no usable artwork without the filter after "
                    f"{self._failures} attempts in {self.saver.running}",
                    self.kodi.LOGWARNING)
                self.next_mode = self.saver.next_mode_after_artwork_failure()
                if self.next_mode is not None:
                    return False
                self.saver.notify_user(tr(S.NO_USABLE_ARTWORK))
            else:
                self.kodi.log(
                    f"UMSA SSaver: no usable artwork after {self._failures} "
                    "attempts, stopping the screensaver",
                    self.kodi.LOGERROR)
                self.saver.notify_user(tr(S.NO_USABLE_ARTWORK))
            if self.saver.running != MODE_NONE:
                self._stop_saver()
            return False
        self._wait_before_retry()
        return True

    def run(self):  # noqa: C901, PLR0912 - wall loop with many mode branches
        """Run the render loop of an image mode until it is left.

        Ends when the saver stops (``saver.running == 'no'``) or the timed
        mode switch continues with ``next_mode``.
        """

        saver = self.saver
        kodi = self.kodi
        ctx = RenderContext(saver, self.gui, kodi)
        self._failures = 0

        try:
            if saver.running == MODE_WALL:
                saver.create_wall()
                ctx.lastpos = None
                # The artwork types of an explicit request win over the wall setting.
                if not saver.art_types:
                    saver.art_types = saver.wall.get('art_types')

            if not saver.art_types:
                saver.art_types = art_types_for_mode(saver.running)

            # A normal stop has already set saver.running to 'no' when the
            # loop ends, but the cleanup needs the mode of this session.
            self._mode = saver.running

            self._mode_started = self._clock()

            while saver.running != MODE_NONE:
                # Safe point: the previous artwork is complete.
                if self._must_end():
                    break
                if self._mode_expired() and self._switch_mode():
                    break
                art = saver.get_random_art(
                    saver.art_types, use_filter=self._use_filter)
                saver.remember_art(art)
                if not art:
                    kodi.log("UMSA SSaver: no artwork returned, skipping iteration", kodi.LOGDEBUG)
                    if not self._artwork_failure():
                        break
                    continue

                roots = saver.parent.umsa.artwork_roots
                filename = saver.resolve_art_path(art, roots)

                if not filename:
                    kodi.log("UMSA SSaver: artwork has no usable file, skipping iteration", kodi.LOGWARNING)
                    if not self._artwork_failure():
                        break
                    continue

                if needs_snapshot_check(art['type']) and not saver.check_snapshot(filename):
                    if not self._artwork_failure():
                        break
                    continue

                aspect = aspect_for(art)

                # New content must not show up in a running fade-out.
                saver.hide_label_now()

                saver.overlay_control(PIC_MACHINE).setImage(
                    saver.get_machine_pic(art), False)

                render_left_picture(ctx, art, roots)

                saver.overlay_control(INFO_LABEL).setLabel(f"{art['gamename']}")
                detail = f"{art['year']}, {art['maker']}"
                if art.get('system_abbr'):
                    detail = f"{detail} \u00b7 {art['system_abbr']}"
                saver.overlay_control(INFO_DETAIL).setLabel(detail)

                if saver.running == MODE_CROSS:
                    render_cross(ctx, filename, aspect)
                elif saver.running == MODE_SLIDE:
                    render_slide(ctx, filename, aspect)
                elif saver.running == MODE_WALL:
                    ctx.wall_pictures += 1
                    # the picture that completes the prefill keeps its time: it sets the background again
                    render_wall(ctx, filename, aspect, background=not self._wall_prefill(ctx))

                # Kodi gives no image-load callback, so the completed render
                # path is the display-success boundary; a partial render is
                # never recorded.
                saver.record_display(art)

                self._failures = 0

                if self._cross_prefill(ctx) or self._wall_prefill(ctx):
                    # The game info stays hidden instead of flickering.
                    saver.set_label_fade('1')
                    kodi.sleep(CROSS_PREFILL_PAUSE)
                    continue

                wait_time = self._wait_time()
                show_at = info_show_at(
                    saver.settings.get('info_delay', 0), wait_time)

                count = 0
                while count < wait_time:
                    if count == show_at:
                        saver.set_label_fade('0')
                    if count == wait_time-1:
                        saver.set_label_fade('1')
                    count += 1
                    kodi.sleep(1000)
                    # The mode switch does not wait for the whole ssaver_time.
                    if (saver.running == MODE_NONE or self._must_end()
                            or self._mode_expired()):
                        break

                ctx.order.reverse()

        finally:
            self._cleanup(ctx)
