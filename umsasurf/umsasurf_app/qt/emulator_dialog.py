"""The dialogs "Start with …" and the values of an emulator."""

from __future__ import annotations

import os
from functools import partial
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from umsa_core.launch.emulator_choice import (
    SCOPE_SET,
    clear_default,
    emulator_link,
    new_emulator,
    store_default,
)
from umsa_core.logging import log

from ..errors import UsageError
from ..library.emulators import ARCHIVES, MODES, change_emulator, program_path, value_name
from .emulators import EmulatorChoices, default_text, list_name, read_choices

_ARCHIVE_TEXTS = {'extract': 'extract them before the start', 'keep': 'hand them over as they are'}
_MODE_TEXTS = {
    'normal': 'normal', 'watch': 'watch: shows the output after an error',
    'fallback': 'fallback: in a terminal, "Stop" cannot end it'}


class EmulatorForm(QDialog):
    """The values of an emulator; :attr:`row` holds them after OK."""

    def __init__(self, parent, row: dict, taken: list[str]) -> None:
        """Show ``row``, as in the database; the names in ``taken`` belong to others."""

        super().__init__(parent)
        self.setWindowTitle('Emulator')
        self.row = row
        self._taken = {name.casefold() for name in taken}
        self.name, self.program, self.folder = (
            QLineEdit(row['name']), QLineEdit(row['exe']), QLineEdit(row['dir']))
        self.archives = _choice(_ARCHIVE_TEXTS, value_name(ARCHIVES, row['zip']))
        self.mode = _choice(_MODE_TEXTS, value_name(MODES, row['mode']))
        self.problem = QLabel(wordWrap=True)
        form = QFormLayout()
        form.addRow('Name', self.name)
        form.addRow('Program', _with_button(self.program, self._choose_program))
        form.addRow('Start in the folder', _with_button(self.folder, self._choose_folder))
        form.addRow('Zips and CHDs', self.archives)
        form.addRow('Start mode', self.mode)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)
        self.resize(560, 0)

    def _choose_program(self) -> None:
        path = choose_program(self, self.program.text())
        if path:
            self.program.setText(path)

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, 'Folder', self.folder.text())
        if path:
            self.folder.setText(os.path.normpath(path))

    def _check(self) -> None:
        """Take the values over; what cannot be used is told and keeps the dialog open."""

        row, name = dict(self.row), self.name.text().strip()
        try:
            if name.casefold() in self._taken:
                raise UsageError(f'there is an emulator {name!r} already')
            row['exe'] = program_path(Path(self.program.text()))
            folder = self.folder.text().strip()
            change_emulator(row, name, Path(folder) if folder else None,
                            self.archives.currentData(), self.mode.currentData())
        except UsageError as error:
            self.problem.setText(str(error))
            return
        self.row = row
        self.accept()


class EmulatorDialog(QDialog):
    """Chooses the emulator of a set, for once or for ever, and changes the configured ones.

    It is used again and again: the answer of a thread may come after it was closed.
    """

    # the emulator to start the set with
    chosen = Signal(object)

    def __init__(self, window, host, jobs) -> None:
        """Build the dialog.

        Args:
            jobs: ``JobThread`` that reads and writes ``status.db``.
        """

        super().__init__(window)
        self._host, self._jobs = host, jobs
        self._actset: dict = {}
        self._choices: EmulatorChoices | None = None
        self._title, self._default = QLabel(wordWrap=True), QLabel(wordWrap=True)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self._start())
        self.list.currentRowChanged.connect(lambda _row: self._enable())
        self.use = QComboBox()
        self.add_button = QPushButton('Add')
        self.add_button.setMenu(QMenu(self))
        self.edit_button, self.remove_button, self.forget_button = (
            QPushButton('Edit …'), QPushButton('Remove …'), QPushButton('Forget the default'))
        changes = QHBoxLayout()
        for button, slot in ((self.add_button, None), (self.edit_button, self._edit),
                             (self.remove_button, self._remove), (self.forget_button, self._forget)):
            # Enter starts the game
            button.setAutoDefault(False)
            changes.addWidget(button)
            if slot is not None:
                button.clicked.connect(lambda _checked=False, slot=slot: slot())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.start_button = buttons.addButton('Start', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._start)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self._title)
        layout.addWidget(self.list)
        layout.addWidget(self._default)
        layout.addWidget(self.use)
        layout.addLayout(changes)
        layout.addWidget(buttons)
        self.setWindowTitle('Start with')
        self.resize(480, 360)

    def ask(self, actset: dict) -> None:
        """Show the emulators of ``actset`` (set info) as soon as they are read."""

        self._actset = actset
        self._title.setText(f"{actset['gamename']} [{actset['swl_name']}/{actset['name']}]")
        self.use.clear()
        self.use.addItems(['only this time', 'always for this set',
                           f'always for all games of {list_name(actset)}'])
        self._run(None, self.open)

    # --- data -----------------------------------------------------------------------------

    def _run(self, change, done=None) -> None:
        """Run ``change(profile)`` in the thread, show the emulators again, then ``done()``."""

        actset = self._actset

        def show(choices) -> None:
            # another set was asked for in the meantime
            if actset is self._actset:
                self._show(choices)
                if done is not None:
                    done()

        self._jobs.run(lambda: read_choices(self._host, actset, change), show, self._failed)

    def _failed(self, error) -> None:
        log(f'UMSA window: the emulators cannot be read or changed: {error!r}', level='error')
        QMessageBox.warning(self if self.isVisible() else self.parentWidget(), self.windowTitle(),
                            f'The emulators cannot be read or changed: {error}')

    def _show(self, choices: EmulatorChoices) -> None:
        before = self._current()
        self._choices = choices
        self.list.clear()
        self.list.addItems([row['name'] for row in choices.rows])
        same = (number for number, row in enumerate(choices.rows)
                if before is not None and _identity(row) == _identity(before))
        self.list.setCurrentRow(next(same, 0))
        self._default.setText(default_text(self._actset, choices) if choices.rows else
                              'There is no emulator for this set: add one.')
        menu = self.add_button.menu()
        menu.clear()
        menu.addAction('New program …').triggered.connect(lambda _checked: self._add())
        if choices.others:
            menu.addSeparator()
        for row in choices.others:
            menu.addAction(row['name']).triggered.connect(partial(self._link, row['id']))
        self._enable()
        self.list.setFocus()

    def _current(self) -> dict | None:
        row = self.list.currentRow()
        return self._choices.rows[row] if self._choices is not None and row >= 0 else None

    def _enable(self) -> None:
        current = self._current()
        configured = current is not None and bool(current.get('id'))
        self.start_button.setEnabled(current is not None)
        self.edit_button.setEnabled(configured)
        self.remove_button.setEnabled(configured)
        self.forget_button.setEnabled(self._choices is not None and self._choices.scope is not None)

    # --- buttons --------------------------------------------------------------------------

    def _start(self) -> None:
        emulator, use = self._current(), self.use.currentIndex()
        if emulator is None:
            return

        def start() -> None:
            self.accept()
            self.chosen.emit(emulator)

        if not use:
            start()
            return
        actset = self._actset
        self._run(lambda profile: store_default(
            actset, profile.emulators, emulator, whole_list=use == 2), start)

    def _forget(self) -> None:
        actset, whole_list = self._actset, self._choices.scope != SCOPE_SET
        self._run(lambda profile: clear_default(actset, profile.emulators, whole_list))

    def _add(self) -> None:
        path = choose_program(self)
        if not path:
            return
        try:
            row = new_emulator(program_path(Path(path)), self._choices.start_mode)
        except UsageError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        link = emulator_link(self._actset)
        self._open_form(row, lambda profile, values: profile.emulators.save_emulator(
            values, False, **link))

    def _link(self, emulator_id: int, _checked: bool = False) -> None:
        link = emulator_link(self._actset)
        self._run(lambda profile: profile.emulators.connect_emulator(emulator_id, **link))

    def _edit(self) -> None:
        row = {name: self._current()[name] for name in ('id', 'name', 'exe', 'dir', 'zip', 'mode')}
        self._open_form(row, lambda profile, values: profile.emulators.save_emulator(values, True))

    def _open_form(self, row: dict, save) -> None:
        taken = [other['name'] or '' for other in self._choices.configured
                 if other['id'] != row.get('id')]
        self.form = form = EmulatorForm(self, row, taken)
        form.accepted.connect(lambda: self._run(lambda profile: save(profile, form.row)))
        form.finished.connect(form.deleteLater)
        form.open()

    def _remove(self) -> None:
        emulator = self._current()
        question = (f"Remove the emulator {emulator['name']} for all games that use it, "
                    'with its defaults?\n\nThe program itself stays.')
        if QMessageBox.question(self, self.windowTitle(), question) == QMessageBox.StandardButton.Yes:
            self._run(lambda profile: profile.emulators.delete_emulator(emulator['id']))


def choose_program(parent, start: str = '') -> str:
    """Return the program file the user chooses, ``''`` without one."""

    pattern = 'Programs (*.exe *.bat *.cmd)' if os.name == 'nt' else ''
    path, _filter = QFileDialog.getOpenFileName(parent, 'Program of the emulator', start, pattern)
    return os.path.normpath(path) if path else ''


def _identity(row: dict) -> tuple:
    return row.get('id'), row['exe'] if not row.get('id') else ''


def _choice(texts: dict[str, str], current: str) -> QComboBox:
    box = QComboBox()
    for name, text in texts.items():
        box.addItem(text, name)
    box.setCurrentIndex(box.findData(current))
    return box


def _with_button(field: QLineEdit, slot) -> QWidget:
    """Return ``field`` with a button "Browse …" that calls ``slot()``."""

    pane = QWidget()
    layout = QHBoxLayout(pane)
    layout.setContentsMargins(0, 0, 0, 0)
    button = QPushButton('Browse …', autoDefault=False)
    button.clicked.connect(lambda _checked=False: slot())
    layout.addWidget(field)
    layout.addWidget(button)
    return pane
