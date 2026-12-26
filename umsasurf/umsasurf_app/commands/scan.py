"""``scan``: read the support files or a collection into the databases."""

import signal
import time

from umsa_core.library import open_profile
from umsa_core.scan.progress import run_scan_with_progress
from umsa_core_python import CoreLog

from ..errors import UsageError
from ..library.settings import read_settings
from ..terminal.interrupt import Interrupt
from ..terminal.output import ProgressLine, say


def add_commands(commands) -> None:
    scan = commands.add_parser(
        'scan', help='read the support files or a collection into the databases',
        description='Read the folders of the settings into the databases, like the scans of the '
                    'frontend. Do not run a scan in Kodi at the same time: one of the two would '
                    'fail. Ctrl+C keeps the stored data.')
    kinds = scan.add_subparsers(dest='kind', required=True)
    dats = kinds.add_parser(
        'dats', help='the machine index of MAME and the support files (support_files_dir); '
                     'games of software lists need it to start')
    dats.set_defaults(handler=_dats)
    gb64 = kinds.add_parser('gb64', help='the GameBase64 collection (gb64_dir), also its SIDs')
    gb64.set_defaults(handler=_gb64)
    exodos = kinds.add_parser('exodos', help='the eXoDOS collection (exodos_dir)')
    exodos.set_defaults(handler=_exodos)
    roms = kinds.add_parser(
        'roms', help='which sets have their ROMs, by file name: the ROM folders of MAME and '
                     'the folders of the collections')
    roms.set_defaults(handler=_roms)


def _dats(_args, home) -> int:
    host = home.host()
    folder = read_settings(host).support_files_dir
    scans = host.scans()
    if not scans.has_dat_sources(folder):
        raise UsageError('there is nothing to read: set mame_exe or support_files_dir')
    return _run(host, scans, 'dats', lambda: scans.dats(folder))


def _gb64(_args, home) -> int:
    host = home.host()
    _need_folder(read_settings(host).gb64_dir, 'GameBase64', 'gb64_dir')
    scans = host.scans()
    return _run(host, scans, 'gb64', scans.gb64)


def _exodos(_args, home) -> int:
    host = home.host()
    _need_folder(read_settings(host).exodos_dir, 'eXoDOS', 'exodos_dir')
    scans = host.scans()
    return _run(host, scans, 'exodos', scans.exodos)


def _roms(_args, home) -> int:
    host = home.host()
    scans = host.scans()
    return _run(host, scans, 'roms', scans.roms)


def _need_folder(folder, name, setting) -> None:
    if not folder:
        raise UsageError(f'the folder of {name} is not set: umsasurf config set {setting} DIR, '
                         'in Kodi in the settings of the UMSA core add-on')


def _run(host, scans, name, scan) -> int:
    """Run ``scan`` with a progress line and return the exit code."""

    # names a missing or unusable database before anything is written
    with open_profile(host.paths):
        pass
    interrupt = Interrupt((signal.SIGINT, signal.SIGTERM))
    line = ProgressLine()
    say(f'writing {host.paths.data_dir}')
    with CoreLog() as log:
        try:
            result = run_scan_with_progress(
                scans.state, name, scan,
                lambda percent, _title, what: line.show(f'{percent:3} %  {what}'), name,
                lambda milliseconds: time.sleep(milliseconds / 1000.0),
                is_cancelled=interrupt.pressed)
        finally:
            line.end()
    return _report(result, log)


def _report(result, log) -> int:
    """Print how the scan ended and return the exit code."""

    if result is not None and result.get('cancelled'):
        say('cancelled')
        return 1
    if result is None or result.get('aborted') or result.get('busy'):
        for warning in log.warnings():
            say(warning)
        say('the scan failed, the stored data is kept')
        return 1
    counts = ', '.join(f"{result[key]} {text}" for key, text in (
        ('entries', 'entries'), ('sets', 'sets'), ('artwork_rows', 'pictures and files'),
        ('sids', 'SIDs'), ('found', 'sets with their ROMs'),
        # GameBase64 has a set for every game
        *(() if result.get('sets') else (('matched', 'games'),))) if result.get(key))
    print(f'done: {counts}' if counts else 'done')
    if result.get('machine_index'):
        print(result['machine_index'])
    if result.get('errors'):
        say(f"{result['errors']} errors, details in {result.get('log')}")
        return 1
    return 0
