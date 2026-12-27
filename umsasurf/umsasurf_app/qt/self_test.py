"""Check of a built program: everything it needs is packed. Needs no data."""

from __future__ import annotations

import importlib
import os
import pkgutil
import sys
import traceback
from pathlib import Path

from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QApplication

from ..library.list_rows import SoftwareRows
from .frozen import free_child_processes

_FORMATS = ('png', 'jpeg')


def run_self_test(home, report: Path) -> int:
    """Run the checks, write their result to the file ``report`` and return the exit code."""

    problems = []
    for check in (_core_modules, _picture_formats, _music_script, _window, _child_processes):
        try:
            problems += check(home)
        except Exception:  # noqa: BLE001 - the report shows it
            problems.append(traceback.format_exc())
    python = sys.version.split()[0]
    report.write_text(
        '\n'.join(problems or ['ok']) + f'\nPython {python}, Core in {home.core_dir}\n',
        encoding='utf-8')
    return 1 if problems else 0


def _core_modules(_home) -> list[str]:
    """Import every module of Core: the program holds the standard modules, Core lies beside it."""

    import umsa_core
    problems = []
    for module in pkgutil.walk_packages(umsa_core.__path__, 'umsa_core.'):
        try:
            importlib.import_module(module.name)
        except ImportError as error:
            problems.append(f'{module.name}: {error}')
    return problems


def _picture_formats(_home) -> list[str]:
    known = {bytes(name).decode() for name in QImageReader.supportedImageFormats()}
    return [f'no pictures of the format {name}' for name in _FORMATS if name not in known]


def _music_script(_home) -> list[str]:
    from umsa_core_python import VGMPLAY_SCRIPT
    return [] if VGMPLAY_SCRIPT.is_file() else [f'{VGMPLAY_SCRIPT} is missing']


def _window(home) -> list[str]:
    from .window import MainWindow
    window = MainWindow(home.host(), home.kind)
    window.show()
    window.lists.fill_software(SoftwareRows([
        {'id': 1, 'name': 'First', 'year': '1990', 'company': 'A', 'systems': ('NES',)},
        {'id': 2, 'name': 'Second', 'year': '1991', 'company': 'B', 'systems': ('Arcade', 'NES')}]))
    window.search_field.setText('second')
    QApplication.processEvents()
    shown = [row['name'] for row in window.lists.software.rows.shown]
    window.close()
    return [] if shown == ['Second'] else [f'the list shows {shown}']


def _child_processes(_home) -> list[str]:
    """A child process must not find our libraries."""

    free_child_processes()
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle is None:
        return []
    return [f'{name} still names {bundle}' for name, value in os.environ.items()
            # PyInstaller names its own folder for its own child processes
            if bundle in value and not name.startswith('_PYI_')]
