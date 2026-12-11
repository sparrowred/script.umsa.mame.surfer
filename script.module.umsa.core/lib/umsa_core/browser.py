"""Opening a web address in the default browser of the desktop.

The browser belongs to the OS user that runs Kodi; Kodi may stay in front
(fullscreen), so the user has to switch windows.
"""

from __future__ import annotations

import os
import webbrowser

from .desktop import desktop_session
from .logging import log

# text browsers need a terminal: nothing Kodi can show
_CONSOLE_BROWSERS = ("lynx", "w3m", "links", "elinks", "www-browser")


def browser_available() -> bool:
    """Return whether :func:`open_in_browser` can show a window.

    Needs a desktop session (on Linux an X11 or Wayland display) and a
    graphical browser known to :mod:`webbrowser`; console browsers do not
    count. Checked at call time, a desktop session can start later.
    """

    if not desktop_session():
        return False
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    name = os.path.basename(str(getattr(browser, "name", "") or ""))
    return name not in _CONSOLE_BROWSERS


def open_in_browser(url: str) -> bool:
    """Open ``url`` in a new tab or window of the default browser.

    Never raises for a browser that cannot be started.

    Returns:
        ``False`` (and a logged warning) when the browser cannot be started or
        reports a failure, else ``True``.

    Raises:
        ValueError: ``url`` is not an ``https://`` address (programmer error).
    """

    if not url.startswith("https://"):
        raise ValueError(f"only https URLs are opened: {url!r}")
    try:
        return bool(webbrowser.open(url, new=2))
    except (webbrowser.Error, OSError) as error:
        log(f"UMSA browser: could not open {url!r}: {error}", level="warning")
        return False
