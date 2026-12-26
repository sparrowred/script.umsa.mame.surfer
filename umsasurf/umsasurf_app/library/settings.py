"""The settings of the profile and the programs they name."""

import shutil
import sys
from pathlib import Path

from umsa_core.settings import EmulationPaths

from ..errors import UsageError


def read_settings(host):
    """Return the ``SharedSettings`` of ``host`` (``PythonHost``).

    Raises:
        UsageError: They cannot be read.
    """

    try:
        return host.settings()
    except (OSError, ValueError) as error:
        raise UsageError(f'the settings cannot be read: {error}') from error


def emulation_paths(settings) -> EmulationPaths:
    """Return the programs and folders of ``settings`` on this computer."""
    return EmulationPaths.from_core(settings, sys.platform, str(Path.home()))


def full_path(text: str) -> str:
    """Return ``text`` as absolute path; the bare name of a program is looked up in the PATH."""

    path = Path(text).expanduser()
    if path.name == text and not path.exists():
        return shutil.which(text) or str(path.absolute())
    return str(path.absolute())


def setting_text(value) -> str:
    """Return the value of a setting as ``PythonHost.change_setting`` takes it."""

    return str(value).lower() if isinstance(value, bool) else str(value)
