"""A path to type in, with the Tab key of a shell."""

from __future__ import annotations

import os

from .page import InputPage
from .rows import DIM, Row, text_row


def complete_path(text: str, only_folders: bool) -> tuple[str, list[str]]:
    """Go on with the path ``text`` as far as it is clear.

    Returns:
        ``(longer text, names it can go on with)``; folders end with a separator.
    """

    folder, start = os.path.split(text)
    names = []
    try:
        with os.scandir(os.path.expanduser(folder) or '.') as entries:
            for entry in entries:
                if entry.name.casefold().startswith(start.casefold()) and (
                        start.startswith('.') or not entry.name.startswith('.')):
                    if entry.is_dir():
                        names.append(entry.name + os.sep)
                    elif not only_folders:
                        names.append(entry.name)
    except (OSError, ValueError):
        return text, []
    # upper and lower case only count when they decide
    exact = [name for name in names if name.startswith(start)]
    names = sorted(exact or names, key=str.casefold)
    # names, not paths: letter by letter is right
    common = os.path.commonprefix(names)  # noqa: RUF071
    if len(common) < len(start):
        return text, names
    return text[:len(text) - len(start)] + common, names


class PathPage(InputPage):
    """A line for a file or a folder; ``done(text)`` also gets an empty one."""

    def __init__(self, app, title: str, done, text: str = '', only_folders: bool = True) -> None:
        super().__init__(app, title, done, text)
        self._only_folders = only_folders
        self._names: list[str] = []

    def rows(self, height, columns):
        return [*super().rows(height, columns), Row(),
                *(text_row(f'    {name}', DIM) for name in self._names)][:height]

    def key(self, name):
        if name == 'tab':
            self._text, self._names = complete_path(self._text, self._only_folders)
            if len(self._names) == 1:
                self._names = []
            return True
        if name == 'enter':
            self._finish()
            return True
        self._names = []
        return super().key(name)

    def keys(self):
        return (('tab', 'complete'), ('enter', 'save'), ('esc', 'back'))
