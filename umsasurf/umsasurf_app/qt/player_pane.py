"""The player below the folder tree: what plays, its buttons and the titles before."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QProgressBar,
    QSizePolicy,
    QStyle,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from umsa_core.music.kinds import KIND_VGM

from ..music.now_playing import minutes
from .music import Music

_FAVOURITE, _NO_FAVOURITE = '\u2665', '\u2661'
_BAR_STEPS = 1000


class ShortLabel(QLabel):
    """A line of text that is cut at the end when there is no room; the tooltip has all of it."""

    def __init__(self, bold: bool = False) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        if bold:
            font = self.font()
            font.setBold(True)
            self.setFont(font)

    def show_text(self, text: str) -> None:
        if text != self.text():
            self.setText(text)
            self.setToolTip(text)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        shown = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter, shown)


class PlayerPane(QWidget):
    """Shows the state of a ``Music``; narrow as the folder tree above it."""

    def __init__(self, music: Music) -> None:
        super().__init__()
        self._music = music
        self.song, self.game = ShortLabel(bold=True), ShortLabel()
        self.kind, self.left = QLabel(), QLabel()
        self.bar = QProgressBar(textVisible=False, maximum=_BAR_STEPS)
        self.bar.setFixedHeight(6)
        self._play_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay)
        self._next_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSkipForward)
        self.play_button = _button('Play random music, next title', music.next)
        self.stop_button = _button('Stop', music.stop)
        self.stop_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        self.favourite_button = _button('Favourite title', music.toggle_favourite)
        self.quieter_button = _button('Quieter (only VGM)', lambda: music.change_volume(False))
        self.quieter_button.setText('\u2212')
        self.louder_button = _button('Louder (only VGM)', lambda: music.change_volume(True))
        self.louder_button.setText('+')
        self.played = QListWidget(focusPolicy=Qt.FocusPolicy.NoFocus)
        self.played.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.played.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.played.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # gives way first when the pane is made small
        self.played.setMinimumHeight(0)
        self.played.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self._lines: list[str] = []
        self._lay_out()
        music.changed.connect(self.refresh)
        self.refresh()

    def _lay_out(self) -> None:
        first, second, buttons = QHBoxLayout(), QHBoxLayout(), QHBoxLayout()
        first.addWidget(self.song, 1)
        first.addWidget(self.kind)
        second.addWidget(self.game, 1)
        second.addWidget(self.left)
        for button in (self.play_button, self.stop_button, self.favourite_button):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(self.quieter_button)
        buttons.addWidget(self.louder_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 0, 0)
        layout.setSpacing(3)
        for line in (first, second):
            layout.addLayout(line)
        layout.addWidget(self.bar)
        layout.addLayout(buttons)
        layout.addWidget(self.played, 1)

    def refresh(self) -> None:
        """Show what the jukebox says now."""

        jukebox, is_open = self._music.jukebox, self._music.player is not None
        info, plays = jukebox.info, is_open and bool(jukebox.info.title)
        self.setEnabled(is_open)
        if plays:
            self.song.show_text(info.song)
            self.game.show_text(info.game)
        elif is_open and jukebox.starting:
            self.song.show_text('Looking for a title …')
            self.game.show_text('')
        else:
            self.song.show_text('No music')
            self.game.show_text('; '.join(
                f'{kind.upper()} {reason}' for kind, (_name, reason) in self._music.missing().items()))
        self.kind.setText(jukebox.kind.upper() if plays else '')
        self.left.setText(f'-{minutes(info.left)}' if plays and info.left is not None else '')
        self.bar.setValue(round(jukebox.part * _BAR_STEPS) if plays else 0)
        busy = is_open and (jukebox.active or jukebox.starting)
        self.play_button.setIcon(self._next_icon if busy else self._play_icon)
        self.stop_button.setEnabled(busy)
        self.favourite_button.setEnabled(plays)
        self.favourite_button.setText(_FAVOURITE if jukebox.favourite else _NO_FAVOURITE)
        for button in (self.quieter_button, self.louder_button):
            button.setEnabled(plays and jukebox.kind == KIND_VGM)
        self._show_played(jukebox.before)

    def _show_played(self, titles) -> None:
        lines = [(_FAVOURITE + ' ' if title.favourite else '')
                 + ' - '.join(filter(None, (title.song, title.game))) for title in titles]
        if lines != self._lines:
            self._lines = lines
            self.played.clear()
            self.played.addItems(lines)
            for row, line in enumerate(lines):
                self.played.item(row).setToolTip(line)


def _button(tip: str, slot) -> QToolButton:
    button = QToolButton(toolTip=tip, autoRaise=True)
    button.clicked.connect(lambda _checked=False: slot())
    return button
