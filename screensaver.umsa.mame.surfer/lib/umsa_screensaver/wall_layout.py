"""Pure layout of the wall screensaver mode.

Kodi-free: picks the lines of a wall, places its slots, tells which slot gets
the next picture and where the picture lies in it. Every line fills the screen
width; some lines hold one picture more than the others. The first slot of the
bottom line can stay free for the left picture of the game info.
"""

from random import choice, randint, sample, shuffle
from typing import NamedTuple

from umsa_core import fit_box
from umsa_core.artwork import HORIZONTAL_RATIO

from . import left_art
from .constants import SCREEN_HEIGHT, SCREEN_WIDTH

# The smallest gap between two slots and to the edge of the screen.
GAP = 20

MIN_PER_LINE = 2

# How much less of the screen than the best mix of lines a mix may cover.
COVER_TOLERANCE = 0.04

# How far the line beside the left picture may differ from the other lines.
CORNER_FEWER = 2
CORNER_MORE = 1

# Largest variance of the setting, in percent of the slot.
MAX_VARIANCE = 20
# Used over a paused video instead of the setting.
PAUSED_VARIANCE = 10

# Kodi sets the aspect mode only in the control constructor, so a picture
# needs a stretching control (known aspect ratio) or one that keeps the
# file's aspect ratio.
STRETCH = 'stretch'
KEEP = 'keep'

TITLES = "Titles"
SNAPS = "Snaps"
BOTH = "Both"
RANDOM = "Random"

ART_SNAP = 'snap'
ART_TITLES = 'titles'
WALL_ART_TYPES = (ART_SNAP, ART_TITLES)
RANDOM_CHOICES = (
    (SNAPS, (ART_SNAP,)),
    (TITLES, (ART_TITLES,)),
    (BOTH, WALL_ART_TYPES),
)


def resolve_wall(wall, available_types=WALL_ART_TYPES, picker=randint):
    """Return ``(per_line, art_types, known)`` of a new wall.

    The ``titles`` mode of ``wall`` decides what is shown: ``Snaps``, ``Titles``,
    ``Both`` (with the number of snaps per line) or ``Random`` (one of those
    three, once per wall; only among the choices whose artwork types are
    available). A line of the wall holds ``per_line`` pictures or one more.

    A type of ``available_types`` without artwork is never chosen: the other
    type is shown and ``per_line`` follows it. With no available type the
    wanted types are returned as wanted.

    ``known`` is ``False`` for an unknown mode, which behaves like ``Snaps``;
    the caller logs it.
    """

    mode = wall['titles']
    known = mode in (TITLES, SNAPS, BOTH, RANDOM)
    available = [art_type for art_type in WALL_ART_TYPES
                 if art_type in available_types]

    if mode == RANDOM:
        choices = [
            (name, types) for name, types in RANDOM_CHOICES
            if all(art_type in available for art_type in types)]
        if not choices:
            choices = list(RANDOM_CHOICES)
        art_types = list(choices[picker(0, len(choices) - 1)][1])
    elif mode == TITLES:
        art_types = [ART_TITLES]
    elif mode == BOTH:
        art_types = list(WALL_ART_TYPES)
    else:
        art_types = [ART_SNAP]

    if available:
        usable = [art_type for art_type in art_types if art_type in available]
        art_types = usable or list(available)

    keys = ('trows', 'trows_b') if art_types == [ART_TITLES] else ('srows', 'srows_b')
    low, high = sorted(wall[key] for key in keys)
    return picker(low, high), art_types, known


class Slot(NamedTuple):
    """Place of one picture in the wall, 4:3 on screen."""

    x: int
    y: int
    width: int
    height: int


def slot_ratio(ar_norm, ar_x):
    """Return width / height of a slot in skin coordinates.

    ``ar_norm`` (16:9 of the skin coordinates) and ``ar_x`` (aspect ratio of
    the real screen) correct it for screens that are not 16:9.
    """

    return HORIZONTAL_RATIO * ar_norm / ar_x


def _line_height(count, ratio):
    return (SCREEN_WIDTH - (count + 1) * GAP) / count / ratio


def _line_sizes(mix, ratio):
    """Return the ``(width, height)`` of the slots of every line of ``mix``.

    Lines that are too high together shrink.
    """

    heights = [_line_height(count, ratio) for count in mix]
    scale = min(1, (SCREEN_HEIGHT - (len(mix) + 1) * GAP) / sum(heights))
    return [(int(height * scale * ratio), int(height * scale)) for height in heights]


def _covered(mix, ratio):
    """Return the share of the screen the slots of ``mix`` cover."""

    area = sum(count * width * height
               for count, (width, height) in zip(mix, _line_sizes(mix, ratio)))
    return area / (SCREEN_WIDTH * SCREEN_HEIGHT)


def corner_line(per_line, ratio):
    """Return the number of slots of the line beside the left picture.

    Its height comes as close to the usual height of that picture as the
    other lines with ``per_line`` pictures allow.
    """

    counts = range(max(MIN_PER_LINE, per_line - CORNER_FEWER), per_line + CORNER_MORE + 1)
    wanted = left_art.BOX_HEIGHT + 2 * left_art.FRAME
    return min(counts, key=lambda count: abs(_line_height(count, ratio) - wanted))


def line_mixes(per_line, ratio, corner=False):
    """Return the mixes of lines that cover most of the screen.

    A mix is a tuple with the number of slots of every line: ``per_line`` or
    one more. With ``corner`` the last line is the one beside the left
    picture (:func:`corner_line`).
    """

    per_line = max(MIN_PER_LINE, per_line)
    bottom = (corner_line(per_line, ratio),) if corner else ()
    most_lines = int(SCREEN_HEIGHT / _line_height(per_line + 1, ratio)) + 1
    rated = []
    for lines in range(1, most_lines + 1):
        for longer in range(lines):
            mix = (per_line,) * (lines - longer) + (per_line + 1,) * longer + bottom
            rated.append((_covered(mix, ratio), mix))
    best, _mix = max(rated)
    return [mix for share, mix in rated if share >= best - COVER_TOLERANCE]


def line_slots(mix, ratio):
    """Return the slots of the lines ``mix`` from top to bottom.

    What the slots leave of the width and the height goes evenly into the gaps.
    """

    sizes = _line_sizes(mix, ratio)
    gap_y = (SCREEN_HEIGHT - sum(height for _width, height in sizes)) / (len(mix) + 1)
    slots = []
    top = gap_y
    for count, (width, height) in zip(mix, sizes):
        gap_x = (SCREEN_WIDTH - count * width) / (count + 1)
        slots.extend(
            Slot(int(gap_x + index * (width + gap_x)), int(top), width, height)
            for index in range(count))
        top += height + gap_y
    return slots


def picture_geometry(slot, aspect, variance=0, picker=randint):
    """Return ``(variant, x, y, width, height)`` of a picture in a slot.

    ``aspect`` is width / height of the picture; ``None`` (the proportions of
    the file) uses the ``KEEP`` control, every ratio ``STRETCH``. The picture
    is fitted into the slot, ``variance`` percent smaller than it, and moves
    at random by up to half of that in every direction. It never leaves the
    slot, so the pictures of a wall do not overlap.
    """

    variant = KEEP
    width = slot.width * (100 - variance) // 100
    height = slot.height * (100 - variance) // 100
    if aspect is not None:
        variant = STRETCH
        # The slot itself is 4:3 on screen, whatever its size in skin coordinates.
        width, height = fit_box(
            aspect / HORIZONTAL_RATIO * slot.width / slot.height, width, height)
    reach_x = slot.width * variance // 200
    reach_y = slot.height * variance // 200
    pos_x = slot.x + (slot.width - width) // 2 + picker(-reach_x, reach_x)
    pos_y = slot.y + (slot.height - height) // 2 + picker(-reach_y, reach_y)
    return variant, pos_x, pos_y, width, height


class Wall:
    """Slots of one wall and the order in which they get their pictures.

    Attributes:
        art_types: Artwork types the wall shows.
        variance: How much smaller than its slot a picture is, in percent.
        slots: Every :class:`Slot` that gets pictures.
        left_box: ``(width, height)`` of the left picture of the game info in
            its free slot, or ``None`` for its usual size.
        tiles: Number of slots that hold a picture at the same time.
    """

    def __init__(self, slots, art_types=(), free_percent=0, variance=0, left_box=None):
        self.art_types = list(art_types)
        self.variance = variance
        self.left_box = left_box
        self.slots = slots
        self.tiles = max(1, round(len(slots) * (1 - free_percent / 100)))
        self._queue = []
        # Indexes of the slots with a picture, the oldest one first.
        self._occupied = []

    @property
    def filled(self):
        """Whether every slot that stays occupied has a picture."""

        return len(self._occupied) >= self.tiles

    def next_slot(self):
        """Return ``(index, freed)`` for the next picture.

        ``index`` is the slot that gets it. ``freed`` is a slot that has to
        lose its picture to keep the free tiles, or ``None``; it is one of
        the older ones, picked at random.
        """

        last = self._occupied[-1] if self._occupied else None
        if not self._queue:
            self._queue = sample(range(len(self.slots)), len(self.slots))
            # The last element comes first: it must not repeat the previous slot.
            if self._queue[-1] == last:
                self._queue.reverse()
        index = self._queue.pop()
        if index in self._occupied:
            self._occupied.remove(index)
        freed = None
        if self.filled:
            freed = self._occupied.pop(randint(0, (len(self._occupied) - 1) // 2))
        self._occupied.append(index)
        return index, freed


def build_wall(per_line, ratio, corner=False, **options):
    """Return a new random :class:`Wall` with ``per_line`` pictures per line, or one more.

    ``ratio`` is the :func:`slot_ratio` of the screen. ``corner`` keeps the
    first slot of the bottom line free for the left picture of the game info,
    which gets the height of that line. ``options`` go to :class:`Wall`.
    """

    mix = choice(line_mixes(per_line, ratio, corner))
    bottom = mix[-1:] if corner else ()
    lines = list(mix[:len(mix) - len(bottom)])
    shuffle(lines)
    slots = line_slots((*lines, *bottom), ratio)
    left_box = None
    if corner:
        free = slots.pop(-bottom[0])
        left_box = free.width - 2 * left_art.FRAME, free.height - 2 * left_art.FRAME
    return Wall(slots, left_box=left_box, **options)
