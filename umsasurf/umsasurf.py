#!/usr/bin/env python3
"""Search the UMSA game database, start games and export ROMs outside Kodi.

Only the start: chooses where Core comes from and runs the package
``umsasurf_app``.
"""

import sys
from pathlib import Path

from umsasurf_app.home import HomeError, activate, find_home, split_options
from umsasurf_app.terminal.output import usage_error


def main(argv=None) -> int:
    """Run the command line ``argv`` and return the exit code (``umsasurf_app.main``)."""

    try:
        portable, kodi, rest = split_options(sys.argv[1:] if argv is None else argv)
        home = find_home(Path(__file__).resolve().parent, portable, kodi)
        activate(home)
    except HomeError as error:
        return usage_error(str(error))
    # Core can be imported only now
    from umsasurf_app.main import main as run
    return run(rest, home)


if __name__ == '__main__':
    raise SystemExit(main())
