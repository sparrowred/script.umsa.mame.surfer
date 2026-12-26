"""The right side of the window: pictures and texts of a set."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QSizePolicy, QTabWidget
from umsa_core.artwork import display_ratio, local_media_path
from umsa_core.dat_parser import split_text_lines
from umsa_core.logging import log

# artwork type → tab, in the order of the tabs
_PICTURES = {'snap': 'Snapshot', 'titles': 'Title', 'covers': 'Cover', 'cabinets': 'Cabinet',
             'flyers': 'Flyer'}
# pictures of a screen: their pixels are not square
_SCREENS = ('snap', 'titles')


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
    """One tab per kind of picture that exists and one with the texts."""

    def __init__(self, jobs, roots: dict, cache) -> None:
        """Build the empty tabs.

        Args:
            jobs: ``JobThread`` that reads the pictures.
            roots: ``SharedSettings.artwork_roots``.
            cache: ``ArchiveCache`` for pictures in archives.
        """

        super().__init__()
        self._jobs, self._roots, self._cache = jobs, roots, cache
        self._set_id = None
        self._found: dict = {}
        self._labels = {}
        for kind, title in _PICTURES.items():
            self._labels[kind] = PictureLabel()
            self.addTab(self._labels[kind], title)
        self._texts = QPlainTextEdit(readOnly=True)
        self.addTab(self._texts, 'Texts')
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
        self._read_picture()

    def show_set(self, info: dict | None, relatives: list, texts: dict) -> None:
        """Show the set ``info``; ``relatives`` lend the pictures it does not have."""

        self._set_id = info['id'] if info else None
        self._found = {}
        for owner in ([info, *relatives] if info else []):
            for art in owner['media']:
                if art['type'] in _PICTURES:
                    self._found.setdefault(art['type'], (art, owner))
        self._texts.setPlainText('\n\n'.join(
            f"=== {label} ===\n" + '\n'.join(split_text_lines(text)).strip()
            for label, text in texts.items()))
        self._filling = True
        for index, kind in enumerate(_PICTURES):
            self._labels[kind].show_picture(QImage(), None)
            self.setTabVisible(index, kind in self._found)
        self.setTabVisible(len(_PICTURES), bool(texts))
        visible = [index for index in range(self.count()) if self.isTabVisible(index)]
        if visible:
            self.setCurrentIndex(self._wanted if self._wanted in visible else visible[0])
        self._filling = False
        self._read_picture()

    def _read_picture(self) -> None:
        """Read the picture of the open tab in the other thread: the archives may lie on a server."""

        index, set_id = self.currentIndex(), self._set_id
        kind = list(_PICTURES)[index] if 0 <= index < len(_PICTURES) else None
        if kind not in self._found:
            return
        art, owner = self._found[kind]
        ratio = display_ratio(owner) if kind in _SCREENS else None

        def show(image) -> None:
            if self._set_id == set_id:
                self._labels[kind].show_picture(image, ratio)

        def failed(error) -> None:
            log(f"UMSA window: no {kind} of {owner['name']!r}: {error}", level='warning')

        self._jobs.run(
            lambda: QImage(local_media_path(art, owner, self._roots, self._cache)), show, failed)
