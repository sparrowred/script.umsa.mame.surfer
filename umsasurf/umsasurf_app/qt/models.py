"""The table models: software and the sets of one software."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from .software_rows import COLUMNS, SoftwareRows

_SOFTWARE_HEADERS = {'name': 'Title', 'systems': 'Systems', 'year': 'Year', 'company': 'Company'}
_SET_HEADERS = ('System', 'Title', 'Set', 'List', 'Year', 'Publisher')
_NO_PARENT = QModelIndex()


class SoftwareModel(QAbstractTableModel):
    """The rows of a ``SoftwareRows``."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.rows = SoftwareRows([])

    def rowCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(self.rows.shown)

    def columnCount(self, parent=_NO_PARENT) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        value = self.rows.shown[index.row()][COLUMNS[index.column()]]
        return ', '.join(value) if isinstance(value, tuple) else value

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return _SOFTWARE_HEADERS[COLUMNS[section]]
        return None

    def sort(self, column, order=Qt.SortOrder.AscendingOrder) -> None:
        self.change(lambda rows: rows.sort(column, order == Qt.SortOrder.DescendingOrder))

    def fill(self, rows: SoftwareRows) -> None:
        """Show another list."""

        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def change(self, action) -> None:
        """Run ``action(rows)``, which changes what is shown."""

        self.beginResetModel()
        action(self.rows)
        self.endResetModel()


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
            return _set_columns(info)[index.column()]
        # without a ROM scan every set counts as found
        if role == Qt.ItemDataRole.ForegroundRole and not info['found']:
            return QColor(Qt.GlobalColor.gray)
        if role == Qt.ItemDataRole.ToolTipRole and not info['found']:
            return 'The ROM scan did not find this set'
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


def _set_columns(info) -> tuple:
    system = info['machine_label'] or info['system_abbr'] or info['swl_description'] or ''
    return (system, info['gamename'], info['name'], info['swl_name'], info['year'] or '',
            info['publisher'] or '')
