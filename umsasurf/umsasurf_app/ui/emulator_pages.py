"""The emulators of a set: choose the default, add, link, change and remove them."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from umsa_core.launch.emulator_choice import (
    SCOPE_SET,
    clear_default,
    emulator_link,
    new_emulator,
    store_default,
)

from ..errors import UsageError
from ..library.emulator_choices import default_text, emulator_choices, list_name
from ..library.emulators import (
    ARCHIVE_TEXTS,
    ARCHIVES,
    MODE_TEXTS,
    MODES,
    change_emulator,
    name_is_taken,
    program_path,
    value_name,
)
from .lists import Item, ListView
from .page import ChoicePage, InputPage, Page
from .path_page import PathPage
from .rows import ACCENT, DIM, TITLE, Row, tail, text_row

_NEW, _FORGET = 'new', 'forget'
_FIELDS = {'name': 'Name', 'exe': 'Program', 'dir': 'Start in the folder', 'zip': 'Zips and CHDs',
           'mode': 'Start mode'}


@dataclass(frozen=True)
class Usable:
    """The line of the emulator number ``number`` that can start the set."""

    number: int


@dataclass(frozen=True)
class Other:
    """The line of a configured emulator that is not linked to the list of the set yet."""

    emulator_id: int


class EmulatorsPage(Page):
    """The emulators of one set; every change is stored at once."""

    title = 'Emulators'

    def __init__(self, app, actset, changed) -> None:
        """Show the emulators of ``actset`` (set info); ``changed()`` is called after every change."""

        super().__init__(app)
        self._actset = actset
        self._tell = changed
        self._list = ListView()
        self._choices = emulator_choices(app.profile.emulators, app.settings, actset)
        self._fill()

    def shown(self):
        self._choices = emulator_choices(self.app.profile.emulators, self.app.settings, self._actset)
        self._fill(self._list.value)

    def _fill(self, value=None) -> None:
        choices = self._choices
        items = [Item(text_row('  Can start this game', TITLE))]
        items += [Item(text_row(f"    {row['name']}", right='default  ' if not number else ''), Usable(number))
                  for number, row in enumerate(choices.rows)]
        if not choices.rows:
            items.append(Item(text_row('    none yet', DIM)))
        if choices.scope is not None:
            items.append(Item(text_row('    forget the default'), _FORGET))
        items += [Item(Row()), Item(text_row(f'  Add for {list_name(self._actset)}', TITLE)),
                  Item(text_row('    new program'), _NEW)]
        items += [Item(text_row(f"    {row['name']}", right=f"{row['exe']}  "), Other(row['id']))
                  for row in choices.others]
        self._list.fill(items, value)

    def _change(self, function) -> None:
        """Write with ``function(emulators)`` and show the result."""

        emulators = self.app.profile.emulators
        self.app.write(lambda: function(emulators))
        self.shown()
        self._tell()

    def rows(self, height, columns):
        actset = self._actset
        head = [text_row(f"  {actset['gamename']}  [{actset['swl_name']}/{actset['name']}]", TITLE)]
        if self._choices.rows:
            head.append(text_row(f'  {default_text(actset, self._choices)}', DIM))
        return [*head, Row(), *self._list.rows(height - len(head) - 1)][:height]

    def key(self, name):
        value = self._list.value
        row = self._choices.rows[value.number] if isinstance(value, Usable) else None
        if name == 'enter':
            self._enter(value, row)
        elif row is not None and name in ('d', 'l'):
            whole_list = name == 'l'
            of = list_name(self._actset) if whole_list else self._actset['gamename']
            self.app.message(f"{of} starts with {row['name']}")
            self._change(lambda emulators: store_default(self._actset, emulators, row, whole_list))
        elif row is not None and name == 'x':
            self._ask_remove(row)
        else:
            return self._list.key(name)
        return True

    def _enter(self, value, row) -> None:
        link = emulator_link(self._actset)
        if value == _NEW:
            self.app.open(PathPage(self.app, 'Program of the emulator', self._add, only_folders=False))
        elif value == _FORGET:
            whole_list = self._choices.scope != SCOPE_SET
            self._change(lambda emulators: clear_default(self._actset, emulators, whole_list))
        elif isinstance(value, Other):
            self._change(lambda emulators: emulators.connect_emulator(value.emulator_id, **link))
        elif row is not None and row.get('id'):
            self.app.open(EmulatorPage(self.app, row))
        elif row is not None:
            self.app.message(f"{row['name']} has no values of its own: the page Library has the settings")

    def _add(self, text: str) -> None:
        if not text:
            return
        try:
            row = new_emulator(program_path(Path(text.strip('"'))), self._choices.start_mode)
        except UsageError as error:
            self.app.message(str(error))
            return
        self.app.open(InputPage(
            self.app, 'Name of the emulator', lambda name: self._save_new(row, name), row['name']))

    def _save_new(self, row, name: str) -> None:
        if name_is_taken(self.app.profile.emulators, name):
            self.app.message(f'there is an emulator {name!r} already')
            return
        link = emulator_link(self._actset)
        self._change(lambda emulators: emulators.save_emulator({**row, 'name': name}, False, **link))

    def _ask_remove(self, row) -> None:
        if not row.get('id'):
            self.app.message(f"{row['name']} cannot be removed")
            return
        self.app.open(ChoicePage(
            self.app, f"Remove {row['name']} for all games that use it? The program itself stays.",
            [('no', False), ('yes', True)],
            lambda yes: self._change(lambda emulators: emulators.delete_emulator(row['id']))
            if yes else None))

    def keys(self):
        if isinstance(self._list.value, Usable):
            return (('enter', 'edit'), ('d', 'default'), ('l', 'list'), ('x', 'remove'), ('esc', 'back'))
        return (('enter', 'choose'), ('esc', 'back'))


class EmulatorPage(Page):
    """The values of a configured emulator; every change is stored at once."""

    title = 'Emulator'

    def __init__(self, app, row: dict) -> None:
        super().__init__(app)
        self._row = {name: row[name] for name in ('id', *_FIELDS)}
        self._list = ListView()
        self._list.fill([Item(Row(), name) for name in _FIELDS])

    def rows(self, height, columns):
        shown = {**self._row, 'zip': ARCHIVE_TEXTS[value_name(ARCHIVES, self._row['zip'])],
                 'mode': MODE_TEXTS[value_name(MODES, self._row['mode'])].partition(':')[0]}
        self._list.fill([
            Item(Row(((f'    {label}', DIM),), ((f'{tail(str(shown[name]), columns - 28)}  ', ACCENT),)), name)
            for name, label in _FIELDS.items()], self._list.value)
        return [text_row(f"  {self._row['name']}", TITLE), Row(), *self._list.rows(height - 2)][:height]

    def key(self, name):
        if name != 'enter':
            return self._list.key(name)
        field = self._list.value
        label, value = _FIELDS[field], self._row[field]
        if field == 'name':
            self.app.open(InputPage(self.app, label, self._rename, value))
        elif field == 'exe':
            self.app.open(PathPage(self.app, label, self._set_program, value, only_folders=False))
        elif field == 'dir':
            self.app.open(PathPage(
                self.app, label,
                lambda text: self._save(folder=Path(text.strip('"'))) if text else None, value))
        else:
            names, texts, argument = ((ARCHIVES, ARCHIVE_TEXTS, 'archive') if field == 'zip' else
                                      (MODES, MODE_TEXTS, 'mode'))
            self.app.open(ChoicePage(
                self.app, label, [(text, choice) for choice, text in texts.items()],
                lambda choice: self._save(**{argument: choice}), value_name(names, value)))
        return True

    def _rename(self, name: str) -> None:
        if name.casefold() != (self._row['name'] or '').casefold() and name_is_taken(
                self.app.profile.emulators, name):
            self.app.message(f'there is an emulator {name!r} already')
        else:
            self._save(name=name)

    def _set_program(self, text: str) -> None:
        if text:
            self._save(program=Path(text.strip('"')))

    def _save(self, program: Path | None = None, **values) -> None:
        """Store new values, as ``change_emulator`` takes them; what cannot be used is told."""

        row = dict(self._row)
        try:
            if program is not None:
                row['exe'] = program_path(program)
            change_emulator(row, **values)
        except UsageError as error:
            self.app.message(f'not saved: {error}')
            return

        def write() -> bool:
            self.app.profile.emulators.save_emulator(row, True)
            return True

        if self.app.write(write):
            self._row = row

    def keys(self):
        return (('enter', 'change'), ('esc', 'back'))
