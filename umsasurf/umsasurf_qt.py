#!/usr/bin/env python3
"""The window of ``umsasurf``: the UMSA software list on the desktop.

Only the start; needs the package ``PySide6-Essentials``. The Windows
program is built from this file (``release/build_windows.py``).
"""

import sys
from pathlib import Path


def main(argv=None) -> int:
    """Show the window and return the exit code (``umsasurf_app.qt.program``)."""

    try:
        from umsasurf_app.qt.program import main as run
    except ModuleNotFoundError as error:
        if error.name != 'PySide6':
            raise
        print('umsasurf_qt needs PySide6: python3 -m pip install PySide6-Essentials', file=sys.stderr)
        return 2
    return run(sys.argv[1:] if argv is None else argv, Path(__file__).resolve().parent)


if __name__ == '__main__':
    raise SystemExit(main())
