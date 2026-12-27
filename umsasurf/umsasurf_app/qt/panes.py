"""The menu "View" > "Show": the parts of the window that can be hidden."""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

FOLDERS, PLAYER, VERSIONS, PICTURES, INFO = 'folders', 'player', 'versions', 'pictures', 'info'
_TITLES = {FOLDERS: 'Folders', PLAYER: 'Player', VERSIONS: 'Versions',
           PICTURES: 'Pictures and music', INFO: 'Info'}
_SHOWN, _HIDDEN = 'shown', 'hidden'


class PaneMenu(QObject):
    """One entry per part; a column goes away with the last of its parts.

    Attributes:
        actions: The entries by the names of the parts.
    """

    # the name of the part and whether it had the keyboard focus, after it was hidden or shown
    changed = Signal(str, bool)

    def __init__(self, menu, panes: dict[str, QWidget], columns: dict[QWidget, tuple[str, ...]]) -> None:
        """Add the entries to ``menu``; every part is shown.

        Args:
            panes: The parts by their names, in the order of the entries.
            columns: Widgets that hold nothing but the parts with these names.
        """

        super().__init__(menu)
        self._panes, self._columns = panes, columns
        self.actions = {}
        for name in panes:
            self.actions[name] = action = menu.addAction(_TITLES[name])
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(partial(self._show, name))

    def is_shown(self, name: str) -> bool:
        return self.actions[name].isChecked()

    def state(self) -> dict[str, str]:
        """Return what is shown as texts for ``WindowState``."""
        return {name: _SHOWN if self.is_shown(name) else _HIDDEN for name in self.actions}

    def restore(self, state) -> None:
        """Hide what the ``WindowState`` ``state`` says."""

        for name, action in self.actions.items():
            action.setChecked(state.text(name) != _HIDDEN)

    def _show(self, name: str, shown: bool) -> None:
        pane, focus = self._panes[name], QApplication.focusWidget()
        had_focus = focus is not None and (focus is pane or pane.isAncestorOf(focus))
        pane.setVisible(shown)
        for column, names in self._columns.items():
            if name in names:
                column.setVisible(any(self.is_shown(other) for other in names))
        self.changed.emit(name, had_focus)
