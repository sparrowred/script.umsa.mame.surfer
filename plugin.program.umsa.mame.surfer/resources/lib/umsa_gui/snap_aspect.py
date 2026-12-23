"""Aspect ratio of snaps in the skin.

The skin has one image control per aspect handling. A list item names the
control of its snap with a property, Python sizes the controls the skin
cannot size itself.
"""

from umsa_core import check_image_aspect, display_ratio, fit_box
from umsa_core.settings import ASPECT_RATIOS, DEFAULT_ASPECT_RATIO

# List item properties, the results of ``check_image_aspect``; the skins repeat them.
FIXED = 'Fixed'
NOT_SCALED = 'NotScaled'
ASPECTS = ('Horizontal', 'Vertical', NOT_SCALED, FIXED)
# Width / height of a snap marked as FIXED.
RATIO = 'ratio'


def mark_aspect(list_item, display):
    """Mark ``list_item`` with the aspect handling of a snap.

    ``display`` holds the display columns of the machine (a set info does).
    """

    aspect = check_image_aspect(display)
    for name in ASPECTS:
        list_item.setProperty(name, '1' if aspect == name else '')
    list_item.setProperty(RATIO, str(display_ratio(display)) if aspect == FIXED else '')


def fit_control(control, ratio, box, screen, centered=False):
    """Give ``control`` the largest size with ``ratio`` inside ``box``.

    ``box`` is ``(x, y, width, height)`` in skin coordinates, ``screen`` the
    screen format of the settings (``'16:9'``, an unknown one counts as that).
    The control stands left on the bottom line of the box or in its center.
    """

    pos_x, pos_y, box_width, box_height = box
    # The skin coordinates are 16:9.
    factor = ASPECT_RATIOS['16:9'] / ASPECT_RATIOS.get(
        screen, ASPECT_RATIOS[DEFAULT_ASPECT_RATIO])
    width, height = fit_box(ratio * factor, box_width, box_height)
    if centered:
        pos_x += (box_width - width)//2
        pos_y += (box_height - height)//2
    else:
        pos_y += box_height - height
    control.setPosition(pos_x, pos_y)
    control.setWidth(width)
    control.setHeight(height)
