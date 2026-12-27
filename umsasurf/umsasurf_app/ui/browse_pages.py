"""The pages "Browse": the folders of all games and the lists behind them."""

from __future__ import annotations

import time

from ..library.list_rows import ORDERS, PLAY_ORDERS
from .catalogue import Catalogue
from .game_page import GamePage
from .lists import Item, ListView, LongList
from .page import Page, choose_filter
from .rows import (
    ACCENT,
    DIM,
    HEART,
    HEART_MARK,
    NORMAL,
    TITLE,
    Row,
    column,
    scanner,
    tail,
    text_row,
)

ALL_GAMES = 'All games'
SOFTWARE, SETS = 'software', 'sets'
_CLOSED, _OPENED = '\u25b8', '\u25be'
_ORDER_TEXTS = {'played': 'how often', 'time': 'play time', 'last': 'last played'}
_SCANNER_COLUMNS, _SCANNER_STEPS = 16, 24
_YEAR_COLUMNS, _COMPANY_COLUMNS, _SYSTEM_COLUMNS, _SET_COLUMNS, _PLAY_COLUMNS = 6, 22, 24, 24, 18
# from these widths on a list has more columns
_WIDE, _VERY_WIDE = 70, 110


def _reading(text: str) -> Row:
    step = int(time.monotonic() * _SCANNER_STEPS)
    return Row(((f'  {text}  ', DIM), *scanner(_SCANNER_COLUMNS, step)))


def _cell(text: str, columns: int) -> str:
    """Return ``text`` as a column with a space after it."""

    return column(text, columns - 1) + ' '


def _filter_part(catalogue) -> tuple:
    return ((f'filter: {catalogue.filter_name}  ', ACCENT),) if catalogue.filter_name else ()


class BrowsePage(Page):
    """The tree of the folders with the number of their titles."""

    title = 'Browse'

    def __init__(self, app) -> None:
        super().__init__(app)
        self.catalogue = Catalogue(app, app.state.text('browse_filter') or None)
        self._list = ListView()
        # the paths of the folders whose content is shown
        self._opened: set[str] = set()
        self._shown = -1
        self._path = app.state.text('browse_folder')
        # the list that was open when the UI ended
        self._go_on = bool(app.state.text('browse_list'))

    @property
    def animated(self):
        return self.catalogue.software is None and self.app.background.busy

    def shown(self):
        self.catalogue.read()
        self.catalogue.read_personal()

    def tick(self):
        if self.catalogue.software is None or self._shown == self.catalogue.version:
            return
        if self._shown < 0:
            self._open_parents()
        self._fill(self._path if self._list.value is None else self._list.value)
        if self._go_on:
            self._go_on = False
            self._open_list()

    def _open_parents(self) -> None:
        """Show the content of the folders above the one that was left."""

        for path in list(self.catalogue.paths()):
            if self._path.startswith(f'{path}/'):
                self._opened.add(path)

    def _fill(self, path: str) -> None:
        self._shown = self.catalogue.version
        items = [Item(self._row(ALL_GAMES, '', 0, None), '')]

        def add(nodes, above, depth) -> None:
            for node in nodes:
                full = above + node.name
                # the folders of the user are always there
                if self.catalogue.count(full) or not (depth or node.children):
                    opened = full in self._opened if node.children else None
                    items.append(Item(self._row(node.name, full, depth, opened), full))
                    if opened:
                        add(node.children, f'{full}/', depth + 1)

        add(self.catalogue.nodes, '', 0)
        self._list.fill(items, path)

    def _row(self, name, path, depth, opened) -> Row:
        mark = {None: ' ', False: _CLOSED, True: _OPENED}[opened]
        return Row(((f"  {'  ' * depth}{mark} ", ACCENT), (name, NORMAL)),
                   ((f'{self.catalogue.count(path):,}  ', DIM),))

    def rows(self, height, columns):
        if self.catalogue.software is None:
            if self.app.background.busy:
                return [_reading('reading all games')]
            return [text_row('  the games cannot be read', DIM)]
        right = _filter_part(self.catalogue)
        head = Row((('  Folders', TITLE),), right)
        return [head, Row(), *self._list.rows(height - 2)][:height]

    def key(self, name):
        if name == 'f3':
            choose_filter(self.app, self.catalogue.filter_name, self.catalogue.set_filter)
        elif self._list.value is None:
            return False
        elif name == 'enter':
            self._open_list()
        elif name in ('left', 'right'):
            self._open_or_close(name == 'right')
        else:
            return self._list.key(name)
        return True

    def _open_list(self) -> None:
        self.app.open(TitlesPage(self.app, self.catalogue, self._list.value or ''))

    def _open_or_close(self, opened: bool) -> None:
        """Show the content of the folder or hide it; one without content leads to the one above it."""

        path = self._list.value
        folder = self.catalogue.folder(path)
        if opened:
            if folder is not None and folder.children:
                self._opened.add(path)
        elif path in self._opened:
            self._opened.discard(path)
        else:
            above = [other for other in self._opened if path.startswith(f'{other}/')]
            path = max(above, key=len, default=path)
        self._fill(path)

    def keys(self):
        return (('enter', 'list'), ('right left', 'open, close'), ('F3', 'filter'))

    def filter_saved(self, name, selections):
        if name == self.catalogue.filter_name:
            self.catalogue.set_filter(name, selections)

    def state(self):
        return {'browse_filter': self.catalogue.filter_name or '', 'browse_list': '',
                'browse_folder': self._path if self._list.value is None else self._list.value}


class TitlesPage(Page):
    """The games or the sets of a folder, narrowed by a text."""

    def __init__(self, app, catalogue, path: str) -> None:
        """Show the folder ``path`` of the ``catalogue``, ``''`` for all games."""

        super().__init__(app)
        self._catalogue = catalogue
        self._path = path
        self._view = SETS if app.state.text('browse_view') == SETS else SOFTWARE
        order = app.state.text('browse_order')
        # the played games come in an order of their own
        self._ordered = getattr(catalogue.folder(path), 'ordered', False)
        self._order = 'last' if self._ordered else order if order in ORDERS else 'title'
        self._text = ''
        self._typing = False
        self._list = LongList()
        # software and set that stay selected, and what the list was made of
        self._kept: tuple[int | None, int | None] = (None, None)
        self._made: tuple = ()

    @property
    def _rows(self):
        return self._catalogue.sets if self._view == SETS else self._catalogue.software

    @property
    def typing(self):
        return self._typing

    @property
    def animated(self):
        return self._rows is None and self.app.background.busy

    def shown(self):
        self._catalogue.read_personal()
        if self._view == SETS:
            self._catalogue.read_sets()

    def tick(self):
        """Bring the list up to date once before it is drawn, however many letters were typed."""

        wanted = (self._catalogue.version, self._view, self._text, self._order)
        if self._rows is None or wanted == self._made:
            return
        rows, before = self._rows, self._made
        rows.limit(self._catalogue.passing, self._catalogue.folder(self._path))
        rows.contain(self._text)
        rows.order(self._order)
        self._made = wanted
        # a new text starts at the first title, else the selected one stays
        same = before and before[2] == self._text
        self._list.fill(len(rows.shown), self._position() if same else None)
        self._keep()

    def _keep(self) -> None:
        """Remember the selected title for the next change of the list."""

        row = self._selected()
        if row is None:
            return
        software_id, set_id = self._ids(row)
        if self._view == SOFTWARE and software_id == self._kept[0]:
            # the way back to the sets leads to the same one
            set_id = self._kept[1]
        self._kept = software_id, set_id

    def _position(self) -> int | None:
        """Return the place of the kept title, for a set that is not there the first one of its game."""

        rows, (software_id, set_id) = self._rows, self._kept
        if self._view == SOFTWARE:
            return rows.index(software_id)
        position = rows.index(set_id)
        if position is None:
            position = next((number for number, row in enumerate(rows.shown)
                             if row.software_id == software_id), None)
        return position

    def _selected(self):
        rows = self._rows
        if rows is None or not 0 <= self._list.position < len(rows.shown):
            return None
        return rows.shown[self._list.position]

    def _ids(self, row) -> tuple:
        """Return software and set id, ``None`` for the usual set."""

        return (row.software_id, row.id) if self._view == SETS else (row['id'], None)

    # -- drawing ----------------------------------------------------------

    def rows(self, height, columns):
        path = self._path or ALL_GAMES
        rows = self._rows
        if rows is None:
            if self.app.background.busy:
                return [text_row(f'  {path}', TITLE), Row(), _reading('reading all sets')][:height]
            return [text_row(f'  {path}', TITLE), Row(), text_row('  the sets cannot be read', DIM)]
        count = len(rows.shown)
        name = {SETS: 'set', SOFTWARE: 'game'}[self._view]
        right = (*_filter_part(self._catalogue),
                 (f"by {_ORDER_TEXTS.get(self._order, self._order)}  ", ACCENT),
                 (f"{count:,} {name}{'' if count == 1 else 's'}  ", DIM))
        line = self._set_row if self._view == SETS else self._software_row
        return [Row(((f'  {path}', TITLE),), right), self._text_row(columns),
                *self._list.rows(height - 2, lambda index: line(rows, rows.shown[index], columns))][:height]

    def _text_row(self, columns) -> Row:
        if not (self._typing or self._text):
            return Row()
        shown = tail(self._text, columns - len('  Text: _'))
        return Row((('  Text: ', TITLE), (shown, ACCENT if self._typing else NORMAL),
                    ('_' if self._typing else '', ACCENT)))

    def _software_row(self, rows, row, columns) -> Row:
        right = _cell(row['year'], _YEAR_COLUMNS)
        if columns >= _WIDE:
            right += _cell(row['company'], _COMPANY_COLUMNS)
        if columns >= _VERY_WIDE:
            right += _cell(', '.join(row['systems']), _SYSTEM_COLUMNS)
        return self._line(rows, row, row['name'], NORMAL, self._play(rows, row) + right)

    def _set_row(self, rows, row, columns) -> Row:
        right = _cell(row.year, _YEAR_COLUMNS)
        if columns >= _WIDE:
            right = _cell(f'{row.list_name}/{row.name}', _SET_COLUMNS) + right
        if columns >= _VERY_WIDE:
            right += _cell(row.publisher, _COMPANY_COLUMNS) + _cell(row.system, _SYSTEM_COLUMNS)
        name = f"{'  ' if rows.is_indented(row) else ''}{row.title}"
        return self._line(rows, row, name, DIM if rows.is_missing(row) else NORMAL,
                          self._play(rows, row) + right)

    @staticmethod
    def _line(rows, row, name, style, right) -> Row:
        mark = f'{HEART_MARK} ' if rows.is_favourite(row) else '  '
        return Row(((mark, HEART), (name, style)), ((right, DIM),))

    def _play(self, rows, row) -> str:
        """Return the value the list is ordered by, when no other column shows it."""

        if self._order not in PLAY_ORDERS:
            return ''
        return _cell(rows.cell(row, rows.order_column(self._order)), _PLAY_COLUMNS)

    # -- keys -------------------------------------------------------------

    def key(self, name):
        if self._typing:
            return self._typed(name)
        # keys may come faster than the drawing
        self.tick()
        if name == '/':
            self._typing = True
        elif name == 'v':
            self._change_view()
        elif name == 'r':
            names = list(ORDERS)
            self._order = names[(names.index(self._order) + 1) % len(names)]
        elif name == 'f3':
            choose_filter(self.app, self._catalogue.filter_name, self._catalogue.set_filter)
        elif name == 'enter':
            if (row := self._selected()) is not None:
                self.app.open(GamePage(self.app, *self._ids(row)))
        elif self._list.key(name, self._group):
            self._keep()
        else:
            return False
        return True

    def _change_view(self) -> None:
        """Show the sets instead of the games, or back; the same game stays selected."""

        self._view = SOFTWARE if self._view == SETS else SETS
        if self._view == SETS:
            self._catalogue.read_sets()

    def _group(self, index: int) -> str | None:
        """Return what neighbours have in common: the first letter, the year or the company.

        ``None`` for a clone below its parent.
        """

        rows = self._rows
        row = rows.shown[index]
        if self._view == SETS and rows.is_indented(row):
            return None
        text = rows.cell(row, rows.order_column(self._order))
        return text[:1].casefold() if self._order == 'title' else text

    def _typed(self, name) -> bool:
        if len(name) == 1:
            self._text += name
        elif name == 'backspace':
            self._text = self._text[:-1]
        elif name == 'clear':
            self._text = ''
        elif name == 'esc':
            self._text, self._typing = '', False
        elif name in ('enter', 'down', 'pagedown'):
            self._typing = False
        else:
            return False
        return True

    def keys(self):
        if self._typing:
            return (('enter', 'list'), ('esc', 'no text'))
        return (('enter', 'open'), ('/', 'text'), ('v', SOFTWARE if self._view == SETS else SETS),
                ('r', 'order'), ('esc', 'back'))

    def state(self):
        return {'browse_view': self._view, 'browse_list': 'open',
                **({} if self._ordered else {'browse_order': self._order})}
