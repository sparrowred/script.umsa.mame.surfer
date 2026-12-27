"""The pages with lists of games: search, favourites, history."""

from __future__ import annotations

import time
from dataclasses import dataclass

from umsa_core.software_details import FAVORITE_DEFAULT, FAVORITE_ORDERS

from ..library.search import LIVE_LETTERS
from ..library.search_worker import SearchWorker
from .game_page import GamePage
from .lists import Item, ListView
from .page import Page, choose_filter, saved_filter
from .rows import (
    ACCENT,
    DIM,
    NORMAL,
    TITLE,
    WARNING,
    Row,
    column,
    scanner,
    tail,
    text_row,
    text_width,
)

# a shorter wait needs no animation
PATIENCE_SECONDS = 0.1
_SCANNER_COLUMNS = 16
_SCANNER_STEPS = 24
_YEAR_COLUMNS = 6
_COMPANY_COLUMNS = 24
# below this width a list shows no companies
_WIDE = 70

# the orders of Core with their texts, the first one is used at the start
_HISTORY_ORDERS = {'last_played': 'last played', 'time_played': 'time', 'play_count': 'count'}
_ORDER_TEXTS = {'swl': 'software list', 'last_played': 'last played'}
_FAVOURITE_ORDERS = {order: _ORDER_TEXTS.get(order, order)
                     for order in dict.fromkeys((FAVORITE_DEFAULT, *FAVORITE_ORDERS))}


@dataclass(frozen=True)
class GameEntry:
    """A game of a list; ``set_id`` is the set its page opens with, ``None`` for the usual one."""

    software_id: int
    set_id: int | None = None


def _games(count: int) -> str:
    return f'{count} game' if count == 1 else f'{count} games'


def _game_row(name, year, company, columns) -> Row:
    right = f'{column(str(year or ""), _YEAR_COLUMNS)}'
    if columns >= _WIDE:
        right += column(company or '', _COMPANY_COLUMNS)
    return text_row(f'  {name}', right=right)


class GamesPage(Page):
    """A list of games that can be ordered."""

    orders: dict

    def __init__(self, app) -> None:
        super().__init__(app)
        self._list = ListView()
        self._order = next(iter(self.orders))
        self._rows: list = []
        self._columns = 0

    def _load(self) -> list[tuple]:
        """Return ``(GameEntry, name, year, company)`` of every game."""

        raise NotImplementedError

    def shown(self):
        self._rows = self._load()
        self._fill(self._columns, self._list.value)

    def _fill(self, columns, value=None) -> None:
        self._columns = columns
        self._list.fill([Item(self._row(row, columns), row[0]) for row in self._rows], value)

    @staticmethod
    def _row(row, columns) -> Row:
        _entry, name, year, company = row
        return _game_row(name, year, company, columns)

    def rows(self, height, columns):
        if columns != self._columns:
            self._fill(columns, self._list.value)
        head = Row((('  Order: ', NORMAL), (self.orders[self._order], ACCENT)),
                   ((f'{_games(len(self._rows))}  ', DIM),))
        if not self._rows:
            return [head, Row(), text_row(f'  no {self.title.lower()} yet', DIM)][:height]
        return [head, Row(), *self._list.rows(height - 2)]

    def key(self, name):
        if name == 'enter':
            if self._list.value is not None:
                self.app.open(GamePage(self.app, self._list.value.software_id,
                                       self._list.value.set_id))
        elif name == 'r':
            names = list(self.orders)
            self._order = names[(names.index(self._order) + 1) % len(names)]
            self._rows = self._load()
            self._fill(self._columns)
        else:
            return self._list.key(name)
        return True

    def keys(self):
        return (('enter', 'open'), ('r', 'order'))


class FavouritesPage(GamesPage):
    """The favourite games."""

    title = 'Favourites'
    orders = _FAVOURITE_ORDERS

    def _load(self):
        return [(GameEntry(row['id'], row['set_id']), f"{row['name']}  [{row['swl']}]", row['year'],
                 row['company']) for row in self.app.profile.software.get_favorites(self._order)]


class HistoryPage(GamesPage):
    """The games that were played; how long, how often and when stands on the right."""

    title = 'History'
    orders = _HISTORY_ORDERS

    def _load(self):
        found, _position = self.app.profile.software.get_last_played(self._order)
        return [(GameEntry(row['id']), row['name'], row['year'], row['company']) for row in found]

    @staticmethod
    def _row(row, columns):
        _entry, name, first, others = row
        return Row(((f'  {column(first, 8)}', ACCENT), (name, NORMAL)), ((f'{others}  ', DIM),))


class SearchPage(Page):
    """A line to type in and the games found; the search runs in a :class:`SearchWorker`."""

    title = 'Search'

    def __init__(self, app) -> None:
        super().__init__(app)
        self._text = app.state.text('search_text')
        self._typing = True
        self._worker: SearchWorker | None = None
        # the text of the running or the last search, and whether Enter asked for it
        self._searched = ''
        self._entered = False
        self._answer = None
        self._filter_name, self._selections = saved_filter(
            app.profile.history, app.state.text('search_filter'))
        self._list = ListView()
        self._columns = 0
        if self._text.strip():
            self._search(self._text.strip())

    @property
    def typing(self):
        return self._typing

    def type(self) -> None:
        """Go to the line to type in."""

        self._typing = True

    def close(self):
        if self._worker is not None:
            self._worker.close()

    @property
    def animated(self):
        return self._worker is not None and self._worker.seconds > 0

    def tick(self):
        answer = self._worker.answer() if self._worker is not None else None
        if answer is None:
            return
        self._answer = answer
        self._fill(self._columns)
        if answer.error:
            self.app.message(f'the search failed: {answer.error}')
        elif self._entered and answer.found.rows:
            self._typing = False
        self._entered = False

    def _fill(self, columns, value=None) -> None:
        self._columns = columns
        rows = self._answer.found.rows if self._answer is not None else []
        self._list.fill([Item(
            _game_row(row['set_name'], row['year'], row['company'], columns),
            GameEntry(row['id'], row['set_id'])) for row in rows], value)

    def rows(self, height, columns):
        if columns != self._columns:
            self._fill(columns, self._list.value)
        return [self._input_row(columns), Row(), *self._list.rows(height - 2)][:height]

    def _input_row(self, columns) -> Row:
        right = self._status()
        room = columns - sum(text_width(text) for text, _style in right) - len('  Search: _ ')
        return Row((('  Search: ', TITLE), (tail(self._text, room), ACCENT if self._typing else NORMAL),
                    ('_' if self._typing else '', ACCENT)), right)

    def _status(self) -> tuple:
        """Return the right side: filter, number of games or the animation of a wait."""

        parts = ((f'filter: {self._filter_name}  ', ACCENT),) if self._filter_name else ()
        if self._worker is not None and self._worker.seconds > PATIENCE_SECONDS:
            step = int(time.monotonic() * _SCANNER_STEPS)
            return (*parts, *scanner(_SCANNER_COLUMNS, step), ('  ', NORMAL))
        if self._answer is None or self._answer.text != self._searched:
            return parts
        found = self._answer.found
        if found.fuzzy:
            return (*parts, ('similar names  ', WARNING))
        if found.hidden:
            return (*parts, (f'{found.hidden} hidden by the filter  ', WARNING))
        shown = f'{len(found.rows)} of ' if found.count > len(found.rows) else ''
        return (*parts, (f'{shown}{_games(found.count)}  ', DIM))

    def key(self, name):
        if name == 'f2':
            self.app.live_search = not self.app.live_search
            self.app.message(f"search while typing: {'on' if self.app.live_search else 'off'}")
        elif name == 'f3':
            choose_filter(self.app, self._filter_name, self._set_filter)
        elif self._typing:
            return self._typed(name)
        elif name == 'enter':
            if self._list.value is not None:
                self.app.open(GamePage(self.app, self._list.value.software_id,
                                       self._list.value.set_id))
        elif name == 'up' and self._list.at_top:
            self._typing = True
        else:
            return self._list.key(name)
        return True

    def _typed(self, name) -> bool:
        """Take a key of the line to type in."""

        if len(name) == 1:
            self._text += name
        elif name == 'backspace':
            self._text = self._text[:-1]
        elif name == 'clear':
            self._text = ''
        elif name == 'enter':
            self._submit()
            return True
        elif name in ('down', 'pagedown', 'esc'):
            self._typing = False
            return True
        else:
            return False
        self._changed()
        return True

    def _changed(self) -> None:
        text = self._text.strip()
        if text == self._searched:
            return
        if self.app.live_search and len(text) >= LIVE_LETTERS:
            self._search(text)
        elif not text:
            self._forget()

    def _submit(self) -> None:
        """Enter: go to the games of the text, search them first when they are not there."""

        text = self._text.strip()
        if not text:
            return
        if (self._answer is not None and self._answer.text == text == self._searched
                and not self._answer.error):
            self._typing = not self._answer.found.rows
            return
        self._entered = True
        if text != self._searched or not self.animated:
            self._search(text)

    def _search(self, text) -> None:
        if self._worker is None:
            self._worker = SearchWorker(self.app.host.paths)
        self._searched = text
        self._worker.search(text, self._selections)

    def _forget(self) -> None:
        self._searched, self._answer, self._entered = '', None, False
        if self._worker is not None:
            self._worker.cancel()
        self._list.fill([])

    def filter_changed(self, name, now, selections):
        if name == self._filter_name:
            self._set_filter(now, selections)

    def _set_filter(self, name, selections) -> None:
        self._filter_name, self._selections = name, selections
        if self._searched:
            self._search(self._searched)

    def state(self):
        return {'search_filter': self._filter_name or '', 'search_text': self._text}

    def keys(self):
        live = f"live:{'on' if self.app.live_search else 'off'}"
        if self._typing:
            return (('enter', 'search'), ('down', 'list'), ('F2', live), ('F3', 'filter'))
        return (('enter', 'open'), ('/', 'type'), ('F2', live), ('F3', 'filter'))
