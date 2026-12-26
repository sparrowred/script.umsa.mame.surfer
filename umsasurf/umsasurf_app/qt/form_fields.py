"""Fields that the forms share."""

from __future__ import annotations

import os

from PySide6.QtWidgets import QComboBox, QFileDialog, QHBoxLayout, QLineEdit, QPushButton, QWidget


def choice_box(texts: dict[str, str], current: str) -> QComboBox:
    """Return a box with the values ``texts`` (value → text), ``current`` is chosen."""

    box = QComboBox()
    for value, text in texts.items():
        box.addItem(text, value)
    box.setCurrentIndex(box.findData(current))
    return box


def with_button(field: QLineEdit, text: str, slot) -> QWidget:
    """Return ``field`` with a button beside it that calls ``slot()``."""

    pane = QWidget()
    layout = QHBoxLayout(pane)
    layout.setContentsMargins(0, 0, 0, 0)
    # Enter is for the button of the form
    button = QPushButton(text, autoDefault=False)
    button.clicked.connect(lambda _checked=False: slot())
    layout.addWidget(field)
    layout.addWidget(button)
    return pane


def choose_folder(parent, start: str = '') -> str:
    """Return the folder the user chooses, ``''`` without one."""

    path = QFileDialog.getExistingDirectory(parent, 'Folder', start)
    return os.path.normpath(path) if path else ''


def choose_file(parent, start: str = '', title: str = 'File', pattern: str = '') -> str:
    """Return the file the user chooses, ``''`` without one; ``pattern`` as in ``QFileDialog``."""

    path, _filter = QFileDialog.getOpenFileName(parent, title, start, pattern)
    return os.path.normpath(path) if path else ''
