"""How the user left the window, in an ini file."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QSettings, QStandardPaths
from umsa_core.logging import log

from ..home import PORTABLE, Home

FILE_NAME = 'umsasurf_qt.ini'


def state_file(home: Home) -> Path:
    """Return the file for the window: beside the own data, never in the folder of a Kodi."""

    if home.kind == PORTABLE:
        return home.data_dir / FILE_NAME
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    return Path(folder) / FILE_NAME


class WindowState:
    """Texts and states of widgets by name; what cannot be read counts as missing."""

    def __init__(self, path: Path | None) -> None:
        """Read ``path``; ``None`` remembers nothing."""

        self._path = path
        self._settings = None if path is None else QSettings(str(path), QSettings.Format.IniFormat)

    def text(self, name: str) -> str:
        """Return a text, ``''`` without one."""

        value = self._value(name)
        return value if isinstance(value, str) else ''

    def state(self, name: str) -> QByteArray:
        """Return the state of a widget, an empty one without it: ``restoreState`` refuses that."""

        value = self._value(name)
        return value if isinstance(value, QByteArray) else QByteArray()

    def write(self, values: dict) -> None:
        """Save ``values``, texts or states by name; a file that cannot be written is only logged."""

        if self._settings is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            log(f'UMSA window: {self._path} cannot be written: {error}', level='warning')
            return
        for name, value in values.items():
            self._settings.setValue(name, value)
        self._settings.sync()
        if self._settings.status() == QSettings.Status.AccessError:
            log(f'UMSA window: {self._path} cannot be written', level='warning')

    def _value(self, name: str):
        return None if self._settings is None else self._settings.value(name)
