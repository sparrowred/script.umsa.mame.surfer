"""The pages of the settings, one per group of ``library.setting_pages``."""

from __future__ import annotations

from umsa_core.settings import path_settings, read_settings_file

from ..errors import UsageError
from ..library.setting_pages import (
    FILES,
    MUSIC,
    PAGES,
    Entry,
    look_for_paths,
    store_setting,
    typed_path,
    value_texts,
)
from ..library.settings import read_settings, setting_text
from .lists import Item, ListView
from .page import ChoicePage, InputPage, Page
from .path_page import PathPage
from .rows import ACCENT, DIM, NORMAL, TITLE, WARNING, Row, tail, text_row, text_width, wrap

SETTING_PAGES = {**PAGES, 'Music': MUSIC}
_KODI = 'These are the settings of Kodi. Change them there, in the add-on "UMSA Core".'
_SWITCH = ('true', 'false')
_HELP_ROWS = 2
_LABEL_COLUMNS = 36


def page_of(name: str) -> str:
    """Return the title of the page with the setting ``name``."""

    return next(title for title, entries in SETTING_PAGES.items()
                if any(entry.name == name for entry in entries))


class SettingsPage(Page):
    """Settings to look at, and to change when they belong to no Kodi.

    Every change is stored at once; leaving the page puts them all to use.
    """

    def __init__(self, app, title: str, name: str = '', hint: str = '', changed=()) -> None:
        """Show the page ``title`` of :data:`SETTING_PAGES`.

        Args:
            name: The setting that is selected at the start.
            hint: Shown above the settings.
            changed: Settings that count as changed from the start.

        Raises:
            UsageError: The settings cannot be read.
        """

        super().__init__(app)
        self.title = title
        self._entries = SETTING_PAGES[title]
        self._writable = app.host.settings_writable
        self._hint = hint if self._writable else _KODI
        self._changed = dict.fromkeys(changed)
        self._stand_ins: dict = {}
        self._missing: set = set()
        self._list = ListView()
        self._columns = 0
        self._values: dict = {}
        self._read()
        self._list.fill([Item(Row(), entry.name) for entry in self._entries], name or None)
        self._look()

    def _read(self) -> None:
        try:
            settings = read_settings_file(self.app.host.settings_file)
        except (OSError, ValueError) as error:
            raise UsageError(f'the settings cannot be read: {error}') from error
        self._values = {entry.name: setting_text(getattr(settings, entry.name))
                        for entry in self._entries}
        self._columns = 0

    def _look(self) -> None:
        """Look for the paths in the background: a folder in the network can take seconds."""

        settings = read_settings(self.app.host)

        def done(result) -> None:
            self._stand_ins, self._missing = result
            self._columns = 0

        self.app.background.run(
            lambda: look_for_paths(settings), done, lambda _error: None)

    @property
    def _entry(self) -> Entry:
        return next(entry for entry in self._entries if entry.name == self._list.value)

    # -- drawing ----------------------------------------------------------

    def rows(self, height, columns):
        if columns != self._columns:
            self._columns = columns
            self._list.fill([Item(self._row(entry, columns), entry.name)
                             for entry in self._entries], self._list.value)
        head = [text_row(f'  Settings: {self.title}', TITLE)]
        if self._hint:
            head += [text_row(f'  {line}', ACCENT) for line in wrap(self._hint, max(columns - 4, 1))]
        room = max(height - len(head) - _HELP_ROWS - 2, 1)
        lines = [*head, Row(), *self._list.rows(room)]
        lines += [Row()] * (height - _HELP_ROWS - len(lines))
        return [*lines, *self._help(columns)][:height]

    def _help(self, columns) -> list[Row]:
        entry = self._entry
        if entry.name in self._missing:
            return [text_row('  This does not exist.', WARNING)]
        return [text_row(f'  {line}', DIM)
                for line in wrap(entry.help, max(columns - 4, 1))[:_HELP_ROWS]]

    def _row(self, entry, columns) -> Row:
        value, style = self._shown(entry)
        # 4 columns before the label, 2 after the value and 2 between them
        room = columns - 8 - min(_LABEL_COLUMNS, text_width(entry.label))
        return Row(((f'    {entry.label}', NORMAL),), ((f'{tail(value, room)}  ', style),))

    def _shown(self, entry) -> tuple[str, str]:
        """Return the text of the value and its style."""

        value = self._values[entry.name]
        texts = value_texts(entry)
        if tuple(texts) == _SWITCH:
            return ('on', ACCENT) if value == 'true' else ('off', DIM)
        if value in texts:
            return texts[value].partition(':')[0], ACCENT
        if not value:
            return self._stand_ins.get(entry.name, '-'), DIM
        return value, WARNING if entry.name in self._missing else ACCENT

    # -- keys -------------------------------------------------------------

    def key(self, name):
        if self._changed and name in ('esc', 'tab', 'backtab', '/'):
            self.app.back()
            self.app.settings_changed(tuple(self._changed))
        elif name in ('enter', ' '):
            if self._writable:
                self._edit()
            else:
                self.app.message('the settings of Kodi are changed in Kodi')
        else:
            return self._list.key(name)
        return True

    def _edit(self) -> None:
        entry = self._entry
        name, value, texts = entry.name, self._values[entry.name], value_texts(entry)
        if tuple(texts) == _SWITCH:
            self._store(name, 'false' if value == 'true' else 'true')
        elif texts:
            self.app.open(ChoicePage(
                self.app, entry.label, [(text, choice) for choice, text in texts.items()],
                lambda text: self._store(name, text), value))
        elif name in path_settings():
            self.app.open(PathPage(
                self.app, entry.label, lambda text: self._store(name, typed_path(text)),
                value, only_folders=name not in FILES))
        else:
            self.app.open(InputPage(
                self.app, entry.label, lambda text: self._store(name, text), value))

    def _store(self, name: str, text: str) -> None:
        if text == self._values[name]:
            return
        try:
            store_setting(self.app.host, name, text)
        except (OSError, ValueError, UsageError) as error:
            self.app.message(f'not saved: {error}')
            return
        self._changed[name] = None
        self._read()
        self._look()

    def keys(self):
        return (('enter', 'change'), ('esc', 'back')) if self._writable else (('esc', 'back'),)
