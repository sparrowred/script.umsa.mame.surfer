"""The emulators of one set as window and terminal offer them."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.launch.emulator_choice import SCOPE_SET, default_emulator, emulator_link
from umsa_core.library import open_profile

from .emulators import start_choices
from .settings import emulation_paths


@dataclass(frozen=True)
class EmulatorChoices:
    """The emulators a set can start with.

    Attributes:
        rows: Those of ``start_choices``, the default one first.
        default: Name of the stored or automatic default; RetroPlayer is not in ``rows``.
        scope: ``emulator_choice.SCOPE_*`` of the stored default, ``None`` without one.
        configured: All configured emulators, also those of other lists.
        start_mode: The setting ``emulation_start``, for a new emulator.
    """

    rows: list
    default: str
    scope: str | None
    configured: list
    start_mode: int

    @property
    def others(self) -> list:
        """The configured emulators that are not offered for the set."""

        offered = {row.get('id') for row in self.rows}
        return [row for row in self.configured if row['id'] not in offered]


def read_choices(host, actset, change=None) -> EmulatorChoices:
    """Return the emulators of ``actset``, after ``change(profile)`` wrote something.

    Raises:
        ProfileError: A database cannot be used.
        ValueError: The settings are no XML.
        OSError: The settings cannot be read.
        sqlite3.Error: ``status.db`` cannot be read or, for ``change``, is locked.
    """

    settings = host.settings()
    with open_profile(host.paths, write_status=change is not None) as profile:
        if change is not None:
            change(profile)
        return emulator_choices(profile.emulators, settings, actset)


def emulator_choices(emulators, settings, actset) -> EmulatorChoices:
    """Return the emulators of ``actset``; ``emulators`` is the ``EmulatorRepository``."""

    mame_available = bool(emulation_paths(settings).mame_exe)
    default, scope = default_emulator(actset, emulators, mame_available)
    return EmulatorChoices(
        start_choices(actset, emulators, mame_available), default['name'], scope,
        emulators.get_emulators(), settings.emulation_start)


def list_name(actset) -> str:
    """Return the name of all games ``actset`` shares its emulators with."""

    (kind, name), = emulator_link(actset).items()
    return f'the MAME driver {name}' if kind == 'source' else f'the list {name}'


def default_text(actset, choices: EmulatorChoices) -> str:
    """Return the line that tells which default is stored, and for what."""

    if choices.scope is None:
        return 'No default is stored.'
    of = 'this set' if choices.scope == SCOPE_SET else f'all games of {list_name(actset)}'
    return f'Default of {of}: {choices.default}'
