"""Python adapter of Core: what a program without Kodi needs to run on it.

The counterpart of the Kodi adapter for ``umsasurf`` and other programs of
their own. It uses only Core and the standard library. Texts for the user,
questions and progress stay with the program.
"""

from __future__ import annotations

import os
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Callable

from umsa_core.data_paths import CoreDataPaths
from umsa_core.library import activate_last_filter, open_library
from umsa_core.logging import set_log
from umsa_core.settings import SharedSettings, read_settings_file, write_setting

# The programs compare this number with the one they were made for: it changes
# whenever they need something new of Core or something they use changes.
INTERFACE = 1


class PythonHost:
    """The profile a program without Kodi works on: folders, settings and databases."""

    def __init__(self, data_dir: Path, temp_dir: Path, settings_writable: bool = False) -> None:
        """Name the folders; nothing is read or created.

        Args:
            data_dir: Absolute folder of the databases and the ``settings.xml``.
            temp_dir: Folder of the caches.
            settings_writable: ``False`` when the settings belong to a Kodi.
        """

        self.paths = CoreDataPaths(data_dir)
        self.temp_dir = temp_dir
        self.settings_writable = settings_writable

    @property
    def settings_file(self) -> Path:
        return self.paths.data_dir / "settings.xml"

    def settings(self) -> SharedSettings:
        """Read the settings; an empty ``rom_temp_dir`` becomes ``umsa`` below ``temp_dir``.

        Raises:
            ValueError: The file is no XML.
            OSError: The file cannot be read.
        """

        settings = read_settings_file(self.settings_file)
        if settings.rom_temp_dir:
            return settings
        return replace(settings, rom_temp_dir=str(self.temp_dir / "umsa"))

    def change_setting(self, name: str, text: str) -> None:
        """Store a setting like :func:`umsa_core.settings.write_setting`.

        Raises:
            PermissionError: The settings belong to a Kodi.
            KeyError: There is no such setting.
            ValueError: The value is not allowed, or the file is no XML.
            OSError: The file cannot be written.
        """

        if not self.settings_writable:
            raise PermissionError(f"{self.settings_file} belongs to Kodi")
        os.makedirs(self.paths.data_dir, exist_ok=True)
        write_setting(self.settings_file, name, text)

    def create_databases(self) -> None:
        """Create what is missing beside ``umsa.db`` and update an older ``status.db``.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
            sqlite3.Error: A database cannot be opened or written.
        """

        with closing(open_library(self.paths, self.settings())) as library:
            activate_last_filter(library)


class CoreLog:
    """The log of Core during a ``with`` block: hands lines on or keeps the warnings.

    With ``echo`` every line goes to it at once as ``<level>: <text>``,
    without it the first line of every warning and error is kept.
    """

    def __init__(self, echo: Callable[[str], None] | None = None) -> None:
        self._echo = echo
        self._warnings: list[str] = []

    def __enter__(self) -> CoreLog:
        set_log(self)
        return self

    def __exit__(self, *_error) -> None:
        set_log(None)

    def __call__(self, *args, level: str = "debug") -> None:
        text = " ".join(str(arg) for arg in args)
        if self._echo is not None:
            self._echo(f"{level}: {text}")
        elif level in ("warning", "error"):
            self._warnings.append(text.partition("\n")[0])

    def warnings(self, reason: str = "") -> list[str]:
        """Return the kept lines except the ones that only repeat ``reason``."""

        shown = reason.partition("\n")[0]
        return [line for line in self._warnings if not shown or shown not in line]
