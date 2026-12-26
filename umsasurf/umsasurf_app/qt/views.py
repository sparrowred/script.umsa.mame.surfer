"""The parts of the window: search field, tables and folder tree."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLineEdit,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
)

_ROW_HEIGHT = 22
_NODE_ROLE = Qt.ItemDataRole.UserRole


class ListView(QTableView):
    """A table of whole rows; letters typed in it go to the search."""

    typed = Signal(str)

    def __init__(self, model, widths) -> None:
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
        for column, width in enumerate(widths):
            self.setColumnWidth(column, width)
        self.horizontalHeader().setStretchLastSection(True)

    def keyboardSearch(self, text) -> None:
        self.typed.emit(text)

    def choose(self, row: int | None) -> None:
        """Make ``row`` the current one and show it."""

        if row is not None:
            index = self.model().index(row, 0)
            self.setCurrentIndex(index)
            self.scrollTo(index)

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
    """The search; Enter and the key down lead to the list."""

    left = Signal()

    def __init__(self) -> None:
        super().__init__(placeholderText='Search (Ctrl+F)', clearButtonEnabled=True)
        self.returnPressed.connect(self.left)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Down:
            self.left.emit()
        else:
            super().keyPressEvent(event)


class FolderView(QTreeWidget):
    """The folder tree with the number of titles; at the top the folder for all of them."""

    # the ``folder_tree.Node``, ``None`` for all titles
    chosen = Signal(object)

    def __init__(self) -> None:
        super().__init__(columnCount=2, headerHidden=True, uniformRowHeights=True)
        columns = self.header()
        # a long name is cut, the numbers stay visible
        columns.setStretchLastSection(False)
        columns.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        columns.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._all = QTreeWidgetItem(['All titles'])
        self.addTopLevelItem(self._all)
        self.setCurrentItem(self._all)
        self.currentItemChanged.connect(self._changed)

    def fill(self, nodes, count: int) -> None:
        """Show ``nodes`` below the folder of all ``count`` titles."""

        self._set_count(self._all, count)
        self.addTopLevelItems([self._item(node) for node in nodes])

    def choose_all(self) -> None:
        self.setCurrentItem(self._all)

    def _item(self, node) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.name])
        item.setToolTip(0, node.name)
        item.setData(0, _NODE_ROLE, node)
        self._set_count(item, node.count)
        item.addChildren([self._item(child) for child in node.children])
        return item

    @staticmethod
    def _set_count(item, count: int) -> None:
        item.setText(1, f'{count:,}')
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def _changed(self, item, _before) -> None:
        self.chosen.emit(item.data(0, _NODE_ROLE) if item is not None else None)
