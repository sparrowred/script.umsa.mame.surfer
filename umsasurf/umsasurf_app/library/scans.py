"""The scans for terminal and window: what each one needs, how it runs and what it read."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.library import ProfileError, open_profile
from umsa_core.scan.progress import run_scan_with_progress

from .settings import read_settings

DATS, ARTWORK, GB64, EXODOS, ROMS = 'dats', 'artwork', 'gb64', 'exodos', 'roms'
SCANS = {DATS: 'MAME and support files', ARTWORK: 'Pictures', GB64: 'GameBase64', EXODOS: 'eXoDOS',
         ROMS: 'ROMs that are there'}
# the settings with the folders of a scan, one of them is enough
_SOURCES = {
    DATS: ('mame_exe', 'support_files_dir'),
    ARTWORK: ('progettosnaps_dir', 'own_artwork_dir'),
    GB64: ('gb64_dir',),
    EXODOS: ('exodos_dir',),
    ROMS: (),
}
# the scans that read what a setting names
_SCANS_OF = {
    'mame_exe': (DATS, ROMS),
    'mame_ini': (DATS, ROMS),
    'support_files_dir': (DATS,),
    'progettosnaps_dir': (ARTWORK,),
    'own_artwork_dir': (ARTWORK,),
    'gb64_dir': (GB64, ROMS),
    'exodos_dir': (EXODOS, ROMS),
    'whdload_dir': (ROMS,),
    'spcsets_dir': (ROMS,),
}


@dataclass(frozen=True)
class ScanReport:
    """How a scan ended.

    Attributes:
        read: What it read, one or two lines; empty when it was cancelled or failed.
        cancelled: It was stopped on request, the stored data is kept.
        failed: Nothing was read, the stored data is kept.
        errors: Number of files that could not be read.
        log: File with the details, ``''`` without one.
    """

    read: tuple = ()
    cancelled: bool = False
    failed: bool = False
    errors: int = 0
    log: str = ''


def missing_sources(host, kind: str) -> tuple:
    """Return the settings of which one is needed before the scan ``kind`` can read anything.

    Empty when there is something to read.

    Raises:
        UsageError: The settings cannot be read.
    """

    settings, names = read_settings(host), _SOURCES[kind]
    if kind == DATS:
        # also a MAME of the PATH
        return () if host.scans().has_dat_sources(settings.support_files_dir) else names
    return () if not names or any(getattr(settings, name) for name in names) else names


def scans_for(host, names) -> list[str]:
    """Return the scans that read what the changed settings ``names`` name and have something to read.

    The ROM scan is among them only when there was one: without it every set
    counts as found, and that is not changed unasked.

    Raises:
        UsageError: The settings cannot be read.
        sqlite3.Error: A database cannot be read.
    """

    kinds = [kind for kind in SCANS if any(kind in _SCANS_OF.get(name, ()) for name in names)
             and not missing_sources(host, kind)]
    if ROMS in kinds and not _knows_roms(host):
        kinds.remove(ROMS)
    return kinds


def _knows_roms(host) -> bool:
    try:
        with open_profile(host.paths) as profile:
            return profile.dats.has_rom_scan()
    except ProfileError:
        return False


def run_scan(host, kind: str, progress, wait, is_cancelled) -> ScanReport:
    """Run the scan ``kind`` into the databases of ``host``, which must be there.

    Args:
        progress: Called as ``progress(percent, title, message)`` about every second.
        wait: ``wait(milliseconds)`` returns ``True`` when the program ends.
        is_cancelled: Asked about every second; ``True`` stops the scan at its next step.

    Raises:
        UsageError: The settings cannot be read.
        ShutdownRequested: ``wait`` reported the end of the program.
    """

    settings, scans = read_settings(host), host.scans()
    scan = {
        DATS: lambda: scans.dats(settings.support_files_dir),
        ARTWORK: lambda: scans.artwork([settings.progettosnaps_dir, settings.own_artwork_dir]),
        GB64: scans.gb64,
        EXODOS: scans.exodos,
        ROMS: scans.roms,
    }[kind]
    return _report(run_scan_with_progress(
        scans.state, kind, scan, progress, kind, None, wait=wait, is_cancelled=is_cancelled))


def _report(result: dict | None) -> ScanReport:
    """Return the report of the summary of a scanner, ``None``: it ended with an exception."""

    if result is None:
        return ScanReport(failed=True)
    log = result.get('log') or ''
    if result.get('cancelled'):
        return ScanReport(cancelled=True, log=log)
    if result.get('aborted') or result.get('busy'):
        return ScanReport(failed=True, log=log)
    counts = ', '.join(f'{result[key]} {text}' for key, text in (
        ('entries', 'entries'), ('sets', 'sets'), ('artwork_rows', 'pictures and files'),
        ('inserted', 'pictures and files'), ('sids', 'SIDs'), ('found', 'sets with their ROMs'),
        # GameBase64 has a set for every game
        *(() if result.get('sets') else (('matched', 'games'),))) if result.get(key))
    index = result.get('machine_index')
    return ScanReport((counts, *([index] if index else [])),
                      errors=result.get('errors') or 0, log=log)
