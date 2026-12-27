"""The long lists as tiles: a picture, the title, year and system."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QItemSelectionModel, QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QColor, QPainter, QPalette, QRegion
from PySide6.QtWidgets import QAbstractItemView, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ..library.info import SCREENS, TILE_PICTURES
from .views import GameKeys

# width of the picture by the name of the size
SIZES = {'small': 128, 'medium': 192, 'large': 288}
_SPACE = 8
_LINES = 2
# scrolling asks for the pictures when it pauses shortly
_WANT_PAUSE_MS = 30
_MISSING_OPACITY = 0.35
# what earlier versions remembered and what stands for it now
_FORMER = {'flyers': 'covers'}
_HEART, _HEART_COLOUR = '\u2665', QColor(214, 40, 57)


def picture_size(kind: str, size: str) -> QSize:
    """Return the room for a picture of the type ``kind`` in the ``size`` of :data:`SIZES`."""

    width = SIZES[size]
    # covers and flyers stand as often as they lie
    return QSize(width, width * 3 // 4 if kind in SCREENS else width)


class TileDelegate(QStyledItemDelegate):
    """Draws a row of a ``ListRows`` as a tile."""

    def __init__(self, pictures, parent) -> None:
        super().__init__(parent)
        self._pictures = pictures
        self.room = QSize()

    def tile_size(self, metrics) -> QSize:
        """Return the size of every tile for the font with these ``metrics``."""
        return QSize(self.room.width() + 2 * _SPACE,
                     self.room.height() + _LINES * metrics.height() + 3 * _SPACE)

    def paint(self, painter, option, index) -> None:
        rows = index.model().rows
        row = rows.shown[index.row()]
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(option.rect.adjusted(2, 2, -2, -2), option.palette.highlight())
        if rows.is_missing(row):
            painter.setOpacity(_MISSING_OPACITY)
        room = QRect(option.rect.topLeft(), self.room).translated(_SPACE, _SPACE)
        self._draw_picture(painter, option, room, rows.ids(row))
        if rows.is_favourite(row):
            painter.setPen(_HEART_COLOUR)
            painter.drawText(room.adjusted(0, 2, -4, 0),
                             Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight, _HEART)
        painter.setPen(option.palette.color(
            QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text))
        height = option.fontMetrics.height()
        line = QRect(room.left(), room.bottom() + _SPACE // 2, room.width(), height)
        for text in (rows.cell(row, 0), below_title(rows, row)):
            painter.drawText(line, Qt.AlignmentFlag.AlignCenter, option.fontMetrics.elidedText(
                text, Qt.TextElideMode.ElideRight, line.width()))
            line.translate(0, height)
        painter.restore()

    def _draw_picture(self, painter, option, room: QRect, title: tuple) -> None:
        picture = self._pictures.get(title)[1]
        if picture is None:
            painter.setPen(option.palette.color(QPalette.ColorRole.Mid))
            painter.drawRect(room.adjusted(0, 0, -1, -1))
            return
        size = picture.deviceIndependentSize().toSize()
        painter.drawPixmap(room.left() + (room.width() - size.width()) // 2,
                           room.top() + (room.height() - size.height()) // 2, picture)


def below_title(rows, row) -> str:
    """Return the second line of a tile: year and systems."""

    headers = rows.HEADERS
    systems = headers.index('Systems' if 'Systems' in headers else 'System')
    return ' \u00b7 '.join(filter(None, (rows.cell(row, headers.index('Year')), rows.cell(row, systems))))


class TileView(GameKeys, QAbstractItemView):
    """The rows of a ``ListModel`` as tiles, with the choice of the table beside it.

    All tiles have the same size, so the place of each one is computed: the
    icon mode of ``QListView`` lays out every row after every letter typed,
    which takes half a second for all sets. It has a model only while it is shown.
    """

    typed = Signal(str)

    def __init__(self, table, pictures) -> None:
        """Build the view for the model of ``table`` (``ListView``); ``pictures`` is a ``TilePictures``."""

        super().__init__()
        self._table, self._pictures = table, pictures
        self._tile = QSize(1, 1)
        self._delegate = TileDelegate(pictures, self)
        self.setItemDelegate(self._delegate)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        # as in the table, which has the same selection
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._timer = QTimer(self, singleShot=True, interval=_WANT_PAUSE_MS)
        self._timer.timeout.connect(self._want_visible)
        pictures.ready.connect(self.viewport().update)

    def show_rows(self, shown: bool) -> None:
        """Take the model and the choice of the table, or give them back."""

        if shown == (self.model() is not None):
            return
        self._timer.stop()
        self.setModel(self._table.model() if shown else None)
        if shown:
            unused = self.selectionModel()
            self.setSelectionModel(self._table.selectionModel())
            unused.deleteLater()

    def show_size(self, room: QSize) -> None:
        """Give every picture this much ``room``."""

        self._delegate.room = room
        self._tile = self._delegate.tile_size(self.fontMetrics())
        self.updateGeometries()
        self.viewport().update()

    # --- places ---------------------------------------------------------------------------

    def visible_rows(self) -> range:
        """Return the numbers of the rows that can be seen, also partly."""

        first, last = (self.verticalOffset() // self._tile.height(),
                       (self.verticalOffset() + self.viewport().height() - 1) // self._tile.height() + 1)
        columns, count = self._columns(self.viewport().width()), self._count()
        return range(min(first * columns, count), min(last * columns, count))

    def _count(self) -> int:
        return 0 if self.model() is None else self.model().rowCount()

    def _columns(self, width: int) -> int:
        return max(1, width // self._tile.width())

    def _left(self, columns: int) -> int:
        """Return the empty space beside the tiles."""
        return max(0, self.viewport().width() - columns * self._tile.width()) // 2

    def visualRect(self, index) -> QRect:
        if not index.isValid():
            return QRect()
        columns = self._columns(self.viewport().width())
        line, column = divmod(index.row(), columns)
        return QRect(QPoint(self._left(columns) + column * self._tile.width(),
                            line * self._tile.height() - self.verticalOffset()), self._tile)

    def indexAt(self, point) -> QModelIndex:
        columns = self._columns(self.viewport().width())
        column = (point.x() - self._left(columns)) // self._tile.width()
        row = (point.y() + self.verticalOffset()) // self._tile.height() * columns + column
        if 0 <= column < columns and 0 <= row < self._count():
            return self.model().index(row, 0)
        return QModelIndex()

    def horizontalOffset(self) -> int:
        return 0

    def verticalOffset(self) -> int:
        return self.verticalScrollBar().value()

    def isIndexHidden(self, _index) -> bool:
        return False

    def updateGeometries(self) -> None:
        columns, height = self._columns(self.viewport().width()), self.viewport().height()
        bar = self.verticalScrollBar()
        bar.setRange(0, max(0, -(-self._count() // columns) * self._tile.height() - height))
        bar.setPageStep(height)
        bar.setSingleStep(self._tile.height() // 3)
        super().updateGeometries()

    def scrollTo(self, index, _hint=QAbstractItemView.ScrollHint.EnsureVisible) -> None:
        if not index.isValid():
            return
        # after a change of the rows the range is still the old one
        self.updateGeometries()
        place, bar = self.visualRect(index), self.verticalScrollBar()
        if place.top() < 0 or place.height() > self.viewport().height():
            bar.setValue(bar.value() + place.top())
        elif place.bottom() >= self.viewport().height():
            bar.setValue(bar.value() + place.bottom() + 1 - self.viewport().height())

    def resizeEvent(self, event) -> None:
        """Keep the chosen game visible, else the first one: other columns move every row."""

        columns = self._columns(event.oldSize().width())
        rows, chosen = self.verticalOffset() // self._tile.height() * columns, self.currentIndex()
        if chosen.isValid() and rows <= chosen.row() < rows + (
                event.oldSize().height() // self._tile.height() + 1) * columns:
            rows = chosen.row()
        super().resizeEvent(event)
        if self._count() and columns != self._columns(self.viewport().width()):
            self.scrollTo(self.model().index(min(rows, self._count() - 1), 0))

    # --- choice ---------------------------------------------------------------------------

    def moveCursor(self, action, _modifiers) -> QModelIndex:
        last, row = self._count() - 1, self.currentIndex().row()
        if last < 0:
            return QModelIndex()
        if row < 0:
            return self.model().index(0, 0)
        columns = self._columns(self.viewport().width())
        page = max(1, self.viewport().height() // self._tile.height()) * columns
        moves = QAbstractItemView.CursorAction
        step = {moves.MoveLeft: -1, moves.MovePrevious: -1, moves.MoveRight: 1, moves.MoveNext: 1,
                moves.MoveUp: -columns, moves.MoveDown: columns, moves.MovePageUp: -page,
                moves.MovePageDown: page, moves.MoveHome: -row, moves.MoveEnd: last - row}[action]
        # nothing is above the first line and below the last one
        border = {moves.MoveUp: 0, moves.MoveDown: last // columns}.get(action)
        if row // columns == border:
            step = 0
        return self.model().index(max(0, min(last, row + step)), 0)

    def currentChanged(self, current, previous) -> None:
        super().currentChanged(current, previous)
        flags = QItemSelectionModel.SelectionFlag
        self.selectionModel().select(current, flags.ClearAndSelect | flags.Rows)

    def setSelection(self, _rect, _flags) -> None:
        """Do nothing: the current row is the chosen one, see :meth:`currentChanged`."""

    def visualRegionForSelection(self, _selection) -> QRegion:
        return QRegion(self.viewport().rect())

    # --- drawing --------------------------------------------------------------------------

    def event(self, event) -> bool:
        # also when the window comes to another screen
        if event.type() in (QEvent.Type.Show, QEvent.Type.DevicePixelRatioChange):
            self._pictures.show_on(self.devicePixelRatioF())
        return super().event(event)

    def paintEvent(self, event) -> None:
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        plain = option.state
        with QPainter(self.viewport()) as painter:
            for row in self.visible_rows():
                index = self.model().index(row, 0)
                option.rect = self.visualRect(index)
                if option.rect.intersects(event.rect()):
                    option.state = plain
                    if self.selectionModel().isSelected(index):
                        option.state |= QStyle.StateFlag.State_Selected
                    self._delegate.paint(painter, option, index)
        if not self._timer.isActive() and self._unknown():
            self._timer.start()

    def _unknown(self) -> list:
        """Return the visible titles nobody has looked for a picture of."""

        visible = self.visible_rows()
        rows = self.model().rows if visible else None
        titles = (rows.ids(rows.shown[row]) for row in visible)
        return [title for title in titles if not self._pictures.get(title)[0]]

    def _want_visible(self) -> None:
        if self.isVisible():
            self._pictures.want(self._unknown())


class TileMenu:
    """The entries of the menu "View" for the tiles.

    Attributes:
        shown: The entry that shows tiles instead of the tables.
        pictures: The entries for the kind of picture, by the keys of ``TILE_PICTURES``.
        sizes: The entries for the size, by the names of :data:`SIZES`.
    """

    def __init__(self, menu, lists, key: str) -> None:
        """Add the entries to ``menu``; they change the ``GameLists`` ``lists``."""

        self._lists = lists
        self.shown = menu.addAction('Tiles')
        self.shown.setCheckable(True)
        self.shown.setShortcut(key)
        self.pictures = self._choices(menu.addMenu('Picture on the tiles'), TILE_PICTURES)
        self.sizes = self._choices(menu.addMenu('Size of the tiles'),
                                   {size: size.capitalize() for size in SIZES})
        self.pictures['snap'].setChecked(True)
        self.sizes['medium'].setChecked(True)
        self._show_pictures()
        self.shown.toggled.connect(lists.show_tiles)

    def state(self) -> dict[str, str]:
        """Return what is chosen as texts for ``WindowState``."""

        return {'tiles/shown': 'yes' if self.shown.isChecked() else 'no',
                'tiles/picture': _chosen(self.pictures), 'tiles/size': _chosen(self.sizes)}

    def restore(self, state) -> None:
        """Choose what the ``WindowState`` ``state`` says, as far as it is still there."""

        for actions, name in ((self.pictures, 'tiles/picture'), (self.sizes, 'tiles/size')):
            chosen = _FORMER.get(state.text(name), state.text(name))
            if chosen in actions:
                actions[chosen].setChecked(True)
        self._show_pictures()
        self.shown.setChecked(state.text('tiles/shown') == 'yes')

    def _choices(self, menu, titles: dict) -> dict:
        """Fill ``menu`` with ``titles``, of which one is chosen; return the entries by their key."""

        group, actions = QActionGroup(menu), {}
        for name, title in titles.items():
            actions[name] = group.addAction(title)
            actions[name].setCheckable(True)
            actions[name].triggered.connect(lambda _checked: self._show_pictures())
        menu.addActions(group.actions())
        return actions

    def _show_pictures(self) -> None:
        self._lists.show_pictures(_chosen(self.pictures), _chosen(self.sizes))


def _chosen(actions: dict) -> str:
    return next(name for name, action in actions.items() if action.isChecked())
