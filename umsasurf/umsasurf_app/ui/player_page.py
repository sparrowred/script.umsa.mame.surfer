"""The page of the music player."""

from __future__ import annotations

import time

from .jukebox import KINDS
from .page import Page, choose_filter
from .rows import (
    ACCENT,
    DIM,
    GRADIENT,
    HEART,
    HEART_MARK,
    KIND_STYLES,
    NORMAL,
    TITLE,
    Row,
    column,
    progress_bar,
    scanner,
    text_row,
)

_LOGO = (
    '\u2588  \u2588 \u2588\u2584 \u2584\u2588 \u2584\u2580\u2580\u2580 \u2584\u2580\u2580\u2584',
    '\u2588  \u2588 \u2588 \u2580 \u2588  \u2580\u2580\u2584 \u2588\u2580\u2580\u2588',
    ' \u2580\u2580  \u2580   \u2580 \u2580\u2580\u2580  \u2580  \u2580',
)
_BORDER = 4
SCANNER_STEPS = 24


def minutes(seconds) -> str:
    return '{:02d}:{:02d}'.format(*divmod(seconds, 60))


class PlayerPage(Page):
    """Title, time left, the choice of the random music and the titles before."""

    title = 'Player'

    @property
    def animated(self):
        return self.app.jukebox.starting

    def rows(self, height, columns):
        jukebox = self.app.jukebox
        lines = [Row(), *(self._playing(columns) if jukebox.active or jukebox.starting
                          else self._idle()), Row(), *self._choice(), Row()]
        titles = jukebox.before[:max(height - len(lines) - 1, 0)]
        if titles:
            lines.append(text_row('  Played', TITLE))
            half = max((columns - _BORDER - 8) // 2, 1)
            lines += [_played_row(entry, half) for entry in titles]
        return lines[:height]

    def _playing(self, columns) -> list[Row]:
        jukebox = self.app.jukebox
        info = jukebox.info
        room = columns - 2 * _BORDER
        if jukebox.starting:
            step = int(time.monotonic() * SCANNER_STEPS)
            return [text_row('    looking for a title', TITLE), Row(), Row(),
                    Row(((' ' * _BORDER, NORMAL), *scanner(room, step)))]
        heart = (f'  {HEART_MARK} ' if jukebox.favourite else '    ', HEART)
        left = '' if info.left is None else f'-{minutes(info.left)}'
        bar = progress_bar(max(room - len(left) - 2, 1), jukebox.part)
        return [
            Row((heart, (info.song, TITLE)),
                ((jukebox.kind.upper(), KIND_STYLES.get(jukebox.kind, DIM)), ('    ', NORMAL))),
            Row(((f'    {info.game}', NORMAL),), ((f'{info.level}    ', DIM),)),
            Row(),
            Row(((' ' * _BORDER, NORMAL), *bar, (f'  {left}', ACCENT)))]

    @staticmethod
    def _idle() -> list[Row]:
        third = len(_LOGO[0]) // 3
        lines = [Row((('    ', NORMAL), (line[:third], GRADIENT[0]), (line[third:2 * third], GRADIENT[3]),
                      (line[2 * third:], GRADIENT[6]))) for line in _LOGO]
        lines[1] = Row((*lines[1].parts, ('    space plays random music', NORMAL)))
        return [*lines, Row()]

    def _choice(self) -> list[Row]:
        jukebox = self.app.jukebox
        formats = [('  Formats   ', NORMAL)]
        for number, kind in enumerate(KINDS, 1):
            state = _switch(jukebox.kinds[kind]) if kind in jukebox.available else ('missing', DIM)
            formats += [(f'[{number}] ', ACCENT), (f'{kind.upper()} ', NORMAL), state, ('    ', NORMAL)]
        titles = [('  Titles    ', NORMAL)]
        for key, name, on in (('j', 'jingles', jukebox.jingles),
                              ('o', 'only favourites', jukebox.favourites)):
            titles += [(f'[{key}] ', ACCENT), (f'{name} ', NORMAL), _switch(on), ('    ', NORMAL)]
        titles += [('[l] ', ACCENT), ('filter ', NORMAL),
                   (jukebox.filter_name, ACCENT) if jukebox.filter_name else ('none', DIM)]
        return [Row(tuple(formats)), Row(tuple(titles))]

    def key(self, name):
        jukebox = self.app.jukebox
        if name in ('1', '2', '3'):
            self.app.message(jukebox.toggle_kind(KINDS[int(name) - 1]))
        elif name == ' ':
            self.app.message(jukebox.next())
        elif name == 's':
            jukebox.stop()
        elif name == 'j':
            jukebox.toggle_jingles()
        elif name == 'o':
            jukebox.toggle_favourites()
        elif name == 'l':
            choose_filter(self.app, jukebox.filter_name, jukebox.set_filter)
        else:
            return False
        return True

    def keys(self):
        return (('space', 'play/next'), ('s', 'stop'), ('f', 'favourite'), ('+ -', 'volume'))


def _switch(on: bool) -> tuple:
    return ('on', ACCENT) if on else ('off', DIM)


def _played_row(entry, half) -> Row:
    return Row((
        (f'  {HEART_MARK} ' if entry.favourite else '    ', HEART),
        (column(entry.song, half - 1) + ' ', NORMAL), (column(entry.game, half), DIM)),
        ((entry.kind.upper(), KIND_STYLES.get(entry.kind, DIM)), (' ', NORMAL)))
