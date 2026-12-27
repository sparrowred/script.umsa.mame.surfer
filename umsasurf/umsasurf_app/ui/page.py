"""What every page of the UI has, and the small ones: help, a text, a choice, an input."""

from __future__ import annotations

import sys

from .lists import Item, ListView
from .rows import ACCENT, NORMAL, TITLE, Row, tail, text_row, wrap

_HELP = (
    ('Everywhere', (
        ('Tab, Shift+Tab', 'next and previous page'), ('/', 'search'), ('Esc', 'back'),
        ('n', 'next title, or start random music'), ('f', 'the title is a favourite, or no longer'),
        ('+ -', 'volume of a VGM (MAME 0.278 or later)'), ('?, F1', 'this help'),
        ('q, Ctrl+C', 'end'))),
    ('Player', (
        ('Space', 'start, next title'), ('s', 'stop'), ('1 2 3', 'formats'), ('j', 'very short titles'),
        ('o', 'only favourite titles'), ('l', 'only SIDs and SPCs of a saved filter'))),
    ('Browse', (
        ('Enter', 'the list of a folder'), ('right, left', 'open and close a folder'),
        ('v', 'the sets instead of the games, and back'), ('/', 'only titles with this text'),
        ('r', 'another order'), ('left, right', 'lists: next letter, year or company'),
        ('F3', 'only what a saved filter lets pass'))),
    ('Lists', (
        ('arrows, PgUp, PgDn', 'move; left and right: next part of a game'),
        ('Enter', 'open a game, start it, play a track, read a text'), ('a', 'play on from a track'),
        ('r', 'another order'), ('F2', 'search while typing on or off'),
        ('F3', 'search in a saved filter'))),
    ('Game', (
        ('f', 'on an emulator or a set: the game is a favourite, or no longer'),
        ('d', 'the game starts with this emulator from now on'))),
    ('Emulators', (
        ('Enter', 'add an emulator or change one'), ('d', 'default of this set'),
        ('l', 'default of the whole software list or driver'), ('x', 'remove an emulator'))),
    ('Library', (
        ('Enter', 'edit a filter, open a category, switch an entry'),
        ('c r x', 'copy, rename, delete a filter; "default" is reset, not deleted'),
        ('/', 'only entries with this text'),
        ('a u i', 'entries: select all, none, the others, of those that are shown'),
        ('left, right', 'entries: previous and next group'),
        ('Tab', 'in the line of a path: complete it'))),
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

    def filter_changed(self, name: str, now: str | None, selections: dict | None) -> None:
        """Called on every page when a saved filter was changed.

        Args:
            now: Its name from now on, ``None`` after it was deleted.
            selections: What it selects from now on, ``None`` after it was deleted.
        """

    def state(self) -> dict[str, str]:
        """Return what the page remembers for the next start (``UiState``)."""

        return {}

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

    def __init__(self, app, title: str, done, text: str = '') -> None:
        """``text`` stands in the line at the start."""

        super().__init__(app)
        self.title = title
        self._done = done
        self._text = text

    @property
    def typing(self):
        return True

    def rows(self, height, columns):
        return [text_row(f' {self.title}', TITLE), Row(),
                Row((('  ', NORMAL), (tail(self._text, columns - 3), ACCENT), ('_', ACCENT)))]

    def key(self, name):
        if len(name) == 1:
            self._text += name
        elif name == 'backspace':
            self._text = self._text[:-1]
        elif name == 'clear':
            self._text = ''
        elif name == 'enter':
            if self._text.strip():
                self._finish()
        else:
            return False
        return True

    def _finish(self) -> None:
        self.app.back()
        self._done(self._text.strip())

    def keys(self):
        return (('enter', 'save'), ('esc', 'back'))


class TextLine:
    """The text that narrows a list; the page starts it with the key ``/``."""

    def __init__(self) -> None:
        self.text = ''
        self.typing = False

    def row(self, columns: int) -> Row:
        """Return the line above the list, an empty one without a text."""

        if not (self.typing or self.text):
            return Row()
        return Row((('  Text: ', TITLE),
                    (tail(self.text, columns - len('  Text: _')), ACCENT if self.typing else NORMAL),
                    ('_' if self.typing else '', ACCENT)))

    def key(self, name: str) -> bool:
        """Take a key while a text is typed; return whether it means something here."""

        if len(name) == 1:
            self.text += name
        elif name == 'backspace':
            self.text = self.text[:-1]
        elif name == 'clear':
            self.text = ''
        elif name == 'esc':
            self.text, self.typing = '', False
        elif name in ('enter', 'down', 'pagedown'):
            self.typing = False
        else:
            return False
        return True


class ChoicePage(Page):
    """A question with a list of answers; ``chosen(value)`` gets the one that Enter takes."""

    def __init__(self, app, title, choices, chosen, value=None, refused=None) -> None:
        """Ask ``title``.

        Args:
            choices: ``(text, value)`` of every answer.
            value: The selected one.
            refused: Called when the page is left without an answer.
        """

        super().__init__(app)
        self.title = title
        self._chosen = chosen
        self._refused = refused
        self._list = ListView()
        self._list.fill([Item(text_row(f'   {text}'), entry) for text, entry in choices], value)

    def rows(self, height, columns):
        head = [text_row(f' {line}', TITLE) for line in wrap(self.title, max(columns - 2, 1))]
        return [*head, Row(), *self._list.rows(max(height - len(head) - 1, 1))][:height]

    def key(self, name):
        if name == 'enter':
            self.app.back()
            self._chosen(self._list.value)
            return True
        if name == 'esc' and self._refused is not None:
            self.app.back()
            self._refused()
            return True
        return self._list.key(name)

    def keys(self):
        return (('enter', 'choose'), ('esc', 'back'))


def saved_filter(history, name: str | None) -> tuple[str | None, dict | None]:
    """Return name and selections of the saved filter ``name``, ``(None, None)`` when it is not there."""

    if not name or name not in history.list_filter_names():
        return None, None
    return name, history.load_filter_selections(name)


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
