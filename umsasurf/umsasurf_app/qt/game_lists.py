"""The two long lists of the window, software and sets, as tables or as tiles."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QTabWidget

from ..library.list_rows import SetRows, SoftwareRows
from ..library.personal import Personal
from .models import ListModel
from .tiles import TileView, picture_size
from .views import ListView

_SOFTWARE_WIDTHS = (380, 190, 55, 190, 60, 80, 120)
_SOFTWARE_HIDDEN = (4, 5, 6)
_SET_WIDTHS = (300, 100, 190, 90, 90, 50, 150, 120, 90, 80, 60, 80, 120)
_SET_HIDDEN = (10, 11, 12)


class GameLists(QTabWidget):
    """The tabs "Software" and "Sets", which show the same filter, folder and text.

    Only the visible list follows a change; :meth:`apply` brings the other
    one up to date when it is shown.

    Attributes:
        passing: ``Gamelist.passing_sets`` of the filter, ``None`` without one.
        folder: The folder of the tree, ``None`` for all titles.
        kept: ``(software id, set id)`` that stays chosen when a list changes.
        sets_read: Whether the list of the sets is there.
        tiles: The two ``TileView``, first the one of the software.
    """

    # another row may be the chosen one
    moved = Signal()
    # Enter or a double click
    started = Signal()
    typed = Signal(str)

    def __init__(self, pictures) -> None:
        """Build empty lists; ``pictures`` is the ``TilePictures`` of the tiles."""

        super().__init__(documentMode=True)
        self._pictures = pictures
        self.tiles: list[TileView] = []
        self.passing: dict[int, int] | None = None
        self.folder = None
        self.kept: tuple[int | None, int | None] = (None, None)
        self.sets_read = False
        self._personal = Personal()
        self._clones_below = True
        # while a text is typed the best title is chosen, else the choice stays
        self._to_first = False
        self.software = ListModel(SoftwareRows([]), self)
        self.all_sets = ListModel(SetRows([], {}), self)
        self.software_view = self._new_view(self.software, _SOFTWARE_WIDTHS, _SOFTWARE_HIDDEN)
        self.all_sets_view = self._new_view(self.all_sets, _SET_WIDTHS, _SET_HIDDEN)
        for table, title in ((self.software_view, 'Software'), (self.all_sets_view, 'Sets')):
            tiles = TileView(table, pictures)
            tiles.typed.connect(self.typed)
            tiles.activated.connect(lambda _index: self.started.emit())
            self.tiles.append(tiles)
            both = QStackedWidget()
            both.addWidget(table)
            both.addWidget(tiles)
            self.addTab(both, title)
        # the sets need the systems of the software list
        self.setTabEnabled(1, False)

    def _new_view(self, model, widths, hidden) -> ListView:
        view = ListView(model, widths, hidden, sortable=True)
        view.selectionModel().currentRowChanged.connect(lambda _new, _old: self.moved.emit())
        view.typed.connect(self.typed)
        view.activated.connect(lambda _index: self.started.emit())
        model.changed.connect(lambda: self._choose_again(view))
        return view

    @property
    def view(self) -> ListView | TileView:
        """The visible list."""
        return self.currentWidget().currentWidget()

    @property
    def table(self) -> ListView:
        """The table of the visible list, which also has the order of its tiles."""
        return self.currentWidget().widget(0)

    @property
    def rows(self):
        """The ``ListRows`` of the visible list."""
        return self.table.model().rows

    @property
    def shows_sets(self) -> bool:
        return self.table is self.all_sets_view

    # --- tiles ----------------------------------------------------------------------------

    def show_tiles(self, shown: bool) -> None:
        """Show tiles instead of the tables, or the tables again; the chosen game stays."""

        focused = self.view.hasFocus()
        for number, tiles in enumerate(self.tiles):
            # first the size, then the rows: they are laid out once
            self.widget(number).setCurrentIndex(int(shown))
            tiles.show_rows(shown)
        self._show_chosen()
        if focused:
            self.view.setFocus()

    def show_pictures(self, kind: str, size: str) -> None:
        """Show pictures of the type ``kind`` in a ``size`` of ``tiles.SIZES`` on the tiles."""

        room = picture_size(kind, size)
        for tiles in self.tiles:
            tiles.show_size(room)
        self._pictures.show_kind(kind, room)
        self._show_chosen()

    def _show_chosen(self) -> None:
        """Scroll to the chosen game: after a change of the view it is at another place."""
        self.view.scrollTo(self.table.currentIndex())

    # --- content --------------------------------------------------------------------------

    def fill_software(self, rows: SoftwareRows) -> None:
        rows.personal = self._personal
        self.software.fill(rows)
        self.setTabEnabled(1, True)

    def fill_sets(self, rows: SetRows) -> None:
        rows.personal, rows.clones_below = self._personal, self._clones_below
        self.sets_read = True
        self.all_sets.fill(rows)

    def show_personal(self, personal: Personal) -> None:
        """Show other favourites and play times; the rows stay the same."""

        self._personal = personal
        for model in (self.software, self.all_sets):
            model.rows.personal = personal
        self.change(self.table.sort_again)

    def put_clones_below(self, below: bool) -> None:
        """Show the clones below their parent or every set at its own place, from :meth:`apply` on."""

        self._clones_below = self.all_sets.rows.clones_below = below

    def apply(self, text: str, to_first: bool = False) -> None:
        """Show what filter, folder and ``text`` leave of the visible list.

        Args:
            to_first: Choose the first row, not the game that was chosen before.
        """

        def leave(rows) -> None:
            rows.limit(self.passing, self.folder)
            rows.contain(text)
            self.table.sort_again(rows)

        self.change(leave, to_first)

    def add_found(self, found, to_first: bool) -> None:
        """Put the result of the search (``library.search.Found``) at the top of the software list."""

        def add(rows) -> None:
            rows.add_found(found)
            self.software_view.sort_again(rows)

        self.change(add, to_first)

    def change(self, action, to_first: bool = False) -> None:
        """Run ``action(rows)`` on the visible list and choose the game again."""

        self._to_first = to_first
        self.table.model().change(action)
        self._to_first = False

    # --- choice ---------------------------------------------------------------------------

    def choice(self) -> tuple[int | None, int | None]:
        """Return the chosen software and its set, ``None`` for the usual one."""

        index, rows = self.table.currentIndex(), self.rows
        if not index.isValid():
            return None, None
        row = rows.shown[index.row()]
        if self.shows_sets:
            return row.software_id, row.id
        return row['id'], rows.set_id(row['id'])

    def _choose_again(self, view) -> None:
        """Choose the same game again after a list changed, else the first one."""

        if view is not self.table:
            return
        rows = view.model().rows
        position = None if self._to_first else rows.index(self.kept[self.shows_sets])
        if position is None and rows.shown:
            position = 0
        self.view.choose(position)
        self.moved.emit()
