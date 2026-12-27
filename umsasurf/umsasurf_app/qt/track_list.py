"""The tab "Music" of the details: the tracks of a game."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QMenu, QTreeWidget, QTreeWidgetItem
from umsa_core.library import open_profile
from umsa_core.logging import log

from ..music.tracks import GameTracks, track_lines

_TRACK_ROLE = Qt.ItemDataRole.UserRole
_HEART = '\u2665 '


class TrackList(QTreeWidget):
    """The music sets of a game with their tracks, read when they are looked at."""

    # the ``Track`` and whether the ones after it follow
    play = Signal(object, bool)

    def __init__(self, host, music, jobs) -> None:
        """Build an empty list.

        Args:
            music: The ``Music`` whose player reads the files.
            jobs: ``JobThread`` for it: a track may lie in an archive on a server.
        """

        super().__init__(headerHidden=True, rootIsDecorated=False, uniformRowHeights=True)
        self._host, self._music, self._jobs = host, music, jobs
        self._game = None
        self._read = False
        self._tracks: GameTracks | None = None
        self.itemActivated.connect(lambda item, _column: self._play(item, album=False))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)

    @property
    def gamename(self) -> str:
        """Title of the game whose tracks are shown."""
        return self._game.actset['gamename'] if self._game is not None else ''

    def show_game(self, game) -> None:
        """Take another ``Game``, ``None`` for none; its tracks are read by :meth:`read`."""

        if game is self._game:
            return
        self._game, self._read, self._tracks = game, False, None
        self.clear()

    def read_again(self) -> None:
        """Read the favourites again, if the tracks are shown already."""

        if self._read:
            self._read = False
            self.read()

    def read(self) -> None:
        """Read the tracks in the background, once for every game."""

        game, player = self._game, self._music.player
        if self._read or game is None or player is None:
            return
        self._read = True
        if self._tracks is None:
            self._note('Reading the tracks …')

        def work() -> tuple:
            with open_profile(self._host.paths) as profile:
                tracks = GameTracks(profile, player, game)
                return tracks, [track_lines(loaded, profile.status) for loaded in tracks.loaded]

        def show(result) -> None:
            if game is self._game:
                self._fill(*result)

        def failed(error) -> None:
            log(f'UMSA window: the tracks of {self.gamename} cannot be read: {error!r}', level='warning')
            if game is self._game:
                self._read = False
                self._note(f'The tracks cannot be read: {error}')

        self._jobs.run(work, show, failed)

    def _note(self, text: str) -> None:
        self.clear()
        self._heading(text)

    def _heading(self, text: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([text])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setToolTip(0, text)
        self.addTopLevelItem(item)
        return item

    def _fill(self, tracks: GameTracks, lines: list) -> None:
        """Show the ``lines`` (``track_lines``) of every loaded set; the chosen track stays."""

        chosen = self.currentItem()
        chosen = chosen.data(0, _TRACK_ROLE) if chosen is not None else None
        self._tracks = tracks
        self.clear()
        number = 0
        for loaded, texts in zip(tracks.loaded, lines):
            heading = self._heading(f'{loaded.title} ({loaded.kind.upper()})')
            for favourite, text in texts:
                number += 1
                item = QTreeWidgetItem([f"{_HEART if favourite else ''}{text}"])
                item.setToolTip(0, text)
                item.setData(0, _TRACK_ROLE, number)
                heading.addChild(item)
                if number == chosen:
                    self.setCurrentItem(item)
        missing = self._music.missing()
        for kind in tracks.missing:
            self._heading(f"{kind.upper()} {missing.get(kind, ('', 'cannot play'))[1]}")
        for title, reason in tracks.failed:
            self._heading(f'{title}: {reason}')
        self.expandAll()

    def _play(self, item, album: bool) -> None:
        number = item.data(0, _TRACK_ROLE)
        if number is not None and self._tracks is not None:
            self.play.emit(self._tracks.track(number), album)

    def _show_menu(self, point) -> None:
        item = self.itemAt(point)
        if item is not None and item.data(0, _TRACK_ROLE) is not None:
            self.track_menu(item).popup(self.viewport().mapToGlobal(point))

    def track_menu(self, item) -> QMenu:
        """Return the menu of a track."""

        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction('Play').triggered.connect(lambda _checked=False: self._play(item, album=False))
        menu.addAction('Play on from here').triggered.connect(
            lambda _checked=False: self._play(item, album=True))
        return menu
