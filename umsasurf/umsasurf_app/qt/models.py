"""The table models: the long lists and the sets of one software."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor

from ..library.list_rows import ListRows

_SET_HEADERS = ('System', 'Title', 'Set', 'List', 'Year', 'Publisher')
_TITLE_COLUMN = 1
_HEART = '\u2665 '
_INDENT = '\u2003\u2003'
_NOT_FOUND = 'The ROM scan did not find this set'
_NO_PARENT = QModelIndex()


class ListModel(QAbstractTableModel):
    """The rows of a ``ListRows``."""

    # after ``modelReset``, on which every view forgets the chosen row
    changed = Signal()

    def __init__(self, rows: ListRows, parent=None) -> None:
        super().__init__(parent)
        self.rows = rows

    def rowCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.rows.shown)

    def columnCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.rows.HEADERS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row = self.rows.shown[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            text = self.rows.cell(row, index.column())
            if index.column():
                return text
            return ((_INDENT if self.rows.is_indented(row) else '')
                    + (_HEART if self.rows.is_favourite(row) else '') + text)
        if role == Qt.ItemDataRole.ToolTipRole:
            return _NOT_FOUND if self.rows.is_missing(row) else self.rows.cell(row, index.column())
        if role == Qt.ItemDataRole.ForegroundRole and self.rows.is_missing(row):
            return QColor(Qt.GlobalColor.gray)
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.rows.HEADERS[section]
        return None

    def sort(self, column, order=Qt.SortOrder.AscendingOrder) -> None:
        self.change(lambda rows: rows.sort(column, order == Qt.SortOrder.DescendingOrder))

    def fill(self, rows: ListRows) -> None:
        """Show another list."""

        self.beginResetModel()
        self.rows = rows
        self.endResetModel()
        self.changed.emit()

    def change(self, action) -> None:
        """Run ``action(rows)``, which changes what is shown."""

        self.beginResetModel()
        action(self.rows)
        self.endResetModel()
        self.changed.emit()


class SetModel(QAbstractTableModel):
    """The sets of a software, those of one system together."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.sets: list = []

    def rowCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.sets)

    def columnCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(_SET_HEADERS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        info = self.sets[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            text = _set_columns(info)[index.column()]
            return _HEART + text if info['favorite'] and index.column() == _TITLE_COLUMN else text
        # without a ROM scan every set counts as found
        if role == Qt.ItemDataRole.ForegroundRole and not info['found']:
            return QColor(Qt.GlobalColor.gray)
        if role == Qt.ItemDataRole.ToolTipRole and not info['found']:
            return _NOT_FOUND
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _SET_HEADERS[section]
        return None

    def fill(self, sets: list) -> None:
        """Show the set infos ``sets``."""

        self.beginResetModel()
        self.sets = sets
        self.endResetModel()

    def mark_favourites(self, set_ids) -> None:
        """Give the favourite sets their heart and take it from the others."""

        for info in self.sets:
            info['favorite'] = info['id'] in set_ids
        if self.sets:
            self.dataChanged.emit(
                self.index(0, _TITLE_COLUMN), self.index(len(self.sets) - 1, _TITLE_COLUMN))

    def index_of(self, set_id: int | None) -> int | None:
        """Return the row of the set ``set_id``, ``None`` without it."""

        return next((row for row, info in enumerate(self.sets) if info['id'] == set_id), None)


def _set_columns(info) -> tuple:
    system = info['machine_label'] or info['system_abbr'] or info['swl_description'] or ''
    return (system, info['gamename'], info['name'], info['swl_name'], info['year'] or '',
            info['publisher'] or '')
