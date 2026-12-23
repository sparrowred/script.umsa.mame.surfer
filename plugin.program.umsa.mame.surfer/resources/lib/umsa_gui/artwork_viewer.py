"""Picture views of the media list: cover slideshow, all artwork, snap compare, manual pages.

The pictures are the paths ``artwork_presenter.create_artworklist`` resolved
already, so nothing is copied; a dialog of its own shows them because Kodi's
``SlideShow`` needs a real folder. Snap compare shows one snap per system in a
grid, whose cells shrink with the number of systems.
"""

from dataclasses import dataclass, replace

import xbmcgui
from umsa_core import check_image_aspect
from umsa_core.artwork import COVER_ART_TYPES
from umsa_core.settings import DEFAULT_ASPECT_RATIO

from . import strings as S
from .constants import (
    ACTION_CANCEL_DIALOG,
    ACTION_ENTER,
    ARTVIEW_GRID_2,
    ARTVIEW_GRID_4,
    ARTVIEW_GRID_9,
    ARTVIEW_GRID_16,
    ARTVIEW_SLIDES,
    ARTVIEW_XML,
    ARTWORK_COVER,
)
from .paths import ADDON_PATH
from .strings import tr

# the largest panel scrolls when there are more systems
GRID_IDS = {
    2: ARTVIEW_GRID_2, 4: ARTVIEW_GRID_4, 9: ARTVIEW_GRID_9, 16: ARTVIEW_GRID_16}
# window properties of the dialog, the skin repeats the names
PROPERTY_GRID = 'grid'
PROPERTY_TITLE = 'title'
PROPERTY_ZOOM = 'zoom'
GRID_SIZES = {grid_id: size for size, grid_id in GRID_IDS.items()}
# snap compare is offered from this many systems on
MIN_COMPARE_SYSTEMS = 2


@dataclass(frozen=True)
class Picture:
    """One picture of a view: its path or URL, artwork type, caption and system.

    ``aspect`` is the ``check_image_aspect`` name of a snap, ``''`` keeps the
    proportions of the file.
    """

    path: str
    art_type: str
    label: str
    system: str = ''
    aspect: str = ''


@dataclass
class ArtworkViewerCtx:
    """The software whose artwork the viewer shows, and the settings (screen format)."""

    software: object = None
    settings: object = None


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


def grid_size(count):
    """Return the cell count (2, 4, 9 or 16) of the panel that fits ``count`` pictures."""

    for size in (2, 4, 9):
        if count <= size:
            return size
    return 16


def snap_pictures(software):
    """Return the first snap of every system, in software order.

    A set whose system has a picture already is skipped, and so is a set
    without a scanned ``snap`` row; screenshots of the MAME snapshot folder
    and title screens do not count.
    """

    pictures = []
    seen = set()
    for machine in software.info:
        for set_info in machine:
            system = set_info.get('system_abbr') or set_info['swl_name']
            if system in seen:
                continue
            for art_type, path in set_info.get('left_art', ()):
                if path and art_type == 'snap':
                    seen.add(system)
                    label = f"{art_type} - {set_info['gamename']} ({system})"
                    pictures.append(Picture(
                        path, art_type, label, system, check_image_aspect(set_info)))
                    break
    return pictures


class ArtworkViewer(xbmcgui.WindowXMLDialog):
    """Full-screen dialog paging through pictures or showing them in a grid.

    In the grid, OK opens the picture big in the slides view and Back returns
    to the grid. Otherwise Back and OK close the dialog.
    """

    _filled = False
    _pictures = ()
    _grid_id = 0
    _title = ''
    _zoomed = False

    def set_pictures(self, pictures):
        """Set the pictures the next ``onInit`` shows."""

        self._pictures = pictures

    def set_grid(self, title):
        """Show the pictures in a grid with the caption ``title`` instead of slides."""

        self._grid_id = GRID_IDS[grid_size(len(self._pictures))]
        self._title = title

    def onInit(self):
        """Fill the slide list once; Kodi runs ``onInit`` again after a child window."""

        if self._filled:
            return
        self._filled = True
        self.getControl(ARTVIEW_SLIDES).addItems(self._items(lambda picture: picture.label))
        if self._grid_id:
            self.getControl(self._grid_id).addItems(
                self._items(lambda picture: picture.system or picture.label))
            self.setProperty(PROPERTY_GRID, str(GRID_SIZES[self._grid_id]))
            self.setProperty(PROPERTY_TITLE, self._title)
            self.setFocusId(self._grid_id)
        else:
            # Kodi focuses the default control before the list has items; an
            # empty list takes no focus, so the first Right would only focus it
            self.setFocusId(ARTVIEW_SLIDES)

    def _items(self, caption):
        """Return a ListItem per picture, labelled with ``caption(picture)``."""

        items = []
        for picture in self._pictures:
            item = xbmcgui.ListItem(caption(picture), offscreen=True)
            item.setArt({'icon': picture.path})
            if picture.aspect:
                item.setProperty(picture.aspect, '1')
            items.append(item)
        return items

    def onAction(self, action):
        """Go back from the big picture or close; Left and Right page in the skin.

        OK is left to ``onClick`` in grid mode, where the focused control
        reports it.
        """

        action_id = action.getId()
        if action_id in ACTION_CANCEL_DIALOG or (action_id in ACTION_ENTER and not self._grid_id):
            self._leave()

    def onClick(self, control_id):
        """Open the clicked grid picture big; any other click goes back or closes."""

        if self._grid_id and control_id == self._grid_id:
            position = self.getControl(self._grid_id).getSelectedPosition()
            self.getControl(ARTVIEW_SLIDES).selectItem(position)
            self._zoomed = True
            self.setProperty(PROPERTY_ZOOM, '1')
            self.setFocusId(ARTVIEW_SLIDES)
        else:
            self._leave()

    def _leave(self):
        """Return from the big picture to the grid, else close the dialog."""

        if self._zoomed:
            self._zoomed = False
            self.setProperty(PROPERTY_ZOOM, '')
            self.setFocusId(self._grid_id)
        else:
            self.close()


def show_pictures(pictures, grid_title=None):
    """Show ``pictures`` in the viewer until the user closes it (GUI thread).

    With ``grid_title`` the pictures are shown as a grid under that caption,
    else as slides.
    """

    viewer = ArtworkViewer(ARTVIEW_XML, ADDON_PATH, 'default', '1080i')
    viewer.set_pictures(pictures)
    if grid_title is not None:
        viewer.set_grid(grid_title)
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


def show_snap_compare(ctx):
    """Show the first snap of every system side by side.

    Returns:
        ``False`` when the software has no snap, else ``True``.
    """

    pictures = snap_pictures(ctx.software)
    if not pictures:
        return False
    if ctx.settings.core.aspect_ratio != DEFAULT_ASPECT_RATIO:
        # Python cannot size the pictures of a list: the boxes of the skin
        # have the right shape on a 16:9 screen only.
        pictures = [replace(picture, aspect='') for picture in pictures]
    show_pictures(pictures, tr(S.ARTWORK_COMPARE_ENTRY, len(pictures)))
    return True
