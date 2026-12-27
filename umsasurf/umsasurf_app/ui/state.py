"""How the user left the UI, in a small file."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from umsa_core.logging import log

from ..home import PORTABLE, Home

FILE_NAME = 'umsasurf_ui.json'
# only kept while the program runs
_NOT_STORED = ('search_text', 'library_line')


def state_file(home: Home, platform: str = sys.platform, environ=os.environ,
               user: Path | None = None) -> Path:
    """Return the file of the UI: beside the own data, never in the folder of a Kodi."""

    if home.kind == PORTABLE:
        return home.data_dir / FILE_NAME
    user = user or Path.home()
    if platform.startswith('win'):
        folder = Path(environ.get('APPDATA') or user / 'AppData' / 'Roaming')
    elif platform == 'darwin':
        folder = user / 'Library' / 'Application Support'
    else:
        folder = Path(environ.get('XDG_CONFIG_HOME') or user / '.config')
    return folder / 'umsasurf' / FILE_NAME


class UiState:
    """Texts by name; what cannot be read counts as missing."""

    def __init__(self, path: Path | None = None) -> None:
        """Read ``path``; ``None`` remembers only until the end of the program."""

        self._path = path
        self._values: dict = {}
        if path is None:
            return
        try:
            values = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            log(f'UMSA terminal: {path} cannot be read: {error}', level='warning')
            return
        if isinstance(values, dict):
            self._values = {name: text for name, text in values.items() if isinstance(text, str)}

    def text(self, name: str) -> str:
        """Return a text, ``''`` without one."""

        return self._values.get(name, '')

    def update(self, values: dict) -> None:
        self._values.update(values)

    def write(self) -> None:
        """Save the texts; a file that cannot be written is only logged."""

        if self._path is None:
            return
        values = {name: text for name, text in self._values.items() if name not in _NOT_STORED}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(values, indent=1, ensure_ascii=False), encoding='utf-8')
        except OSError as error:
            log(f'UMSA terminal: {self._path} cannot be written: {error}', level='warning')
