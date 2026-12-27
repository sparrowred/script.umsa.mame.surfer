"""The right side of the window: pictures and texts of a set, the music of its game."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QSizePolicy, QTabWidget
from umsa_core.artwork import display_ratio, local_media_path
from umsa_core.dat_parser import split_text_lines
from umsa_core.logging import log

from ..library.info import PICTURES, SCREENS, find_pictures
from ..music.tracks import game_music


class PictureLabel(QLabel):
    """A picture that fills the space it gets and keeps its aspect ratio."""

    def __init__(self) -> None:
        super().__init__(alignment=Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._picture = QPixmap()
        self._ratio: float | None = None

    def show_picture(self, image: QImage, ratio: float | None) -> None:
        """Show ``image`` with the aspect ``ratio``, ``None`` for the one of its pixels."""

        self._picture, self._ratio = QPixmap.fromImage(image), ratio
        self._draw()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._draw()

    def _draw(self) -> None:
        if self._picture.isNull():
            self.clear()
            return
        size = self._picture.size()
        if self._ratio:
            size = QSize(round(size.height() * self._ratio), size.height())
        size.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        self.setPixmap(self._picture.scaled(
            size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))


class DetailsPane(QTabWidget):
    """One tab per kind of picture that exists, one with the texts and one with the music.

    Attributes:
        tracks: The ``TrackList`` of the last tab.
    """

    def __init__(self, jobs, roots: dict, cache, tracks) -> None:
        """Build the empty tabs.

        Args:
            jobs: ``JobThread`` that reads the pictures.
            roots: ``SharedSettings.artwork_roots``.
            cache: ``ArchiveCache`` for pictures in archives.
            tracks: The ``TrackList`` for the music.
        """

        super().__init__()
        self._jobs, self._roots, self._cache = jobs, roots, cache
        self._set_id = None
        self._found: dict = {}
        self._labels = {}
        for kind, title in PICTURES.items():
            self._labels[kind] = PictureLabel()
            self.addTab(self._labels[kind], title)
        self._texts = QPlainTextEdit(readOnly=True)
        self.addTab(self._texts, 'Texts')
        self.tracks = tracks
        self.addTab(tracks, 'Music')
        # the tab the user chose; a set without it shows its first one
        self._wanted = 0
        self._filling = False
        self.tabBarClicked.connect(self._want)
        self.currentChanged.connect(self._tab_changed)
        self.show_set(None, [], {})

    def use(self, roots: dict, cache) -> None:
        """Look for the pictures of the next sets in other folders; arguments as at the start."""
        self._roots, self._cache = roots, cache

    def _want(self, index: int) -> None:
        if index >= 0:
            self._wanted = index

    def _tab_changed(self, index: int) -> None:
        # also with the keyboard
        if not self._filling:
            self._want(index)
        self._read_tab()

    def show_set(self, info: dict | None, sets: list, texts: dict, game=None) -> None:
        """Show the set ``info``; the other ``sets`` of its software lend the pictures it does not have.

        Args:
            game: Its ``library.find.Game``, for the music.
        """

        self._set_id = info['id'] if info else None
        self._found = find_pictures(info, sets) if info else {}
        self._texts.setPlainText('\n\n'.join(
            f"=== {label} ===\n" + '\n'.join(split_text_lines(text)).strip()
            for label, text in texts.items()))
        self._filling = True
        for index, kind in enumerate(PICTURES):
            self._labels[kind].show_picture(QImage(), None)
            self.setTabVisible(index, kind in self._found)
        self.setTabVisible(self.indexOf(self._texts), bool(texts))
        self.tracks.show_game(game)
        self.setTabVisible(self.indexOf(self.tracks), game is not None and bool(game_music(game)))
        visible = [index for index in range(self.count()) if self.isTabVisible(index)]
        if visible:
            self.setCurrentIndex(self._wanted if self._wanted in visible else visible[0])
        self._filling = False
        self._read_tab()

    def _read_tab(self) -> None:
        # without a visible tab the last one stays the current one
        if not self.isTabVisible(self.currentIndex()):
            return
        if self.currentWidget() is self.tracks:
            self.tracks.read()
        else:
            self._read_picture()

    def _read_picture(self) -> None:
        """Read the picture of the open tab in the other thread: the archives may lie on a server."""

        index, set_id = self.currentIndex(), self._set_id
        kind = list(PICTURES)[index] if 0 <= index < len(PICTURES) else None
        if kind not in self._found:
            return
        art, owner = self._found[kind]
        ratio = display_ratio(owner) if kind in SCREENS else None

        def show(image) -> None:
            if self._set_id == set_id:
                self._labels[kind].show_picture(image, ratio)

        def failed(error) -> None:
            log(f"UMSA window: no {kind} of {owner['name']!r}: {error}", level='warning')

        self._jobs.run(
            lambda: QImage(local_media_path(art, owner, self._roots, self._cache)), show, failed)
