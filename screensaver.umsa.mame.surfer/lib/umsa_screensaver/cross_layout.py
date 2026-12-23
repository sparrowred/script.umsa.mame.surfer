"""Placement of the cross pictures and the background they leave free.

Kodi-free: finds a position that spares the newest pictures and tells how
many of the oldest pictures have to leave to keep some background visible.
A rectangle is ``(left, top, right, bottom)``, cut at the screen.
"""

from math import sqrt
from random import randint

from umsa_core import fit_box

from .constants import SCREEN_HEIGHT, SCREEN_WIDTH
from .wall_layout import KEEP, STRETCH

# Box of a picture with a known aspect ratio: 4:3 fills its width, 3:4 its height.
BOX_WIDTH = 540
BOX_HEIGHT = 480

# Width of a picture in a KEEP control by its height. The size of the file is
# not read: covers and flyers are mostly portraits, this is their median.
KEEP_ASPECT = 0.77

# Random positions per picture; the one with the lowest cost wins.
CANDIDATES = 12

# Cost of covering the newest pictures, the newest one first.
NEWEST_WEIGHTS = (1.0, 0.75, 0.56)
MIDDLE_WEIGHT = 2.0

# Pixels per cell of the grid the free share is measured on.
CELL = 20


def cross_geometry(aspect, x_axis, y_axis):
    """Return ``(variant, x, y, width, height)`` of a cross picture.

    ``x_axis``/``y_axis`` is the random center of the picture, ``aspect`` its
    width / height. ``None`` (the proportions of the file) needs the ``KEEP``
    variant, every ratio ``STRETCH``.
    """

    if aspect is None:
        return KEEP, x_axis-270, y_axis-270, 540, 540
    width, height = fit_box(aspect, BOX_WIDTH, BOX_HEIGHT)
    return STRETCH, x_axis - width//2, y_axis - height//2, width, height


def visible_rect(variant, pos_x, pos_y, width, height):
    """Return the part of the screen a cross picture covers.

    A ``STRETCH`` picture fills its control, a ``KEEP`` one is taken as a
    portrait in the middle of its box.
    """

    if variant == KEEP:
        portrait = round(height * KEEP_ASPECT)
        pos_x += (width - portrait) // 2
        width = portrait
    return (max(0, pos_x), max(0, pos_y),
            min(SCREEN_WIDTH, pos_x + width), min(SCREEN_HEIGHT, pos_y + height))


def middle_rect(percent):
    """Return the middle of the screen with ``percent`` of its area, ``None`` for 0."""

    if percent <= 0:
        return None
    scale = sqrt(percent / 100)
    left = round(SCREEN_WIDTH * (1 - scale) / 2)
    top = round(SCREEN_HEIGHT * (1 - scale) / 2)
    return left, top, SCREEN_WIDTH - left, SCREEN_HEIGHT - top


def _area(rect):
    return (rect[2] - rect[0]) * (rect[3] - rect[1])


def _overlap(rect, other):
    width = min(rect[2], other[2]) - max(rect[0], other[0])
    height = min(rect[3], other[3]) - max(rect[1], other[1])
    return width * height if width > 0 and height > 0 else 0


def _cost(rect, newest, middle):
    area = _area(rect)
    cost = sum(
        weight * _overlap(rect, old) / min(area, _area(old))
        for weight, old in zip(NEWEST_WEIGHTS, newest))
    if middle is not None:
        cost += MIDDLE_WEIGHT * _overlap(rect, middle) / area
    return cost


def place(aspect, newest, middle=None):
    """Return ``(geometry, rect)`` of a new picture at a random position.

    ``newest`` are the rectangles of the shown pictures, the newest one
    first; the picture covers the first ones as little as possible. With
    ``middle`` it also keeps out of that rectangle if it can.
    """

    best = None
    for _ in range(CANDIDATES):
        geometry = cross_geometry(aspect, randint(0, SCREEN_WIDTH), randint(0, SCREEN_HEIGHT))
        rect = visible_rect(*geometry)
        cost = _cost(rect, newest, middle)
        if best is None or cost < best[0]:
            best = cost, geometry, rect
    return best[1], best[2]


def free_share(rects):
    """Return the percentage of the screen no rectangle covers."""

    columns = SCREEN_WIDTH // CELL
    rows = [0] * (SCREEN_HEIGHT // CELL)
    for left, top, right, bottom in rects:
        first = round(left / CELL)
        mask = ((1 << (round(right / CELL) - first)) - 1) << first
        for row in range(round(top / CELL), round(bottom / CELL)):
            rows[row] |= mask
    covered = sum(bin(row).count('1') for row in rows)
    return 100 * (1 - covered / (columns * len(rows)))


def surplus(rects, target, maximum):
    """Return how many of the oldest pictures have to leave.

    ``rects`` are all pictures, the oldest one first. At most ``maximum``
    stay, and ``target`` percent of the screen stay free. The last picture
    never leaves.
    """

    count = max(0, len(rects) - maximum)
    while count < len(rects) - 1 and free_share(rects[count:]) < target:
        count += 1
    return count
