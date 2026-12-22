"""ZIP extraction, ROM building from the software-list XML and clean ROM names."""

import os
import re
from zipfile import BadZipFile, ZipFile

from umsa_core import log
from umsa_core.gb64.names import NFO_MEMBER, SWL_PREFIX
from umsa_core.launch.rom_cache import PART_SUFFIX, _remove_part, _rename, staged_dir
from umsa_core.launch.rom_finder import EXTENSIONS, KEEP_EXTENSIONS, NONMAME
from umsa_core.launch.swl_rom_builder import (
    BUILD_LISTS,
    BuildError,
    build_set,
    check_chip,
    needs_build,
    verify_image,
)
from umsa_core.swl_xml import find_hash_file, load_software

MAX_STEM_LENGTH = 120
_NO_FILES = 'Error: zipfile contains no files.'
# Characters Windows does not allow in a file name, and control characters.
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')

# Lists whose missing hash file was already logged in this run.
_reported: set = set()


class _EmptyArchive(Exception):
    """Raised when the archive holds no file to start."""


class _Plan:
    """The files an extraction of a set from the XML consists of.

    ``files`` is ``[(file name, rom)]`` in launch order (``rom`` is ``None``
    for the built image); ``m3u`` is ``(name, text)`` for a set of several
    disks, ``disks`` the names of the disk files that the m3u lists.
    """

    def __init__(self, files, m3u=None):
        self.files = files
        self.m3u = m3u
        self.disks = [name for name, _rom in files] if m3u else []


def safe_file_stem(text, default=''):
    """Return ``text`` as a file name stem that is valid on every platform.

    Removes the characters Windows rejects and control characters, trailing
    dots and spaces, and cuts at 120 characters. ``default`` is returned when
    nothing is left.
    """

    stem = _UNSAFE.sub('', text or '')[:MAX_STEM_LENGTH].strip().rstrip('. ')
    return stem or default


def _listing(folder):
    """Return the sorted file names of a folder; the first one is the launch file.

    A partial file, left behind when Kodi was killed, is not listed.
    """

    return sorted(name for name in os.listdir(folder) if not name.endswith(PART_SUFFIX))


def _startable(names, swl_name):
    """Return ``names`` without the info file every GB64 archive holds."""

    if not swl_name.startswith(SWL_PREFIX):
        return names
    return [name for name in names if name.upper() != NFO_MEMBER]


def _needs_extension(name, swl_name):
    """Return whether ``name`` lacks an extension the cores of the list accept."""

    extension = os.path.splitext(name)[1].lower()
    return (extension != EXTENSIONS[swl_name]
            and extension not in KEEP_EXTENSIONS.get(swl_name, ()))


def _suffix(name, swl_name):
    """Return the extension of the clean name of the file ``name``."""

    own = os.path.splitext(name)[1]
    if swl_name not in EXTENSIONS or own.lower() in KEEP_EXTENSIONS.get(swl_name, ()):
        return own
    return EXTENSIONS[swl_name]


def _load_software(emurun):
    """Return the XML entry of the set of ``emurun``, ``None`` without a hash file or entry."""

    swl_name = emurun.swl_name
    if swl_name == 'mame' or swl_name in NONMAME:
        return None
    hash_file = find_hash_file(emurun.hash_paths, swl_name)
    if hash_file is None:
        if swl_name not in _reported:
            _reported.add(swl_name)
            log(f'UMSA rom_extractor: no hash file {swl_name}.xml in the hashpath of mame.ini, '
                f'extracting {swl_name} sets as they are', level='warning')
        return None
    software = load_software(hash_file, emurun.set_name)
    if software is None:
        log(f'UMSA rom_extractor: {emurun.set_name} is not in {hash_file}', level='debug')
    return software


def set_needs_build(emurun):
    """Return whether the set of ``emurun`` has to be built from its chips."""

    if emurun.swl_name not in BUILD_LISTS:
        return False
    software = _load_software(emurun)
    return software is not None and needs_build(software, emurun.swl_name)


def _plan(software, emurun):
    """Return the :class:`_Plan` of ``software``, ``None`` when it names no file."""

    swl_name = emurun.swl_name
    stem = safe_file_stem(emurun.description, emurun.set_name)
    roms = [rom for part in software.parts for area in part.dataareas
            for rom in area.roms if rom.name]
    if not roms:
        return None
    if needs_build(software, swl_name):
        return _Plan([(stem + _suffix(roms[0].name, swl_name), None)])
    if len(roms) == 1:
        return _Plan([(stem + _suffix(roms[0].name, swl_name), roms[0])])
    # the extension stays last: the .m3u, FS-UAE and the cores pick the format by it
    files = []
    for index, rom in enumerate(roms):
        base, extension = os.path.splitext(rom.name)
        if index == 0 and swl_name in EXTENSIONS and _needs_extension(rom.name, swl_name):
            extension = EXTENSIONS[swl_name]
        files.append((f'{stem} ({base}){extension}', rom))
    if len(software.parts) > 1:
        names = [name for name, _rom in files]
        return _Plan(files, (stem + '.m3u', '\n'.join(names) + '\n'))
    return _Plan(files)


def _member_reader(set_zip, parent):
    """Return ``open_member(name, crc)`` reading the set's ZIP, then the parent's."""

    paths = [set_zip]
    if parent:
        paths.append(os.path.join(os.path.dirname(set_zip), parent + '.zip'))

    def open_member(name, crc):
        for path in paths:
            if not os.path.isfile(path):
                continue
            with ZipFile(path) as archive:
                infos = archive.infolist()
                match = next((i for i in infos if crc and int(crc, 16) == i.CRC), None)
                match = match or next((i for i in infos if i.filename == name), None)
                if match is not None:
                    return archive.read(match)
        raise BuildError(f'{name} is neither in {set_zip} nor in its parent')

    return open_member


def _read_file(path):
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except OSError:
        return None


def _is_current(path, software, swl_name, rom):
    """Return whether the file ``path`` holds what the XML says."""

    data = _read_file(path)
    if data is None:
        return False
    if rom is None:
        return verify_image(software, swl_name, data)
    try:
        check_chip(rom, data, rom.size)
    except BuildError:
        return False
    return True


def _write(path, data):
    """Write ``data`` to ``path`` through ``path + '.part'``, which never stays behind."""

    part = path + PART_SUFFIX
    try:
        with open(part, 'wb') as handle:
            handle.write(data if isinstance(data, bytes) else data.encode('utf-8'))
        _rename(os.replace, part, path)
    except BaseException:
        _remove_part(part)
        raise


def _ensure_files(folder, plan, software, emurun, written):
    """Make the files of ``plan`` in ``folder`` match the XML.

    A file that is missing or does not match is built or extracted again and
    replaced under its name; matching files and every other file are not
    touched. The names that were written are appended to ``written``.

    Raises:
        BuildError: A chip is missing or does not match the XML.
    """

    open_member = _member_reader(emurun.zips[0], software.cloneof)
    for name, rom in plan.files:
        path = os.path.join(folder, name)
        if _is_current(path, software, emurun.swl_name, rom):
            continue
        if rom is None:
            data = build_set(software, open_member, emurun.swl_name)
        else:
            data = open_member(rom.name, rom.crc)
            check_chip(rom, data, rom.size)
        _write(path, data)
        written.append(name)
    if plan.m3u:
        path = os.path.join(folder, plan.m3u[0])
        current = _read_file(path)
        if current is None or current.decode('utf-8', 'replace') != plan.m3u[1]:
            _write(path, plan.m3u[1])
            written.append(plan.m3u[0])


def _extract_plain(folder, zip_file, swl_name, stem):
    """Extract ``zip_file`` into ``folder``; one file gets the clean name."""

    with ZipFile(zip_file) as archive:
        archive.extractall(folder)
    names = _listing(folder)
    if not _startable(names, swl_name):
        raise _EmptyArchive(zip_file)
    if len(names) == 1:
        target = stem + _suffix(names[0], swl_name)
    elif swl_name in EXTENSIONS and _needs_extension(names[0], swl_name):
        target = names[0] + EXTENSIONS[swl_name]
    else:
        return
    os.rename(os.path.join(folder, names[0]), os.path.join(folder, target))


def _fill_new(staging, plan, software, emurun):
    """Fill the new folder from the XML plan, else (also on a failure) by plain extraction."""

    written = []
    if plan is not None:
        try:
            _ensure_files(staging, plan, software, emurun, written)
            return
        except BuildError as error:
            log(f'UMSA rom_extractor: cannot build {emurun.swl_name}/{emurun.set_name} '
                f'from the XML, extracting the files as they are: {error}', level='warning')
            for name in written:
                os.remove(os.path.join(staging, name))
    _extract_plain(staging, emurun.zips[0], emurun.swl_name,
                   safe_file_stem(emurun.description, emurun.set_name))


def _launch_files(folder, plan, swl_name):
    """Return the names of the files of ``folder`` that can be started, the launch file first.

    The disks an m3u lists are left out: the m3u stands for them.
    """

    names = _startable(_listing(folder), swl_name)
    if plan is None:
        return names
    if plan.m3u and plan.m3u[0] in names:
        names = [name for name in names if name not in plan.disks]
    launch = plan.m3u[0] if plan.m3u else plan.files[0][0]
    if launch in names:
        names.remove(launch)
        names.insert(0, launch)
    return names


def existing_files(emurun):
    """Return the file names in ``emurun.folder``, the launch file first; ``None`` when there are none.

    Lists the temp folder of an earlier extraction (or a patched ROM put there)
    without touching it; the disks of an ``.m3u`` and the GB64 info file are left out.
    """

    folder = emurun.folder
    if not folder or not os.path.isdir(folder) or not os.listdir(folder):
        return None
    software = _load_software(emurun)
    plan = _plan(software, emurun) if software is not None else None
    return _launch_files(folder, plan, emurun.swl_name) or None


def extract_rom(emurun):
    """Extract or build the ROM of the first ROM zip of ``emurun`` into ``emurun.folder``.

    With the hash file of the list (``emurun.hash_paths``) the files are made
    as the software-list XML says: chips are assembled into one image, files
    get the name of the game, disk sets an ``.m3u``. A failure there falls
    back to the plain extraction. A new folder is filled through
    :func:`umsa_core.launch.rom_cache.staged_dir`, so it only exists once complete.
    An existing folder is never deleted: the files UMSA expects are checked
    against the XML and replaced when they differ, every other file stays;
    without an XML entry the folder is reused as it is.
    ``emurun.extract_files`` gets the file names, the launch file first.

    Returns:
        ``''`` on success, else an error text.
    """
    folder = emurun.folder
    if os.path.isdir(folder) and not os.listdir(folder):
        # Leftover of an extraction that produced nothing.
        os.rmdir(folder)

    software = _load_software(emurun)
    plan = _plan(software, emurun) if software is not None else None
    try:
        if not os.path.exists(folder):
            with staged_dir(folder) as staging:
                _fill_new(staging, plan, software, emurun)
        elif plan is not None:
            try:
                _ensure_files(folder, plan, software, emurun, [])
            except BuildError as error:
                log(f'UMSA rom_extractor: cannot check {folder} against the XML, '
                    f'reusing it: {error}', level='warning')
    except BadZipFile:
        return "Error: zipfile extraction was unsuccessful."
    except _EmptyArchive:
        return _NO_FILES
    except OSError as error:
        log(f"UMSA Emu: could not extract {emurun.zips[0]}: {error}",
            level='warning')
        return f"Error: zipfile extraction failed: {error}"
    files = _launch_files(folder, plan, emurun.swl_name)
    if not files:
        return _NO_FILES
    emurun.extract_files = files
    return ""
