"""The dialog "Settings": the settings of Core that this window uses."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from umsa_core.logging import log
from umsa_core.settings import NO_COUNTRY, path_settings, read_settings_file, setting_choices

from ..library.emulators import program_path
from ..library.settings import emulation_paths, full_path, setting_text
from .form_fields import choice_box, choose_file, choose_folder, with_button


class Entry(NamedTuple):
    """A setting in the dialog; ``choices`` are the texts of its values where they need one."""

    name: str
    label: str
    help: str
    choices: dict[str, str] | None = None


PAGES = {
    'Folders': (
        Entry('mame_exe', 'MAME', 'The program file. Empty: the MAME of the PATH.'),
        Entry('progettosnaps_dir', 'Progetto-SNAPS',
              'Pictures from progettosnaps.net, unpacked: snap, titles, cabinets, flyers …'),
        Entry('support_files_dir', 'Support files',
              'Texts for MAME: history.xml, mameinfo.dat, gameinit.dat …'),
        Entry('own_artwork_dir', 'Own pictures', 'In the same folders as Progetto-SNAPS; they come first.'),
        Entry('gb64_dir', 'GameBase64', 'The folder of the collection for the C64.'),
        Entry('exodos_dir', 'eXoDOS', 'The folder of the collection for DOS.'),
        Entry('whdload_dir', 'WHDLoad', 'The folder of the collection for the Amiga.'),
        Entry('spcsets_dir', 'SPC sets', 'Music of the Super Nintendo from snesmusic.org, one .rsn per set.'),
        Entry('rom_temp_dir', 'Folder for copies',
              'For ROMs that are unpacked and for the ROM cache. Empty: a folder of the system.'),
    ),
    'Emulation': (
        Entry('emulation_start', 'Start mode', 'How MAME is started.', {
            '0': 'normal', '1': 'watch: shows the output after an error',
            '2': 'fallback: in a terminal, "Stop" cannot end it'}),
        Entry('terminal', 'Terminal', 'For the mode "fallback", for example xterm. Not needed on Windows.'),
        Entry('rom_cache', 'Start from a copy of the ROMs',
              'Copies ROMs and CHDs first, good for a slow network.'),
        Entry('batocera_layout', 'Sort the copies as Batocera does',
              'One folder per system. Off: one folder per set.'),
        Entry('mame_ini', 'mame.ini', 'Empty: the one MAME would use itself.'),
        Entry('mame_working_dir', 'MAME works in', 'Relative folders of the mame.ini begin here.'),
        Entry('chdman_exe', 'chdman', 'Unpacks CHDs. Empty: the one beside MAME or of the PATH.'),
    ),
    'Display': (
        Entry('pref_country', 'Region 1', 'The version that is chosen first when a game has several.'),
        Entry('pref_country2', 'Region 2', 'When there is no version for region 1.'),
        Entry('pref_country3', 'Region 3', 'When there is none for the regions 1 and 2.'),
        Entry('vgm_show_machine_list', 'Show the music sets of a game', 'As versions beside its games.'),
        Entry('media_cache_mode', 'Copy pictures before they are shown', 'Good for a slow network.', {
            '0': 'only those in archives', '1': 'all of an archive at once',
            '3': 'those in archives, and videos', '2': 'always'}),
        Entry('media_cache_mb', 'Space for copies (MB)', 'The oldest ones are deleted first.'),
    ),
}
_FILES = ('mame_exe', 'terminal', 'mame_ini', 'chdman_exe')
# what stands in for an empty setting, by the attribute of EmulationPaths
_STAND_INS = ('mame_exe', 'mame_ini', 'mame_working_dir', 'chdman_exe')
_KODI = 'These are the settings of Kodi. Change them there, in the add-on "UMSA Core".'


class SettingsDialog(QDialog):
    """Shows the settings, and changes them when they belong to no Kodi.

    It is used again and again; every time it reads the file.
    """

    # the names of the settings that have another value now, after the dialog was closed
    changed = Signal(object)

    def __init__(self, window, host, jobs) -> None:
        """Build the dialog without values.

        Args:
            jobs: ``JobThread`` that looks for the files: a folder in the
                network can take seconds.
        """

        super().__init__(window)
        self._host, self._jobs = host, jobs
        self._stored: dict[str, str] = {}
        self._written: list[str] = []
        self.fields: dict[str, QWidget] = {}
        self._labels: dict[str, str] = {}
        self._notes: dict[str, tuple[QLabel, str]] = {}
        self._hint = QLabel(wordWrap=True)
        self.pages = QTabWidget()
        for title, entries in PAGES.items():
            self.pages.addTab(self._page(entries), title)
        self.problem = QLabel(wordWrap=True)
        self.buttons = QDialogButtonBox()
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        if host.settings_writable:
            self.buttons.addButton(QDialogButtonBox.StandardButton.Save)
            self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        else:
            self.buttons.addButton(QDialogButtonBox.StandardButton.Close)
        layout = QVBoxLayout(self)
        layout.addWidget(self._hint)
        layout.addWidget(self.pages)
        layout.addWidget(self.problem)
        layout.addWidget(self.buttons)
        self.finished.connect(self._finish)
        self.setWindowTitle('Settings')
        self.resize(720, 640)

    def _page(self, entries) -> QWidget:
        page, form = QWidget(), QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        page.setLayout(form)
        for entry in entries:
            self._labels[entry.name] = entry.label
            note = QLabel(entry.help, wordWrap=True)
            font = note.font()
            font.setPointSizeF(font.pointSizeF() * 0.85)
            note.setFont(font)
            self._notes[entry.name] = note, entry.help
            both = QVBoxLayout()
            both.setSpacing(1)
            both.addWidget(self._field(entry))
            both.addWidget(note)
            form.addRow(entry.label, both)
        area = QScrollArea(widgetResizable=True)
        area.setWidget(page)
        return area

    def _field(self, entry: Entry) -> QWidget:
        """Return the field of ``entry``, for a path with its button; :attr:`fields` gets the field."""

        name, writable = entry.name, self._host.settings_writable
        values = setting_choices(name)
        if name in path_settings():
            field = QLineEdit(readOnly=not writable)
            field.editingFinished.connect(self._look)
            shown = with_button(field, 'Choose …', lambda: self._choose(name)) if writable else field
        elif values == ('true', 'false'):
            field = shown = QCheckBox(enabled=writable)
        elif values:
            texts = entry.choices or {
                value: 'no other' if value == NO_COUNTRY else value for value in values}
            field = shown = choice_box(texts, values[0])
            field.setEnabled(writable)
        else:
            field = shown = QLineEdit(readOnly=not writable)
        self.fields[name] = field
        return shown

    def ask(self, name: str = '', hint: str = '') -> None:
        """Show the stored values, with ``hint`` above them and the focus at the setting ``name``."""

        try:
            settings = read_settings_file(self._host.settings_file)
        except (OSError, ValueError) as error:
            log(f'UMSA window: the settings cannot be read: {error}', level='error')
            self.parentWidget().tell(f'The settings cannot be read: {error}')
            return
        self._stored = {name: setting_text(getattr(settings, name)) for name in self.fields}
        self._written = []
        for setting, text in self._stored.items():
            _show(self.fields[setting], text)
        self._hint.setText(hint if self._host.settings_writable else _KODI)
        self._hint.setVisible(bool(self._hint.text()))
        self.problem.clear()
        self._look()
        self.open()
        if name:
            self.show_field(name)

    def show_field(self, name: str) -> None:
        """Bring the setting ``name`` into view and give it the focus."""

        for number, entries in enumerate(PAGES.values()):
            if any(entry.name == name for entry in entries):
                self.pages.setCurrentIndex(number)
        self.fields[name].setFocus()

    # --- paths ----------------------------------------------------------------------------

    def _choose(self, name: str) -> None:
        field = self.fields[name]
        choose = choose_file if name in _FILES else choose_folder
        path = choose(self, field.text())
        if path:
            field.setText(path)
            self._look()

    def _look(self) -> None:
        """Mark the paths that do not exist, and show in empty fields what is used instead."""

        texts = {name: self._text(name) for name in self.fields if name in path_settings()}

        def look() -> tuple:
            paths = emulation_paths(replace(self._host.settings(), **texts))
            stand_ins = {name: getattr(paths, name) for name in _STAND_INS if not texts[name]}
            return stand_ins, {name for name, text in texts.items() if text and not os.path.exists(text)}

        def show(result) -> None:
            stand_ins, missing = result
            for name in texts:
                self.fields[name].setPlaceholderText(stand_ins.get(name, ''))
                note, text = self._notes[name]
                gone = name in missing and self._text(name) == texts[name]
                note.setText('<b>This does not exist.</b>' if gone else text)

        def failed(error) -> None:
            log(f'UMSA window: the paths cannot be checked: {error!r}', level='warning')

        self._jobs.run(look, show, failed)

    # --- values ---------------------------------------------------------------------------

    def _text(self, name: str) -> str:
        """Return the value of the field ``name`` as the settings store it."""

        field = self.fields[name]
        if isinstance(field, QCheckBox):
            return setting_text(field.isChecked())
        if not isinstance(field, QLineEdit):
            return field.currentData()
        text = field.text().strip()
        if name in path_settings():
            # Windows copies a path with quotes
            text = text.strip('"')
            return full_path(text) if text and text != self._stored[name] else text
        return text

    def _save(self) -> None:
        """Store what was changed; a refused value is told and keeps the dialog open."""

        for name, before in self._stored.items():
            text = self._text(name)
            if text == before:
                continue
            try:
                if name in _FILES and text.endswith('.app'):
                    text = program_path(Path(text))
                self._host.change_setting(name, text)
            except Exception as error:  # noqa: BLE001 - whatever it is, the user has to know
                log(f'UMSA window: the setting {name} was not stored: {error!r}', level='warning')
                self.show_field(name)
                self.problem.setText(f'{self._labels[name]}: {error}')
                return
            self._stored[name] = text
            self._written.append(name)
        self.accept()

    def _finish(self) -> None:
        # also after "Cancel": a refused value does not take back the ones before it
        if self._written:
            self.changed.emit(tuple(self._written))


def _show(field: QWidget, text: str) -> None:
    if isinstance(field, QCheckBox):
        field.setChecked(text == 'true')
    elif isinstance(field, QLineEdit):
        field.setText(text)
    else:
        field.setCurrentIndex(field.findData(text))
