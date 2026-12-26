"""What every page of the UI has, and the small ones: help, a text, a choice, an input."""

from __future__ import annotations

import sys

from .lists import Item, ListView
from .rows import ACCENT, NORMAL, TITLE, Row, text_row, wrap

_HELP = (
    ('Everywhere', (
        ('Tab, Shift+Tab', 'next and previous page'), ('/', 'search'), ('Esc', 'back'),
        ('n', 'next title, or start random music'), ('f', 'the title is a favourite, or no longer'),
        ('+ -', 'volume of a VGM (MAME 0.278 or later)'), ('?, F1', 'this help'),
        ('q, Ctrl+C', 'end'))),
    ('Player', (
        ('Space', 'start, next title'), ('s', 'stop'), ('1 2 3', 'formats'), ('j', 'very short titles'),
        ('o', 'only favourite titles'), ('l', 'only SIDs and SPCs of a saved filter'))),
    ('Lists', (
        ('arrows, PgUp, PgDn', 'move; left and right: next part of a game'),
        ('Enter', 'open a game, start it, play a track, read a text'), ('a', 'play on from a track'),
        ('r', 'another order'), ('F2', 'search while typing on or off'),
        ('F3', 'search in a saved filter'))),
    ('Game', (
        ('f', 'on an emulator or a set: the game is a favourite, or no longer'),
        ('d', 'the game starts with this emulator from now on'))),
    ('Library', (
        ('Enter', 'edit a filter, open a category, switch an entry'), ('c', 'copy a filter'),
        ('a u i', 'entries: select all, none, the others'),
        ('left, right', 'entries: previous and next group'))),
)


class Page:
    """One screen between the tabs and the line of the keys; knows nothing of the terminal.

    ``app`` is the ``App``: its ``jukebox``, ``profile`` and ``settings``, and
    ``message``, ``open``, ``back`` for what a page wants of it.
    """

    title = ''

    def __init__(self, app) -> None:
        self.app = app

    def shown(self) -> None:
        """Called whenever the page appears: read what may have changed."""

    def tick(self) -> None:
        """Called before every drawing."""

    @property
    def animated(self) -> bool:
        """Whether something moves that needs more than ten pictures a second."""

        return False

    @property
    def typing(self) -> bool:
        """Whether letters are text here, not keys."""

        return False

    def rows(self, height: int, columns: int) -> list[Row]:
        """Return at most ``height`` rows for a window of ``columns``."""

        raise NotImplementedError

    def key(self, name: str) -> bool:
        """Take the key ``name`` (``Screen.key``); return whether it means something here."""

        raise NotImplementedError

    def keys(self) -> tuple:
        """Return ``(key, text)`` for the line of the keys."""

        return ()

    def filter_saved(self, name: str, selections: dict) -> None:
        """Called on every page when the saved filter ``name`` has new ``selections``."""

    def close(self) -> None:
        """Called once, when the page is left or the UI ends."""


class ScrollPage(Page):
    """Text that the arrow keys move."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self._top = 0
        self._height = 1

    def _lines(self, columns: int) -> list[Row]:
        """Return the whole text for a window of ``columns``."""

        raise NotImplementedError

    def rows(self, height, columns):
        lines = self._lines(columns)
        self._height = height
        self._top = max(0, min(self._top, len(lines) - height))
        return lines[self._top:self._top + height]

    def key(self, name):
        page = max(self._height - 1, 1)
        steps = {'up': -1, 'down': 1, 'pageup': -page, 'pagedown': page, ' ': page,
                 'home': -self._top, 'end': sys.maxsize}
        if name not in steps:
            return False
        self._top += steps[name]
        return True

    def keys(self):
        return (('up down', 'move'), ('esc', 'back'))


class HelpPage(ScrollPage):
    """All keys."""

    title = 'Help'

    def __init__(self, app) -> None:
        super().__init__(app)
        self._text: list[Row] = []
        for heading, keys in _HELP:
            self._text.append(text_row(f' {heading}', TITLE))
            self._text += [Row(((f'   {key:20}', ACCENT), (text, NORMAL))) for key, text in keys]

    def _lines(self, _columns):
        return self._text

    def key(self, name):
        if name in ('enter', '?', 'f1'):
            self.app.back()
            return True
        return super().key(name)


class TextPage(ScrollPage):
    """A long text below its title."""

    def __init__(self, app, title: str, text: str) -> None:
        super().__init__(app)
        self.title = title
        self._text = text
        self._wrapped: tuple = (0, [])

    def _lines(self, columns):
        if self._wrapped[0] != columns:
            self._wrapped = (columns, [
                text_row(f'  {line}') for line in wrap(self._text, max(columns - 4, 1))])
        return self._wrapped[1]

    def rows(self, height, columns):
        return [text_row(f' {self.title}', TITLE), Row(), *super().rows(height - 2, columns)]


class InputPage(Page):
    """A line to type in; ``done(text)`` gets what Enter takes."""

    def __init__(self, app, title: str, done) -> None:
        super().__init__(app)
        self.title = title
        self._done = done
        self._text = ''

    @property
    def typing(self):
        return True

    def rows(self, height, columns):
        return [text_row(f' {self.title}', TITLE), Row(),
                Row((('  ', NORMAL), (self._text, ACCENT), ('_', ACCENT)))]

    def key(self, name):
        if len(name) == 1:
            self._text += name
        elif name == 'backspace':
            self._text = self._text[:-1]
        elif name == 'clear':
            self._text = ''
        elif name == 'enter':
            if self._text.strip():
                self.app.back()
                self._done(self._text.strip())
        else:
            return False
        return True

    def keys(self):
        return (('enter', 'save'), ('esc', 'back'))


class ChoicePage(Page):
    """A question with a list of answers; ``chosen(value)`` gets the one that Enter takes."""

    def __init__(self, app, title, choices, chosen, value=None) -> None:
        """``choices`` are ``(text, value)``, ``value`` is the selected one."""

        super().__init__(app)
        self.title = title
        self._chosen = chosen
        self._list = ListView()
        self._list.fill([Item(text_row(f'   {text}'), entry) for text, entry in choices], value)

    def rows(self, height, columns):
        return [text_row(f' {self.title}', TITLE), Row(), *self._list.rows(height - 2)]

    def key(self, name):
        if name == 'enter':
            self.app.back()
            self._chosen(self._list.value)
            return True
        return self._list.key(name)

    def keys(self):
        return (('enter', 'choose'), ('esc', 'back'))


def choose_filter(app, name, chosen) -> None:
    """Ask for a saved filter; ``chosen(name, selections)`` gets it, ``(None, None)`` for none."""

    history = app.profile.history

    def answer(value):
        if value:
            chosen(value, history.load_filter_selections(value))
        else:
            chosen(None, None)

    app.open(ChoicePage(
        app, 'Saved filter', [('none', ''), *((entry, entry) for entry in history.list_filter_names())],
        answer, name or ''))
