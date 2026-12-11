"""Artwork slideshows of the media list: the cover slideshow and all artwork.

The pictures are the paths ``artwork_presenter.create_artworklist`` resolved
already, so nothing is copied; a dialog of its own shows them because Kodi's
``SlideShow`` needs a real folder.
"""

from dataclasses import dataclass

import xbmcgui
from umsa_core.artwork import COVER_ART_TYPES

from .constants import (
    ACTION_CANCEL_DIALOG,
    ACTION_ENTER,
    ARTVIEW_SLIDES,
    ARTVIEW_XML,
    ARTWORK_COVER,
)
from .paths import ADDON_PATH


@dataclass(frozen=True)
class Picture:
    """One picture of a slideshow: its path or URL, artwork type and caption."""

    path: str
    art_type: str
    label: str


@dataclass
class ArtworkViewerCtx:
    """The software whose artwork the viewer shows."""

    software: object = None


def _pictures(software, art_types=None):
    """Return the pictures of the shown software, optionally only of ``art_types``.

    Machine order, then set order, then the order of the artwork rows; a row
    without a path is left out.
    """

    pictures = []
    for machine in software.info:
        for set_info in machine:
            system = set_info.get('system_abbr') or set_info['swl_name']
            for art_type, path in set_info.get('right_art', ()):
                if path and (art_types is None or art_type in art_types):
                    label = f"{art_type} - {set_info['gamename']} ({system})"
                    pictures.append(Picture(path, art_type, label))
    return pictures


def cover_pictures(software):
    """Return the front cover pictures of the shown software."""

    return _pictures(software, COVER_ART_TYPES)


def all_pictures(software):
    """Return every picture of the right artwork list; no screenshots or titles."""

    return _pictures(software)


class ArtworkViewer(xbmcgui.WindowXMLDialog):
    """Full-screen dialog paging through pictures; Back and OK close it."""

    _filled = False
    _pictures = ()

    def set_pictures(self, pictures):
        """Set the pictures the next ``onInit`` shows."""

        self._pictures = pictures

    def onInit(self):
        """Fill the slide list once; Kodi runs ``onInit`` again after a child window."""

        if self._filled:
            return
        self._filled = True
        items = []
        for picture in self._pictures:
            item = xbmcgui.ListItem(picture.label, offscreen=True)
            item.setArt({'icon': picture.path})
            items.append(item)
        self.getControl(ARTVIEW_SLIDES).addItems(items)

    def onAction(self, action):
        """Close on Back and OK; Left and Right page in the skin."""

        if action.getId() in ACTION_CANCEL_DIALOG + ACTION_ENTER:
            self.close()

    def onClick(self, control_id):
        """Close on a mouse click on a picture."""

        self.close()


def show_pictures(pictures):
    """Show ``pictures`` in the viewer until the user closes it (GUI thread)."""

    viewer = ArtworkViewer(ARTVIEW_XML, ADDON_PATH, 'default', '1080i')
    viewer.set_pictures(pictures)
    viewer.doModal()
    del viewer


def show_slideshow(ctx, which):
    """Show the cover slideshow (``ARTWORK_COVER``) or all artwork (``ARTWORK_ALL``).

    When that one has no pictures the other one is shown.

    Returns:
        ``False`` when the software has no picture at all, else ``True``.
    """

    covers = cover_pictures(ctx.software)
    everything = all_pictures(ctx.software)
    first, second = (covers, everything) if which == ARTWORK_COVER else (everything, covers)
    pictures = first or second
    if not pictures:
        return False
    show_pictures(pictures)
    return True
