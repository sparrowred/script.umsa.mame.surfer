"""Rendering of the screensaver artwork.

Render loop of the cross, slide and wall modes (the video mode lives in
``video_session``). It drives the window only through ``Saver`` methods, so
the window stays the single owner of the Kodi controls.
"""

from time import monotonic

from umsa_core import fit_box

from . import cross_layout, left_art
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
    IMAGE_STRETCHED,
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
from .wall_layout import KEEP, STRETCH, picture_geometry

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
        # Cross pictures as (variant, control, visible rectangle), oldest first.
        self.piclist = []
        # Percent of the background the cross pictures leave free.
        self.free_share = 0
        # Part of the screen the cross pictures keep out of, or None.
        self.middle = None
        # A paused video of the user shows through the cross pictures.
        self.over_video = False
        # A cross picture had to leave: the screen is full.
        self.cross_filled = False
        # Controls that left the window and wait for reuse, per variant.
        self.spare = {STRETCH: [], KEEP: []}
        # The layout of the wall mode (wall_layout.Wall).
        self.wall = None
        # Wall pictures as (variant, control) by the index of their slot.
        self.wall_pictures = {}


def take_control(ctx, geometry, filename):
    """Return an image control with a picture that is not in the window yet.

    ``geometry`` is ``(variant, x, y, width, height)``. A control that left
    the window before is reused; adding it puts it on top.
    """

    variant, pos_x, pos_y, width, height = geometry
    if ctx.spare[variant]:
        control = ctx.spare[variant].pop()
        control.setImage(filename)
        control.setPosition(pos_x, pos_y)
        control.setWidth(width)
        control.setHeight(height)
        return control
    if variant == KEEP:
        return ctx.gui.ControlImage(pos_x, pos_y, width, height, filename, 2)
    return ctx.gui.ControlImage(pos_x, pos_y, width, height, filename)


def drop_control(ctx, variant, control):
    """Take a control out of the window and keep it for :func:`take_control`."""

    ctx.saver.removeControl(control)
    ctx.spare[variant].append(control)


def render_cross(ctx, filename, aspect):
    """Show one picture at a random position (cross mode).

    The position spares the newest pictures. The oldest pictures leave
    while less than ``ctx.free_share`` percent of the background is visible
    or more than ``CROSS_MAX_PICTURES`` are shown. Their controls are
    reused: one gets the new picture and comes back on top; the others keep
    their state.
    """

    rects = [rect for _variant, _control, rect in ctx.piclist]
    geometry, new_rect = cross_layout.place(aspect, rects[::-1], ctx.middle)
    for _ in range(cross_layout.surplus(
            [*rects, new_rect], ctx.free_share, CROSS_MAX_PICTURES)):
        ctx.cross_filled = True
        old_variant, oldest, _rect = ctx.piclist.pop(0)
        drop_control(ctx, old_variant, oldest)
    control = take_control(ctx, geometry, filename)
    ctx.piclist.append((geometry[0], control, new_rect))
    ctx.saver.addControl(control)


def render_slide(ctx, filename, aspect):
    """Show one picture in the slide view (slide mode).

    A picture with a known ``aspect`` is fitted into the screen with a
    stretching control, any other one (``None``) keeps its file proportions.
    """

    saver = ctx.saver
    order = ctx.order
    used, unused = IMAGE[order[0]], IMAGE_STRETCHED[order[0]]
    if aspect is not None:
        used, unused = unused, used
        width, height = fit_box(
            aspect * saver.settings['ar_norm'] / saver.settings['ar_x'],
            SCREEN_WIDTH, SCREEN_HEIGHT)
        control = saver.getControl(used)
        control.setPosition((SCREEN_WIDTH - width)//2, (SCREEN_HEIGHT - height)//2)
        control.setWidth(width)
        control.setHeight(height)
    saver.getControl(unused).setImage('')
    saver.getControl(used).setImage(filename)
    saver.setProperty(f'SlideView.Slide{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Slide{order[1]+1}', '1')
    saver.setProperty(f'SlideView.Fade1{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Fade1{order[1]+1}', '1')
    saver.getControl(BACKG[order[0]]).setImage(filename)


def render_wall(ctx, filename, aspect):
    """Show one picture in the next slot of the wall (wall mode).

    The picture it replaces leaves afterwards, so the slot is never empty in
    between.
    """

    saver = ctx.saver
    wall = ctx.wall
    index, freed = wall.next_slot()
    geometry = picture_geometry(wall.slots[index], aspect, wall.variance)
    control = take_control(ctx, geometry, '')
    saver.addControl(control)
    # Only a control of the window can load a picture without Kodi's texture cache.
    control.setImage(filename, False)
    for slot in (index, freed):
        if slot in ctx.wall_pictures:
            drop_control(ctx, *ctx.wall_pictures.pop(slot))
    ctx.wall_pictures[index] = geometry[0], control


def render_wall_background(ctx, filename):
    """Crossfade the background of the wall to a picture."""

    saver = ctx.saver
    order = ctx.order
    saver.getControl(BACKG[order[0]]).setImage(filename)
    saver.setProperty(f'SlideView.Fade1{order[0]+1}', '0')
    saver.setProperty(f'SlideView.Fade1{order[1]+1}', '1')


def render_left_picture(ctx, art, roots):
    """Show the left picture of the artwork in the overlay.

    A snap/title/video row gets the flyer or cover of the set, every other
    row the snap. eXoDOS/GB64 rows bring ``left_pic`` along; the others use
    the clone/parent fallback of ``ArtworkQueries.get_set_artwork``. A wall
    with a free corner sets the size of the picture.
    """

    saver = ctx.saver
    box = ctx.wall.left_box if ctx.wall else None
    if art['type'] in SCREEN_ROW_TYPES:
        if 'left_pic' in art:  # noqa: SIM108 - readability
            snapshot = art['left_pic']
        else:
            snapshot = saver.get_set_artwork(art, left_picture_type(art), roots)
        saver.show_left_art(snapshot, left_art.ARTWORK, use_cache=False, box=box)
    elif 'left_pic' in art:
        saver.show_left_art(
            art['left_pic'], left_art.SCREEN, display_for(art), use_cache=False, box=box)
    else:
        snapshot = saver.get_set_artwork(art, 'snap', roots)
        if snapshot and saver.check_snapshot(snapshot):
            saver.show_left_art(
                snapshot, left_art.SCREEN, display_for(art), use_cache=False, box=box)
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
            for control_id in (*IMAGE, *IMAGE_STRETCHED, *BACKG):
                saver.getControl(control_id).setImage('')
        elif self._mode == MODE_CROSS:
            ctx.piclist.reverse()
            for _variant, control, _rect in ctx.piclist:
                saver.removeControl(control)
        elif self._mode == MODE_WALL:
            for _variant, control in ctx.wall_pictures.values():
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

    def _quiet_time_over(self):
        """Stop a woken screensaver after the display time of Kodi without a key.

        It inhibits Kodi's screensaver and with it the display timer, which
        runs again afterwards. Returns ``True`` when the render loop has to end.
        """

        deadline = getattr(self.saver, 'quiet_deadline', None)
        if deadline is None or self._clock() < deadline:
            return False
        self.kodi.log("UMSA SSaver: no key for the display time, stopping", self.kodi.LOGINFO)
        self._stop_saver()
        return True

    def _must_end(self):
        """Return whether Kodi's abort or the end of the quiet time ends the loop."""

        return self._abort_requested() or self._quiet_time_over()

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

    def _prepare_background(self, ctx):
        """Set how much of the background the cross pictures leave free."""

        settings = self.saver.settings
        ctx.over_video = self.saver.user_video_paused()
        ctx.free_share = settings.get(
            'cross_free_paused' if ctx.over_video else 'cross_free', 0)
        if ctx.over_video and settings.get('cross_middle_free'):
            ctx.middle = cross_layout.middle_rect(ctx.free_share)

    def _cross_prefill(self, ctx):
        """Return whether the cross prefill still fills the screen.

        The first pictures of a cross session follow each other without
        the ``ssaver_time`` pause until the first one had to leave or
        ``CROSS_MAX_PICTURES`` are shown; never over a paused video.
        """

        saver = self.saver
        return (saver.running == MODE_CROSS
                and bool(saver.settings.get('cross_prefill'))
                and not ctx.over_video
                and not ctx.cross_filled
                and len(ctx.piclist) < CROSS_MAX_PICTURES)

    def _wall_prefill(self, ctx):
        """Return whether the wall prefill still fills the wall.

        The first pictures of a wall session follow each other without the
        picture time pause until every slot that stays occupied has one.
        """

        saver = self.saver
        return (saver.running == MODE_WALL
                and bool(saver.settings.get('wall_prefill'))
                and not ctx.wall.filled)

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
        self._prepare_background(ctx)
        self._failures = 0

        try:
            if saver.running == MODE_WALL:
                ctx.wall = saver.create_wall(ctx.over_video)
                # The artwork types of an explicit request win over the wall setting.
                if not saver.art_types:
                    saver.art_types = ctx.wall.art_types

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
                    render_wall(ctx, filename, aspect)
                    # The picture that completes the prefill keeps its time: it sets the background again.
                    if not self._wall_prefill(ctx):
                        render_wall_background(ctx, filename)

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
