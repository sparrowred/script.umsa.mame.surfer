"""Artwork availability checks and mode planning of the screensaver.

Kodi-free. Asks the artwork database whether a mode has anything to show; it
never scans the filesystem, a missing file is left to the render loop.
"""

from random import choice

from .artwork_selector import art_types_for_mode
from .constants import IMAGE_MODES, MODE_CROSS, MODE_SLIDE, MODE_VIDEOS, MODE_WALL

# Order of the timed mode switch; the muted video mode joins at the end.
ROTATION_ORDER = (*IMAGE_MODES, MODE_VIDEOS)

# Order of the first mode over a paused video of the user. The caller leaves
# the video mode out; it is listed for a video paused after that check.
OVER_VIDEO_ORDER = (MODE_CROSS, MODE_WALL, MODE_SLIDE, MODE_VIDEOS)

REASON_OK = 'ok'
REASON_NO_MODES = 'no_modes'
REASON_NO_VIDEOS = 'no_videos'
REASON_NO_ARTWORK = 'no_artwork'


class AvailabilityError(Exception):
    """The availability check itself failed.

    Raised instead of answering ``False``, so a broken database never looks
    like an empty one.
    """


class StartPlan:
    """The result of the startup availability check.

    Attributes:
        mode: The mode that may run, ``None`` when nothing may run.
        reason: One of the ``REASON_*`` values.
        candidates: The viable modes the plan was built from.
    """

    def __init__(self, mode=None, reason=REASON_OK, candidates=()):
        self.mode = mode
        self.reason = reason
        self.candidates = list(candidates)

    @property
    def ok(self):
        return self.mode is not None

    def __repr__(self):  # pragma: no cover - debugging helper
        return (
            f"StartPlan(mode={self.mode!r}, reason={self.reason!r}, "
            f"candidates={self.candidates!r})"
        )


def has_artwork(ggdb, art_types):
    """Return whether the artwork database holds a row of the given types.

    Raises :class:`AvailabilityError` when the database query fails, so a
    query error is never read as "no artwork".
    """

    types = [art_type for art_type in dict.fromkeys(art_types or []) if art_type]
    if not types:
        return False
    if ggdb is None:
        raise AvailabilityError("no artwork database available")
    try:
        return bool(ggdb.art_queries.has_artwork(types))
    except Exception as error:
        raise AvailabilityError(f"artwork availability query failed: {error}") from error


def mode_available(ggdb, mode, art_types=None):
    """Return whether the artwork database holds artwork for the mode.

    ``art_types`` overrides the artwork types of the mode.
    """

    types = list(art_types) if art_types else art_types_for_mode(mode)
    return has_artwork(ggdb, types)


def available_modes(ggdb, modes, art_types=None):
    return [mode for mode in modes if mode_available(ggdb, mode, art_types)]


def image_fallback_modes(ggdb, configured):
    """Return the image modes usable as fallback.

    The configured image modes come first; when none has artwork, the other
    image modes are considered, if the database confirms them.
    """

    configured_images = [mode for mode in configured if mode in IMAGE_MODES]
    fallback = available_modes(ggdb, configured_images)
    if fallback:
        return fallback
    others = [mode for mode in IMAGE_MODES if mode not in configured_images]
    return available_modes(ggdb, others)


def rotation_candidates(ggdb, configured, include_videos=False):
    """Return the modes the timed mode switch may rotate through.

    Only configured modes with available artwork count; the video mode only
    with ``include_videos``. Raises :class:`AvailabilityError`.
    """

    allowed = ROTATION_ORDER if include_videos else IMAGE_MODES
    return available_modes(ggdb, [mode for mode in configured if mode in allowed])


def next_rotation_mode(current, candidates):
    """Return the mode after ``current`` in the rotation, or ``None``.

    The order is cross, slide, wall, videos, wrapping around; only
    ``candidates`` count. ``None`` means there is no other mode.
    """

    others = [mode for mode in ROTATION_ORDER if mode in candidates and mode != current]
    if not others:
        return None
    if current not in ROTATION_ORDER:
        return others[0]
    start = ROTATION_ORDER.index(current)
    for step in range(1, len(ROTATION_ORDER)):
        mode = ROTATION_ORDER[(start + step) % len(ROTATION_ORDER)]
        if mode in others:
            return mode
    return None  # pragma: no cover - others is never empty here


def choose_over_video(modes):
    """Choose the mode over a paused video: cross shows it, the wall is next."""

    return min(modes, key=OVER_VIDEO_ORDER.index)


def plan_start(ggdb, candidates, configured=None, chooser=choice):
    """Plan the start of an automatically selected screensaver mode.

    ``candidates`` are the modes that may be selected (the caller removes
    the video mode when audio plays), ``configured`` the modes of the user.
    Only modes with available artwork are selected.

    Without a videosnap the plan falls back to an image mode and reports
    ``no_videos`` so the caller can tell the user.
    """

    candidates = [mode for mode in (candidates or []) if mode]
    configured = [mode for mode in (configured or []) if mode]
    if not candidates:
        return StartPlan(reason=REASON_NO_MODES)

    images = [mode for mode in candidates if mode in IMAGE_MODES]
    viable_images = available_modes(ggdb, images)

    if MODE_VIDEOS in candidates:
        if mode_available(ggdb, MODE_VIDEOS):
            plan = StartPlan(candidates=[*viable_images, MODE_VIDEOS])
            plan.mode = chooser(plan.candidates)
            return plan
        fallback = image_fallback_modes(ggdb, configured or images)
        if not fallback:
            return StartPlan(reason=REASON_NO_ARTWORK, candidates=[])
        plan = StartPlan(reason=REASON_NO_VIDEOS, candidates=fallback)
        plan.mode = chooser(fallback)
        return plan

    if viable_images:
        plan = StartPlan(candidates=viable_images)
        plan.mode = chooser(viable_images)
        return plan
    return StartPlan(reason=REASON_NO_ARTWORK, candidates=[])


def plan_request(ggdb, requested_mode, requested_art_types=None, configured=None,
                 chooser=choice):
    """Plan the start of an explicitly requested screensaver mode.

    A requested image mode is never replaced: without artwork the session
    does not start. The video mode falls back to an artwork mode like the
    automatic selection.
    """

    configured = [mode for mode in (configured or []) if mode]
    if not requested_mode:
        return StartPlan(reason=REASON_NO_MODES)

    types = list(requested_art_types) if requested_art_types else art_types_for_mode(requested_mode)
    if mode_available(ggdb, requested_mode, types):
        return StartPlan(mode=requested_mode, candidates=[requested_mode])

    if requested_mode == MODE_VIDEOS:
        fallback = image_fallback_modes(ggdb, configured)
        if not fallback:
            return StartPlan(reason=REASON_NO_ARTWORK)
        plan = StartPlan(reason=REASON_NO_VIDEOS, candidates=fallback)
        plan.mode = chooser(fallback)
        return plan
    return StartPlan(reason=REASON_NO_ARTWORK)
