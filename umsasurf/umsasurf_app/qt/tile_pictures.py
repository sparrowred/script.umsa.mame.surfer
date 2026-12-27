"""The pictures of the tiles: read in the background, a limited number of them kept."""

from __future__ import annotations

import sqlite3
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from umsa_core.artwork import display_ratio, local_media_path
from umsa_core.library import open_profile
from umsa_core.logging import log

from ..library.find import open_game
from ..library.info import SCREENS, find_tile_picture

# memory for the pictures that were shown
_KEPT_BYTES = 96 * 2**20
# what a title without a picture counts
_EMPTY_BYTES = 256
# until a database that could not be read is tried again
_RETRY_MS = 5000


class TilePictures(QObject):
    """Pictures by title, a pair of software and set id; :meth:`want` says which ones to read.

    Attributes:
        kind: The type of the pictures, a key of ``library.info.TILE_PICTURES``.
    """

    # another picture can be drawn
    ready = Signal()
    # from the reading thread: generation, title, image or ``None``
    _read_one = Signal(int, object, object)

    def __init__(self, host, jobs) -> None:
        """Build the store without a folder, see :meth:`use`.

        Args:
            jobs: ``JobThread`` that reads the pictures and the databases.
        """

        super().__init__()
        self._host, self._jobs = host, jobs
        self._roots: dict = {}
        self._cache = None
        self._settings = None
        self.kind = 'snap'
        self._size = QSize()
        self._pixel_ratio = 1.0
        self._kept: OrderedDict = OrderedDict()
        self._bytes = 0
        # an answer of an earlier generation belongs to other pictures
        self._generation = 0
        # guards what follows, for both threads
        self._lock = threading.Lock()
        self._wanted: list = []
        # read, or on the way to :meth:`_take`
        self._busy: set = set()
        self._running = False
        # what the next picture is read with
        self._task: tuple = ()
        self._read_one.connect(self._take)
        # whoever draws the pictures then wants them again
        self._retry = QTimer(self, singleShot=True, interval=_RETRY_MS)
        self._retry.timeout.connect(self.ready)

    def use(self, settings, cache) -> None:
        """Take the folders and regions of ``settings`` and an ``ArchiveCache``; forgets every picture."""

        self._settings, self._roots, self._cache = settings, settings.artwork_roots(), cache
        self.forget()

    def stop(self) -> None:
        """Read nothing until :meth:`use`; the picture that is being read is the last one."""

        self._settings = None
        self._retry.stop()
        self.forget()

    def show_kind(self, kind: str, size: QSize) -> None:
        """Read pictures of the type ``kind`` that fit into ``size`` from now on."""

        if (kind, size) != (self.kind, self._size):
            self.kind, self._size = kind, size
            self.forget()

    def show_on(self, pixel_ratio: float) -> None:
        """Read pictures for a screen with ``pixel_ratio`` pixels per unit of a size from now on."""

        if pixel_ratio != self._pixel_ratio:
            self._pixel_ratio = pixel_ratio
            self.forget()

    def forget(self) -> None:
        """Forget every picture and read none that is still wanted."""

        self._generation += 1
        with self._lock:
            self._wanted, self._busy = [], set()
            self._task = (self._generation, self.kind, self._size * self._pixel_ratio, self._settings,
                          self._roots, self._cache)
        self._kept.clear()
        self._bytes = 0
        self.ready.emit()

    def get(self, title: tuple) -> tuple[bool, QPixmap | None]:
        """Return ``(whether it was read, picture or None)`` of ``title``."""

        if title not in self._kept:
            return False, None
        self._kept.move_to_end(title)
        return True, self._kept[title]

    def want(self, titles: list) -> None:
        """Read the pictures of ``titles`` that are not known, in this order, and no others any more."""

        with self._lock:
            self._wanted = [title for title in titles
                            if title not in self._kept and title not in self._busy]
            starts = bool(self._wanted) and not self._running and self._settings is not None
            self._running = self._running or starts
        if starts:
            regions = self._settings.region_preferences
            self._jobs.run(lambda: self._work(regions), lambda _nothing: None, self._failed)

    def _work(self, regions) -> None:
        """Read what is wanted until nothing is left; runs in the other thread."""

        with open_profile(self._host.paths, regions) as profile:
            while (wanted := self._next()) is not None:
                title, (generation, *task) = wanted
                try:
                    image = _read(profile, title, *task)
                except sqlite3.Error:
                    # locked for example: nobody knows yet whether there is a picture
                    raise
                except Exception as error:  # noqa: BLE001 - a broken file must not hide the others
                    # thousands may be missing on a server that is away
                    log(f'UMSA window: no picture of {title}: {error!r}', level='debug')
                    image = None
                self._read_one.emit(generation, title, image)

    def _next(self) -> tuple | None:
        """Return the next title and what to read it with; ``None`` ends :meth:`_work`."""

        with self._lock:
            if not self._wanted:
                self._running = False
                return None
            title = self._wanted.pop(0)
            self._busy.add(title)
            return title, self._task

    def _failed(self, error) -> None:
        with self._lock:
            self._wanted, self._busy, self._running = [], set(), False
        log(f'UMSA window: the pictures of the tiles cannot be read: {error!r}', level='warning')
        if self._settings is not None:
            self._retry.start()

    def _take(self, generation: int, title: tuple, image: QImage | None) -> None:
        if generation != self._generation:
            return
        with self._lock:
            self._busy.discard(title)
        if title in self._kept:
            return
        picture = None
        if image is not None and not image.isNull():
            picture = QPixmap.fromImage(image)
            picture.setDevicePixelRatio(self._pixel_ratio)
        self._kept[title] = picture
        self._bytes += _size_of(picture)
        while self._bytes > _KEPT_BYTES:
            _title, dropped = self._kept.popitem(last=False)
            self._bytes -= _size_of(dropped)
        self.ready.emit()


def _size_of(picture: QPixmap | None) -> int:
    return _EMPTY_BYTES if picture is None else picture.width() * picture.height() * 4


def _read(profile, title: tuple, kind: str, box: QSize, settings, roots: dict, cache) -> QImage | None:
    """Return the picture that the details show for ``title``, as large as ``box`` allows."""

    game = open_game(profile, *title, settings.vgm_show_machine_list)
    found = find_tile_picture(
        game.actset, [info for machine in game.visible for info in machine], kind)
    if found is None:
        return None
    art, owner = found
    reader = QImageReader(local_media_path(art, owner, roots, cache))
    reader.setDecideFormatFromContent(True)
    size, ratio = reader.size(), display_ratio(owner) if kind in SCREENS else None
    if size.isValid():
        if ratio:
            size = QSize(max(1, round(size.height() * ratio)), size.height())
        # a large scan is decoded in this size already
        reader.setScaledSize(size.scaled(box, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()
