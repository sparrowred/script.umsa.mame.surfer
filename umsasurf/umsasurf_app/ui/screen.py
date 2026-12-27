"""The terminal through ``curses``; the only module that uses it."""

from __future__ import annotations

import contextlib
import locale
import os

from ..errors import UsageError
from . import rows

try:
    import curses
except ImportError:
    # Python for Windows has none
    curses = None

_NO_CURSES = ('this Python has no module "curses", which the UI needs{hint}. All commands work '
              'without it: umsasurf --help')
_NO_CURSES_HINT = ': py -m pip install windows-curses' if os.name == 'nt' else ''
# for a terminal without UTF-8
_PLAIN = str.maketrans({
    '\u2501': '=', '\u2578': '-', '\u2500': '-', '\u2665': '*', '\u266a': '~', '\u2026': '.',
    '\u25b8': '+', '\u25be': '-', '\u2588': '#', '\u2580': '"', '\u2584': '_'})
_CHARACTERS = {
    '\t': 'tab', '\n': 'enter', '\r': 'enter', '\x1b': 'esc', '\x7f': 'backspace',
    '\x08': 'backspace', '\x15': 'clear'}
# Enter of the number pad on Windows
_PADENTER = 459
_ESCAPE_MILLISECONDS = 25
_COLOURS = {rows.ACCENT: 'CYAN', rows.WARNING: 'YELLOW', rows.HEART: 'RED',
            'vgm': 'GREEN', 'sid': 'YELLOW', 'spc': 'MAGENTA'}
# with 256 colours: from cyan over blue to pink
_SHADES = (51, 45, 39, 75, 111, 141, 177, 213)


class Screen:
    """Draws rows and reads keys in the window of :func:`open_screen`."""

    def __init__(self, window) -> None:
        self._window = window
        self._plain = os.name != 'nt' and window.encoding.lower() not in ('utf-8', 'utf8')
        self._attributes = _attributes()
        self._keys = _key_names()

    def size(self) -> tuple[int, int]:
        """Return ``(lines, columns)``."""

        return self._window.getmaxyx()

    def draw(self, lines) -> None:
        """Show the ``Row`` list ``lines`` from the top; the rest of the window is empty."""

        height, columns = self.size()
        self._window.erase()
        for number, row in enumerate(lines[:height]):
            place = 0
            for text, style in rows.layout(row, columns):
                # the last cell of the window is written, but reported as an error
                with contextlib.suppress(curses.error):
                    self._window.addstr(
                        number, place, self._encodable(text), self._attributes.get(style, 0))
                place += rows.text_width(text)
        self._window.refresh()

    def key(self, seconds: float) -> str | None:
        """Wait at most ``seconds`` for a key.

        Returns:
            The character, the name of a special key (``up``, ``enter``), ``''``
            for a key without a name or ``None`` without a key.
        """

        self._window.timeout(int(seconds * 1000))
        try:
            key = self._window.get_wch()
        except curses.error:
            return None
        if isinstance(key, str):
            return _CHARACTERS.get(key, key if key.isprintable() else '')
        if key == curses.KEY_RESIZE and os.name == 'nt':
            curses.resize_term(0, 0)
        return self._keys.get(key, '')

    @contextlib.contextmanager
    def left(self):
        """Give the terminal back for the ``with`` block; what is typed in it is dropped after it."""

        curses.endwin()
        try:
            yield
        finally:
            curses.flushinp()
            self._window.refresh()

    def _encodable(self, text: str) -> str:
        if not self._plain:
            return text
        encoding = self._window.encoding
        return text.translate(_PLAIN).encode(encoding, 'replace').decode(encoding)


@contextlib.contextmanager
def open_screen():
    """Take the terminal for the ``with`` block and give the :class:`Screen`.

    Raises:
        UsageError: There is no ``curses``, or the terminal cannot show the UI; nothing changed.
    """

    check_terminal()
    # an unknown locale only costs the special characters
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, '')
    window = curses.initscr()
    try:
        curses.noecho()
        curses.cbreak()
        window.keypad(True)
        if hasattr(curses, 'set_escdelay'):
            curses.set_escdelay(_ESCAPE_MILLISECONDS)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        yield Screen(window)
    finally:
        window.keypad(False)
        curses.echo()
        curses.nocbreak()
        curses.endwin()


def check_terminal() -> None:
    """Raise :class:`UsageError` when the UI cannot be shown in this terminal."""

    if curses is None:
        raise UsageError(_NO_CURSES.format(hint=_NO_CURSES_HINT))
    if os.name == 'nt':
        return
    name = os.environ.get('TERM', '')
    try:
        curses.setupterm()
        known = curses.tigetstr('cup') is not None
    except curses.error:
        known = False
    if not known:
        raise UsageError(f'the UI does not work in this terminal (TERM={name!r}). All commands '
                         'work: umsasurf --help')


def _attributes() -> dict:
    """Return the ``curses`` attribute of every style; without colours only bold, dim and reverse."""

    attributes = {
        rows.TITLE: curses.A_BOLD, rows.DIM: curses.A_DIM, rows.ACCENT: curses.A_BOLD,
        rows.HEAD: curses.A_REVERSE | curses.A_BOLD, rows.SELECTED: curses.A_REVERSE,
        rows.WARNING: curses.A_BOLD, rows.HEART: curses.A_BOLD}
    try:
        curses.start_color()
        curses.use_default_colors()
    except curses.error:
        return attributes
    if not curses.has_colors():
        return attributes
    shades = _SHADES if curses.COLORS >= 256 else (curses.COLOR_CYAN,) * len(_SHADES)
    wanted = [(style, getattr(curses, f'COLOR_{name}'), curses.A_BOLD)
              for style, name in _COLOURS.items()]
    wanted += [(style, colour, 0) for style, colour in zip(rows.GRADIENT, shades, strict=True)]
    for pair, (style, colour, extra) in enumerate(wanted, 1):
        curses.init_pair(pair, colour, -1)
        attributes[style] = curses.color_pair(pair) | extra
    return attributes


def _key_names() -> dict:
    return {
        curses.KEY_UP: 'up', curses.KEY_DOWN: 'down', curses.KEY_LEFT: 'left',
        curses.KEY_RIGHT: 'right', curses.KEY_PPAGE: 'pageup', curses.KEY_NPAGE: 'pagedown',
        curses.KEY_HOME: 'home', curses.KEY_END: 'end', curses.KEY_ENTER: 'enter',
        _PADENTER: 'enter', curses.KEY_BTAB: 'backtab', curses.KEY_BACKSPACE: 'backspace',
        curses.KEY_DC: 'backspace', curses.KEY_F1: 'f1', curses.KEY_F2: 'f2',
        curses.KEY_F3: 'f3'}
