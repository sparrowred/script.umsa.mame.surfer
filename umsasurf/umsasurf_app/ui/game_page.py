"""The page of a game: start it, choose a set, play its music."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.launch.emulator_choice import BUILTIN_EMULATORS, default_emulator
from umsa_core.settings import EmulationPaths

from ..library.emulators import usable_emulators
from ..library.find import open_game
from ..music.tracks import GameTracks, track_lines, why_not
from ..terminal.output import UsageError
from .lists import Item, ListView
from .page import Page
from .rows import ACCENT, DIM, HEART, HEART_MARK, KIND_STYLES, NORMAL, TITLE, WARNING, Row, text_row

_RETROPLAYER_EXE = BUILTIN_EMULATORS['kodi']['exe']


@dataclass(frozen=True)
class Start:
    """The line that starts the game with the emulator number ``number``."""

    number: int


@dataclass(frozen=True)
class ChooseSet:
    set_id: int


@dataclass(frozen=True)
class PlayTrack:
    number: int


def start_choices(actset, emulators, mame_available: bool) -> list[dict]:
    """Return the emulators ``actset`` can start with, the default one first.

    RetroPlayer runs only inside Kodi and is left out. ``emulators`` is the
    ``EmulatorRepository``.
    """

    builtin, linked = usable_emulators(actset, emulators, mame_available)
    default, _scope = default_emulator(actset, emulators, mame_available)
    choices: list = []
    for emulator in (default, *(BUILTIN_EMULATORS[name] for name in builtin), *linked):
        known = [(entry.get('id'), entry['exe']) for entry in choices]
        if (emulator['exe'] != _RETROPLAYER_EXE
                and (emulator.get('id'), emulator['exe']) not in known):
            choices.append(dict(emulator))
    return choices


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
        self._choices = start_choices(self._game.actset, profile.emulators, self._mame)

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
        self._list.fill([*lines, *self._set_items(), *self._track_items()], value)

    def _set_items(self) -> list[Item]:
        sets = [info for machine in self._game.visible for info in machine]
        if len(sets) < 2:
            return []
        items = [Item(Row()), Item(text_row('  Sets', TITLE))]
        for info in sets:
            chosen = info['id'] == self._game.actset['id']
            items.append(Item(
                Row((('  * ' if chosen else '    ', ACCENT), (info['gamename'], NORMAL)),
                    ((f"{info['swl_name']}/{info['name']}  ", DIM),)), ChooseSet(info['id'])))
        return items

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
        head = Row(((f"  {actset['gamename']}", TITLE),),
                   ((f"{actset['year'] or ''}  {actset['publisher'] or ''}  ", NORMAL),))
        under = text_row(
            f"  {actset['swl_name']}/{actset['name']}  {actset['swl_description'] or ''}", DIM)
        return [head, under, Row(), *self._list.rows(height - 3)][:height]

    def key(self, name):
        value = self._list.value
        if name == 'enter':
            self._enter(value)
        elif name == 'a' and isinstance(value, PlayTrack):
            self._play(value.number, album=True)
        else:
            return self._list.key(name)
        return True

    def _enter(self, value) -> None:
        if isinstance(value, Start):
            actset = self._game.actset
            self.app.start_game(
                self._software_id, actset['id'], self._choices[value.number], actset['gamename'])
        elif isinstance(value, ChooseSet):
            self._load(value.set_id)
            self._fill()
        elif isinstance(value, PlayTrack):
            self._play(value.number, album=False)

    def _play(self, number, album) -> None:
        self.app.message(self.app.jukebox.play_track(
            self._tracks.track(number), self._game.actset['gamename'], album))

    def keys(self):
        if isinstance(self._list.value, PlayTrack):
            return (('enter', 'play'), ('a', 'play on from here'), ('esc', 'back'))
        return (('enter', 'choose' if isinstance(self._list.value, ChooseSet) else 'start'),
                ('esc', 'back'))
