"""The right side of the window: the pictures of a set and the music of its game, below them its info texts."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from umsa_core.artwork import display_ratio, local_media_path
from umsa_core.dat_parser import split_text_lines
from umsa_core.logging import log

from ..library.info import PICTURES, SCREENS, TEXT_TITLES, find_pictures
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


class PicturePane(QTabWidget):
    """One tab per kind of picture that exists and one with the music; without them one that says so.

    Attributes:
        tracks: The ``TrackList`` of the tab "Music".
    """

    def __init__(self, jobs, roots: dict, cache, tracks) -> None:
        """Build the empty tabs, arguments as for :class:`DetailsPane`."""

        super().__init__()
        self._jobs, self._roots, self._cache = jobs, roots, cache
        self._set_id = None
        self._found: dict = {}
        self._labels = {}
        for kind, title in PICTURES.items():
            self._labels[kind] = PictureLabel()
            self.addTab(self._labels[kind], title)
        self.tracks = tracks
        self.addTab(tracks, 'Music')
        # keeps the place of the pane while the user goes through the list
        self._nothing = QLabel('No pictures', alignment=Qt.AlignmentFlag.AlignCenter, enabled=False)
        self.addTab(self._nothing, 'Pictures')
        # the tab the user chose; a set without it shows its first one
        self._wanted = 0
        self._filling = False
        self.tabBarClicked.connect(self._want)
        self.currentChanged.connect(self._tab_changed)
        self.show_set(None, [])

    def use(self, roots: dict, cache) -> None:
        """Look for the pictures of the next sets in other folders; arguments as at the start."""
        self._roots, self._cache = roots, cache

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # not when only the window comes back
        if not event.spontaneous():
            self._read_tab()

    def _want(self, index: int) -> None:
        if index >= 0 and self.widget(index) is not self._nothing:
            self._wanted = index

    def _tab_changed(self, index: int) -> None:
        # also with the keyboard
        if not self._filling:
            self._want(index)
        self._read_tab()

    def show_set(self, info: dict | None, sets: list, game=None) -> None:
        """Show the set ``info``, arguments as for :meth:`DetailsPane.show_set`."""

        self._set_id = info['id'] if info else None
        self._found = find_pictures(info, sets) if info else {}
        self._filling = True
        for index, kind in enumerate(PICTURES):
            self._labels[kind].show_picture(QImage(), None)
            self.setTabVisible(index, kind in self._found)
        self.tracks.show_game(game)
        has_music = game is not None and bool(game_music(game))
        self.setTabVisible(self.indexOf(self.tracks), has_music)
        self.setTabVisible(self.indexOf(self._nothing), not self._found and not has_music)
        visible = [index for index in range(self.count()) if self.isTabVisible(index)]
        self.setCurrentIndex(self._wanted if self._wanted in visible else visible[0])
        self._filling = False
        self._read_tab()

    def _read_tab(self) -> None:
        """Read what the open tab shows; a hidden pane reads it when it is shown."""

        if not self.isVisible():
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


class InfoPane(QWidget):
    """The info texts of a set, one at a time.

    Attributes:
        sections: The box that chooses the text; disabled without one.
        text: The field with the chosen text.
    """

    def __init__(self) -> None:
        super().__init__()
        self.sections = QComboBox(toolTip='Info about the game')
        # a long name does not widen the pane
        self.sections.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        # nobody scrolls to reach the last ones
        self.sections.setMaxVisibleItems(20)
        self.text = QPlainTextEdit(readOnly=True, placeholderText='No info')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.addWidget(self.sections)
        layout.addWidget(self.text)
        # the section the user chose; a set without it shows its first one
        self._wanted = ''
        self.sections.activated.connect(self._want)
        self.sections.currentIndexChanged.connect(lambda _index: self._show_text())
        self.show_texts({})

    def show_texts(self, texts: dict) -> None:
        """Offer ``texts`` by label, in their order (``shown_texts``)."""

        self.sections.blockSignals(True)
        self.sections.clear()
        for label, text in texts.items():
            self.sections.addItem(TEXT_TITLES.get(label, label), (label, text))
        labels = list(texts)
        if labels:
            self.sections.setCurrentIndex(labels.index(self._wanted) if self._wanted in labels else 0)
        self.sections.blockSignals(False)
        self.sections.setEnabled(bool(labels))
        self._show_text()

    def _want(self, index: int) -> None:
        self._wanted = self.sections.itemData(index)[0]

    def _show_text(self) -> None:
        _label, text = self.sections.currentData() or ('', '')
        self.text.setPlainText('\n'.join(split_text_lines(text)).strip())


class DetailsPane(QSplitter):
    """The pictures and the music of a set above its info texts.

    Attributes:
        pictures: The ``PicturePane``.
        info: The ``InfoPane``.
    """

    def __init__(self, jobs, roots: dict, cache, tracks) -> None:
        """Build the empty panes.

        Args:
            jobs: ``JobThread`` that reads the pictures.
            roots: ``SharedSettings.artwork_roots``.
            cache: ``ArchiveCache`` for pictures in archives.
            tracks: The ``TrackList`` for the music.
        """

        super().__init__(Qt.Orientation.Vertical, childrenCollapsible=False)
        self.pictures = PicturePane(jobs, roots, cache, tracks)
        self.info = InfoPane()
        self.addWidget(self.pictures)
        self.addWidget(self.info)
        self.setSizes([420, 380])

    def show_set(self, info: dict | None, sets: list, texts: dict, game=None) -> None:
        """Show the set ``info``; the other ``sets`` of its software lend the pictures it does not have.

        Args:
            texts: Its info texts by label (``shown_texts``).
            game: Its ``library.find.Game``, for the music.
        """

        self.pictures.show_set(info, sets, game)
        self.info.show_texts(texts)
