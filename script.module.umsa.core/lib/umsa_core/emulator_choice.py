"""Choose the emulator a click on a set starts."""

MAME_EMULATOR = {'exe': 'mame', 'name': 'MAME'}
RETROPLAYER_EMULATOR = {'exe': 'kodi', 'name': 'Retroplayer'}


def auto_emulator(mame_available: bool) -> dict:
    """Return a copy of the MAME entry when MAME exists, else of the RetroPlayer entry."""

    return dict(MAME_EMULATOR if mame_available else RETROPLAYER_EMULATOR)
