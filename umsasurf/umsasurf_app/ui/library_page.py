"""The pages of the library: its numbers, the saved filters with their entries, updates and settings."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.default_filter import DEFAULT_FILTER_NAME

from ..errors import UsageError
from ..library.filters import (
    CATEGORIES,
    CATEGORY_TEXTS,
    LISTS,
    SWITCH_TEXTS,
    SWITCHES,
    choose_entries,
    create_filter,
    delete_filter,
    filter_entries,
    matching_entries,
    open_filter,
    passing_games,
    rename_filter,
    reset_filter,
    split_entries,
)
from ..library.find import filter_selections
from ..library.scans import missing_sources
from ..library.setting_pages import PAGES
from ..library.statistics import statistics
from .lists import Item, ListView
from .page import ChoicePage, InputPage, Page, TextLine, TextPage
from .rows import ACCENT, DIM, NORMAL, TITLE, Row, text_row
from .settings_pages import page_of
from .work import DATABASE, WORK

_SWITCH_LINES = {'found': 'ROMs', 'covers': 'Covers and flyers', 'snaps': 'Snapshots and titles',
                 'music': 'Music'}
# what the entries of a category have in common, for the keys left and right
_GROUPS = {
    LISTS: lambda title: title[:1].upper(), 'games': lambda title: title.split(' / ')[0],
    'machines': lambda title: title.split(' / ')[0], 'years': lambda title: f'{title[:3]}0',
    'players': lambda _title: 'Players'}
_OPTIONS = {'a': 'all', 'u': 'none', 'i': 'invert'}
# copy, rename, delete or reset
_FILTER_KEYS = ('c', 'r', 'x')


@dataclass(frozen=True)
class EditFilter:
    name: str


@dataclass(frozen=True)
class Update:
    """The line that does one of ``work.WORK``."""

    kind: str


@dataclass(frozen=True)
class ShowSettings:
    title: str


def _count(session, category, entries) -> str:
    selected, _others = split_entries(session, category, entries)
    return f'{len(selected)} of {len(entries)}'


class LibraryPage(Page):
    """The way to the statistics, the saved filters, the scans and the settings."""

    title = 'Library'

    def __init__(self, app) -> None:
        super().__init__(app)
        self._list = ListView()
        self._left = app.state.text('library_line')

    def shown(self):
        self._fill(self._list.value)

    def _fill(self, value) -> None:
        names = self.app.profile.history.list_filter_names()
        items = [
            Item(text_row('  Library', TITLE)), Item(text_row('    Statistics'), 'statistics'),
            Item(Row()), Item(text_row('  Saved filters', TITLE)),
            *(Item(text_row(f'    {name}'), EditFilter(name)) for name in names),
            Item(Row()), Item(text_row('  Update', TITLE)),
            *(Item(text_row(f'    {name}'), Update(kind)) for kind, name in WORK.items()),
            Item(Row()), Item(text_row('  Settings', TITLE)),
            *(Item(text_row(f'    {title}'), ShowSettings(title)) for title in PAGES)]
        value = value or next(
            (item.value for item in items if item.value is not None and str(item.value) == self._left), None)
        self._list.fill(items, value)

    def state(self):
        return {'library_line': str(self._list.value or self._left)}

    def rows(self, height, columns):
        return self._list.rows(height)

    def key(self, name):
        value = self._list.value
        if name == 'enter':
            if isinstance(value, Update):
                self._update(value.kind)
            elif isinstance(value, ShowSettings):
                self.app.show_settings(value.title)
            else:
                self.app.open(FilterPage(self.app, value.name) if isinstance(value, EditFilter)
                              else self._statistics())
        elif name in _FILTER_KEYS and isinstance(value, EditFilter):
            self._change_filter(name, value.name)
        else:
            return self._list.key(name)
        return True

    def _change_filter(self, key: str, name: str) -> None:
        """Copy, rename, delete or reset the filter ``name``; only the last two ask before."""

        if key == 'c':
            self.app.open(InputPage(self.app, f'Name of the copy of {name}',
                                    lambda text: self._copy(name, text)))
        elif name == DEFAULT_FILTER_NAME:
            if key == 'x':
                self._ask(f'Restore the filter "{name}"? Its changes are lost.',
                          'restore it', lambda: self._reset(name))
            else:
                self.app.message(f'"{name}" keeps its name')
        elif key == 'r':
            self.app.open(InputPage(self.app, f'New name of {name}',
                                    lambda text: self._rename(name, text), name))
        else:
            self._ask(f'Delete the filter "{name}"?', 'delete it', lambda: self._delete(name))

    def _ask(self, question, answer, action) -> None:
        self.app.open(ChoicePage(self.app, question, [('keep it', False), (answer, True)],
                                 lambda agreed: action() if agreed else None))

    def _update(self, kind: str) -> None:
        """Do one of ``work.WORK``; a scan without its folder leads to the settings."""

        try:
            missing = () if kind == DATABASE else missing_sources(self.app.host, kind)
        except UsageError as error:
            self.app.message(str(error))
            return
        if missing:
            self.app.show_settings(page_of(missing[0]), missing[0], f'{WORK[kind]}: set the folder first.')
        else:
            self.app.ask_and_leave((kind,))

    def _statistics(self) -> TextPage:
        lines = []
        for heading, numbers in statistics(self.app.profile, self.app.host.paths):
            lines += ['', heading, *(f'  {name:15}  {value}' for name, value in numbers)]
        return TextPage(self.app, 'Statistics', '\n'.join(lines[1:]))

    def _copy(self, source, name) -> None:
        if self.app.write(lambda: create_filter(self.app.profile, name, source)):
            self.shown()
            self.app.open(FilterPage(self.app, name))

    def _rename(self, name, new) -> None:
        if new != name and self._written(lambda: rename_filter(self.app.profile, name, new)):
            self._changed(name, new)

    def _delete(self, name) -> None:
        if self._written(lambda: delete_filter(self.app.profile, name)):
            self._changed(name, None)

    def _reset(self, name) -> None:
        if self._written(lambda: reset_filter(self.app.profile)):
            self._changed(name, name)

    def _written(self, action) -> bool:
        return self.app.write(lambda: (action(), True)) is not None

    def _changed(self, name, now) -> None:
        selections = filter_selections(self.app.profile, now) if now is not None else None
        self.app.filter_changed(name, now, selections)
        self._fill(EditFilter(now or DEFAULT_FILTER_NAME))

    def keys(self):
        if isinstance(self._list.value, EditFilter):
            if self._list.value.name == DEFAULT_FILTER_NAME:
                return (('enter', 'edit'), ('c', 'copy'), ('x', 'reset'))
            return (('enter', 'edit'), ('c', 'copy'), ('r', 'rename'), ('x', 'delete'))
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
        for category, text in CATEGORY_TEXTS.items():
            count = _count(self._session, category, filter_entries(self.app.profile.games, category))
            lines.append(Item(text_row(f'    {text}', right=f'{count}  '), category))
        for switch, text in _SWITCH_LINES.items():
            only = SWITCH_TEXTS[switch] if self._session.is_on(SWITCHES[switch]) else 'all games'
            lines.append(Item(text_row(f'    {text}', right=f'{only}  '), switch))
        self._list.fill(lines, self._list.value)

    def _save(self) -> None:
        # Kodi keeps the filter it starts with
        session = self._session
        if self.app.write(lambda: session.save(used=False)):
            self.app.filter_changed(session.name, session.name, {
                category: list(ids) for category, ids in session.selections.items()})

    def close(self):
        self._save()

    def rows(self, height, columns):
        head = Row(((f'  {self._session.name}', TITLE),), ((f'{self._count}  ', ACCENT),))
        return [head, Row(), *self._list.rows(height - 2)]

    def key(self, name):
        if name not in ('enter', ' '):
            return self._list.key(name)
        if self._list.value in SWITCHES:
            self._session.toggle_switch(SWITCHES[self._list.value])
            self.shown()
        else:
            self.app.open(EntriesPage(self.app, self._session, self._list.value))
        return True

    def keys(self):
        return (('enter', 'switch' if self._list.value in SWITCHES else 'open'), ('esc', 'back'))


class EntriesPage(Page):
    """The entries of a category to select."""

    def __init__(self, app, session, category) -> None:
        super().__init__(app)
        self._session = session
        self._category = category
        self._entries = filter_entries(app.profile.games, category)
        self._text = TextLine()
        self._list = ListView()
        self._fill()

    def _fill(self) -> None:
        active = set(self._session.selections[CATEGORIES[self._category]])
        lines: list = []
        group = None
        for entry in self._shown():
            if (entry_group := _GROUPS[self._category](entry.title)) != group:
                group = entry_group
                lines.append(Item(text_row(f'  {group}', TITLE)))
            selected = entry.entry_id in active
            short = f'{entry.name}  ' if entry.name != entry.title else ''
            lines.append(Item(Row(
                (('    [x] ' if selected else '    [ ] ', ACCENT if selected else DIM),
                 (entry.title, NORMAL)), ((f'{short}{entry.count:6}  ', DIM),)), entry.entry_id))
        self._list.fill(lines, self._list.value)

    def _shown(self) -> list:
        return matching_entries(self._entries, self._text.text)

    @property
    def typing(self):
        return self._text.typing

    def rows(self, height, columns):
        count = _count(self._session, self._category, self._entries)
        head = Row(((f'  {self._session.name}: {CATEGORY_TEXTS[self._category]}', TITLE),),
                   ((f'{count}  ', ACCENT),))
        return [head, self._text.row(columns), *self._list.rows(height - 2)]

    def key(self, name):
        if self._text.typing:
            if not self._text.key(name):
                return False
        elif name == '/':
            self._text.typing = True
        elif name in ('enter', ' '):
            if self._list.value is not None:
                self._session.toggle(CATEGORIES[self._category], self._list.value)
        elif name in _OPTIONS:
            choose_entries(self._session, self._category, _OPTIONS[name], self._entries, self._shown())
        else:
            return self._list.key(name)
        self._fill()
        return True

    def keys(self):
        if self._text.typing:
            return (('enter', 'list'), ('esc', 'no text'))
        return (('space', 'switch'), ('/', 'text'), ('a u i', 'all, none, others'), ('esc', 'back'))
