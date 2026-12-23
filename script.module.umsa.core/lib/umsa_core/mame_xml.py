"""Machine index of MAME (``mame -listxml``) for the DAT scan and the ROM cache.

The scan reads ``mame.xml`` of a hash folder or the output of ``mame -listxml``
as a stream and stores parent, BIOS, device ROMs, disks and media devices of
every machine in dat.db. The index has no ROM files; a start that needs those
of one set asks MAME for that set (:func:`read_set_roms`).
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import threading
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from . import process as process_module
from .dat_repository import DatRepository
from .logging import log
from .sqlite import connect_sqlite_readonly

PROGRESS_EVERY = 1000
LISTXML_FILE = 'mame.xml'
LISTXML_TIMEOUT = 60
VERSION_TIMEOUT = 10
ROM_MEMO_LIMIT = 32

# SetRom.role
ROM_OWN = 'own'
ROM_MERGED = 'merged'
ROM_BIOS = 'bios'
ROM_DEVICE = 'device'
ROM_OPTIONAL = 'optional'

_rom_memo: dict = {}


class MameIndexCancelled(Exception):
    """Raised while reading the machine XML when the scan is cancelled."""


@dataclass(frozen=True)
class Machine:
    """One machine of the XML, ready to be stored.

    Attributes:
        has_roms: Whether a ROM of the machine is dumped.
        own_roms: Whether such a ROM is in no parent or BIOS set (no ``merge``).
        devices: Names of the referenced devices (``device_ref``).
        disks: ``(name, merge)`` of every dumped ``disk``.
        media: ``(type, tag, instance, briefname, interface)`` of every media device.
    """

    name: str
    cloneof: str | None
    romof: str | None
    is_bios: int
    is_device: int
    has_roms: int
    own_roms: int
    devices: tuple
    disks: tuple
    media: tuple


@dataclass(frozen=True)
class SetRom:
    """One ROM file a set needs.

    Attributes:
        crc: CRC32 of the content.
        role: ``ROM_OWN`` (only in the set itself), ``ROM_MERGED`` (also in its
            parent or BIOS set), ``ROM_BIOS`` (one of several BIOS versions),
            ``ROM_DEVICE`` (from a device set) or ``ROM_OPTIONAL``.
    """

    name: str
    crc: int
    size: int
    role: str = ROM_OWN


def _machine(element) -> Machine:
    """Return the :class:`Machine` of a ``<machine>`` element."""

    media = tuple(
        (device.get('type'), device.get('tag'), instance.get('name'),
         instance.get('briefname'), device.get('interface'))
        for device in element.findall('device')
        for instance in device.findall('instance'))
    roms = [rom for rom in element.findall('rom') if rom.get('status') != 'nodump']
    return Machine(
        name=element.get('name', ''),
        cloneof=element.get('cloneof'),
        romof=element.get('romof'),
        is_bios=int(element.get('isbios') == 'yes'),
        is_device=int(element.get('isdevice') == 'yes'),
        has_roms=int(bool(roms)),
        own_roms=int(any(not rom.get('merge') for rom in roms)),
        devices=tuple(ref.get('name', '') for ref in element.findall('device_ref')),
        disks=tuple((disk.get('name', ''), disk.get('merge')) for disk in element.findall('disk')
                    if disk.get('status') != 'nodump'),
        media=media,
    )


def iter_machines(stream, is_cancelled=None, progress=None, info=None):
    """Yield the :class:`Machine` of every ``<machine>`` of a ``-listxml`` stream.

    Elements are cleared after use, so the whole tree is never in memory.
    ``info['build']`` gets the ``build`` attribute of ``<mame>`` (MAME
    version). ``progress(count)`` is called every :data:`PROGRESS_EVERY`
    machines.

    Raises:
        MameIndexCancelled: When ``is_cancelled()`` is true.
        xml.etree.ElementTree.ParseError: On damaged XML.
    """

    root = None
    count = 0
    for event, element in ET.iterparse(stream, events=('start', 'end')):
        if event == 'start':
            if root is None:
                root = element
                if info is not None:
                    info['build'] = element.get('build', '')
            continue
        if element.tag != 'machine':
            continue
        yield _machine(element)
        root.clear()
        count += 1
        if is_cancelled is not None and is_cancelled():
            raise MameIndexCancelled()
        if progress is not None and count % PROGRESS_EVERY == 0:
            progress(count)


def required_zips(index, machine) -> list:
    """Return the names of the ROM sets ``machine`` needs, itself first.

    The machine, its ``cloneof`` and ``romof`` chain and every device with ROMs
    that these reference (each once; the devices again reference devices).
    ``index`` is a :class:`umsa_core.dat_repository.DatRepository`.
    """

    names: list = []
    queue = [machine]
    while queue:
        name = queue.pop(0)
        if name in names:
            continue
        row = index.get_mame_machine(name)
        if row is None:
            continue
        names.append(name)
        queue.extend(parent for parent in (row['cloneof'], row['romof']) if parent)
        queue.extend(index.get_mame_devices(name))
    return names


def required_devices(index, machine) -> list:
    """Return the names of the devices with ROMs that ``machine`` references, also through other devices."""

    names: list = []
    queue = index.get_mame_devices(machine)
    while queue:
        name = queue.pop(0)
        if name not in names:
            names.append(name)
            queue.extend(index.get_mame_devices(name))
    return names


def required_rom_zips(index, machine) -> list:
    """Return the :func:`required_zips` of ``machine`` that have a zip: machines without ROMs left out.

    Many console drivers (``nes``, ``genesis``, ``a2600``) have no ROMs, so
    no ROM set holds a zip of them.
    """

    names = []
    for name in required_zips(index, machine):
        row = index.get_mame_machine(name)
        if row is not None and row['has_roms']:
            names.append(name)
    return names


def required_disks(index, machine) -> list:
    """Return ``(set, disk name)`` of the CHDs ``machine`` itself needs.

    Only the disks of ``machine``: one without ``merge`` is in its own set,
    one with ``merge`` is the disk of that name in the nearest parent
    (``cloneof``/``romof``) that holds it itself; a merged disk no parent
    holds is left out. Parents' own disks are not needed (a clone of
    ``area51`` does not copy the parent's disk).
    """

    disks = []
    for disk, merge in index.get_mame_disks(machine):
        if not merge:
            disks.append((machine, disk))
            continue
        holder = _disk_holder(index, machine, merge)
        if holder is not None:
            disks.append(holder)
    return disks


def _disk_holder(index, machine, disk):
    """Return ``(set, disk)`` of the parent of ``machine`` that holds ``disk`` itself, or ``None``."""

    seen = {machine}
    row = index.get_mame_machine(machine)
    while row is not None:
        parent = row['cloneof'] or row['romof']
        if not parent or parent in seen:
            return None
        seen.add(parent)
        for name, merge in index.get_mame_disks(parent):
            if name == disk:
                if not merge:
                    return parent, name
                disk = merge
                break
        row = index.get_mame_machine(parent)
    return None


def open_index(dat_db):
    """Return a read-only ``DatRepository`` of the machine index, ``None`` without an index.

    The caller closes ``repo.connection``.
    """

    try:
        connection = connect_sqlite_readonly(dat_db, row_factory=sqlite3.Row)
    except sqlite3.Error:
        return None
    repo = DatRepository(connection)
    try:
        if repo.get_mame_source() is not None:
            return repo
    except sqlite3.Error:
        pass
    connection.close()
    return None


def mame_version(mame_exe) -> str:
    """Return the version ``mame_exe -version`` prints (``0.276``).

    ``''`` without an executable and when it cannot be started, gives no answer
    within ``VERSION_TIMEOUT`` seconds or does not know the option.
    """

    if not mame_exe:
        return ''
    try:
        # The output is "0.276 (mame0276)".
        output = subprocess.run(
            [mame_exe, '-version'], check=False, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=VERSION_TIMEOUT,
            encoding='utf-8', errors='replace',
            **process_module.hidden_console_kwargs()).stdout
    except (OSError, subprocess.SubprocessError) as error:
        log(f'UMSA mame index: no version from {mame_exe}: {error}', level='warning')
        return ''
    match = re.match(r'\s*(\d+\.\d+\w*)', output)
    return match.group(1) if match else ''


def find_source(hash_paths, mame_exe):
    """Return the file the index is read from, ``''`` when there is none.

    ``mame.xml`` of the first hash folder that has one, else the MAME executable
    (its ``-listxml`` output is streamed).
    """

    for directory in hash_paths or ():
        path = os.path.join(directory, LISTXML_FILE)
        if os.path.isfile(path):
            return path
    return mame_exe if mame_exe and os.path.isfile(mame_exe) else ''


@contextmanager
def _listxml_output(exe, working_dir, machine=None, timeout=None):
    """Run ``exe -listxml [machine]`` and yield its stdout; the process is gone afterwards.

    With ``timeout`` (seconds) a timer kills a process that is still running
    then, which ends the read of its output.
    """

    command = [exe, '-listxml'] + ([machine] if machine else [])
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=working_dir or None, **process_module.hidden_console_kwargs())
    timer = None
    if timeout:
        timer = threading.Timer(timeout, process.kill)
        timer.daemon = True
        timer.start()
    try:
        yield process.stdout
    finally:
        if timer is not None:
            timer.cancel()
        if process.poll() is None:
            process.kill()
        process.stdout.close()
        process.wait()


def _read(source, working_dir, is_cancelled, progress, info):
    """Yield the machines of ``source`` (an XML file or the MAME executable)."""

    if source.lower().endswith('.xml'):
        with open(source, 'rb') as handle:
            yield from iter_machines(handle, is_cancelled, progress, info)
        return
    with _listxml_output(source, working_dir) as stream:
        yield from iter_machines(stream, is_cancelled, progress, info)


def _find_machine(stream, name, is_cancelled):
    """Return the ``<machine>`` element ``name`` of a ``-listxml`` stream, ``None`` when it is not there."""

    for _event, element in ET.iterparse(stream):
        if element.tag != 'machine':
            continue
        if element.get('name') == name:
            return element
        element.clear()
        if is_cancelled is not None and is_cancelled():
            raise MameIndexCancelled()
    return None


def read_machine_element(name, hash_paths, mame_exe, working_dir='', is_cancelled=None):
    """Return the ``<machine>`` element of ``name``, ``None`` when no source knows it.

    Asks ``mame_exe -listxml name`` first (one machine, killed after
    :data:`LISTXML_TIMEOUT` seconds), else reads ``mame.xml`` of a hash folder
    up to the machine. Blocking: call it from a worker thread.

    Raises:
        MameIndexCancelled: When ``is_cancelled()`` is true.
        OSError: When ``mame.xml`` cannot be read.
    """

    if mame_exe and os.path.isfile(mame_exe):
        try:
            with _listxml_output(mame_exe, working_dir, name, LISTXML_TIMEOUT) as stream:
                element = _find_machine(stream, name, is_cancelled)
        except (OSError, ET.ParseError) as error:
            # MAME prints nothing on stdout for an unknown machine.
            log(f'UMSA mame_xml: -listxml {name} gave no machine: {error}', level='warning')
            element = None
        if element is not None:
            return element
    path = find_source(hash_paths, '')
    if not path:
        return None
    with open(path, 'rb') as handle:
        return _find_machine(handle, name, is_cancelled)


def _rom_role(rom, device) -> str:
    if rom.get('optional') == 'yes' or (device and rom.get('bios')):
        return ROM_OPTIONAL
    if device:
        return ROM_DEVICE
    if rom.get('bios'):
        return ROM_BIOS
    return ROM_MERGED if rom.get('merge') else ROM_OWN


def _collect_set_roms(stream, name, wanted, is_cancelled):
    """Return the ROMs of the machine ``name`` and its devices, ``None`` when it is not in ``stream``.

    ``wanted`` are the names of the machine and its devices, the read stops
    when all were seen; ``None`` takes every machine of the stream as a device.
    """

    roms: dict = {}
    root = None
    for event, element in ET.iterparse(stream, events=('start', 'end')):
        if event == 'start':
            root = element if root is None else root
            continue
        if element.tag != 'machine':
            continue
        machine = element.get('name')
        if wanted is None or machine in wanted:
            roms[machine] = [
                SetRom(rom.get('name', ''), int(rom.get('crc'), 16), int(rom.get('size') or 0),
                       _rom_role(rom, machine != name))
                for rom in element.findall('rom') if rom.get('crc')]
            if wanted is not None and len(roms) == len(wanted):
                break
        root.clear()
        if is_cancelled is not None and is_cancelled():
            raise MameIndexCancelled()
    own = roms.pop(name, None)
    if own is None:
        return None
    return tuple(own + [rom for device in roms.values() for rom in device])


def read_set_roms(name, hash_paths, mame_exe, working_dir='', devices=(),
                  is_cancelled=None):
    """Return the :class:`SetRom` files of the MAME set ``name`` and its devices, ``None`` when unknown.

    The files of the parent and the BIOS that the set uses are listed too
    (a complete, non-merged set); dumps that do not exist are left out. Asks
    ``mame_exe -listxml name``, else reads ``mame.xml`` of a hash folder,
    where only the devices named in ``devices`` are found. The last results
    are kept until their source changes. Blocking, like
    :func:`read_machine_element`; a failure is logged and gives ``None``.

    Raises:
        MameIndexCancelled: When ``is_cancelled()`` is true.
    """

    exe = mame_exe if mame_exe and os.path.isfile(mame_exe) else ''
    for source in (exe, find_source(hash_paths, '')):
        if not source:
            continue
        wanted = None if source == exe else frozenset((name, *devices))
        try:
            stat = os.stat(source)
            key = (name, source, stat.st_size, stat.st_mtime, wanted)
            if key in _rom_memo:
                return _rom_memo[key]
            if wanted is None:
                with _listxml_output(exe, working_dir, name, LISTXML_TIMEOUT) as stream:
                    roms = _collect_set_roms(stream, name, None, is_cancelled)
            else:
                with open(source, 'rb') as stream:
                    roms = _collect_set_roms(stream, name, wanted, is_cancelled)
        except (OSError, ET.ParseError) as error:
            log(f'UMSA mame_xml: no ROM list of {name} from {source}: {error}', level='warning')
            continue
        if roms is not None:
            if len(_rom_memo) >= ROM_MEMO_LIMIT:
                _rom_memo.pop(next(iter(_rom_memo)))
            _rom_memo[key] = roms
            return roms
    return None


def scan_machine_index(repo, hash_paths, mame_exe, working_dir='',
                       progress=None, is_cancelled=None) -> str:
    """Fill the machine index of ``repo`` (a ``DatRepository`` of dat.db) and return a report line.

    The source is :func:`find_source`. An unchanged source (path, size,
    mtime) is not read again. A failure or a cancel keeps the old index and is
    reported in the line, never raised.
    """

    source = find_source(hash_paths, mame_exe)
    if not source:
        return 'Machine index: skipped, no mame.xml in the hashpath and no MAME executable'
    try:
        stat = os.stat(source)
        known = repo.get_mame_source()
    except (OSError, sqlite3.Error) as error:
        # The source vanished since find_source, or dat.db cannot be read.
        log(f'UMSA mame index: cannot check {source}: {error}', level='error')
        return f'Machine index: failed ({error}), the old index is kept'
    if known and (known['path_or_exe'], known['size'], known['mtime']) == (
            source, stat.st_size, int(stat.st_mtime)):
        return (f"Machine index: unchanged, {known['machines']} machines "
                f"from {source} (MAME {known['version']})")

    # iter_machines adds the MAME build to this dict while the rows are written.
    info = {
        'path': source, 'size': stat.st_size, 'mtime': int(stat.st_mtime),
        'scanned_at': datetime.now().isoformat(timespec='seconds'),
    }

    def report(count):
        if progress is not None:
            progress(None, f'MAME machines: {count}')

    report(0)

    try:
        count = repo.replace_mame_index(
            _read(source, working_dir, is_cancelled, report, info), info)
    except MameIndexCancelled:
        return 'Machine index: cancelled, the old index is kept'
    except (OSError, ET.ParseError, sqlite3.Error) as error:
        log(f'UMSA mame index: cannot read {source}: {error}', level='error')
        return f'Machine index: failed ({error}), the old index is kept'
    return f"Machine index: {count} machines from {source} (MAME {info.get('build', '')})"
