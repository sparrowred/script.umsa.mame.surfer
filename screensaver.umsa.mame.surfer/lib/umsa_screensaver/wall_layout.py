"""Pure layout of the wall screensaver mode.

Kodi-free: picks the lines of a wall, places its slots, tells which slot gets
the next picture and where the picture lies in it. Every line fills the screen
width, but the lines hold different numbers of pictures.
"""

from itertools import combinations_with_replacement
from random import choice, randint, sample, shuffle
from typing import NamedTuple

from umsa_core import fit_box
from umsa_core.artwork import HORIZONTAL_RATIO

from . import left_art
from .constants import SCREEN_HEIGHT, SCREEN_WIDTH

# The smallest gap between two slots and to the edge of the screen.
GAP = 14

# A line holds up to this many pictures more or less than the wall on average.
LINE_SPREAD = 2
MIN_PER_LINE = 2

# How far the heights of the lines may miss the screen height.
FIT_TOLERANCE = 0.03

# From this many pictures per line the left picture of the game info hides
# whole slots; those it covers by more than this share stay empty.
FREE_CORNER_FROM = 6
FREE_CORNER_SHARE = 1 / 3

# Largest shift of a picture in percent of its slot; always used over a paused video.
MAX_VARIANCE = 20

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
    available). ``per_line`` is the average number of pictures per line.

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


def _height_scale(mix, ratio):
    """Return the factor that makes the lines of ``mix`` fill the screen height."""

    return ((SCREEN_HEIGHT - (len(mix) + 1) * GAP)
            / sum(_line_height(count, ratio) for count in mix))


def line_mixes(per_line, ratio):
    """Return the mixes of lines that fill the screen.

    A mix is a tuple with the number of pictures of every line, ``per_line``
    on average (rounded). Without a mix inside ``FIT_TOLERANCE`` only the
    closest one is returned.
    """

    per_line = max(MIN_PER_LINE, per_line)
    counts = range(max(MIN_PER_LINE, per_line - LINE_SPREAD), per_line + LINE_SPREAD + 1)
    most_lines = int(SCREEN_HEIGHT / _line_height(counts[-1], ratio)) + 1
    rated = []
    for lines in range(1, most_lines + 1):
        for mix in combinations_with_replacement(counts, lines):
            if abs(sum(mix) - per_line * lines) <= lines / 2:
                rated.append((abs(_height_scale(mix, ratio) - 1), mix))
    fitting = [mix for miss, mix in rated if miss <= FIT_TOLERANCE]
    return fitting or [min(rated)[1]]


def line_slots(mix, ratio):
    """Return the slots of the lines ``mix`` from top to bottom.

    Lines that are too high together shrink; what is left of the width and
    the height goes evenly into the gaps.
    """

    scale = min(1, _height_scale(mix, ratio))
    sizes = [(int(_line_height(count, ratio) * scale * ratio),
              int(_line_height(count, ratio) * scale)) for count in mix]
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


def left_picture_share(slot):
    """Return the share of a slot the left picture of the game info can cover."""

    width = (min(slot.x + slot.width, left_art.BOX_X + left_art.BOX_WIDTH)
             - max(slot.x, left_art.BOX_X))
    height = (min(slot.y + slot.height, left_art.BOX_BOTTOM)
              - max(slot.y, left_art.BOX_BOTTOM - left_art.BOX_HEIGHT))
    if width <= 0 or height <= 0:
        return 0
    return width * height / (slot.width * slot.height)


def _shift(position, size, slot_size, limit, variance, picker):
    """Return ``position`` moved by up to ``variance`` percent, inside ``limit``."""

    reach = slot_size * variance // 100
    return position + picker(max(-reach, min(0, -position)),
                             min(reach, max(0, limit - size - position)))


def picture_geometry(slot, aspect, variance=0, picker=randint):
    """Return ``(variant, x, y, width, height)`` of a picture in a slot.

    ``aspect`` is width / height of the picture; ``None`` (the proportions of
    the file) uses the ``KEEP`` control, every ratio ``STRETCH``. A 4:3
    picture fills the slot, every other one is fitted and centered. Then it
    moves at random by up to ``variance`` percent of the slot, but never off
    the screen.
    """

    variant, width, height = KEEP, slot.width, slot.height
    if aspect is not None:
        variant = STRETCH
        # The slot itself is 4:3 on screen, whatever its size in skin coordinates.
        width, height = fit_box(
            aspect / HORIZONTAL_RATIO * slot.width / slot.height, slot.width, slot.height)
    pos_x = _shift(slot.x + (slot.width - width) // 2, width, slot.width,
                   SCREEN_WIDTH, variance, picker)
    pos_y = _shift(slot.y + (slot.height - height) // 2, height, slot.height,
                   SCREEN_HEIGHT, variance, picker)
    return variant, pos_x, pos_y, width, height


class Wall:
    """Slots of one wall and the order in which they get their pictures.

    Attributes:
        art_types: Artwork types the wall shows.
        variance: Largest shift of a picture in percent of its slot.
        slots: Every :class:`Slot` that gets pictures.
        tiles: Number of slots that hold a picture at the same time.
    """

    def __init__(self, slots, art_types=(), free_percent=0, variance=0):
        self.art_types = list(art_types)
        self.variance = variance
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


def build_wall(per_line, ratio, free_corner=False, **options):
    """Return a new random :class:`Wall` with ``per_line`` pictures per line on average.

    ``ratio`` is the :func:`slot_ratio` of the screen. ``free_corner`` keeps
    the slots under the left picture of the game info empty when the pictures
    are small. ``options`` go to :class:`Wall`.
    """

    mix = list(choice(line_mixes(per_line, ratio)))
    shuffle(mix)
    slots = line_slots(mix, ratio)
    if free_corner and per_line >= FREE_CORNER_FROM:
        slots = [slot for slot in slots if left_picture_share(slot) <= FREE_CORNER_SHARE]
    return Wall(slots, **options)
