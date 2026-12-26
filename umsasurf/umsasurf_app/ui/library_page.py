"""The pages of the library: its numbers and the saved filters with their entries."""

from __future__ import annotations

from dataclasses import dataclass

from ..library.filters import (
    CATEGORIES,
    LISTS,
    create_filter,
    filter_entries,
    open_filter,
    passing_games,
    split_entries,
)
from ..library.statistics import statistics
from .lists import Item, ListView
from .page import InputPage, Page, TextPage
from .rows import ACCENT, DIM, NORMAL, TITLE, Row, text_row

_FOUND = 'found'
_CATEGORY_TEXTS = {
    LISTS: 'Software lists', 'games': 'Game categories', 'machines': 'Machine categories',
    'years': 'Years', 'players': 'Players'}
# what the entries of a category have in common, for the keys left and right
_GROUPS = {
    LISTS: lambda title: title[:1].upper(), 'games': lambda title: title.split(' / ')[0],
    'machines': lambda title: title.split(' / ')[0], 'years': lambda title: f'{title[:3]}0',
    'players': lambda _title: 'Players'}
_OPTIONS = {'a': 'all', 'u': 'none', 'i': 'invert'}


@dataclass(frozen=True)
class EditFilter:
    name: str


def _count(session, category, entries) -> str:
    selected, _others = split_entries(session, category, entries)
    return f'{len(selected)} of {len(entries)}'


class LibraryPage(Page):
    """The way to the statistics and to the saved filters."""

    title = 'Library'

    def __init__(self, app) -> None:
        super().__init__(app)
        self._list = ListView()

    def shown(self):
        names = self.app.profile.history.list_filter_names()
        self._list.fill([
            Item(text_row('  Library', TITLE)), Item(text_row('    Statistics'), 'statistics'),
            Item(Row()), Item(text_row('  Saved filters', TITLE)),
            *(Item(text_row(f'    {name}'), EditFilter(name)) for name in names)], self._list.value)

    def rows(self, height, columns):
        return self._list.rows(height)

    def key(self, name):
        value = self._list.value
        if name == 'enter':
            self.app.open(FilterPage(self.app, value.name) if isinstance(value, EditFilter)
                          else self._statistics())
        elif name == 'c' and isinstance(value, EditFilter):
            self.app.open(InputPage(self.app, f'Name of the copy of {value.name}',
                                    lambda text: self._copy(value.name, text)))
        else:
            return self._list.key(name)
        return True

    def _statistics(self) -> TextPage:
        lines = []
        for heading, numbers in statistics(self.app.profile, self.app.host.paths):
            lines += ['', heading, *(f'  {name:15}  {value}' for name, value in numbers)]
        return TextPage(self.app, 'Statistics', '\n'.join(lines[1:]))

    def _copy(self, source, name) -> None:
        if self.app.write(lambda: create_filter(self.app.profile, name, source)):
            self.shown()
            self.app.open(FilterPage(self.app, name))

    def keys(self):
        if isinstance(self._list.value, EditFilter):
            return (('enter', 'edit'), ('c', 'copy'))
        return (('enter', 'open'),)


class FilterPage(Page):
    """The categories of a saved filter; every change is saved when its page is left."""

    def __init__(self, app, name: str) -> None:
        super().__init__(app)
        self._session = open_filter(app.profile, name)
        self._list = ListView()
        self._count = ''

    def shown(self):
        self._save()
        self._count = passing_games(self._session)
        lines = []
        for category, text in _CATEGORY_TEXTS.items():
            count = _count(self._session, category, filter_entries(self.app.profile.games, category))
            lines.append(Item(text_row(f'    {text}', right=f'{count}  '), category))
        only = 'only games whose ROMs were found' if self._session.only_scraped else 'all games'
        lines.append(Item(text_row('    ROMs', right=f'{only}  '), _FOUND))
        self._list.fill(lines, self._list.value)

    def _save(self) -> None:
        # Kodi keeps the filter it starts with
        if self.app.write(lambda: self._session.save(used=False)):
            self.app.filter_saved(self._session.name, self._session.selections)

    def close(self):
        self._save()

    def rows(self, height, columns):
        head = Row(((f'  {self._session.name}', TITLE),), ((f'{self._count}  ', ACCENT),))
        return [head, Row(), *self._list.rows(height - 2)]

    def key(self, name):
        if name not in ('enter', ' '):
            return self._list.key(name)
        if self._list.value == _FOUND:
            self._session.toggle_scraped()
            self.shown()
        else:
            self.app.open(EntriesPage(self.app, self._session, self._list.value))
        return True

    def keys(self):
        return (('enter', 'switch' if self._list.value == _FOUND else 'open'), ('esc', 'back'))


class EntriesPage(Page):
    """The entries of a category to select."""

    def __init__(self, app, session, category) -> None:
        super().__init__(app)
        self._session = session
        self._category = category
        self._entries = filter_entries(app.profile.games, category)
        self._list = ListView()
        self._fill()

    def _fill(self) -> None:
        active = set(self._session.selections[CATEGORIES[self._category]])
        lines: list = []
        group = None
        for entry in self._entries:
            if (entry_group := _GROUPS[self._category](entry.title)) != group:
                group = entry_group
                lines.append(Item(text_row(f'  {group}', TITLE)))
            selected = entry.entry_id in active
            short = f'{entry.name}  ' if entry.name != entry.title else ''
            lines.append(Item(Row(
                (('    [x] ' if selected else '    [ ] ', ACCENT if selected else DIM),
                 (entry.title, NORMAL)), ((f'{short}{entry.count:6}  ', DIM),)), entry.entry_id))
        self._list.fill(lines, self._list.value)

    def rows(self, height, columns):
        count = _count(self._session, self._category, self._entries)
        head = Row(((f'  {self._session.name}: {_CATEGORY_TEXTS[self._category]}', TITLE),),
                   ((f'{count}  ', ACCENT),))
        return [head, Row(), *self._list.rows(height - 2)]

    def key(self, name):
        category = CATEGORIES[self._category]
        if name in ('enter', ' '):
            if self._list.value is not None:
                self._session.toggle(category, self._list.value)
        elif name in _OPTIONS:
            self._session.apply_option(category, _OPTIONS[name])
        else:
            return self._list.key(name)
        self._fill()
        return True

    def keys(self):
        return (('space', 'switch'), ('a u i', 'all, none, others'), ('esc', 'back'))
