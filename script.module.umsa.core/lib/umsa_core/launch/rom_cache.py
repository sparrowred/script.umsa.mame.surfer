"""ROM cache in the temp folder: extracted sets and copies of ROM zips and CHDs.

Copies are laid out like a MAME rompath and made only while the setting
``rom_cache`` is on. A cache entry only exists once it is complete. MARP
replays and the eXoDOS launcher never use the cache; MAME uses it only for
the sets of its machine index (:func:`cache_mame_roms`).
"""

import os
import shutil
from contextlib import contextmanager
from time import monotonic, sleep
from zipfile import BadZipFile, ZipFile

from umsa_core import log
from umsa_core import process as process_module
from umsa_core.abort import ShutdownRequested, resolve_wait
from umsa_core.mame_xml import required_disks, required_zips
from umsa_core.swl_xml import find_hash_file, load_software

COPY_BLOCK_SIZE = 1024 * 1024
# Seconds between two progress updates / abort checks of a running copy.
COPY_PROGRESS_INTERVAL = 0.25
PART_SUFFIX = '.part'
# Folder of the copies without the Batocera layout.
ARCHIVE_ROOT = 'roms'
# Batocera system folder of everything the mapping does not know.
DEFAULT_SYSTEM = 'mame'
# Batocera system folder of the arcade sets FBNeo knows.
FBNEO_SYSTEM = 'fbneo'
# Windows: a virus scanner or the indexer often holds a file that was just
# written, and renaming it (or its folder) fails for a moment.
RENAME_ATTEMPTS = 5
RENAME_RETRY_SECONDS = 0.1


class CacheCopyCancelled(Exception):
    """Raised when the user cancels a running copy or extraction into the cache."""


class CopyProgress:
    """Progress, cancel and shutdown check of one running copy or extraction.

    Args:
        action: What the dialog says before the name (``'caching'``).
        name: File or set shown in the dialog.
        total: Amount of work in the unit of :meth:`advance`, e.g. bytes.
        dialog: Optional dialog that shows the progress and can cancel.
        wait: Abort-aware wait (:data:`umsa_core.abort.Wait`).
    """

    def __init__(self, action, name, total, dialog=None, wait=None):
        self._action = action
        self._name = name
        self._total = total
        self._dialog = dialog
        self._wait = resolve_wait(wait, None)
        self._done = 0
        self._last_check = monotonic()

    def advance(self, amount):
        """Count ``amount`` as done; check the dialog and the host every ``COPY_PROGRESS_INTERVAL``.

        Raises:
            CacheCopyCancelled: The user cancelled.
            ShutdownRequested: The host asks to stop.
        """

        self._done += amount
        now = monotonic()
        if now - self._last_check < COPY_PROGRESS_INTERVAL:
            return
        self._last_check = now
        if self._dialog:
            percent = int(self._done * 100 / self._total) if self._total else 100
            self._dialog.update(percent, f'{self._action} {self._name}: {percent}%')
            if self._dialog.iscanceled():
                raise CacheCopyCancelled(f'{self._action} {self._name} cancelled')
        # 1 ms: only asks for the abort request.
        if self._wait(1):
            raise ShutdownRequested(f'shutdown while {self._action} {self._name}')


class CacheLayout:
    """Folders of the ROM cache below the ROM temp folder.

    ``batocera`` (setting ``batocera_layout``) sorts the entries into
    Batocera-style system folders; ``batomame`` maps a MAME driver source
    (arcade) or ``<softwarelist>.xml`` to its possible system folders
    (:func:`umsa_core.paths.load_batocera_mapping`), ``fbneo`` holds the
    arcade sets that can go to the FBNeo folder too.
    """

    def __init__(self, temp_dir, batocera=False, batomame=None, fbneo=frozenset()):
        self.temp_dir = temp_dir
        self.batocera = bool(batocera)
        self.batomame = batomame or {}
        self.fbneo = fbneo
        # software list -> system folders of one launch, the used one first
        self._bound: dict = {}

    def systems(self, swl_name, source=None, set_name=''):
        """Return the Batocera system folders a set can go to, the proposal first."""

        key = source if swl_name == 'mame' else f'{swl_name}.xml'
        folders = list(self.batomame.get(key) or [DEFAULT_SYSTEM])
        if swl_name == 'mame' and set_name in self.fbneo and FBNEO_SYSTEM not in folders:
            folders.append(FBNEO_SYSTEM)
        return folders

    def bound(self, swl_name, systems):
        """Return the layout of one launch: every set of ``swl_name`` goes to ``systems[0]``.

        :meth:`find_archive` also looks in the other ``systems``.
        """

        layout = CacheLayout(self.temp_dir, self.batocera, self.batomame, self.fbneo)
        layout._bound = {**self._bound, swl_name: list(systems)}
        return layout

    def _search_systems(self, swl_name, source):
        return self._bound.get(swl_name) or self.systems(swl_name, source)

    def system_dir(self, swl_name, source=None):
        """Return the Batocera system folder of a software list or arcade driver."""

        return self._search_systems(swl_name, source)[0]

    def extract_dir(self, swl_name, set_name, source=None):
        """Return the folder of an extracted set."""

        entry = f'{swl_name}_{set_name}'
        if not self.batocera:
            return os.path.join(self.temp_dir, entry)
        return os.path.join(self.temp_dir, self.system_dir(swl_name, source), entry)

    def archive_path(self, swl_name, set_name, filename, source=None, chd=False):
        """Return the path of the cached copy of a ROM zip (or of a CHD of the set)."""

        return self._archive_path(
            self.system_dir(swl_name, source), swl_name, set_name, filename, chd)

    def _archive_path(self, system, swl_name, set_name, filename, chd):
        if not self.batocera:
            base = os.path.join(self.temp_dir, ARCHIVE_ROOT, swl_name)
        elif swl_name == 'mame':
            base = os.path.join(self.temp_dir, system)
        else:
            base = os.path.join(self.temp_dir, system, swl_name)
        if chd:
            base = os.path.join(base, set_name)
        return os.path.join(base, os.path.basename(filename))

    def find_archive(self, swl_name, set_name, filename, source=None, chd=False):
        """Return the existing cached copy in one of the possible folders, ``None`` without one."""

        paths = (self._archive_path(system, swl_name, set_name, filename, chd)
                 for system in self._search_systems(swl_name, source))
        return next((path for path in paths if os.path.isfile(path)), None)


def _rename(move, source, target):
    """Run ``move(source, target)``; on Windows retry a ``PermissionError`` a few times."""

    for attempt in range(RENAME_ATTEMPTS):
        try:
            move(source, target)
            return
        except PermissionError:
            if not process_module.is_windows() or attempt == RENAME_ATTEMPTS - 1:
                raise
            sleep(RENAME_RETRY_SECONDS)


@contextmanager
def staged_dir(folder):
    """Fill a new cache folder so that it only ever exists completely.

    Yields ``folder + '.part'`` (a leftover of a killed run is removed
    first) and renames it to ``folder`` when the block ends normally. Any
    exception - also a cancel or a shutdown request - removes the staging
    folder, so "the folder exists" always means "the content is complete".
    """

    staging = folder + PART_SUFFIX
    if os.path.lexists(staging):
        shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    try:
        yield staging
        _rename(os.rename, staging, folder)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def is_cached(src, dst):
    """Return whether ``dst`` is a complete, current copy of ``src``."""

    try:
        source, copy = os.stat(src), os.stat(dst)
    except OSError:
        return False
    # copystat keeps the mtime; file systems round it differently.
    return source.st_size == copy.st_size and abs(source.st_mtime - copy.st_mtime) < 2


def _remove_part(part):
    """Remove a partial copy; a failure is only logged."""
    try:
        os.remove(part)
    except FileNotFoundError:
        pass
    except OSError as error:
        log(f'UMSA cache: could not remove partial copy {part}: {error}',
            level='warning')


def copy_to_cache(src, dst, dialog=None, wait=None):
    """Copy ``src`` to ``dst`` unless a current copy exists; return ``dst``.

    The data goes to ``dst + '.part'`` and is renamed when complete, so a
    file under its final name is never half written. ``dialog`` shows the
    progress and can cancel (``CacheCopyCancelled``); ``wait``
    (:data:`umsa_core.abort.Wait`) stops the copy when the host shuts down
    (``ShutdownRequested``). Both remove the partial copy.
    """

    if is_cached(src, dst):
        log(f'UMSA cache: hit {dst}', level='debug')
        return dst

    total = os.path.getsize(src)
    part = dst + PART_SUFFIX
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    log(f'UMSA cache: copying {src} -> {dst} ({total} bytes)', level='debug')
    progress = CopyProgress('caching', os.path.basename(src), total, dialog, wait)
    try:
        with open(src, 'rb') as source, open(part, 'wb') as target:
            while True:
                block = source.read(COPY_BLOCK_SIZE)
                if not block:
                    break
                target.write(block)
                progress.advance(len(block))
        shutil.copystat(src, part)
        _rename(os.replace, part, dst)
    except BaseException:
        _remove_part(part)
        raise
    return dst


def find_in_rompath(rel, rom_paths):
    """Return the first existing ``<folder>/<rel>`` of ``rom_paths``, ``None`` when there is none."""

    return next((path for path in (os.path.join(folder, rel) for folder in rom_paths)
                 if os.path.isfile(path)), None)


def archive_members(path):
    """Return the ``ZipInfo`` of every file in the zip ``path``; ``[]`` when it cannot be read."""

    try:
        with ZipFile(path) as archive:
            return [info for info in archive.infolist() if not info.is_dir()]
    except (OSError, BadZipFile) as error:
        log(f'UMSA cache: cannot read {path}: {error}', level='warning')
        return []


def _holds_files_of(copy, original):
    """Return whether the cached zip ``copy`` has every file of ``original`` (by CRC).

    True for a complete set that :mod:`umsa_core.launch.set_builder` built
    from ``original`` and its parents.
    """

    if not os.path.isfile(copy) or is_cached(original, copy):
        return False
    files = {info.CRC for info in archive_members(original)}
    return bool(files) and files <= {info.CRC for info in archive_members(copy)}


def _needed_chds(index, set_name, chds):
    """Return the ``chds`` the machine ``set_name`` itself needs, each once.

    The search lists the CHDs of the parent too. All of them when the machine
    index names none of the found files.
    """

    needed = {os.path.join(name, f'{disk}.chd') for name, disk in required_disks(index, set_name)}
    found: dict = {}
    for chd in chds:
        rel = os.path.join(os.path.basename(os.path.dirname(chd)), os.path.basename(chd))
        if rel in needed:
            found.setdefault(rel, chd)
    return list(found.values()) or chds


def cache_archives(emurun, layout, dialog=None, wait=None, index=None, rom_paths=(),
                   complete_zip=''):
    """Copy the found ROM zip and CHDs into the cache and start from there.

    ``emurun.zips`` / ``emurun.chds`` get the cached paths, so the
    later steps use the cache without knowing about it; the original paths
    go to ``source_zips`` / ``source_chds``. ``complete_zip`` is the zip of
    the set in the cache when it is there already and has all files of the
    set (:mod:`umsa_core.launch.set_builder`). Without it the zip is copied
    and, for a ``mame`` set and a machine ``index``, the other sets it needs
    (parent, BIOS, ROM devices, :func:`umsa_core.mame_xml.required_zips`)
    beside it: an emulator started with the archive looks for them there.
    They are found beside the original zip, else in ``rom_paths``. With an
    ``index`` only the CHDs of the set itself are copied. Raises like
    :func:`copy_to_cache`.
    """

    swl_name = emurun.swl_name
    set_name = emurun.set_name
    source = emurun.source
    zips = list(emurun.zips or [])
    chds = list(emurun.chds or [])
    emurun.source_zips = list(zips)
    emurun.source_chds = list(chds)

    if index is not None and swl_name == 'mame':
        chds = _needed_chds(index, set_name, chds)
    if complete_zip:
        zips = [complete_zip]
    elif zips and zips[0]:
        if index is not None and swl_name == 'mame':
            _cache_required_zips(index, emurun, zips[0], layout, rom_paths, dialog, wait)
        zips[0] = copy_to_cache(
            zips[0], layout.archive_path(swl_name, set_name, zips[0], source),
            dialog, wait)
    emurun.chds = [
        copy_to_cache(chd, layout.archive_path(swl_name, set_name, chd, source, chd=True),
                      dialog, wait) if chd else chd
        for chd in chds]
    emurun.zips = zips


def _cache_required_zips(index, emurun, set_zip, layout, rom_paths, dialog, wait):
    """Copy the sets the machine of ``emurun`` needs into the folder of its cached zip."""

    folders = [os.path.dirname(set_zip), *rom_paths]
    for name in required_zips(index, emurun.set_name)[1:]:
        original = (find_in_rompath(f'{name}.zip', folders)
                    or layout.find_archive('mame', name, f'{name}.zip', emurun.source))
        if original is None:
            log(f'UMSA cache: {name}.zip needed by {emurun.set_name} not found',
                level='debug')
            continue
        # the source of the started set: everything in one folder
        copy_to_cache(original, layout.archive_path('mame', name, original, emurun.source),
                      dialog, wait)


def software_chain(hash_paths, swl_name, set_name):
    """Return ``(swl, set, Software or None)`` of a software set, its parents and required sets.

    Follows ``cloneof`` and the ``requirement`` shared feature (``name`` of
    the same list or ``list:name``), each set once.
    """

    chain, queue = [], [(swl_name, set_name)]
    while queue:
        swl, name = queue.pop(0)
        if any(entry[:2] == (swl, name) for entry in chain):
            continue
        hash_file = find_hash_file(hash_paths, swl)
        software = load_software(hash_file, name) if hash_file else None
        chain.append((swl, name, software))
        if software is None:
            continue
        if software.cloneof:
            queue.append((swl, software.cloneof))
        requirement = software.sharedfeat.get('requirement')
        if requirement:
            queue.append(tuple(requirement.split(':', 1)) if ':' in requirement
                         else (swl, requirement))
    return chain


def _mame_wanted(index, machine, software, hash_paths, source, clone=None):
    """Return ``(rel, swl, set, chd, driver)`` of every file a MAME start of ``machine`` can use.

    ``index`` ``None`` (no machine index) gives the zips of the machine and
    its parent ``clone`` only.
    """

    wanted = []
    if index is not None:
        names = required_zips(index, machine)
    else:
        names = [machine] + ([clone] if clone and clone != machine else [])
    for name in names:
        wanted.append((f'{name}.zip', 'mame', name, False,
                       source if name == machine else None))
    if index is not None:
        for name, disk in required_disks(index, machine):
            wanted.append((os.path.join(name, f'{disk}.chd'), 'mame', name, True,
                           source if name == machine else None))
    chain = software_chain(hash_paths, *software) if software else ()
    for position, (swl, name, entry) in enumerate(chain):
        wanted.append((os.path.join(swl, f'{name}.zip'), swl, name, False, None))
        # only the started software's discs: a clone does not need the parent's
        if position or entry is None:
            continue
        for part in entry.parts:
            for area in part.diskareas:
                for disk in area.disks:
                    wanted.append((os.path.join(swl, name, f'{disk.name}.chd'),
                                   swl, name, True, None))
    return wanted


def _rompath_root(path, rel):
    """Return the rompath folder of ``path``: ``path`` without the components of ``rel``."""

    root = path
    for _ in range(rel.count(os.sep) + 1):
        root = os.path.dirname(root)
    return root


def cache_mame_roms(index, machine, software, layout, mame_ini,
                    dialog=None, wait=None, source=None):
    """Copy the ROM sets and CHDs a MAME start needs; return the folders to put in ``-rompath``.

    The sets are the machine closure of the machine index
    (:func:`umsa_core.mame_xml.required_zips`) and, for a software-list start
    ``software=(list, set)``, the software ZIP, its parent and required
    software. Only files found in the ``rompath`` of ``mame_ini`` (the
    ``hashpath`` gives the software lists) are copied; MAME finds the rest in
    the original rompath. A cached zip with all files of the original stays
    (a complete set built for another emulator). A file missing in the rompath
    that is already in the cache (a download) adds its folder as well. Only the CHDs of the started
    machine and software are copied. ``source`` is the driver source of
    ``machine`` (Batocera layout). Raises like :func:`copy_to_cache`.
    """

    rom_paths = mame_ini.get('rompath', [])
    roots = []
    for rel, swl, name, chd, driver in _mame_wanted(
            index, machine, software, mame_ini.get('hashpath', []), source):
        target = layout.archive_path(swl, name, rel, driver, chd=chd)
        original = find_in_rompath(rel, rom_paths)
        if original is not None:
            copy = target if not chd and _holds_files_of(target, original) else (
                copy_to_cache(original, target, dialog, wait))
        else:
            copy = layout.find_archive(swl, name, rel, driver, chd=chd)
            if copy is None:
                continue
        root = _rompath_root(copy, rel)
        if root not in roots:
            roots.append(root)
    return roots


def downloaded_mame_roots(index, machine, software, layout, mame_ini, source=None,
                          clone=None):
    """Return the cache folders that hold downloaded files of a MAME start, for ``-rompath``.

    Without the ROM cache setting MAME reads the rompath only; a file of the
    start (see :func:`cache_mame_roms`) that is missing there but lies in
    the cache adds its folder. Without a machine ``index`` the parent
    ``clone`` stands in for the closure. Nothing is copied.
    """

    rom_paths = mame_ini.get('rompath', [])
    roots = []
    for rel, swl, name, chd, driver in _mame_wanted(
            index, machine, software, mame_ini.get('hashpath', []), source, clone):
        if find_in_rompath(rel, rom_paths) is not None:
            continue
        cached = layout.find_archive(swl, name, rel, driver, chd=chd)
        if cached is not None:
            root = _rompath_root(cached, rel)
            if root not in roots:
                roots.append(root)
    return roots
