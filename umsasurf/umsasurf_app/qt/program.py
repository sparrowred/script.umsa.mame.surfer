"""Start of the window: options, Core and data, log, first run."""

from __future__ import annotations

import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from ..home import HomeError, activate, find_home, split_options
from .frozen import free_child_processes, program_dir
from .macos import name_menu_bar

EXIT_USAGE = 2
SELF_TEST = '--self-test'
LOG_NAME = 'umsasurf_qt.log'
_TITLE = 'UMSA MAME Surfer'


def main(argv, script_dir: Path) -> int:
    """Show the window on the data that ``umsasurf`` uses too.

    Args:
        argv: ``--portable``, ``--kodi DIR`` or ``--self-test FILE``.
        script_dir: Folder of the entry; unused in the built program.

    Returns:
        Exit code: ``0``, ``1`` when the data cannot be used or the self-test
        found something, ``2`` for wrong arguments or a Core that does not fit.
    """

    unnamed = name_menu_bar(_TITLE)
    app = QApplication(['umsasurf'])
    # the name of the folder for the state of the window
    app.setApplicationName('umsasurf')
    app.setApplicationDisplayName(_TITLE)
    try:
        portable, kodi, rest = split_options(argv)
        if rest and (rest[0] != SELF_TEST or len(rest) != 2):
            raise HomeError(f'unknown option: {rest[0]}')
        home = find_home(program_dir(script_dir), portable, kodi)
        activate(home)
    except HomeError as error:
        QMessageBox.critical(None, _TITLE, str(error))
        return EXIT_USAGE
    if rest:
        from .self_test import run_self_test
        return run_self_test(home, Path(rest[1]))
    return _run_window(app, home, unnamed)


def _run_window(app, home, unnamed: str = '') -> int:
    # Core can be imported only now
    from umsa_core.logging import log
    from umsa_core_python import CoreLog

    from .window import MainWindow
    from .window_state import state_file

    free_child_processes()
    host = home.host()
    with _LogFile(home.temp_dir / LOG_NAME) as lines, CoreLog(lines.write):
        def hook(kind, error, trace) -> None:
            text = ''.join(traceback.format_exception(kind, error, trace))
            log(f'UMSA window: {text}', level='error')

        sys.excepthook = hook
        threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)
        if unnamed:
            log(f'UMSA window: the menu bar shows the name of Python: {unnamed}', level='info')
        try:
            window = MainWindow(host, home.kind, state_file(home), lambda: lines.warnings)
        except Exception as error:  # noqa: BLE001 - without a console only a message tells it
            log(f'UMSA window: the start failed: {traceback.format_exc()}', level='error')
            QMessageBox.critical(None, _TITLE, f'The window cannot open: {error}')
            return 1
        window.show()
        # inside of the event loop, so that every message has the window behind it
        QTimer.singleShot(0, window.prepare)
        return app.exec()


class _LogFile:
    """The log of one run; a folder that cannot be written gives none.

    Attributes:
        warnings: The first line of every warning and error.
    """

    def __init__(self, path: Path) -> None:
        self.warnings: list[str] = []
        self._path = path
        self._stream = None

    def __enter__(self) -> _LogFile:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._stream = open(self._path, 'w', encoding='utf-8', buffering=1)
        except OSError:
            self._stream = None
        return self

    def __exit__(self, *_error) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def write(self, line: str) -> None:
        """Write a line of ``CoreLog``, without the details."""

        level, _colon, text = line.partition(': ')
        if level in ('warning', 'error'):
            self.warnings.append(text.partition('\n')[0])
        if self._stream is not None and not line.startswith('debug'):
            self._stream.write(line + '\n')
