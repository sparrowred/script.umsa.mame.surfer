"""The music of the window: the player of Core, its state and the menu "Music"."""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup
from umsa_core.library import open_profile
from umsa_core.logging import log
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.playlist import NOTICE_FAVORITE_ADDED, NOTICE_FAVORITE_REMOVED
from umsa_core_python import MusicPlayer

from ..errors import UsageError
from ..library.find import filter_selections
from ..music.jukebox import KINDS, Jukebox
from ..music.now_playing import NOTICES
from . import help_menu

_TICK_MS = 200
_FAVOURITE_TEXTS = (NOTICES[NOTICE_FAVORITE_ADDED], NOTICES[NOTICE_FAVORITE_REMOVED])
# the setting with the player of a format, and what is missing without it
_PLAYERS = {KIND_VGM: ('mame_exe', 'MAME'), KIND_SID: ('sidplay_exe', 'sidplayfp'),
            KIND_SPC: ('spcplay_exe', 'ffplay or mpv')}
_NO_FILTER = 'None'


class Music(QObject):
    """The ``MusicPlayer`` with its ``Jukebox``; the databases are only used between :meth:`open` and :meth:`close`.

    Attributes:
        jukebox: What plays and what is picked next.
        filter_name: Saved filter of the random SIDs and SPCs, ``None`` without one.
    """

    # a message for the user
    told = Signal(str)
    # something to draw may have changed
    changed = Signal()
    # a title became a favourite, or is none any more
    favourites_changed = Signal()

    def __init__(self, parent, host, jobs, warnings) -> None:
        """Build the music without a player.

        Args:
            jobs: ``JobThread`` that reads the saved filters.
            warnings: As for ``Jukebox``.
        """

        super().__init__(parent)
        self._host, self._jobs = host, jobs
        self._player: MusicPlayer | None = None
        self.jukebox = Jukebox(warnings)
        self.filter_name: str | None = None
        self._timer = QTimer(self, interval=_TICK_MS)
        self._timer.timeout.connect(self._tick)

    @property
    def player(self) -> MusicPlayer | None:
        """The open player, ``None`` while the databases are closed."""
        return self._player

    def open(self, profile) -> None:
        """Make the music usable; random music that :meth:`close` ended goes on.

        A player that is open already goes on playing and only looks again
        for its formats.

        Args:
            profile: The open ``Profile``: the numbers in a filter may be
                others in another database.
        """

        if self._player is not None:
            self.jukebox.find_formats()
            self.changed.emit()
            return
        try:
            self._player = MusicPlayer(self._host, self.jukebox.publish, self.jukebox.notice)
        except (OSError, ValueError) as error:
            log(f'UMSA window: no music: {error}', level='error')
            self.told.emit(f'There is no music, the settings cannot be read: {error}')
            return
        if self.filter_name is not None:
            try:
                self.jukebox.set_filter(self.filter_name, filter_selections(profile, self.filter_name))
            except UsageError:
                self.choose_filter(None)
        self.jukebox.connect(self._player)
        self._timer.start()
        self._tick()

    def close(self) -> None:
        """End the music and let go of the databases; waits at most a few seconds."""

        if self._player is None:
            return
        self._timer.stop()
        self.jukebox.disconnect()
        player, self._player = self._player, None
        player.close()
        self.changed.emit()

    def missing(self) -> dict[str, tuple[str, str]]:
        """Return the formats that cannot play: the setting that helps, ``''`` for none, and why."""

        if self._player is None:
            return {}
        reasons = {kind: _PLAYERS[kind] for kind in KINDS if kind not in self.jukebox.available}
        reasons = {kind: (setting, f'needs {name}') for kind, (setting, name) in reasons.items()}
        if KIND_SID in reasons and self._player.settings.sidplay_exe:
            reasons[KIND_SID] = ('', 'needs GameBase64, see the menu "Update"')
        return reasons

    # --- commands -------------------------------------------------------------------------

    def next(self) -> None:
        """Start random music or go on to the next title."""
        self._run(self.jukebox.next)

    def stop(self) -> None:
        self._run(self.jukebox.stop)

    def toggle_favourite(self) -> None:
        self._run(self.jukebox.toggle_favourite)

    def change_volume(self, louder: bool) -> None:
        self._run(lambda: self.jukebox.change_volume(louder))

    def play_track(self, track, gamename: str, album: bool) -> None:
        """Play a ``Track``, with ``album`` on to the last one of its set."""
        self._run(lambda: self.jukebox.play_track(track, gamename, album))

    def suspend(self) -> None:
        """End the music before a game starts; :meth:`resume` goes on with it."""
        self._run(self.jukebox.suspend)

    def resume(self) -> None:
        self._run(self.jukebox.resume)

    def _run(self, command) -> None:
        if self._player is not None:
            self._tell(command())
            self.changed.emit()

    def choose_filter(self, name: str | None) -> None:
        """Pick random SIDs and SPCs only from what the saved filter ``name`` lets pass."""

        self.filter_name = name
        if name is None:
            self.jukebox.set_filter(None, None)
            return

        def read() -> dict:
            with open_profile(self._host.paths) as profile:
                return filter_selections(profile, name)

        def show(selections) -> None:
            if name == self.filter_name:
                self.jukebox.set_filter(name, selections)

        def failed(error) -> None:
            log(f'UMSA window: the filter {name} of the music failed: {error}', level='warning')
            if name == self.filter_name:
                self.choose_filter(None)
                self.told.emit(f'The filter of the music cannot be used: {error}')

        self._jobs.run(read, show, failed)

    # --- what happened --------------------------------------------------------------------

    def _tick(self) -> None:
        for message in self.jukebox.tick():
            self._tell(message)
            if message in _FAVOURITE_TEXTS:
                self.favourites_changed.emit()
        self.changed.emit()

    def _tell(self, message: str | None) -> None:
        if message:
            self.told.emit(message[:1].upper() + message[1:])


class MusicMenu:
    """The entries of ``menu``, the menu "Music"."""

    def __init__(self, menu, music: Music, filter_names, show_settings) -> None:
        """Fill ``menu``.

        Args:
            filter_names: Returns the names of the saved filters.
            show_settings: ``show_settings(name, hint)`` opens the settings at one of them.
        """

        self.menu = menu
        self._music, self._jukebox = music, music.jukebox
        self._filter_names, self._show_settings = filter_names, show_settings
        _add(menu, 'Play, next title', music.next, help_menu.NEXT_TITLE_KEY)
        _add(menu, 'Stop', music.stop, help_menu.STOP_MUSIC_KEY)
        _add(menu, 'Favourite title', music.toggle_favourite, help_menu.FAVOURITE_TITLE_KEY)
        menu.addSeparator()
        self.formats = {}
        for kind in KINDS:
            self.formats[kind] = action = menu.addAction(kind.upper())
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, kind=kind: self._pick(kind))
        menu.addSeparator()
        self.jingles = _add(menu, 'Also very short titles', self._jukebox.toggle_jingles)
        self.favourites = _add(menu, 'Only favourite titles', self._jukebox.toggle_favourites)
        for action in (self.jingles, self.favourites):
            action.setCheckable(True)
        self.filters = menu.addMenu('SIDs and SPCs of a filter')
        menu.addSeparator()
        menu.aboutToShow.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        """Bring marks, reasons and filters up to date."""

        missing = self._music.missing()
        for kind, action in self.formats.items():
            reason = missing.get(kind)
            action.setText(f'{kind.upper()}: {reason[1]}' if reason else kind.upper())
            action.setChecked(self._jukebox.kinds[kind])
        self.jingles.setChecked(self._jukebox.jingles)
        self.favourites.setChecked(self._jukebox.favourites)
        self.filters.clear()
        group = QActionGroup(self.filters)
        for name in (None, *self._filter_names()):
            action = self.filters.addAction(name or _NO_FILTER)
            action.setCheckable(True)
            action.setChecked(name == self._music.filter_name)
            action.triggered.connect(
                lambda _checked=False, name=name: self._music.choose_filter(name))
            group.addAction(action)

    def _pick(self, kind: str) -> None:
        """Pick the format or not; one that cannot play leads to the setting of its player."""

        reason = self._music.missing().get(kind)
        if reason is None:
            # before the first player there is no format
            if kind in self._jukebox.available:
                self._jukebox.toggle_kind(kind)
        elif reason[0]:
            self._show_settings(reason[0], f'{kind.upper()} {reason[1]}: choose the program file.')
        else:
            self._music.told.emit(f'{kind.upper()} {reason[1]}')
        self.refresh()


def _add(menu, text: str, slot, key: str = '') -> QAction:
    action = menu.addAction(text)
    action.triggered.connect(lambda _checked=False: slot())
    if key:
        action.setShortcut(key)
    return action
