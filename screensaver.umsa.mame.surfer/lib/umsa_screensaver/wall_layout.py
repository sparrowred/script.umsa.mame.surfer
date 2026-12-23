"""Pure geometry of the wall screensaver layout.

Kodi-free: computes rows, cell sizes and positions and the geometry of a
picture inside its cell; the Kodi window creates the controls from them.
"""

from random import randint, sample, shuffle

from umsa_core import fit_box
from umsa_core.artwork import HORIZONTAL_RATIO, VERTICAL_RATIO

from .constants import SCREEN_WIDTH

X_SPACE = 30
# The smallest vertical gap.
Y_SPACE = 14
X_MAX = SCREEN_WIDTH
# The game info of umsa_overlay.xml starts here.
Y_MAX = 923

ASPECT_BASE = 1.3333

# Kodi sets the aspect mode only in the control constructor, so every cell
# owns a stretching control (known aspect ratio) and one that keeps the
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


def resolve_wall(wall, available_types=WALL_ART_TYPES, row_picker=randint):
    """Return ``(rows, art_types, known)`` of the current wall.

    The ``titles`` mode of ``wall`` decides what is shown: ``Snaps``, ``Titles``,
    ``Both`` (with the snap rows) or ``Random`` (one of those three, once per
    wall; only among the choices whose artwork types are available).

    A type of ``available_types`` without artwork is never chosen: the other
    type is shown and the rows follow it. With no available type the wanted
    types are returned as wanted.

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
        art_types = list(choices[row_picker(0, len(choices) - 1)][1])
    elif mode == TITLES:
        art_types = [ART_TITLES]
    elif mode == BOTH:
        art_types = list(WALL_ART_TYPES)
    else:
        art_types = [ART_SNAP]

    if available:
        usable = [art_type for art_type in art_types if art_type in available]
        art_types = usable or list(available)

    if art_types == [ART_TITLES]:
        rows = wall['trows']
        rows_b = wall['trows_b']
    else:
        rows = wall['srows']
        rows_b = wall['srows_b']

    rows = row_picker(rows, rows_b) if rows < rows_b else row_picker(rows_b, rows)
    return rows, art_types, known


def compute_grid(rows, ar_norm, ar_x):
    """Return the cell geometry of a wall with ``rows`` rows.

    Keys: ``width``, ``height``, ``cols``, ``evspace`` (vertical spacing, also
    above the first and below the last cell), ``vert_width``, ``vert_x``
    (vertical images) and ``pics`` (cells).
    """

    width = int((X_MAX-(rows+1)*X_SPACE)/rows)
    height = int(width/ASPECT_BASE/ar_norm*ar_x)
    cols = max(1, int(Y_MAX/height))
    # Slightly smaller cells rather than one line less.
    fitting = int((Y_MAX-(cols+1)*Y_SPACE)/cols)
    if height > fitting:
        height = fitting
        width = int(height*ASPECT_BASE*ar_norm/ar_x)
    evspace = int((Y_MAX-height*cols)/(cols+1))
    vert_width = int(height/ASPECT_BASE*ar_norm/ar_x)
    vert_x = int((width-vert_width)/2)
    return {
        'width': width,
        'height': height,
        'cols': cols,
        'evspace': evspace,
        'vert_width': vert_width,
        'vert_x': vert_x,
        'pics': rows*cols,
    }


def cell_positions(rows, cols, width, height, evspace):
    """Return the (x, y) position of every wall cell, row by row.

    The wall is centered on the screen width.
    """

    positions = []
    left = (X_MAX - rows*width - (rows-1)*X_SPACE) // 2
    actual_x = left
    actual_y = evspace
    for _column in range(cols):
        for _row in range(rows):
            positions.append((actual_x, actual_y))
            actual_x += width+X_SPACE
        actual_y += height+evspace
        actual_x = left
    return positions


def cell_geometry(cell, aspect, grid):
    """Return ``(variant, x, y, width, height)`` of a picture in a wall cell.

    ``aspect`` is width / height of the picture; ``None`` (the proportions of
    the file) uses the ``KEEP`` control, every ratio ``STRETCH``. A 4:3
    picture fills the cell, every other one is fitted and centered.
    """

    pos_x, pos_y = cell
    cell_width, cell_height = grid['width'], grid['height']
    if aspect is None:
        return KEEP, pos_x, pos_y, cell_width, cell_height
    if aspect == HORIZONTAL_RATIO:
        return STRETCH, pos_x, pos_y, cell_width, cell_height
    if aspect == VERTICAL_RATIO:
        return (STRETCH, pos_x + grid['vert_x'], pos_y,
                grid['vert_width'], cell_height)
    # The cell itself is 4:3 on screen, whatever its size in skin coordinates.
    width, height = fit_box(
        aspect / HORIZONTAL_RATIO * cell_width / cell_height, cell_width, cell_height)
    return (STRETCH, pos_x + (cell_width - width)//2,
            pos_y + (cell_height - height)//2, width, height)


def free_slot_count(pics, free_percent):
    if free_percent == 0:
        return 0
    return round(pics-(pics*free_percent/100))


def shuffle_positions(positions):
    """Shuffle the position list of the wall in place."""

    shuffle(positions)
    return positions


def next_position(wall, lastpos, position_sampler=sample):
    """Return the next free wall position.

    Refills the position list when it ran empty.
    """

    if not wall['pos']:
        pos = position_sampler(range(wall['pics']), wall['pics'])
        # The last element is popped first: it must not repeat the previous position.
        if len(pos) > 1 and pos[-1] == lastpos:
            pos[0], pos[-1] = pos[-1], pos[0]
        wall['pos'] = pos
    return wall['pos'].pop()
