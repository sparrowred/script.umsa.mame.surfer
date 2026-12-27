"""The dialog "Filters": new, copied, renamed and deleted filters, and the entries they select."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.filter_session import FilterSession
from umsa_core.library import open_profile
from umsa_core.logging import log

from ..library import scans
from ..library.filters import (
    CATEGORIES,
    CATEGORY_TEXTS,
    LISTS,
    SWITCH_TEXTS,
    SWITCHES,
    choose_entries,
    create_filter,
    delete_filter,
    filter_entries,
    matching_entries,
    open_filter,
    passing_games,
    rename_filter,
    reset_filter,
    save_filter,
    split_entries,
)
from .views import SearchField

# the place whose filter is shown first and that shows a saved one
LISTS_PLACE = 'lists'
_ID_ROLE = Qt.ItemDataRole.UserRole
_NAME_COLUMN, _COUNT_COLUMN = 1, 2
_OPTIONS = {'All': 'all', 'None': 'none', 'Invert': 'invert'}
_PICTURE_TIP = f'Counts after a scan "{scans.SCANS[scans.ARTWORK]}"'
_SWITCH_TIPS = {
    'found': f'Counts after a scan "{scans.SCANS[scans.ROMS]}"',
    'covers': _PICTURE_TIP, 'snaps': _PICTURE_TIP,
    'music': f'After a scan "{scans.SCANS[scans.ROMS]}" only music that is there'}
_CHECKED, _UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked


class EntryList(QWidget):
    """The entries of a category, a mark at each one the filter selects, and a text to find them."""

    # the filter selects something else
    changed = Signal()

    def __init__(self, category: str) -> None:
        super().__init__()
        self._category = category
        self._entries: list = []
        self._session = None
        self.text = SearchField('Show only entries with this text')
        self.text.textChanged.connect(lambda _text: self._show_matching())
        self.text.left.connect(self._go_to_entries)
        self.tree = QTreeWidget(columnCount=3, rootIsDecorated=False, uniformRowHeights=True)
        self.tree.setHeaderLabels(['Entry', 'Name', 'Games'])
        self.tree.setColumnWidth(0, 380)
        self.tree.setColumnHidden(_NAME_COLUMN, category != LISTS)
        self.tree.itemChanged.connect(self._marked)
        self.number = QLabel()
        below = QHBoxLayout()
        self.buttons = {}
        for text, option in _OPTIONS.items():
            button = QPushButton(text, autoDefault=False, toolTip='For the entries that are shown')
            button.clicked.connect(lambda _checked=False, option=option: self._choose(option))
            below.addWidget(button)
            self.buttons[option] = button
        below.addStretch()
        below.addWidget(self.number)
        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(self.tree)
        layout.addLayout(below)

    def fill(self, entries) -> None:
        """Take the entries (``library.filters.Entry``) of the category, without a filter."""

        self._entries, self._session = entries, None
        self.tree.blockSignals(True)
        self.tree.clear()
        items = []
        for entry in entries:
            item = QTreeWidgetItem([entry.title, entry.name, f'{entry.count:,}'])
            item.setData(0, _ID_ROLE, entry.entry_id)
            item.setCheckState(0, _UNCHECKED)
            item.setTextAlignment(
                _COUNT_COLUMN, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            items.append(item)
        self.tree.addTopLevelItems(items)
        self.tree.blockSignals(False)
        self._show_matching()

    def show_filter(self, session) -> None:
        """Mark what ``session`` (``FilterSession``) selects; the marks change it from now on."""

        self._session = session
        active = set(session.selections[CATEGORIES[self._category]])
        self.tree.blockSignals(True)
        for item in self._items():
            item.setCheckState(0, _CHECKED if item.data(0, _ID_ROLE) in active else _UNCHECKED)
        self.tree.blockSignals(False)
        self._count()

    def _items(self):
        return (self.tree.topLevelItem(row) for row in range(self.tree.topLevelItemCount()))

    def _show_matching(self) -> None:
        shown = {entry.entry_id for entry in matching_entries(self._entries, self.text.text())}
        for item in self._items():
            item.setHidden(item.data(0, _ID_ROLE) not in shown)

    def _go_to_entries(self) -> None:
        shown = next((item for item in self._items() if not item.isHidden()), None)
        if shown is not None:
            self.tree.setCurrentItem(shown)
            self.tree.setFocus()

    def _marked(self, item, _column) -> None:
        category, entry_id = CATEGORIES[self._category], item.data(0, _ID_ROLE)
        active = entry_id in self._session.selections[category]
        if active != (item.checkState(0) == _CHECKED):
            self._session.toggle(category, entry_id)
            self._count()
            self.changed.emit()

    def _choose(self, option: str) -> None:
        if self._session is None:
            return
        choose_entries(self._session, self._category, option, self._entries,
                       matching_entries(self._entries, self.text.text()))
        self.show_filter(self._session)
        self.changed.emit()

    def _count(self) -> None:
        selected, _others = split_entries(self._session, self._category, self._entries)
        self.number.setText(f'{len(selected):,} of {len(self._entries):,} selected')


class FilterDialog(QDialog):
    """Edits the saved filters.

    The entries of all filters are saved together with "Save"; a new, copied,
    renamed, deleted or restored filter counts at once. The dialog is used
    again and again; every time it reads the filters.
    """

    # a filter was changed: the names of :meth:`ask`, as they are now
    changed = Signal(object)

    def __init__(self, window, host, jobs, count_jobs) -> None:
        """Build the dialog without filters.

        Args:
            jobs: ``JobThread`` that reads and writes ``status.db``.
            count_jobs: ``JobThread`` for the number of games, only the newest one counts.
        """

        super().__init__(window)
        self._host, self._jobs, self._count_jobs = host, jobs, count_jobs
        # ``FilterSession`` by name: their profile is closed, so they only keep the selections
        self._sessions: dict = {}
        # the filters in use by their place, see :meth:`ask`
        self._used: dict[str, str | None] = {}
        self._written = self._busy = False
        self.names = QListWidget()
        self.names.currentRowChanged.connect(lambda _row: self._show_filter())
        self.new_button, self.copy_button, self.rename_button, self.delete_button = (
            QPushButton(text, autoDefault=False) for text in ('New …', 'Copy …', 'Rename …', 'Delete …'))
        for button, slot in ((self.new_button, self._new), (self.copy_button, self._copy),
                             (self.rename_button, self._rename), (self.delete_button, self._delete)):
            button.clicked.connect(lambda _checked=False, slot=slot: slot())
        self.switches = {}
        for name, text in SWITCH_TEXTS.items():
            self.switches[name] = box = QCheckBox(text[0].upper() + text[1:])
            box.setToolTip(_SWITCH_TIPS[name])
            box.toggled.connect(lambda _checked, name=name: self._switch(name))
        self.games = QLabel()
        self.pages = QTabWidget()
        self.lists = {}
        for category, text in CATEGORY_TEXTS.items():
            self.lists[category] = page = EntryList(category)
            page.changed.connect(self._edited)
            self.pages.addTab(page, text)
        self.problem = QLabel(wordWrap=True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        self._lay_out()
        self.finished.connect(self._finish)
        self.setWindowTitle('Filters')
        self.resize(900, 640)

    def _lay_out(self) -> None:
        left = QGridLayout()
        left.addWidget(self.names, 0, 0, 1, 2)
        left.addWidget(self.new_button, 1, 0)
        left.addWidget(self.copy_button, 1, 1)
        left.addWidget(self.rename_button, 2, 0)
        left.addWidget(self.delete_button, 2, 1)
        right = QVBoxLayout()
        right.addWidget(self.games)
        right.addWidget(self.pages)
        switches = QGridLayout()
        for number, box in enumerate(self.switches.values()):
            switches.addWidget(box, number // 2, number % 2)
        right.addLayout(switches)
        both = QHBoxLayout()
        both.addLayout(left, 1)
        both.addLayout(right, 3)
        layout = QVBoxLayout(self)
        layout.addLayout(both)
        layout.addWidget(self.problem)
        layout.addWidget(self.buttons)

    def ask(self, used: dict[str, str | None]) -> None:
        """Show the saved filters and choose the one of the lists, else the one used last.

        Args:
            used: The name of the filter of every place that has one, ``None``
                for none: :data:`LISTS_PLACE` and any other. A new name is
                followed, a deleted filter is none.
        """

        name = used[LISTS_PLACE]
        self._used, self._written, self._busy = dict(used), False, True
        self._sessions = {}
        self.names.clear()
        self.problem.clear()
        self.games.setText('Reading the filters …')
        self._enable()
        self.open()

        def read() -> tuple:
            with open_profile(self._host.paths) as profile:
                entries = {category: filter_entries(profile.games, category) for category in CATEGORIES}
                return entries, _sessions(profile)

        def show(result) -> None:
            entries, sessions = result
            for category, page in self.lists.items():
                page.text.clear()
                page.fill(entries[category])
            self._busy = False
            self._take(sessions, name)

        self._jobs.run(read, show, self._failed)

    # --- the filters ----------------------------------------------------------------------

    @property
    def session(self):
        """The ``FilterSession`` of the chosen filter, ``None`` without one."""

        item = self.names.currentItem()
        return self._sessions.get(item.data(_ID_ROLE)) if item is not None else None

    def _take(self, sessions: dict, name: str | None) -> None:
        """Show the filters as they are saved now and choose ``name``; unsaved changes stay."""

        for other, session in self._sessions.items():
            if session.dirty and other in sessions:
                sessions[other].selections = session.selections
        self._sessions = sessions
        self.names.blockSignals(True)
        self.names.clear()
        for saved in sessions:
            item = QListWidgetItem()
            item.setData(_ID_ROLE, saved)
            self.names.addItem(item)
        self.names.setCurrentRow(list(sessions).index(name) if name in sessions else 0)
        self.names.blockSignals(False)
        self._show_filter()

    def _show_filter(self) -> None:
        session = self.session
        self._enable()
        if session is None:
            self.games.setText('There is no filter')
            return
        for page in self.lists.values():
            page.show_filter(session)
        for name, box in self.switches.items():
            box.blockSignals(True)
            box.setChecked(session.is_on(SWITCHES[name]))
            box.blockSignals(False)
        self._edited()

    def _enable(self) -> None:
        session = self.session
        protected = session is not None and session.name == DEFAULT_FILTER_NAME
        for part in (self.pages, *self.switches.values(), self.copy_button, self.delete_button,
                     self.buttons.button(QDialogButtonBox.StandardButton.Save)):
            part.setEnabled(session is not None)
        self.rename_button.setEnabled(session is not None and not protected)
        self.delete_button.setText('Restore …' if protected else 'Delete …')

    def _switch(self, name: str) -> None:
        self.session.toggle_switch(SWITCHES[name])
        self._edited()

    def _edited(self) -> None:
        """Mark the filters with unsaved changes and count the games of the chosen one."""

        for row in range(self.names.count()):
            item = self.names.item(row)
            name = item.data(_ID_ROLE)
            item.setText(f'{name} *' if self._sessions[name].dirty else name)
        name = self.session.name
        selections = _copied(self.session.selections)

        def count() -> str:
            with open_profile(self._host.paths) as profile:
                return passing_games(FilterSession(profile, name, selections))

        def show(games) -> None:
            if self.session is not None and self.session.name == name:
                self.games.setText(f'{name}: {games}')

        self._count_jobs.run(
            count, show, lambda error: self.games.setText(f'The games cannot be counted: {error}'))

    # --- changes --------------------------------------------------------------------------

    def _new(self) -> None:
        name = self._ask_name('New filter', 'Name of the new filter, a copy of "default":')
        if name:
            self._change(lambda profile: create_filter(profile, name, DEFAULT_FILTER_NAME), name)

    def _copy(self) -> None:
        """Save the chosen filter with its unsaved changes under another name; it loses them itself."""

        source = self.session
        name = self._ask_name('Copy the filter', f'Name of the copy of "{source.name}":')
        if name:
            selections = _copied(source.selections)
            self._change(lambda profile: create_filter(profile, name, source.name, selections), name,
                         lambda: self._sessions.pop(source.name))

    def _rename(self) -> None:
        old = self.session.name
        new = self._ask_name('Rename the filter', f'New name of "{old}":', old)

        def renamed() -> None:
            self._sessions[new] = self._sessions.pop(old)
            self._follow(old, new)

        if new and new != old:
            self._change(lambda profile: rename_filter(profile, old, new), new, renamed)

    def _delete(self) -> None:
        """Delete the chosen filter, or restore the one that cannot be deleted."""

        name = self.session.name

        def forget() -> None:
            del self._sessions[name]

        def deleted() -> None:
            forget()
            self._follow(name, None)

        if name == DEFAULT_FILTER_NAME:
            if self._agrees(f'Restore the filter "{name}"? Its changes are lost.'):
                self._change(reset_filter, name, forget)
        elif self._agrees(f'Delete the filter "{name}"?'):
            self._change(lambda profile: delete_filter(profile, name), DEFAULT_FILTER_NAME, deleted)

    def _follow(self, old: str, new: str | None) -> None:
        self._used = {place: new if name == old else name for place, name in self._used.items()}

    def _ask_name(self, title: str, text: str, name: str = '') -> str:
        """Return the name the user types, ``''`` without one."""

        typed, accepted = QInputDialog.getText(self, title, text, text=name)
        return typed.strip() if accepted else ''

    def _agrees(self, question: str) -> bool:
        return QMessageBox.question(
            self, self.windowTitle(), question) == QMessageBox.StandardButton.Yes

    def _change(self, action, name: str, done=lambda: None) -> None:
        """Run ``action(profile)`` in the background, then ``done()``, and choose ``name``."""

        # a second click before the first one is done
        if self._busy:
            return

        def work() -> dict:
            with self._profile() as profile:
                action(profile)
                return _sessions(profile)

        def show(sessions) -> None:
            self._busy, self._written = False, True
            done()
            self._take(sessions, name)
            # it was closed in the meantime
            if not self.isVisible():
                self._finish()

        self._run(work, show)

    def _save(self) -> None:
        """Save every changed filter and close the dialog; a failure keeps it open."""

        if self._busy or self.session is None:
            return
        name = self.session.name
        dirty = [(session.name, _copied(session.selections))
                 for session in self._sessions.values() if session.dirty]

        def work() -> None:
            with self._profile() as profile:
                for changed, selections in dirty:
                    save_filter(profile, changed, selections)

        def saved(_nothing) -> None:
            self._busy = False
            if dirty:
                # who saves a filter wants to see what it does
                self._used[LISTS_PLACE], self._written = name, True
            self.accept()

        self._run(work, saved)

    def _run(self, work, done) -> None:
        self._busy = True
        self.problem.clear()
        self._jobs.run(work, done, self._failed)

    def _failed(self, error) -> None:
        log(f'UMSA window: a filter was not read or saved: {error!r}', level='warning')
        self._busy = False
        self.problem.setText(f'{error}')

    def _profile(self):
        return open_profile(
            self._host.paths, write_status=True, nonmame=self._host.settings().nonmame)

    def _finish(self) -> None:
        # also after "Cancel": a renamed or deleted filter stays so
        if self._written:
            self._written = False
            self.changed.emit(self._used)


def _sessions(profile) -> dict:
    """Return the ``FilterSession`` of every saved filter by its name, the one used last first."""
    return {name: open_filter(profile, name) for name in profile.history.list_filter_names()}


def _copied(selections: dict) -> dict:
    """Return ``selections`` for another thread, which must not see later changes."""
    return {category: list(ids) for category, ids in selections.items()}
