"""``scan``: read the support files or a collection into the databases."""

import signal
import time

from umsa_core.library import open_profile
from umsa_core_python import CoreLog

from ..errors import UsageError
from ..library import scans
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
    artwork = kinds.add_parser(
        'artwork', help='the pictures of Progetto-SNAPS (progettosnaps_dir) and your own ones '
                        '(own_artwork_dir)')
    artwork.set_defaults(handler=_artwork)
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
    if scans.missing_sources(host, scans.DATS):
        raise UsageError('there is nothing to read: set mame_exe or support_files_dir')
    return _run(host, scans.DATS)


def _artwork(_args, home) -> int:
    host = home.host()
    if scans.missing_sources(host, scans.ARTWORK):
        raise UsageError('there is nothing to read: set progettosnaps_dir or own_artwork_dir')
    return _run(host, scans.ARTWORK)


def _gb64(_args, home) -> int:
    return _collection(home.host(), scans.GB64, 'GameBase64')


def _exodos(_args, home) -> int:
    return _collection(home.host(), scans.EXODOS, 'eXoDOS')


def _roms(_args, home) -> int:
    return _run(home.host(), scans.ROMS)


def _collection(host, kind, name) -> int:
    for setting in scans.missing_sources(host, kind):
        raise UsageError(f'the folder of {name} is not set: umsasurf config set {setting} DIR, '
                         'in Kodi in the settings of the UMSA core add-on')
    return _run(host, kind)


def _run(host, kind) -> int:
    # names a missing or unusable database before anything is written
    with open_profile(host.paths):
        pass
    return run_and_tell(host, kind, Interrupt((signal.SIGINT, signal.SIGTERM)).pressed)[0]


def run_and_tell(host, kind, is_cancelled) -> tuple[int, str]:
    """Run a scan with a progress line and print how it ended.

    Args:
        is_cancelled: Asked about every second; ``True`` stops the scan at its next step.

    Returns:
        ``(exit code, how it ended in a few words)``.

    Raises:
        UsageError: The settings cannot be read.
    """

    line = ProgressLine()
    say(f'writing {host.paths.data_dir}')
    with CoreLog() as log:
        try:
            report = scans.run_scan(
                host, kind, lambda percent, _title, what: line.show(f'{percent:3} %  {what}'),
                lambda milliseconds: time.sleep(milliseconds / 1000.0), is_cancelled)
        finally:
            line.end()
    return _tell(report, log)


def _tell(report, log) -> tuple[int, str]:
    if report.cancelled:
        say('cancelled')
        return 1, 'cancelled'
    if report.failed:
        for warning in log.warnings():
            say(warning)
        say('the scan failed, the stored data is kept')
        return 1, 'the scan failed'
    counts, *more = report.read
    print(f'done: {counts}' if counts else 'done')
    for line in more:
        print(line)
    if report.errors:
        say(f'{report.errors} errors, details in {report.log}')
        return 1, f'{report.errors} errors'
    return 0, counts or 'done'
