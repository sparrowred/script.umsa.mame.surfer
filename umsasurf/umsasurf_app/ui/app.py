"""The UI: the tabs with their pages, the music below them and the way to a game and back."""

from __future__ import annotations

import signal
import sqlite3
import sys
import time
from pathlib import Path

from umsa_core.library import open_profile
from umsa_core.logging import set_log
from umsa_core_python import CoreLog, MusicPlayer

from ..commands.start import run_game
from ..errors import UsageError
from ..library.find import open_game
from ..library.settings import read_settings
from ..terminal.interrupt import END_SIGNALS, Interrupt
from ..terminal.output import say
from .jukebox import Jukebox
from .library_page import LibraryPage
from .list_pages import FavouritesPage, HistoryPage, SearchPage
from .page import HelpPage, Page
from .player_page import PlayerPage, minutes
from .rows import ACCENT, DIM, HEAD, HEART, HEART_MARK, NORMAL, NOTE_MARK, TITLE, WARNING, Row, text_row
from .screen import open_screen

DRAW_SECONDS, ANIMATION_SECONDS = 0.1, 0.04
MESSAGE_SECONDS = 5.0
MIN_LINES, MIN_COLUMNS = 10, 40
_TABS = (PlayerPage, SearchPage, FavouritesPage, HistoryPage, LibraryPage)
_COMMON_KEYS = (('tab', 'page'), ('?', 'help'), ('q', 'quit'))
_TYPING_KEYS = (('tab', 'page'), ('F1', 'help'), ('ctrl+c', 'quit'))


class App:
    """What the pages share, and the loop.

    Attributes:
        host: The ``PythonHost`` of the data.
        settings: Its ``SharedSettings``.
        profile: The open ``Profile``, only for the main thread; writes go through :meth:`write`.
        player: The ``MusicPlayer``.
        system: Platform and home folder, for ``EmulationPaths.from_core``.
        live_search: Search while typing.
    """

    def __init__(self, host, settings, profile, player, jukebox, live_search=True) -> None:
        self.host = host
        self.settings = settings
        self.profile = profile
        self.player = player
        self.jukebox = jukebox
        self.live_search = live_search
        self.system = (sys.platform, str(Path.home()))
        self.ended = False
        self._screen = None
        # the pages of every tab, the last one is shown
        self._pages: list[list[Page]] = [[page(self)] for page in _TABS]
        self._tab = 0
        self._message = ''
        self._message_end = 0.0
        self._outside = _no_game

    @property
    def page(self) -> Page:
        return self._pages[self._tab][-1]

    # -- for the pages ----------------------------------------------------

    def message(self, text: str) -> None:
        """Show ``text`` for some seconds; an empty one changes nothing."""

        if text:
            self._message, self._message_end = text, time.monotonic() + MESSAGE_SECONDS

    def write(self, function):
        """Return ``function()``, ``None`` when it could not write; the reason is shown."""

        try:
            return function()
        except (sqlite3.Error, UsageError) as error:
            self.message(f'not saved: {error}')
            return None

    def filter_saved(self, name, selections) -> None:
        """Take new ``selections`` of the saved filter ``name`` over wherever it is used."""

        selections = {category: list(ids) for category, ids in selections.items()}
        if self.jukebox.filter_name == name:
            self.jukebox.set_filter(name, selections)
        for pages in self._pages:
            for page in pages:
                page.filter_saved(name, selections)

    def open(self, page) -> None:
        """Show ``page`` above the one that is shown."""

        self._pages[self._tab].append(page)
        page.shown()

    def back(self) -> None:
        """Close the page that is shown, unless it is the first one of its tab."""

        if len(self._pages[self._tab]) > 1:
            self._pages[self._tab].pop().close()
            self.page.shown()

    def start_game(self, software_id, set_id, emulator, name) -> None:
        """Leave the UI, start the set with ``emulator`` and come back after its end."""

        def choose(profile, settings, _mame_available):
            game = open_game(profile, software_id, set_id, settings.vgm_show_machine_list)
            return game.actset, emulator

        self.jukebox.suspend()
        ended_well = self._outside(lambda: run_game(self.host, choose, Interrupt()))
        self.jukebox.resume()
        if ended_well:
            self.message(f'back from {name}')
        self.page.shown()

    # -- the loop ---------------------------------------------------------

    def run(self, screen, interrupt, log) -> None:
        """Draw and take keys until ``q`` or a signal of ``interrupt``.

        ``log`` is the ``CoreLog`` of the UI; a game has one of its own meanwhile.
        """

        self._outside = lambda function: _outside(screen, log, function)
        self.page.shown()
        while not self.ended and not interrupt.pressed():
            self.tick()
            screen.draw(self.rows(*screen.size()))
            animated = self.page.animated
            key = screen.key(ANIMATION_SECONDS if animated else DRAW_SECONDS)
            # held keys come faster than the drawing
            while key is not None and not self.ended:
                self.key(key)
                key = screen.key(0)

    def close(self) -> None:
        """End all pages; tell what could not be saved."""

        self._message = ''
        for pages in self._pages:
            for page in pages:
                page.close()
        if self._message:
            say(self._message)

    def tick(self) -> None:
        messages = self.jukebox.tick()
        for message in messages:
            self.message(message)
        if messages:
            # a title may have become a favourite
            self.page.shown()
        self.page.tick()

    def key(self, name: str) -> None:
        """Pass the key to the page; what it does not know is for the whole UI."""

        if self.page.key(name):
            return
        if name in ('tab', 'backtab'):
            self._show_tab((self._tab + (1 if name == 'tab' else -1)) % len(self._pages))
        elif name == 'esc':
            self.back()
        elif name == '/':
            self._show_tab(1)
            while len(self._pages[1]) > 1:
                self.back()
            self.page.type()
        elif name == '?' or name == 'f1':
            self.open(HelpPage(self))
        elif name == 'q':
            self.ended = True
        elif name == 'n':
            self.message(self.jukebox.next())
        elif name == 'f':
            self.message(self.jukebox.toggle_favourite())
        elif name in ('+', '-'):
            self.message(self.jukebox.change_volume(name == '+'))

    def _show_tab(self, number) -> None:
        self._tab = number
        self.page.shown()

    # -- drawing ----------------------------------------------------------

    def rows(self, height: int, columns: int) -> list[Row]:
        """Return the rows of the whole window."""

        if height < MIN_LINES or columns < MIN_COLUMNS:
            return [text_row('the window is too small', WARNING)]
        line = text_row('\u2500' * columns, DIM)
        below = [] if isinstance(self.page, PlayerPage) else [self._music_row()]
        room = height - 4 - len(below)
        body = self.page.rows(room, columns)[:room]
        body += [Row()] * (room - len(body))
        return [self._head(), line, *body, line, *below, self._last_row()]

    def _head(self) -> Row:
        parts = [(' umsasurf ', HEAD), ('  ', NORMAL)]
        for number, pages in enumerate(self._pages):
            title = pages[0].title
            parts += [(f'[{title}]', ACCENT) if number == self._tab else (f' {title} ', NORMAL),
                      (' ', NORMAL)]
        return Row(tuple(parts))

    def _music_row(self) -> Row:
        jukebox = self.jukebox
        info = jukebox.info
        if not info.title:
            text = 'looking for a title' if jukebox.starting else 'no music'
            return text_row(f' {NOTE_MARK} {text}', DIM)
        left = '' if info.left is None else f'-{minutes(info.left)} '
        return Row(
            ((f' {HEART_MARK if jukebox.favourite else NOTE_MARK} ',
              HEART if jukebox.favourite else ACCENT),
             (info.song, TITLE), (f'  {info.game}', DIM)), ((left, ACCENT),))

    def _last_row(self) -> Row:
        if self._message and time.monotonic() < self._message_end:
            return text_row(f' {self._message}', WARNING)
        parts: list = []
        common = _TYPING_KEYS if self.page.typing else _COMMON_KEYS
        for key, text in (*self.page.keys(), *common):
            parts += [(' ' if not parts else '  ', NORMAL), (key, ACCENT), (f' {text}', DIM)]
        return Row(tuple(parts))


def _no_game(_function) -> bool:
    return False


def _outside(screen, log, function) -> bool:
    """Run ``function`` in the normal terminal; after a failure wait until its texts are read.

    Returns:
        Whether ``function`` returned the exit code 0.
    """

    handlers = {number: signal.getsignal(number) for number in END_SIGNALS}
    with screen.left():
        try:
            code = function()
        except Exception as error:  # noqa: BLE001 - told like in the command, the UI goes on
            say(f'umsasurf: {error or type(error).__name__}')
            code = 1
        finally:
            set_log(log)
        if code:
            _wait_for_enter()
        for number, handler in handlers.items():
            signal.signal(number, handler)
    return not code


def _wait_for_enter() -> None:
    # the handler of the UI only sets a flag and would not end input()
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        input('Enter goes back to umsasurf ')
    except (EOFError, KeyboardInterrupt):
        say('')


def run_ui(home, live_search: bool) -> int:
    """Run the UI on the data of ``home`` until the user ends it; return the exit code.

    Raises:
        UsageError: The terminal or the settings do not allow it.
        ProfileError: A database cannot be used.
    """

    host = home.host()
    settings = read_settings(host)
    with CoreLog() as log, open_profile(
            host.paths, settings.region_preferences, write_status=True) as profile:
        jukebox = Jukebox(log.warnings)
        with MusicPlayer(host, jukebox.publish, jukebox.notice) as player:
            jukebox.connect(player)
            app = App(host, settings, profile, player, jukebox, live_search)
            try:
                with open_screen() as screen:
                    app.run(screen, Interrupt(END_SIGNALS), log)
            finally:
                app.close()
    return 0
