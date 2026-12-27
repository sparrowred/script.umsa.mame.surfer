"""The parts of the window: search field, tables and folder tree."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLineEdit,
    QMenu,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
)

_ROW_HEIGHT = 22
_NODE_ROLE = Qt.ItemDataRole.UserRole


class GameKeys:
    """What the views of the games do with keys, beside a view class of Qt with a signal ``typed``.

    Letters go to the search.
    """

    def keyPressEvent(self, event) -> None:
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and event.modifiers() & (
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            # belongs to the menu, also while its entry is disabled
            event.ignore()
        else:
            super().keyPressEvent(event)

    def keyboardSearch(self, text) -> None:
        self.typed.emit(text)

    def choose(self, row: int | None) -> None:
        """Make ``row`` the current one and show it."""

        if row is not None:
            index = self.model().index(row, 0)
            self.setCurrentIndex(index)
            self.scrollTo(index)


class ListView(GameKeys, QTableView):
    """A table of whole rows.

    A right click on the header chooses the columns, they can be moved with the mouse.
    """

    typed = Signal(str)

    def __init__(self, model, widths, hidden=(), sortable: bool = False) -> None:
        """Show ``model`` with the ``widths`` of its columns; those in ``hidden`` are not shown at first."""

        super().__init__()
        self.setModel(model)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.setTabKeyNavigation(False)
        rows = self.verticalHeader()
        rows.hide()
        # a fixed height: Qt does not ask every row for its size
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(_ROW_HEIGHT)
        header = self.horizontalHeader()
        for column, width in enumerate(widths):
            self.setColumnWidth(column, width)
        for column in hidden:
            self.hideColumn(column)
        header.setStretchLastSection(True)
        header.setSectionsMovable(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda point: self.columns_menu().popup(header.mapToGlobal(point)))
        if sortable:
            self.setSortingEnabled(True)
            self.unsort()
        self._first_columns = header.saveState()

    # --- columns --------------------------------------------------------------------------

    def columns_menu(self) -> QMenu:
        """Return a menu that shows and hides every column but the first one."""

        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for column in range(1, self.model().columnCount()):
            action = menu.addAction(self.model().headerData(column, Qt.Orientation.Horizontal))
            action.setCheckable(True)
            action.setChecked(not self.isColumnHidden(column))
            action.toggled.connect(
                lambda shown, column=column: self.setColumnHidden(column, not shown))
        menu.addSeparator()
        menu.addAction('Reset columns').triggered.connect(lambda _checked: self.reset_columns())
        return menu

    def reset_columns(self) -> None:
        """Restore the first choice, order and width of the columns, unsorted."""
        self.horizontalHeader().restoreState(self._first_columns)

    def columns(self) -> tuple[str, QByteArray]:
        """Return the names of all columns and the state of the header."""

        model = self.model()
        names = [model.headerData(column, Qt.Orientation.Horizontal)
                 for column in range(model.columnCount())]
        return '|'.join(names), self.horizontalHeader().saveState()

    def restore_columns(self, names: str, state: QByteArray) -> None:
        """Take over a former :meth:`columns`, unless there were other columns then."""

        if names == self.columns()[0] and not self.horizontalHeader().restoreState(state):
            self.reset_columns()

    # --- order ----------------------------------------------------------------------------

    def unsort(self) -> None:
        """Take the arrow out of the header: the rows are in the order of the list."""

        self.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)

    def sort_again(self, rows) -> None:
        """Bring the changed ``rows`` (``ListRows``) into the order of the clicked column."""

        header = self.horizontalHeader()
        if header.isSortIndicatorShown() and header.sortIndicatorSection() >= 0:
            rows.sort(header.sortIndicatorSection(),
                      header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder)


class SearchField(QLineEdit):
    """A text that narrows a list; Enter and the key down lead to the list."""

    left = Signal()

    def __init__(self, hint: str) -> None:
        """Show ``hint`` in the empty field."""
        super().__init__(placeholderText=hint, clearButtonEnabled=True)

    def keyPressEvent(self, event) -> None:
        # Enter would also press the button of a dialog
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.left.emit()
        else:
            super().keyPressEvent(event)


class FolderView(QTreeWidget):
    """The folder tree with the number of titles.

    At the top the folders for all titles, the favourites and the played
    games, which are always there; other folders without a title are hidden.
    """

    # the ``folder_tree.Node`` or ``SetFolder``, ``None`` for all titles
    chosen = Signal(object)

    def __init__(self) -> None:
        super().__init__(columnCount=2, headerHidden=True, uniformRowHeights=True)
        columns = self.header()
        # a long name is cut, the numbers stay visible
        columns.setStretchLastSection(False)
        columns.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        columns.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._software_ids: frozenset[int] = frozenset()
        self._passing: frozenset[int] | None = None
        self._all = QTreeWidgetItem(['All titles'])
        self._personal: list[QTreeWidgetItem] = []
        self.addTopLevelItem(self._all)
        self.setCurrentItem(self._all)
        self.currentItemChanged.connect(lambda _item, _before: self.chosen.emit(self.folder()))

    def fill(self, nodes, software_ids: frozenset[int]) -> None:
        """Show ``nodes`` below the folder of all titles, which are ``software_ids``."""

        self._software_ids = software_ids
        # those of an earlier list
        if self.topLevelItemCount() > 1 + len(self._personal):
            self.choose_all()
        while self.topLevelItemCount() > 1 + len(self._personal):
            self.takeTopLevelItem(self.topLevelItemCount() - 1)
        self.addTopLevelItems([self._item(node) for node in nodes])
        self._count()

    def show_personal(self, folders) -> None:
        """Show or replace the ``SetFolder`` of the favourites and of the played games."""

        if not self._personal:
            self._personal = [self._item(folder) for folder in folders]
            self.insertTopLevelItems(1, self._personal)
        for item, folder in zip(self._personal, folders):
            item.setData(0, _NODE_ROLE, folder)
        self._count()

    def show_passing(self, software_ids: frozenset[int] | None) -> None:
        """Count only the titles a filter lets pass, ``None``: all; the chosen folder may change."""

        self._passing = software_ids
        self._count()

    def folder(self):
        """Return the chosen folder, ``None`` for all titles."""

        item = self.currentItem()
        return item.data(0, _NODE_ROLE) if item is not None else None

    def choose_all(self) -> None:
        self.setCurrentItem(self._all)

    def path(self) -> list[str]:
        """Return the names that lead to the chosen folder."""

        names, item = [], self.currentItem()
        while item is not None:
            names.insert(0, item.text(0))
            item = item.parent()
        return names

    def choose(self, path: list[str]) -> None:
        """Choose the folder of a former :meth:`path`; nothing happens when it is not there."""

        item = self.invisibleRootItem()
        for name in path:
            children = (item.child(row) for row in range(item.childCount()))
            item = next((child for child in children
                         if child.text(0) == name and not child.isHidden()), None)
            if item is None:
                return
        if path:
            self.setCurrentItem(item)

    def _item(self, node) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.name])
        item.setToolTip(0, node.name)
        item.setData(0, _NODE_ROLE, node)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.addChildren([self._item(child) for child in getattr(node, 'children', ())])
        return item

    def _count(self) -> None:
        """Write the numbers and hide the folders without a title."""

        visible = self._software_ids if self._passing is None else self._software_ids & self._passing
        chosen_is_gone = False

        def count(item) -> None:
            nonlocal chosen_is_gone
            number = len(item.data(0, _NODE_ROLE).software_ids() & visible)
            item.setText(1, f'{number:,}')
            hidden = not number and item not in self._personal
            item.setHidden(hidden)
            chosen_is_gone = chosen_is_gone or (hidden and item is self.currentItem())
            for row in range(item.childCount()):
                count(item.child(row))

        self._all.setText(1, f'{len(visible):,}')
        self._all.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for row in range(1, self.topLevelItemCount()):
            count(self.topLevelItem(row))
        if chosen_is_gone:
            self.choose_all()
