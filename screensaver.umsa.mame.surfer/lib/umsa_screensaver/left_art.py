"""Geometry of the small artwork in the bottom left corner of the overlay.

Kodi-free. The overlay control stretches the image into the computed
rectangle, so the rectangle alone decides the proportions on screen: a game
screen gets 4:3 (3:4 for vertical games), other artwork keeps the
proportions of its file.
"""

# Bounding box in 1080i coordinates, anchored at the bottom left corner; 4:3
# and 3:4 snaps come out as 280x210 and 210x280.
BOX_X = 15
BOX_BOTTOM = 1065
BOX_WIDTH = 280
BOX_HEIGHT = 280

SCREEN = 'screen'
ARTWORK = 'artwork'

SCREEN_ASPECTS = {
    'Horizontal': 4 / 3,
    'Vertical': 3 / 4,
}

# Used when the image file cannot be measured; square avoids stretching artwork.
FALLBACK_ASPECTS = {
    SCREEN: 4 / 3,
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

    ``kind`` is ``SCREEN`` or ``ARTWORK``; ``display`` is ``Horizontal``,
    ``Vertical`` or ``NotScaled``; ``image_size`` is the pixel size, if known.
    """

    file_aspect = image_aspect(image_size)
    if kind == SCREEN:
        if display == 'Horizontal' and file_aspect is not None and file_aspect < 1:
            # The orientation is only known for snap/title rows: a portrait
            # snap file belongs to a vertical game.
            return SCREEN_ASPECTS['Vertical']
        if display in SCREEN_ASPECTS:
            return SCREEN_ASPECTS[display]
        # NotScaled (LCD, handhelds, pinball): the screen keeps its own shape.
    return file_aspect or FALLBACK_ASPECTS.get(kind, FALLBACK_ASPECTS[ARTWORK])


def fit_rect(aspect, ar_norm, ar_x):
    """Return ``(x, y, width, height)`` of the left artwork control.

    The largest rectangle with the on-screen ``aspect`` inside the bounding
    box, aligned to its bottom left corner. ``ar_norm`` (16:9 of the skin
    coordinates) and ``ar_x`` (aspect ratio of the real screen) correct the
    width for screens that are not 16:9.
    """

    factor = ar_norm / ar_x
    width = BOX_HEIGHT * aspect * factor
    height = BOX_HEIGHT
    if width > BOX_WIDTH:
        width = BOX_WIDTH
        height = BOX_WIDTH / (aspect * factor)
    width = round(width)
    height = round(height)
    return BOX_X, BOX_BOTTOM - height, width, height
