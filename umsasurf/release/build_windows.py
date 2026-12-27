#!/usr/bin/env python3
"""Build the window of ``umsasurf`` as a program that needs no Python, packed as a zip.

    python build_windows.py [--output DIR]

Needs Python 3.10 or later with ``PySide6-Essentials`` and ``pyinstaller``.
PyInstaller builds for the system it runs on: the Windows program comes from
Windows, on Linux the same call makes a program to check the packing.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import platform
import shutil
import sys
import sysconfig
import tempfile
import xml.etree.ElementTree as ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UMSASURF = ROOT / 'umsasurf'
CORE = ROOT / 'script.module.umsa.core'
NAME = 'umsasurf-qt'
# the text of ``qt_licences.py`` for every version of Qt that can be packed
QT_LICENCES = UMSASURF / 'release' / 'licences'
# OpenGL without a graphics card, 20 MB: this window is drawn without OpenGL
_UNUSED = ('opengl32sw.dll',)
_SOURCES = """The sources of the programs in this folder
==========================================

UMSA MAME Surfer {version}
  https://github.com/sparrowred/script.umsa.mame.surfer

Qt {qt} (qtbase, qtsvg and qtimageformats)
  https://download.qt.io/official_releases/qt/{qt_short}/{qt}/submodules/

PySide6 and Shiboken {pyside}
  https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{pyside}-src/

Python {python}
  https://www.python.org/downloads/source/

PyInstaller {pyinstaller}
  https://github.com/pyinstaller/pyinstaller/releases
"""
# standard modules no part of Core can need: tests, Tk, tools for developers
_LEFT_OUT = frozenset((
    '__main__', '_tkinter', 'antigravity', 'ensurepip', 'idlelib', 'lib2to3', 'pydoc_data', 'test',
    'this', 'tkinter', 'turtle', 'turtledemo', 'venv'))
_VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'UMSA MAME Surfer'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('OriginalFilename', '{name}.exe'),
      StringStruct('ProductName', 'UMSA MAME Surfer'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def standard_modules() -> list[str]:
    """Return the names of the standard modules, also those inside of packages.

    Core lies beside the program as files, so PyInstaller does not see what it
    imports, and a newer Core may import something else.
    """

    names = {name for name in sys.stdlib_module_names
             if name not in _LEFT_OUT and '_test' not in name and not name.startswith('_xx')
             and not name.startswith('xx') and importlib.util.find_spec(name) is not None}
    library = Path(sysconfig.get_path('stdlib'))
    for path in library.glob('*/**/*.py'):
        parts = path.relative_to(library).with_suffix('').parts
        if parts[0] in names and '__main__' not in parts and 'test' not in parts:
            names.add('.'.join(parts[:-1] if parts[-1] == '__init__' else parts))
    return sorted(names)


def core_version() -> str:
    """Return the version of the Core add-on, which is also the one of the program."""

    return ElementTree.parse(CORE / 'addon.xml').getroot().get('version', '0')


def build(work: Path, version: str) -> Path:
    """Run PyInstaller below ``work`` and return the folder of the program."""

    from PyInstaller.__main__ import run

    arguments = [
        str(UMSASURF / 'umsasurf_qt.py'), '--name', NAME, '--onedir', '--noupx', '--noconfirm',
        '--log-level', 'WARN', '--distpath', str(work / 'dist'), '--workpath', str(work / 'build'),
        '--specpath', str(work), '--exclude-module', 'umsa_core',
        '--exclude-module', 'umsa_core_python']
    for name in standard_modules():
        arguments += ['--hidden-import', name]
    if sys.platform == 'win32':
        numbers = tuple(([int(part) for part in version.split('.') if part.isdigit()] + [0] * 4)[:4])
        info = work / 'version.txt'
        info.write_text(_VERSION_INFO.format(numbers=numbers, version=version, name=NAME),
                        encoding='utf-8')
        arguments += ['--windowed', '--version-file', str(info)]
    run(arguments)
    return work / 'dist' / NAME


def remove_unused(program: Path) -> None:
    """Delete the libraries PyInstaller always adds and this program never loads."""

    for path in [path for path in program.rglob('*.dll') if path.name in _UNUSED]:
        path.unlink()


def add_core(program: Path) -> None:
    """Copy what ``umsasurf`` uses of Core beside the program, as files that can be exchanged."""

    target = program / 'core'
    shutil.copytree(CORE / 'lib' / 'umsa_core', target / 'lib' / 'umsa_core',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
    shutil.copy2(CORE / 'lib' / 'umsa_core_python.py', target / 'lib')
    (target / 'resources').mkdir()
    shutil.copy2(CORE / 'resources' / 'vgmplay.lua', target / 'resources')


def licence_texts() -> dict[str, Path]:
    """Return the licences of everything in the program by the name they get there.

    Raises:
        FileNotFoundError: One is missing; the program must not be passed on
            without it.
    """

    qt = importlib.metadata.version('PySide6-Essentials')
    python = [Path(folder) / 'LICENSE.txt' for folder in (sys.base_prefix, sysconfig.get_path('stdlib'))]
    pyinstaller = [Path(str(path.locate())) for path in importlib.metadata.files('pyinstaller') or ()
                   if path.name == 'COPYING.txt']
    places = {
        'GPL-3.0.txt': ([ROOT / 'LICENSE'], 'the project'),
        'Python.txt': (python, 'Python'),
        'PyInstaller.txt': (pyinstaller, 'PyInstaller'),
        f'Qt-{qt}.txt': ([QT_LICENCES / f'Qt-{qt}.txt'], f'Qt {qt}: run qt_licences.py'),
    }
    texts = {}
    for name, (paths, owner) in places.items():
        texts[name] = next((path for path in paths if path.is_file()), None)
        if texts[name] is None:
            raise FileNotFoundError(f'there is no licence text of {owner}')
    return texts


def add_texts(program: Path, version: str, licences: dict[str, Path]) -> None:
    """Copy the instructions and the ``licences`` and name the sources."""

    shutil.copy2(UMSASURF / 'release' / 'README.txt', program)
    target = program / 'licences'
    target.mkdir()
    for name, path in licences.items():
        shutil.copy2(path, target / name)
    qt = importlib.metadata.version('PySide6-Essentials')
    (target / 'Sources.txt').write_text(_SOURCES.format(
        version=version, qt=qt, qt_short='.'.join(qt.split('.')[:2]), pyside=qt,
        python=platform.python_version(), pyinstaller=importlib.metadata.version('pyinstaller')),
        encoding='utf-8')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--output', type=Path, default=ROOT / 'dist', help='folder of the zip')
    output = parser.parse_args().output.resolve()
    version = core_version()
    # nobody waits for a build that ends without them
    licences = licence_texts()
    system = 'windows' if sys.platform == 'win32' else sys.platform
    machine = platform.machine().lower().replace('amd64', 'x64')
    with tempfile.TemporaryDirectory(prefix='umsasurf-qt-') as folder:
        program = build(Path(folder), version)
        remove_unused(program)
        add_core(program)
        add_texts(program, version, licences)
        output.mkdir(parents=True, exist_ok=True)
        archive = shutil.make_archive(
            str(output / f'{NAME}-{version}-{system}-{machine}'), 'zip', program.parent, NAME)
    print(archive)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
