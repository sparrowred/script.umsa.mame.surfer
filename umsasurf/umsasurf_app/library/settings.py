"""The settings of the profile and the programs they name."""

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
