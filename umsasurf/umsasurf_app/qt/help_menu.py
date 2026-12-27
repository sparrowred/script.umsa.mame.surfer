"""The menu "Help": keys and the program itself."""

from __future__ import annotations

import sys

import PySide6
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QMessageBox

from .first_run import TITLE

START_WITH_KEY = 'Shift+Return'
FAVOURITE_KEY = 'Ctrl+D'
SOFTWARE_KEY = 'Ctrl+1'
SETS_KEY = 'Ctrl+2'
TILES_KEY = 'Ctrl+T'
TO_SOFTWARE_KEY = 'Ctrl+Return'
FILTERS_KEY = 'Ctrl+Shift+F'
NEXT_TITLE_KEY = 'Ctrl+N'
STOP_MUSIC_KEY = 'Ctrl+Shift+N'
FAVOURITE_TITLE_KEY = 'Ctrl+Shift+D'
NEXT_PANE_KEY = 'F6'
PANE_BEFORE_KEY = 'Shift+F6'
KEYS_KEY = 'F1'

_KEYS = (
    (('Return',), 'start the chosen game'),
    ((START_WITH_KEY,), 'choose the emulator to start it with, once or for ever'),
    (('Ctrl+F',), 'go to the search; letters typed in a list go there too'),
    (('Esc',), 'end the search'),
    ((FAVOURITE_KEY,), 'make the chosen set the favourite of its game, or take that away'),
    ((SOFTWARE_KEY, SETS_KEY), 'show the software list, the sets'),
    ((TILES_KEY,), 'show tiles with pictures instead of the list, or the list again'),
    ((TO_SOFTWARE_KEY,), 'from a set to its title in the software list'),
    ((FILTERS_KEY,), 'edit the filters'),
    ((NEXT_TITLE_KEY,), 'start random music, go on to the next title'),
    ((STOP_MUSIC_KEY,), 'end the music'),
    ((FAVOURITE_TITLE_KEY,), 'make the title that plays a favourite, or take that away'),
    ((NEXT_PANE_KEY, PANE_BEFORE_KEY),
     'to the next part of the window: folders, player, list, versions, pictures, info; and back'),
    ((KEYS_KEY,), 'this help'),
)


def show_keys(window) -> None:
    rows = ''.join(
        f"<tr><td><b>{', '.join(_name(key) for key in keys)}</b>&nbsp;&nbsp;</td><td>{text}</td></tr>"
        for keys, text in _KEYS)
    QMessageBox.information(window, TITLE, f'<table cellpadding="3">{rows}</table>')


def show_about(window) -> None:
    QMessageBox.about(
        window, TITLE,
        '<p><b>UMSA MAME Surfer</b><br>Games and data: umsa.info</p>'
        '<p>Free software under the GNU GPL, version 3.</p>'
        f'<p>Uses Qt and PySide6 {PySide6.__version__}, also under the GNU GPL, version 3, '
        f'and Python {sys.version.split()[0]}.</p>'
        + ('<p>The folder "licences" beside the program has all licences and the places of the sources.</p>'
           if getattr(sys, 'frozen', False) else ''))


def _name(key: str) -> str:
    """Return the name of a key as this system writes it."""
    return QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText)
