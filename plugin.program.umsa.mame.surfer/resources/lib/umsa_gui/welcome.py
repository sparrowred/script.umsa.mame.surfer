"""Welcome text of the first start, shown before the settings open."""

from . import strings as S
from .strings import tr


def welcome_text(mame_exe, version):
    """Return the text with Kodi markup.

    Args:
        mame_exe: MAME executable that was found, ``''`` without one.
        version: Its version, ``''`` when it is unknown.
    """

    if not mame_exe:
        mame = tr(S.WELCOME_MAME_MISSING)
    elif version:
        mame = tr(S.WELCOME_MAME_VERSION, version, mame_exe)
    else:
        mame = tr(S.WELCOME_MAME, mame_exe)
    settings = [mame, tr(S.WELCOME_ARTWORK), tr(S.WELCOME_SUPPORT_FILES)]
    return "[CR][CR]".join([
        tr(S.WELCOME_INTRO),
        "[CR]".join([tr(S.WELCOME_SETTINGS)] + [f"- {line}" for line in settings]),
        tr(S.WELCOME_DOWNLOAD),
        "[CR]".join([tr(S.WELCOME_MAIN_MENU), tr(S.WELCOME_MENU_ENTRIES)]),
    ])


def show_welcome(dialog, mame_exe, version):
    """Show the welcome text and return when it is closed."""

    dialog.textviewer(tr(S.WELCOME_TITLE), welcome_text(mame_exe, version))
