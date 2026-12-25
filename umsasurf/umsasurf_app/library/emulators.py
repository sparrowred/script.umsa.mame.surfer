"""The emulators a set can start with."""

from umsa_core.launch.emulator_choice import SCOPE_SOURCE, list_scope


def usable_emulators(actset, emulators, mame_available: bool) -> tuple:
    """Return ``(names of the built-in ones, rows of the configured ones)`` for ``actset``.

    ``emulators`` is the ``EmulatorRepository`` of the profile.
    """

    linked = (emulators.get_emulators(source=actset['source'])
              if list_scope(actset) == SCOPE_SOURCE
              else emulators.get_emulators(swl_name=actset['swl_name']))
    builtin = ['mame'] if mame_available else []
    if actset['swl_name'] == 'exodos':
        builtin += ['exodos', 'exodos_alt']
    return builtin, linked
