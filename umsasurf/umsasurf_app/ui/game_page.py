"""The page of a game: start it, choose a set, read its texts, play its music."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.launch.emulator_choice import store_default
from umsa_core.settings import EmulationPaths

from ..errors import UsageError
from ..library.emulators import start_choices
from ..library.find import open_game
from ..library.info import other_systems
from ..music.tracks import GameTracks, track_lines, why_not
from .emulator_pages import EmulatorsPage
from .lists import Item, ListView
from .page import Page, TextPage
from .rows import ACCENT, DIM, HEART, HEART_MARK, KIND_STYLES, NORMAL, TITLE, WARNING, Row, text_row


@dataclass(frozen=True)
class Start:
    """The line that starts the game with the emulator number ``number``."""

    number: int


@dataclass(frozen=True)
class ChangeEmulators:
    """The line that leads to the ``EmulatorsPage``."""


@dataclass(frozen=True)
class ChooseSet:
    set_id: int


@dataclass(frozen=True)
class ReadText:
    name: str


@dataclass(frozen=True)
class PlayTrack:
    number: int


class GamePage(Page):
    """One game with the set that is chosen.

    The tracks are read after the first drawing: that may unpack an archive.
    """

    def __init__(self, app, software_id: int, set_id: int | None) -> None:
        super().__init__(app)
        self._software_id = software_id
        self._mame = bool(EmulationPaths.from_core(app.settings, *app.system).mame_exe)
        self._list = ListView()
        self._problem = ''
        self._game = None
        self._choices: list = []
        self._systems: list = []
        self._tracks: GameTracks | None = None
        # drawings to wait before the tracks are read
        self._reading = 1
        self._load(set_id)
        self._fill()

    def _load(self, set_id) -> None:
        profile, settings = self.app.profile, self.app.settings
        try:
            self._game = open_game(
                profile, self._software_id, set_id, settings.vgm_show_machine_list)
        except UsageError as error:
            self._problem = str(error)
            return
        self._systems = other_systems(self._game.actset, self._game.machines)
        self._read_choices()

    def _read_choices(self) -> None:
        self._choices = start_choices(self._game.actset, self.app.profile.emulators, self._mame)

    def shown(self):
        # a favourite may have changed
        self._fill(self._list.value)

    def tick(self):
        if self._tracks is not None or self._game is None:
            return
        if self._reading:
            self._reading -= 1
            return
        self._tracks = GameTracks(self.app.profile, self.app.player, self._game)
        self._fill(self._list.value)

    def _fill(self, value=None) -> None:
        if self._game is None:
            return
        lines = [Item(text_row('  Start', TITLE))]
        lines += [Item(text_row(f"    with {choice['name']}", right='default  ' if not number else ''),
                       Start(number)) for number, choice in enumerate(self._choices)]
        if not self._choices:
            lines.append(Item(text_row('    no emulator for this set', DIM)))
        lines.append(Item(text_row('    change the emulators', DIM), ChangeEmulators()))
        self._list.fill([*lines, *self._set_items(), *self._text_items(),
                         *self._track_items()], value)

    def _set_items(self) -> list[Item]:
        sets = [info for machine in self._game.visible for info in machine]
        if len(sets) < 2:
            return []
        items = [Item(Row()), Item(text_row('  Sets', TITLE))]
        for info in sets:
            chosen = info['id'] == self._game.actset['id']
            items.append(Item(
                Row((('  * ' if chosen else '    ', ACCENT), (info['gamename'], NORMAL),
                     (f'  {HEART_MARK}' if info['favorite'] else '', HEART)),
                    ((f"{info['swl_name']}/{info['name']}  ", DIM),)), ChooseSet(info['id'])))
        return items

    def _text_items(self) -> list[Item]:
        names = list(self._game.texts)
        if not names:
            return []
        return [Item(Row()), Item(text_row('  Texts', TITLE)),
                *(Item(text_row(f'    {name}'), ReadText(name)) for name in names)]

    def _track_items(self) -> list[Item]:
        heading = [Item(Row()), Item(text_row('  Music', TITLE))]
        tracks = self._tracks
        if tracks is None:
            return [*heading, Item(text_row('    reading the tracks', DIM))]
        items: list = []
        number = 0
        for loaded in tracks.loaded:
            items.append(Item(Row(
                ((f'    {loaded.title}', DIM),),
                ((loaded.kind.upper(), KIND_STYLES[loaded.kind]), ('  ', NORMAL)))))
            for favourite, text in track_lines(loaded, self.app.profile.status):
                number += 1
                items.append(Item(Row((
                    (f'  {HEART_MARK} ' if favourite else '    ', HEART),
                    (f'{number:3}  ', DIM), (text, NORMAL))), PlayTrack(number)))
        settings = self.app.player.settings
        items += [Item(text_row(f'    {why_not(kind, settings)}', WARNING))
                  for kind in tracks.missing]
        items += [Item(text_row(f'    {title}: {reason}', WARNING))
                  for title, reason in tracks.failed]
        return [*heading, *items] if items else []

    def rows(self, height, columns):
        if self._game is None:
            return [text_row(f'  {self._problem}', WARNING)]
        actset = self._game.actset
        head = Row(((f"  {actset['gamename']}", TITLE),
                    (f'  {HEART_MARK}' if self._game.favourite else '', HEART)),
                   ((f"{actset['year'] or ''}  {actset['publisher'] or ''}  ", NORMAL),))
        under = text_row(
            f"  {actset['swl_name']}/{actset['name']}  {actset['swl_description'] or ''}", DIM)
        lines = [head, under]
        if self._systems:
            lines.append(text_row(f"  also on {', '.join(self._systems)}", ACCENT))
        return [*lines, Row(), *self._list.rows(height - len(lines) - 1)][:height]

    def key(self, name):
        value = self._list.value
        if name == 'enter':
            self._enter(value)
        elif name == 'a' and isinstance(value, PlayTrack):
            self._play(value.number, album=True)
        elif name == 'd' and isinstance(value, Start):
            self._store_default(self._choices[value.number])
        elif name == 'f' and isinstance(value, (Start, ChooseSet)):
            self._toggle_favourite(
                value.set_id if isinstance(value, ChooseSet) else self._game.actset['id'])
        else:
            return self._list.key(name)
        return True

    def _enter(self, value) -> None:
        if isinstance(value, Start):
            actset = self._game.actset
            self.app.start_game(
                self._software_id, actset['id'], self._choices[value.number], actset['gamename'])
        elif isinstance(value, ChangeEmulators):
            self.app.open(EmulatorsPage(self.app, self._game.actset, self._read_choices))
        elif isinstance(value, ChooseSet):
            self._load(value.set_id)
            self._fill()
        elif isinstance(value, ReadText):
            self.app.open(TextPage(
                self.app, f"{self._game.actset['gamename']}: {value.name}",
                self._game.texts[value.name]))
        elif isinstance(value, PlayTrack):
            self._play(value.number, album=False)

    def _store_default(self, emulator) -> None:
        actset, emulators = self._game.actset, self.app.profile.emulators
        self.app.message(f"{actset['gamename']} starts with {emulator['name']}")
        self.app.write(lambda: store_default(actset, emulators, emulator, whole_list=False))
        self._load(actset['id'])
        self._fill()

    def _toggle_favourite(self, set_id) -> None:
        """Make the set the favourite of the game; the favourite is none afterwards."""

        profile, favourite = self.app.profile, self._game.favourite
        if favourite is not None and favourite['id'] == set_id:
            self.app.write(lambda: profile.status.delete_favorite(set_id))
        else:
            self.app.write(lambda: profile.software.save_favorite(set_id))
        self._load(self._game.actset['id'])
        self._fill(self._list.value)

    def _play(self, number, album) -> None:
        self.app.message(self.app.jukebox.play_track(
            self._tracks.track(number), self._game.actset['gamename'], album))

    def keys(self):
        if isinstance(self._list.value, PlayTrack):
            return (('enter', 'play'), ('a', 'play on from here'), ('esc', 'back'))
        if isinstance(self._list.value, ChooseSet):
            return (('enter', 'choose'), ('f', 'favourite'), ('esc', 'back'))
        if isinstance(self._list.value, Start):
            return (('enter', 'start'), ('d', 'default'), ('f', 'favourite'), ('esc', 'back'))
        if isinstance(self._list.value, ChangeEmulators):
            return (('enter', 'open'), ('esc', 'back'))
        return (('enter', 'read'), ('esc', 'back'))
