"""Start an emulator for a set: preparation, selections, run and play time.

:func:`launch` holds the rules every program shares. What the user sees and
decides goes through the :class:`LaunchUi` of the program, which also reports
the :class:`LaunchResult`. RetroPlayer is not started here but by Kodi.
"""

from __future__ import annotations

import os
import time
import traceback
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from ..abort import ShutdownRequested, Wait, time_wait
from ..background_call import CallCancelled, run_in_background
from ..logging import log
from ..process import ProcessState
from .chd_extractor import CHDExtractionCancelled
from .emurun import EmuRun, new_emurun
from .preparer import RomNotFoundError
from .rom_cache import CacheCopyCancelled
from .savestates import SaveState, list_savestates, with_savestate

# LaunchResult.state
FINISHED = 'finished'  # the emulator ended
PREPARE_FAILED = 'prepare_failed'
START_FAILED = 'start_failed'
RUN_FAILED = 'run_failed'  # it started, waiting for its end failed
CANCELLED = 'cancelled'  # by the user, before the start
DOWNLOAD = 'download'  # the missing files are downloaded instead
SHUTDOWN = 'shutdown'  # the host asked to stop

# LaunchUi.step
STEP_SEARCH_SCRIPT = 'search_script'
STEP_DOWNLOAD_REPLAY = 'download_replay'


class MameMissingError(Exception):
    """Raised when a start with MAME finds no MAME executable in the settings."""


class _SelectionCancelled(Exception):
    pass


class _DownloadStarted(Exception):
    pass


@dataclass
class LaunchJob:
    """What to start and with what.

    Attributes:
        emulation: The ``Emulation`` with the settings of the program; its
            ``emurun`` is the run state of the launch.
        db: The open ``DBMod``, or a ``library.Profile`` that can write the status.
        actset: Set info of the set (``GameRepository``).
        emu_infos: The emulator: a row of ``EmulatorRepository`` or an entry
            of ``emulator_choice.BUILTIN_EMULATORS``.
        mame_dir: Working directory of MAME.
        emulation_start: See ``EmuRun.emulation_start``.
        wait: Abort-aware wait; ``True`` ends the launch as ``SHUTDOWN``.
    """

    emulation: Any
    db: Any
    actset: dict
    emu_infos: dict
    mame_dir: str = ''
    emulation_start: int = 0
    wait: Wait = time_wait

    @property
    def exe(self) -> str:
        return self.emu_infos.get('exe', '') or ''

    @property
    def label(self) -> str:
        """Software list and set for the log."""
        return f'swl={self.actset.get("swl_name")!r} set={self.actset.get("name")!r}'


@dataclass(frozen=True)
class LaunchResult:
    """How a launch ended.

    Attributes:
        state: ``FINISHED``, ``PREPARE_FAILED``, ``START_FAILED``,
            ``RUN_FAILED``, ``CANCELLED``, ``DOWNLOAD`` or ``SHUTDOWN``.
        error: The reason of a failed launch; already logged.
        emulator_runs: The emulator was left running, with the links the
            launch created.
        seconds: Run time.
        exit_code: ``None`` when it is not known (started in a terminal).
        speed: Average speed reported by MAME, empty at full speed.
        command: Program and arguments.
        out: Captured output, only with ``emulation_start`` 1.
        err: Captured error output, only with ``emulation_start`` 1.
        recorded: The play time was added to ``status.db``.
    """

    state: str
    error: Exception | None = None
    emulator_runs: bool = False
    seconds: float = 0
    exit_code: int | None = None
    speed: str = ''
    command: tuple = ()
    out: str = ''
    err: str = ''
    recorded: bool = False


class LaunchUi:
    """What a program shows and asks during a launch; without overrides it shows and asks nothing.

    A selection returns the index of the chosen entry, or ``None`` when the
    user cancelled, which ends the launch. An exception of a selection or of
    :meth:`before_run` ends it as failed.

    Attributes:
        progress: Object with ``update(percent, text)`` and ``iscanceled()``
            for the long steps of the preparation and the cancel button
            during the run; ``None`` without one.
    """

    progress: Any = None

    def step(self, name: str) -> None:
        """Show that the preparation step ``name`` (``STEP_*``) starts."""

    def choose_disc(self, names: list[str]) -> int | None:
        """Choose the CHD to start of a set with several."""
        return 0

    def choose_file(self, names: list[str]) -> int | None:
        """Choose the file to start of a set with several."""
        return 0

    def choose_savestate(self, states: list[SaveState]) -> int | None:
        """Choose a save state, the newest is the first: 0 starts without one, ``n`` with ``states[n - 1]``."""
        return 0

    def offer_download(self, machine: str | None, set_found: bool) -> bool:
        """Offer the download of missing files of the set in ``emulation.emurun``.

        ``machine`` is the MAME machine of a software-list set that starts
        with MAME. With ``set_found`` only parent, BIOS or device sets can be
        missing. ``True`` ends the launch: a download runs, or the user
        cancelled it.
        """
        return False

    def before_run(self) -> None:
        """Called right before the emulator starts."""

    def after_run(self, shutdown: bool) -> None:
        """Called after the run or a failed start; ``shutdown``: the host stops, nothing is to be resumed."""


def launch(job: LaunchJob, ui: LaunchUi) -> LaunchResult:
    """Prepare the files of the set, start the emulator and wait for its end.

    A failure is logged and returned, never raised. The links the launch
    created are removed, unless the emulator still runs and uses them.
    """

    launch_id = uuid4().hex[:8]
    emulator_runs = False
    try:
        result = _prepare(job, ui, launch_id) or _run(job, ui, launch_id)
        emulator_runs = result.emulator_runs
        return result
    finally:
        _clean_up(job, launch_id, emulator_runs)


def _clean_up(job: LaunchJob, launch_id: str, emulator_runs: bool) -> None:
    if emulator_runs:
        log(f'UMSA launch: launch={launch_id} emulator left running, its links are kept',
            level='warning')
        # the clean-up of the next launch must not find them, however early that one fails
        job.emulation.emurun = EmuRun()
        return
    try:
        job.emulation.after_run()
    except Exception as error:  # noqa: BLE001 - must not hide the result of the launch
        log(f'UMSA launch: launch={launch_id} cleanup after the emulator run failed: '
            f'{error}\n{traceback.format_exc()}', level='warning')


# --- preparation ------------------------------------------------------------

def _prepare(job: LaunchJob, ui: LaunchUi, launch_id: str) -> LaunchResult | None:
    """Prepare the run; return the result when the launch ends here."""

    try:
        _prepare_run(job, ui, launch_id)
    except ShutdownRequested:
        log(f'UMSA launch: launch={launch_id} the host shuts down, preparation stopped',
            level='warning')
        return LaunchResult(SHUTDOWN)
    except (_SelectionCancelled, CHDExtractionCancelled, CacheCopyCancelled,
            CallCancelled) as error:
        log(f'UMSA launch: launch={launch_id} cancelled for {job.label}: {error}', level='debug')
        return LaunchResult(CANCELLED)
    except _DownloadStarted:
        return LaunchResult(DOWNLOAD)
    except MameMissingError as error:
        log(f'UMSA launch: launch={launch_id} {error}', level='error')
        return LaunchResult(START_FAILED, error=error)
    except RomNotFoundError as error:
        log(f'UMSA launch: launch={launch_id} preparation stopped: {error}', level='warning')
        return LaunchResult(PREPARE_FAILED, error=error)
    except Exception as error:  # noqa: BLE001 - part of the result
        log(f'UMSA launch: launch={launch_id} preparation failed for {job.label} with '
            f'{job.emu_infos.get("name", "")!r}: {error}\n{traceback.format_exc()}',
            level='error')
        return LaunchResult(PREPARE_FAILED, error=error)
    return None


def _prepare_run(job: LaunchJob, ui: LaunchUi, launch_id: str) -> None:
    """Fill ``emulation.emurun`` with everything the start needs."""

    emulation, exe = job.emulation, job.exe
    emulation.emurun = new_emurun(
        job.actset, job.db.games, job.emulation_start, job.mame_dir, launch_id,
        dats=job.db.dats, hash_paths=emulation.mame_ini.get('hashpath', []))
    log(f'UMSA launch: launch={launch_id} selected emulator='
        f'{job.emu_infos.get("name", "")!r} exe={exe!r} {job.label} '
        f'description={job.actset.get("gamename")!r} '
        f'mode={job.emulation_start} zip_setting={job.emu_infos.get("zip")!r}',
        level='debug')
    if exe in ('mame', 'marp') and not (emulation.mame_exe or '').strip():
        raise MameMissingError(
            'MAME executable not configured and not found; set mame_exe in the Core settings')

    _choose_disc(job, ui)
    try:
        _prepare_files(job, ui)
    except RomNotFoundError:
        _offer_download(job, ui, launch_id, None)
        raise
    if exe == 'mame':
        # its parent, BIOS or device sets may be missing although the set is there
        _offer_download(job, ui, launch_id, _mame_machine(job.actset))
        _choose_savestate(job, ui)
    elif 'exodos' not in exe and exe != 'marp':
        _choose_file(job, ui)


def _prepare_files(job: LaunchJob, ui: LaunchUi) -> None:
    emulation, exe, emu_infos = job.emulation, job.exe, job.emu_infos
    if 'exodos' in exe:
        ui.step(STEP_SEARCH_SCRIPT)
        emulation.prepare_exodos_run(emu_infos)
    elif exe == 'marp':
        ui.step(STEP_DOWNLOAD_REPLAY)
        run_in_background(
            lambda: emulation.prepare_marp_run(emu_infos), wait=job.wait,
            is_cancelled=ui.progress.iscanceled if ui.progress else None)
    elif exe == 'mame':
        emulation.prepare_mame_run(job.db, job.actset, dialog=ui.progress, wait=job.wait)
    else:
        emulation.other_emulator(emu_infos, dialog=ui.progress, wait=job.wait)


def _chosen(index: int | None, what: str) -> int:
    if index is None:
        raise _SelectionCancelled(f'{what} selection')
    return index


def _choose_disc(job: LaunchJob, ui: LaunchUi) -> None:
    """Set ``emurun.disc`` for a set with several CHDs; it does not change the command line of MAME."""

    emurun = job.emulation.emurun
    names = [disk['disk'] for disk in emurun.disks if disk['disk']]
    if len(names) > 1 and job.exe not in ('mame', 'marp'):
        emurun.disc = names[_chosen(ui.choose_disc(names), 'CHD')]


def _choose_file(job: LaunchJob, ui: LaunchUi) -> None:
    """Let the user choose the file to start when there are several.

    Offers the files of the extraction, or the archive and the files of its
    existing temp folder when the archive is started.
    """

    emurun = job.emulation.emurun
    # FS-UAE gets every disk on its command line: nothing to choose.
    if 'fs-uae' in job.exe.lower():
        return
    names = list(emurun.archive_choices or [])
    archive = isinstance(emurun.args, str) and bool(names)
    if archive:
        names.insert(0, os.path.basename(emurun.args))
    else:
        names = list(emurun.extract_files or [])
        if len(names) < 2:
            return
    index = _chosen(ui.choose_file(names), 'file')
    if not (archive and index == 0):
        emurun.args = os.path.join(emurun.folder, names[index])


def _choose_savestate(job: LaunchJob, ui: LaunchUi) -> None:
    """Add ``-state <slot>`` to the arguments of MAME when the user chooses a save state."""

    emurun = job.emulation.emurun
    states = list_savestates(job.emulation.state_directory, emurun.state_subdir)
    if not states:
        return
    index = _chosen(ui.choose_savestate(states), 'save state')
    if index:
        slot = states[index - 1].slot
        emurun.args = with_savestate(emurun.args, slot)
        log(f'UMSA launch: loading save state {slot!r}', level='debug')


def _mame_machine(actset: dict) -> str | None:
    """Return the MAME machine of a software-list set, ``None`` for an arcade or GB64 set."""

    swl_name = actset.get('swl_name') or ''
    if swl_name == 'mame' or swl_name.startswith('gb64_'):
        return None
    return actset.get('machine_name')


def _offer_download(job: LaunchJob, ui: LaunchUi, launch_id: str, machine: str | None) -> None:
    """End the launch when missing files are downloaded; otherwise it goes on as without an offer.

    Raises:
        _DownloadStarted: The launch ends.
    """

    emurun = job.emulation.emurun
    set_found = bool(emurun.zips or emurun.chds)
    if ui.offer_download(machine, set_found):
        missing = 'parent/BIOS sets' if set_found else 'ROM'
        log(f'UMSA launch: launch={launch_id} no {missing} of {job.label}, '
            f'start ends with the offered download', level='info')
        raise _DownloadStarted


# --- run --------------------------------------------------------------------

def _run(job: LaunchJob, ui: LaunchUi, launch_id: str) -> LaunchResult:
    """Start the prepared emulator and wait for its end."""

    emulation, name = job.emulation, job.emu_infos.get('name', '')
    mode = emulation.emurun.emulation_start
    started = shutdown = False
    try:
        ui.before_run()
        start = time.time()
        log(f'UMSA launch: launch={launch_id} starting emulator={name!r} mode={mode}', level='debug')
        if mode in (0, 1):
            emulation.start_managed_process(capture_output=(mode == 1))
        else:
            emulation.run()
        started = True
        out, err = emulation.wait_for_completion(dialog=ui.progress, wait=job.wait)
        seconds = time.time() - start
    except ShutdownRequested:
        shutdown = True
        log(f'UMSA launch: launch={launch_id} the host shuts down while {name!r} runs',
            level='warning')
        return LaunchResult(SHUTDOWN, emulator_runs=started and _still_runs(job))
    except Exception as error:  # noqa: BLE001 - part of the result
        # besides ProcessLaunchError e.g. a TypeError of the terminal
        log(f'UMSA launch: launch={launch_id} {name} '
            f'{"run" if started else "launch"} failed: {error}\n{traceback.format_exc()}',
            level='error')
        if started:
            return LaunchResult(RUN_FAILED, error=error, emulator_runs=_still_runs(job))
        return LaunchResult(START_FAILED, error=error)
    finally:
        _after_run(ui, launch_id, shutdown)

    exit_code = _exit_code(job, launch_id)
    log(f'UMSA launch: launch={launch_id} emulator run completed: emulator={name!r} '
        f'{job.label} mode={mode} duration={seconds:.3f}s '
        f'managed_exit_code={exit_code!r}', level='debug')
    return LaunchResult(
        FINISHED, seconds=seconds, exit_code=exit_code, speed=_average_speed(out),
        command=_command(emulation.emurun), out=out, err=err,
        recorded=job.exe != 'marp' and _record_play(job, launch_id, int(seconds)))


def _after_run(ui: LaunchUi, launch_id: str, shutdown: bool) -> None:
    try:
        ui.after_run(shutdown)
    except Exception as error:  # noqa: BLE001 - must not hide the result of the launch
        log(f'UMSA launch: launch={launch_id} the program could not resume after the run: '
            f'{error}\n{traceback.format_exc()}', level='warning')


def _still_runs(job: LaunchJob) -> bool:
    """Return whether the emulator runs after an aborted wait; ``True`` when that cannot be told."""

    if job.emulation.emurun.emulation_start not in (0, 1):
        return False  # the terminal start waits for the end itself
    try:
        return job.emulation.managed_process_status().state is ProcessState.RUNNING
    except Exception:  # noqa: BLE001 - the end of the wait is logged already
        return True


def _exit_code(job: LaunchJob, launch_id: str) -> int | None:
    if job.emulation.emurun.emulation_start not in (0, 1):
        return None
    try:
        return job.emulation.managed_process_status().exit_code
    except Exception as error:  # noqa: BLE001 - optional; treated as unknown
        log(f'UMSA launch: launch={launch_id} could not read the emulator exit status: {error}',
            level='warning')
        return None


def _command(emurun: EmuRun) -> tuple:
    args = [emurun.args] if isinstance(emurun.args, str) else list(emurun.args or [])
    return (emurun.emu_exe, *args) if emurun.emu_exe else tuple(args)


def _average_speed(out: str) -> str:
    """Return the emulation speed of the MAME output, or ``''`` at full speed."""

    if "Average speed:" not in out:
        return ''
    # MAME prints: "Average speed: 97.51% (12 seconds)"; the text is read
    # backwards to take the last occurrence.
    rev = out[::-1]
    percent = rev[rev.find('( %') + 2:rev.find(' :deeps')][::-1]
    return '' if percent == "100.00%" else percent


def _record_play(job: LaunchJob, launch_id: str, seconds: int) -> bool:
    try:
        return job.db.status.record_play(job.actset.get('id'), seconds)
    except Exception as error:  # noqa: BLE001 - play time is optional; must not hide the result
        log(f'UMSA launch: launch={launch_id} could not record the play time: {error}',
            level='warning')
        return False
