"""What every page of the UI has, and the two small ones: help and a choice."""

from __future__ import annotations

from .lists import Item, ListView
from .rows import ACCENT, NORMAL, TITLE, Row, text_row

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
        ('Enter', 'open a game, start it, play a track'), ('a', 'play on from a track'),
        ('r', 'another order'), ('F2', 'search while typing on or off'),
        ('F3', 'search in a saved filter'))),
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

    def close(self) -> None:
        """Called once at the end of the UI."""


class HelpPage(Page):
    """All keys; up and down move the text in a low window."""

    title = 'Help'

    def __init__(self, app) -> None:
        super().__init__(app)
        self._top = 0
        self._lines: list[Row] = []
        for heading, keys in _HELP:
            self._lines.append(text_row(f' {heading}', TITLE))
            self._lines += [Row(((f'   {key:20}', ACCENT), (text, NORMAL))) for key, text in keys]

    def rows(self, height, columns):
        self._top = max(0, min(self._top, len(self._lines) - height))
        return self._lines[self._top:self._top + height]

    def key(self, name):
        if name in ('enter', '?', 'f1'):
            self.app.back()
        elif name in ('up', 'down'):
            self._top += 1 if name == 'down' else -1
        elif name in ('pageup', 'pagedown'):
            self._top += 10 if name == 'pagedown' else -10
        else:
            return False
        return True

    def keys(self):
        return (('up down', 'move'), ('esc', 'back'))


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
