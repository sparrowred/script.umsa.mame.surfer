"""The hidden command behind the Tab key; runs before Core can be imported."""

from __future__ import annotations

from ..home import activate, find_home, split_options
from .bash_line import BashLine
from .walk import FOLDERS, suggestions

COMPLETE_COMMAND = '__complete'
BASH = 'bash'


def answer(script_dir, args) -> int:
    """Print what can stand at the cursor, one word per line, with its help text behind a tab.

    A single line ``:files`` or ``:folders`` leaves the names to the shell.
    Whatever goes wrong gives no answer.

    Args:
        script_dir: Resolved folder of the program.
        args: ``bash``, the line up to the cursor and ``$2``; for the other shells
            its name, the words before the cursor without the program and the
            word at the cursor.
    """

    try:
        lines = _lines(script_dir, args)
    except Exception:  # noqa: BLE001 - a message would stand in the middle of the typed line
        return 0
    if lines:
        print('\n'.join(lines))
    return 0


def _lines(script_dir, args) -> list:
    shell, *words = args
    if shell == BASH:
        line = BashLine(*words)
        found = _suggestions(script_dir, line.words[1:], line.current)
        if not isinstance(found, str):
            return [reply for reply in (line.reply(word) for word, _text in found) if reply]
    else:
        found = _suggestions(script_dir, words[:-1], words[-1])
    if isinstance(found, str):
        return [found]
    return [f'{word}\t{text}' for word, text in found]


def _suggestions(script_dir, before, current):
    if before[-1:] == ['--kodi'] or current.startswith('--kodi='):
        return FOLDERS
    portable, kodi, rest = split_options(before)
    home = find_home(script_dir, portable, kodi)
    activate(home)
    # Core can be imported only now
    from ..main import build_parser
    return suggestions(build_parser()[0], rest, current, home)
