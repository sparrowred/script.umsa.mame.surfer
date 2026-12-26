"""Where Core and the data come from: an installed Kodi add-on or the own folder.

Runs before Core can be imported, so it uses the standard library only.
"""

from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

KODI, PORTABLE, PROFILE = 'kodi', 'portable', 'profile'

CORE_ADDON = 'script.module.umsa.core'
# The number of the Python adapter this program was made for.
INTERFACE = 7
# This file beside the program selects the own folder for good.
PORTABLE_MARKER = 'portable'
_STORE_KODI = ('Packages', 'XBMCFoundation.Kodi_4n2hpmxwrvr6p', 'LocalCache', 'Roaming', 'Kodi')


class HomeError(Exception):
    """No usable Core or no usable option; the text is for the user."""


@dataclass(frozen=True)
class Home:
    """The folders of one run.

    Attributes:
        kind: ``KODI``, ``PORTABLE`` or ``PROFILE`` (a data folder named by the user).
        core_dir: Folder with the ``lib`` and ``resources`` of Core.
        data_dir: Databases and ``settings.xml``.
        temp_dir: Folder of the caches.
    """

    kind: str
    core_dir: Path
    data_dir: Path
    temp_dir: Path

    def with_profile(self, profile: Path) -> Home:
        """Return the same Core with the data of ``profile``."""

        return replace(self, kind=PROFILE, data_dir=profile, temp_dir=_temp_of(profile))

    def host(self):
        """Return the ``PythonHost`` of Core for these folders; only after :func:`activate`."""

        from umsa_core_python import PythonHost
        return PythonHost(self.data_dir, self.temp_dir, settings_writable=self.kind == PORTABLE)


def split_options(argv) -> tuple:
    """Take ``--portable`` and ``--kodi DIR`` out of ``argv``.

    Returns:
        ``(portable, Kodi folder or None, the other arguments)``.

    Raises:
        HomeError: ``--kodi`` has no folder, or both options are given.
    """

    portable, kodi, rest = False, None, []
    args = iter(argv)
    for arg in args:
        if arg == '--':
            rest += [arg, *args]
        elif arg == '--portable':
            portable = True
        elif arg == '--kodi' or arg.startswith('--kodi='):
            folder = arg.partition('=')[2] if '=' in arg else next(args, '')
            if not folder:
                raise HomeError('--kodi needs the folder of a Kodi')
            kodi = Path(folder).expanduser().absolute()
        else:
            rest.append(arg)
    if portable and kodi:
        raise HomeError('--portable and --kodi do not go together')
    return portable, kodi, rest


def find_home(script_dir: Path, portable: bool = False, kodi: Path | None = None) -> Home:
    """Choose Core and data.

    ``--portable``, then ``--kodi``, the marker file, a Kodi with the Core
    add-on, else the own folder.

    Args:
        script_dir: Resolved folder of the program.

    Raises:
        HomeError: The named Kodi has no Core add-on, or there is no Core at all.
    """

    if kodi is not None:
        if not _has_core(kodi):
            raise HomeError(f'{kodi} has no add-on {CORE_ADDON}; the folder of a Kodi is the one '
                            'with "addons" and "userdata"')
        return _kodi_home(kodi)
    if not (portable or (script_dir / PORTABLE_MARKER).exists()):
        for folder in kodi_folders():
            if _has_core(folder):
                return _kodi_home(folder)
    data_dir = script_dir / 'data'
    for core_dir in (script_dir / 'core', script_dir.parent / CORE_ADDON):
        if (core_dir / 'lib' / 'umsa_core').is_dir():
            return Home(PORTABLE, core_dir, data_dir, data_dir / 'temp')
    raise HomeError(f'no Core modules in {script_dir / "core"}'
                    + ('' if portable else ' and no Kodi with the UMSA add-ons; '
                                           '--kodi DIR names its folder'))


def kodi_folders(platform: str = sys.platform, environ=os.environ, user: Path | None = None) -> list:
    """Return the folders where a Kodi of this system keeps ``addons`` and ``userdata``."""

    user = user or Path.home()
    if platform.startswith('win'):
        folders = [Path(environ['APPDATA'], 'Kodi')] if environ.get('APPDATA') else []
        if environ.get('LOCALAPPDATA'):
            folders.append(Path(environ['LOCALAPPDATA'], *_STORE_KODI))
        return folders
    if platform == 'darwin':
        return [user / 'Library' / 'Application Support' / 'Kodi']
    return [user / '.kodi', user / '.var' / 'app' / 'tv.kodi.Kodi' / 'data']


def kodi_temp(folder: Path, platform: str = sys.platform, user: Path | None = None) -> Path:
    """Return the folder ``special://temp`` of the Kodi in ``folder``."""

    if platform.startswith('win'):
        return folder / 'cache'
    if platform == 'darwin' and folder.name != 'portable_data':
        return (user or Path.home()) / '.kodi' / 'temp'
    return folder / 'temp'


def activate(home: Home) -> None:
    """Make Core importable and check that it fits this program.

    Raises:
        HomeError: Core is of another version.
    """

    lib = home.core_dir / 'lib'
    sys.path.insert(0, str(lib))
    number = 0
    if (lib / 'umsa_core_python.py').is_file():
        import umsa_core_python
        number = umsa_core_python.INTERFACE
    if number == INTERFACE:
        return
    older = 'the UMSA add-ons' if number < INTERFACE else 'umsasurf'
    raise HomeError(f'{home.core_dir} does not fit this umsasurf: update {older}, '
                    'or use --portable with the own data of umsasurf')


def _has_core(folder: Path) -> bool:
    return (folder / 'addons' / CORE_ADDON / 'lib' / 'umsa_core').is_dir()


def _kodi_home(folder: Path) -> Home:
    return Home(KODI, folder / 'addons' / CORE_ADDON,
                folder / 'userdata' / 'addon_data' / CORE_ADDON, kodi_temp(folder))


def _temp_of(profile: Path) -> Path:
    """Return the temp folder of the Kodi ``profile`` belongs to, else the one of the system."""

    if profile.parent.name == 'addon_data' and len(profile.parents) > 2:
        temp = kodi_temp(profile.parents[2])
        if temp.is_dir():
            return temp
    return Path(tempfile.gettempdir())
