"""Desktop session check and opening a file with the program of the operating system."""

from __future__ import annotations

import os
import subprocess
import sys

from .logging import log
from .process import launch_popen


def desktop_session() -> bool:
    """Return whether a program with a window can be shown.

    Windows and macOS always can; Linux needs an X11 or Wayland display;
    anything else (Android, a bare console) cannot.
    """

    if sys.platform in ("win32", "darwin"):
        return True
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return False


def open_with_default_program(path: str) -> bool:
    """Open the local file ``path`` with the default program of the desktop.

    The program runs on its own: nothing waits for it and its output is
    discarded. Never raises.

    Returns:
        ``False`` (and a logged warning) when ``path`` is not a local file or
        the program cannot be started, else ``True``.
    """

    if not os.path.isfile(path):
        log(f"UMSA desktop: {path!r} is not a local file", level="warning")
        return False
    try:
        if sys.platform == "win32":
            os.startfile(path)
        else:
            program = "open" if sys.platform == "darwin" else "xdg-open"
            launch_popen(
                [program, path], None, hide_console=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as error:
        log(f"UMSA desktop: could not open {path!r}: {error}", level="warning")
        return False
    return True
