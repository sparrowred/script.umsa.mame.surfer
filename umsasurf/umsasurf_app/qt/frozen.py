"""What is different in the program built by PyInstaller. Standard library only."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# set by the start of a PyInstaller program for its own Qt and libraries
_OWN_VARIABLES = ('QT_PLUGIN_PATH', 'QML2_IMPORT_PATH')
_SEARCH_PATHS = ('PATH', 'LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH')


def program_dir(script_dir: Path) -> Path:
    """Return the folder of the program: that of the executable, from the source ``script_dir``."""

    return Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else script_dir


def free_child_processes(environ=os.environ) -> None:
    """Take our libraries out of what an emulator inherits.

    Otherwise it could load the Qt or the C++ runtime of this program instead
    of its own. Call it after all modules are imported. Does nothing when the
    program runs from the source.
    """

    bundle = getattr(sys, '_MEIPASS', None)
    if bundle is None:
        return
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # type: ignore[attr-defined]  # Windows only
    for name in _OWN_VARIABLES:
        if environ.get(name, '').startswith(bundle):
            del environ[name]
    for name in _SEARCH_PATHS:
        if name not in environ:
            continue
        # the start keeps the value of the user in <name>_ORIG
        value = environ.pop(f'{name}_ORIG', environ[name])
        folders = [folder for folder in value.split(os.pathsep) if not _below(folder, bundle)]
        if folders:
            environ[name] = os.pathsep.join(folders)
        else:
            del environ[name]


def _below(folder: str, bundle: str) -> bool:
    folder, bundle = (os.path.normcase(os.path.normpath(path)) if path else ''
                      for path in (folder, bundle))
    return folder == bundle or folder.startswith(bundle + os.sep)
