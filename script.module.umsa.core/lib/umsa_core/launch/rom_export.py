"""Copy the ROMs of a reviewed game list out of the rompath.

Step two of the ROM export: :func:`plan_export` turns the ``+`` entries of the
review list (:mod:`umsa_core.launch.rom_list`) into the files every arcade set needs
(sets, clones, parent, BIOS, device ROMs, CHDs), :func:`run_export` copies
them into a plain MAME rompath or into the Batocera folder layout.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from ..abort import Wait
from ..logging import log
from ..mame_xml import required_disks, required_rom_zips
from .rom_cache import copy_to_cache, find_in_rompath, is_cached
from .rom_list import MARK_COPY, MARK_DECIDE, ReviewEntry
from .set_builder import plan_set

SWL_NAME = 'mame'
# Batocera system folder of every driver source the mapping does not know.
DEFAULT_SYSTEM = 'mame'


@dataclass(frozen=True)
class ExportJob:
    """One file to copy.

    Attributes:
        kind: ``zip`` or ``chd``.
        set_name: The first exported set that needs the file; not part of
            the identity, so a file shared by several sets is one job.
        file_set: Set the file belongs to (parent, BIOS, device or the set itself).
        disk: Name of the CHD; empty for a zip.
        source: Driver source of ``set_name`` (selects the Batocera folder).
    """

    kind: str
    set_name: str = field(compare=False)
    file_set: str
    source: str | None
    disk: str = ''

    @property
    def rel(self) -> str:
        """Return the path of the file below a rompath folder."""
        if self.kind == 'chd':
            return os.path.join(self.file_set, f'{self.disk}.chd')
        return f'{self.file_set}.zip'


@dataclass
class ExportPlan:
    """What an export copies.

    Attributes:
        jobs: Files to copy, each once.
        unknown: Keys of the review list that umsa.db does not know.
        unindexed: Sets missing in the machine index.
        undecided: Number of ``?`` entries (not copied).
        sets: Number of exported sets.
    """

    jobs: list[ExportJob] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    unindexed: list[str] = field(default_factory=list)
    undecided: int = 0
    sets: int = 0


@dataclass
class ExportReport:
    """Outcome of :func:`run_export`.

    Attributes:
        copied: Destination paths written (dry run: left empty).
        current: Number of files that already had a current copy.
        planned: Destination paths a dry run would write.
        missing: ``(rel path, set that needs it)`` of files not in the rompath.
        merged: Number of clones without a zip of their own whose files are
            in the parent's zip.
        error: Why the run stopped early (``<destination>: <OSError>``), ``''``
            when it went through.
    """

    copied: list[str] = field(default_factory=list)
    current: int = 0
    planned: list[str] = field(default_factory=list)
    missing: list[tuple] = field(default_factory=list)
    merged: int = 0
    error: str = ''


class ExportLayout:
    """Destination paths of an export.

    Plain layout: ``<target>/<set>.zip`` and ``<target>/<set>/<disk>.chd``.
    Batocera layout: the same below ``<target>/<system>/``; ``batomame`` maps
    a driver source to its system folder (:func:`umsa_core.paths.load_batocera_mapping`),
    everything else goes to ``mame``. Parent, BIOS and device zips sit in the
    folder of the set that needs them.
    """

    def __init__(self, target, batocera=False, batomame=None):
        self.target = target
        self.batocera = bool(batocera)
        self.batomame = batomame or {}

    def _base(self, source) -> str:
        if not self.batocera:
            return self.target
        return os.path.join(self.target, self.batomame.get(source) or DEFAULT_SYSTEM)

    def zip_path(self, file_set, source=None) -> str:
        """Return the destination of ``<file_set>.zip`` needed by a set of ``source``."""

        return os.path.join(self._base(source), f'{file_set}.zip')

    def chd_path(self, file_set, disk, source=None) -> str:
        """Return the destination of the CHD ``disk`` of ``file_set``."""

        return os.path.join(self._base(source), file_set, f'{disk}.chd')

    def destination(self, job: ExportJob) -> str:
        """Return the destination of a job."""

        if job.kind == 'chd':
            return self.chd_path(job.file_set, job.disk, job.source)
        return self.zip_path(job.file_set, job.source)


def plan_export(entries: Iterable[ReviewEntry], games, index) -> ExportPlan:
    """Return the files needed by the ``+`` entries.

    Every arcade set of a software is exported (all clones) with
    :func:`umsa_core.mame_xml.required_rom_zips` and
    :func:`umsa_core.mame_xml.required_disks`. ``games`` is a
    :class:`umsa_core.game_repository.GameRepository`, ``index`` the machine
    index (:func:`umsa_core.mame_xml.open_index`). A key umsa.db does not know
    and a set missing in the index are listed, the plan goes on.
    """

    plan = ExportPlan()
    seen_keys: set[str] = set()
    seen_jobs: set[ExportJob] = set()
    for entry in entries:
        if entry.mark == MARK_DECIDE:
            plan.undecided += 1
        if entry.mark != MARK_COPY or entry.set_name in seen_keys:
            continue
        seen_keys.add(entry.set_name)
        try:
            software_id = games.get_info_by_set_and_swl(entry.set_name, SWL_NAME)['software_id']
        except TypeError:
            plan.unknown.append(entry.set_name)
            continue
        for row in games.get_swl_sets_for_software(software_id, SWL_NAME):
            _plan_set(plan, seen_jobs, index, row['name'], row['source'])
    return plan


def _plan_set(plan, seen_jobs, index, set_name, source) -> None:
    """Add the jobs of one set to ``plan``."""

    if index.get_mame_machine(set_name) is None:
        plan.unindexed.append(set_name)
        return
    plan.sets += 1
    jobs = [ExportJob('zip', set_name, name, source)
            for name in required_rom_zips(index, set_name)]
    for file_set, disk in required_disks(index, set_name):
        jobs.append(ExportJob('chd', set_name, file_set, source, disk))
    for job in jobs:
        if job not in seen_jobs:
            seen_jobs.add(job)
            plan.jobs.append(job)


def merged_check(index, rom_paths: Sequence[str],
                 read_roms: Callable) -> Callable[[str], bool]:
    """Return ``check(set)``: whether a clone without a zip is in the zips of its parents (merged sets).

    ``read_roms(set)`` returns the ``SetRom`` files of a set
    (:func:`umsa_core.mame_xml.read_set_roms`), ``None`` when unknown.
    """

    def check(set_name):
        machine = index.get_mame_machine(set_name)
        if machine is None or not machine['cloneof']:
            return False
        parents = [path for path in (
            find_in_rompath(f'{name}.zip', rom_paths)
            for name in required_rom_zips(index, set_name)[1:]) if path is not None]
        roms = read_roms(set_name) if parents else None
        return bool(roms) and plan_set(roms, None, parents).startable

    return check


def run_export(plan: ExportPlan, layout: ExportLayout, rom_paths: Sequence[str],
               wait: Wait | None = None,
               progress: Callable[[int, int, str], None] | None = None,
               dry_run: bool = False,
               in_parent: Callable[[str], bool] = lambda _set: False) -> ExportReport:
    """Copy the files of ``plan`` from ``rom_paths`` to ``layout``.

    A destination is written once however many jobs name it; a current copy
    (:func:`umsa_core.launch.rom_cache.is_cached`) is skipped, so a second run only
    adds what is missing. A file not found in ``rom_paths`` goes to
    ``missing`` and the run goes on, except the zip of a set whose files
    are in its parent's zip (``in_parent(set)``, :func:`merged_check`).
    ``dry_run`` copies nothing. ``wait``
    (:data:`umsa_core.abort.Wait`) stops a running copy with
    :class:`umsa_core.abort.ShutdownRequested`, which removes the partial
    file. ``progress(done, total, rel)`` is called before each file.

    A copy that fails with ``OSError`` (target full or read-only) removes
    its partial file and stops the run: the report holds what was done so
    far and the reason in ``error``.
    """

    report = ExportReport()
    seen: set[str] = set()
    total = len(plan.jobs)
    for position, job in enumerate(plan.jobs, 1):
        destination = layout.destination(job)
        if destination in seen:
            continue
        seen.add(destination)
        if progress is not None:
            progress(position, total, job.rel)
        original = find_in_rompath(job.rel, rom_paths)
        if original is None and job.kind == 'zip' and in_parent(job.file_set):
            report.merged += 1
        elif original is None:
            report.missing.append((job.rel, job.set_name))
        elif is_cached(original, destination):
            report.current += 1
        elif dry_run:
            report.planned.append(destination)
        else:
            try:
                copy_to_cache(original, destination, None, wait)
            except OSError as error:
                # The next copies would fail the same way (full or read-only target).
                log(f'UMSA export: copy of {original} to {destination} failed: {error}',
                    level='error')
                report.error = f'{destination}: {error}'
                break
            report.copied.append(destination)
    return report
