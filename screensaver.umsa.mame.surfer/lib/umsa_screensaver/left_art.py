"""Geometry of the small artwork in the bottom left corner of the overlay.

Kodi-free. The overlay control stretches the image into the computed
rectangle, so the rectangle alone decides the proportions on screen: a game
screen gets the aspect ratio of its machine, other artwork keeps the
proportions of its file.
"""

from umsa_core import fit_box
from umsa_core.artwork import HORIZONTAL_RATIO

from .constants import SCREEN_HEIGHT

# Distance of the overlay parts to the edges of the screen (umsa_overlay.xml).
MARGIN = 24
# Width of the frame the skin draws around the picture (bordersize).
FRAME = 8

# Bounding box in 1080i coordinates, anchored at the bottom left corner; 4:3
# and 3:4 snaps come out as 280x210 and 210x280.
BOX_X = MARGIN + FRAME
BOX_BOTTOM = SCREEN_HEIGHT - MARGIN - FRAME
BOX_WIDTH = 280
BOX_HEIGHT = 280

SCREEN = 'screen'
ARTWORK = 'artwork'

# Used when the image file cannot be measured; square avoids stretching artwork.
FALLBACK_ASPECTS = {
    SCREEN: HORIZONTAL_RATIO,
    ARTWORK: 1.0,
}


def image_aspect(image_size):
    """Return width/height of an image size, ``None`` when it is unusable."""

    if not image_size:
        return None
    width, height = image_size
    if width <= 0 or height <= 0:
        return None
    return width / height


def target_aspect(kind, display=None, image_size=None):
    """Return the aspect ratio the left artwork is shown with.

    ``kind`` is ``SCREEN`` or ``ARTWORK``; ``display`` is width / height of
    the game screen, ``None`` if unknown (LCD, handhelds, pinball: the file
    has the right proportions); ``image_size`` is the pixel size, if known.
    """

    if kind == SCREEN and display is not None:
        return display
    return image_aspect(image_size) or FALLBACK_ASPECTS.get(kind, FALLBACK_ASPECTS[ARTWORK])


def fit_rect(aspect, ar_norm, ar_x, box=None):
    """Return ``(x, y, width, height)`` of the left artwork control.

    The largest rectangle with the on-screen ``aspect`` inside the bounding
    box, aligned to its bottom left corner. ``ar_norm`` (16:9 of the skin
    coordinates) and ``ar_x`` (aspect ratio of the real screen) correct the
    width for screens that are not 16:9. ``box`` is another
    ``(width, height)`` of the bounding box, at the same corner.
    """

    width, height = fit_box(aspect * ar_norm / ar_x, *(box or (BOX_WIDTH, BOX_HEIGHT)))
    return BOX_X, BOX_BOTTOM - height, width, height
