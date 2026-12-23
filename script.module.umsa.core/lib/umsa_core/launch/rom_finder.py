"""Find the ROM zips and CHDs of a set in the MAME rompath or the non-MAME folders."""

import os
import posixpath

from ..logging import log

NONMAME = ('exodos', 'gb64_quik', 'gb64_cart', 'gb64_cass', 'gb64_flop', 'whdload_games', 'whdload_demos')
EXTENSIONS = {
    'snes': '.sfc',
    'gameboy': '.gb',
    'gbcolor': '.gbc',
    'gba': '.gba',
    'n64': '.n64',
    'n64dd': '.ndd',
    'nes': '.nes',
    'vboy': '.vb',
    'megadriv': '.md',
    '32x': '.32x',
    'sms': '.sms',
    'gamegear': '.gg',
    'sg1000': '.sg',
    'pico': '.pco',
    'a2600': '.a26',
    'a5200': '.a52',
    'a7800': '.a78',
    'lynx': '.lnx',
    'ngp': '.ngp',
    'ngpc': '.ngc',
    'wswan': '.ws',
    'wscolor': '.wsc',
    'pokemini': '.min',
    'vectrex': '.vec',
    'channelf': '.chf',
    'sgx': '.sgx',
    'coleco': '.col',
    'svision': '.sv',
    'jaguar': '.j64',
    'videopac': '.bin',
    'msx1_cart': '.rom',
    'msx2_cart': '.rom',
}
# Extensions a list's cores already accept: a start file that has one keeps its name.
_MSX_KEEP = ('.rom', '.dsk', '.mx1', '.mx2', '.cas')
KEEP_EXTENSIONS = {
    'msx1_cart': _MSX_KEEP,
    'msx2_cart': _MSX_KEEP,
}


def _software_chds(emurun, rom_paths):
    """Return the CHDs of a software-list set disc by disc, the chosen disc first.

    A disc is looked for in every rompath, in the folder of the set and of its
    parent (merged sets). Without a file of the chosen disc the list is empty:
    another disc must not start in its place.
    """

    names = []
    for row in emurun.disks or []:
        try:
            name = row['disk']
        except (KeyError, IndexError, TypeError):
            continue
        if name:
            names.append(name)
    if emurun.disc:
        names.sort(key=lambda name: name != emurun.disc)

    folders = [emurun.set_name]
    if emurun.set_clone:
        folders.append(emurun.set_clone)
    chds = []
    for name in names:
        files = [os.path.join(path, emurun.swl_name, folder, f'{name}.chd')
                 for path in rom_paths for folder in folders]
        found = [file for file in files if os.path.isfile(file)]
        if not found and name == emurun.disc:
            log(f'UMSA rom_finder: no CHD of the chosen disc {name!r} of '
                f'{emurun.swl_name}/{emurun.set_name}', level='warning')
            return []
        chds.extend(found)
    return chds


def find_roms(emurun, rom_paths):
    """Set ``emurun.zips`` and ``emurun.chds`` from the MAME rompath.

    ``emurun`` needs ``swl_name``, ``set_name`` and optionally ``set_clone``,
    ``disks`` and ``disc``. MAME CHDs are found by listing the set directories,
    because umsa.db has no file names for them; software-list CHDs use the
    disk names of ``emurun.disks``. When the chosen ``emurun.disc`` has no
    file, no CHD is found.

    Returns:
        The first zip for a software-list set (VGM uses it), else ``None``.
    """
    zips, chds = [], []
    swl_name = emurun.swl_name
    set_name = emurun.set_name
    set_clone = emurun.set_clone

    zip_name = set_name + '.zip' if swl_name == 'mame' else os.path.join(swl_name, set_name + '.zip')

    if swl_name == 'mame':
        set_dirs = [set_name]
        if set_clone and set_clone != set_name:
            set_dirs.append(set_clone)
        seen_chds = set()
        for path in rom_paths:
            for directory_name in set_dirs:
                chd_dir = os.path.join(path, directory_name)
                try:
                    with os.scandir(chd_dir) as entries:
                        for entry in sorted(
                            entries, key=lambda item: (item.name.casefold(), item.name)
                        ):
                            if (
                                entry.name.lower().endswith('.chd')
                                and entry.is_file()
                                and entry.path not in seen_chds
                            ):
                                chds.append(entry.path)
                                seen_chds.add(entry.path)
                except (FileNotFoundError, NotADirectoryError):
                    continue
    else:
        chds = _software_chds(emurun, rom_paths)

    for path in rom_paths:
        zip_file = os.path.join(path, zip_name)
        if os.path.isfile(zip_file):
            zips.append(zip_file)

    emurun.zips = zips
    emurun.chds = chds

    return zips[0] if swl_name != 'mame' and zips else None


def _exodos_script(dospath, app_path):
    """Return the name of the game script in the eXoDOS folder ``dospath``.

    The script of ``app_path`` (stored mapping) wins, matched exactly or
    case-insensitively. Without a mapping or a match the first sorted ``.bat``
    that is neither an installer nor an exception script is taken. ``''`` when
    the folder is missing or has no script.
    """

    if not os.path.isdir(dospath):
        return ''
    dosfiles = sorted(os.listdir(dospath))
    wanted = posixpath.basename(app_path or '')
    if wanted:
        if wanted in dosfiles:
            return wanted
        matches = [name for name in dosfiles if name.lower() == wanted.lower()]
        if len(matches) == 1:
            return matches[0]
        log(f'UMSA rom_finder: eXoDOS script {wanted!r} not found in {dospath}, using the first script', level='debug')
    for name in dosfiles:
        if '.bat' in name and not any(x in name for x in ('install', 'exception')):
            return name
    return ''


def _exodos_dos_folder(root, set_name, app_path):
    """Return the ``!dos`` folder of an eXoDOS game below the eXoDOS ``root``.

    The folder of ``app_path`` (stored mapping) wins when it exists: its
    spelling is the one on disk, the set name may differ in case. Else
    ``eXo/eXoDOS/!dos/<set_name>``.
    """

    folder = posixpath.dirname(app_path or '')
    if folder:
        mapped = os.path.join(root, folder)
        if os.path.isdir(mapped):
            return mapped
    return os.path.join(root, 'eXo/eXoDOS/!dos/', set_name)


def _exodos_archive(root, script, zip_name):
    """Return the game archive in ``eXo/eXoDOS/`` below the eXoDOS ``root``, ``''`` if none.

    The archive named like the game ``script`` comes first, then the
    ``zip_name`` stored by the eXoDOS scan, which needs no ``!dos`` folder.
    """

    candidates = []
    if script:
        candidates.append(os.path.splitext(os.path.basename(script))[0] + '.zip')
    if zip_name and zip_name not in candidates:
        candidates.append(zip_name)
    for name in candidates:
        path = os.path.join(root, 'eXo/eXoDOS/', name)
        if os.path.isfile(path):
            return path
    log(f'UMSA rom_finder: no eXoDOS archive of {candidates!r} below {root}', level='debug')
    return ''


def gb64_archive(root, set_name, zip_path=''):
    """Return the archive of a GB64 game below the GB64 ``root``.

    ``zip_path`` is the archive stored by the GB64 scan (relative to
    ``root``); it wins when the file exists, else ``Games/<set_name>.zip``.
    """
    if zip_path:
        stored = os.path.join(root, zip_path)
        if os.path.isfile(stored):
            return stored
        log(f'UMSA rom_finder: stored GB64 archive {stored} missing, using Games/{set_name}.zip')
    return os.path.join(root, 'Games', set_name + '.zip')


def whdload_name(emurun):
    """Return the archive of a WHDLoad set below the WHDLoad root, ``''`` without a description.

    ``<games|demos>/<first character>/<name>.lha``; the name comes from
    ``description`` (demos add ``_<publisher>``), a leading digit goes to
    the folder ``0``.
    """

    swl_name = emurun.swl_name or ''
    filename = (emurun.description or '').replace(', ', '_')
    filename = filename.replace('(', '_').replace(')', '').replace(' ', '')
    if not filename:
        return ''
    filename = filename[0] + '/' + filename
    if filename[0].isnumeric():
        filename = '0' + filename[1:]
    if 'demo' in swl_name:
        filename = filename + '_' + (emurun.publisher or '')
    return swl_name.split('_')[-1] + '/' + filename + '.lha'


def relative_name(emurun):
    """Return the archive of the set below the root of its collection, ``''`` when unknown.

    A ``/``-separated path: ``<set>.zip`` (MAME), ``<swl>/<set>.zip``
    (software list), the GB64 archive below ``Games``, the eXoDOS archive
    stored by the scan, the WHDLoad ``.lha`` (:func:`whdload_name`).
    """

    swl_name = emurun.swl_name or ''
    set_name = emurun.set_name or ''
    if not swl_name or not set_name:
        return ''
    if swl_name == 'exodos':
        return emurun.exodos_zip_name or ''
    if swl_name.startswith('gb64_'):
        stored = (emurun.gb64_zip_path or '').replace('\\', '/')
        if stored.startswith('Games/'):
            return stored[len('Games/'):]
        return stored or set_name + '.zip'
    if 'whdload' in swl_name:
        return whdload_name(emurun)
    if swl_name == 'mame':
        return set_name + '.zip'
    return f'{swl_name}/{set_name}.zip'


def cached_archive(emurun, layout):
    """Return the archive of the set in the ROM cache ``layout``, ``None`` when it is not there.

    A downloaded archive (:mod:`umsa_core.launch.rom_download`) lies where the ROM
    cache puts its copy (``CacheLayout.archive_path``).
    """

    relative = relative_name(emurun)
    if not relative:
        return None
    path = layout.archive_path(
        emurun.swl_name, emurun.set_name, posixpath.basename(relative), emurun.source)
    return path if os.path.isfile(path) else None


def use_cached_archive(emurun, layout):
    """Take the archive from the ROM cache when the search found no file; return whether it did."""

    if emurun.zips or emurun.chds:
        return False
    cached = cached_archive(emurun, layout)
    if cached is None:
        return False
    log(f'UMSA rom_finder: {emurun.swl_name}/{emurun.set_name} found in the ROM cache: '
        f'{cached}', level='debug')
    emurun.zips = [cached]
    return True


def find_nonmame_roms(emurun, nonmame_paths, exodos_shell=''):
    """Set ``emurun.zips`` (and for eXoDOS ``emu_exe``) for a non-MAME set.

    Args:
        emurun: Needs ``swl_name``, ``set_name``; WHDLoad also
            ``description`` and ``publisher``.
        nonmame_paths: Roots by ``'exodos'``, ``'gb64'`` and ``'whdload'``.
        exodos_shell: ``'shell'`` or ``'alt'`` selects the eXoDOS launcher.
    """
    zips, chds = [], []
    filename = ''

    swl_name = emurun.swl_name or ''
    set_name = emurun.set_name or ''

    if swl_name == 'exodos':
        root = nonmame_paths.get('exodos', '')
        dospath = _exodos_dos_folder(root, set_name, emurun.exodos_app_path)
        shellname = ''
        if os.path.isdir(dospath):
            shellname = _exodos_script(dospath, emurun.exodos_app_path)
            if exodos_shell == 'alt':
                emurun.emu_exe = os.path.join(dospath, 'Extras/Alternate Launcher.bat')
            elif exodos_shell == 'shell':
                emurun.emu_exe = os.path.join(dospath, shellname)
        filename = _exodos_archive(root, shellname, emurun.exodos_zip_name)
    elif 'gb64_' in swl_name:
        filename = gb64_archive(nonmame_paths.get('gb64', ''), set_name, emurun.gb64_zip_path)
    elif 'whdload' in swl_name:
        relative = whdload_name(emurun)
        if relative:
            filename = os.path.join(nonmame_paths.get('whdload', ''), relative)

    # Not found: zips stays empty, the caller warns.
    if os.path.isfile(filename):
        zips.append(filename)

    emurun.zips = zips
    emurun.chds = chds
