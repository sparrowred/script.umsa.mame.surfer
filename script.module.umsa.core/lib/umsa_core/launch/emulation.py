"""Emulator launches (:class:`Emulation`).

VGM playback belongs to :class:`~umsa_core.music.vgm.playback.VgmPlayback`, which the
music service owns.
"""

import os
import shlex
import subprocess
from time import monotonic

from umsa_core import (
    ProcessLaunchError,
    ProcessRunner,
    ProcessState,
    ProcessStatus,
    log,
)
from umsa_core import process as process_module

# Some names below are re-exported for callers that import them from here.
from umsa_core.abort import ShutdownRequested, resolve_wait
from umsa_core.launch.chd_extractor import (
    CHDExtractionCancelled,  # noqa: F401
    CHDExtractionError,  # noqa: F401
    extract_chd,
)
from umsa_core.launch.emurun import EmuRun
from umsa_core.launch.preparer import LaunchPreparer
from umsa_core.launch.rom_cache import CacheLayout
from umsa_core.launch.rom_extractor import extract_rom
from umsa_core.launch.rom_finder import (
    find_nonmame_roms,
    find_roms,
    use_cached_archive,
)
from umsa_core.mame_ini import load_mame_options
from umsa_core.process import (
    LAUNCH_FAILED,
    LAUNCH_PERMISSION_DENIED,
    LAUNCH_PROGRAM_MISSING,
    LAUNCH_WORKING_DIR_MISSING,
)


class Emulation:
    """Launch emulators and own their process."""

    def __init__(self, temp_dir='.', mame_ini_file=None, mame_dir='.', mame_exe=None,  # noqa: PLR0913 - one parameter per emulator setting
                    chdman_exe=None, nonmame=None, terminal='', rom_cache=False,
                    cache_layout=None, dat_db=None, choose_system=None):
        self.mame_exe = mame_exe
        self.mame_dir = mame_dir
        self.chdman_exe = chdman_exe
        self.process_runner = ProcessRunner()
        self.temp_dir = temp_dir
        self.emurun = EmuRun()
        # A fresh dict per instance, so instances never share one default.
        self.nonmame = nonmame if nonmame is not None else {}
        self.terminal = terminal

        self.mame_ini = load_mame_options(mame_ini_file, mame_dir)

        self.launch_preparer = LaunchPreparer(
            mame_exe=mame_exe,
            mame_dir=mame_dir,
            nonmame=self.nonmame,
            mame_ini=self.mame_ini,
            temp_dir=temp_dir,
            terminal=terminal,
            chdman_exe=chdman_exe,
            find_roms=find_roms,
            find_nonmame_roms=find_nonmame_roms,
            extract_rom=extract_rom,
            extract_chd=extract_chd,
            rom_cache=rom_cache,
            cache_layout=cache_layout,
            dat_db=dat_db,
            choose_system=choose_system,
        )

    @classmethod
    def from_settings(cls, settings, paths, dat_db, choose_system=None) -> "Emulation":
        """Build the instance a program launches with.

        Args:
            settings: The ``SharedSettings``; ``rom_temp_dir`` must be set.
            paths: The ``EmulationPaths`` resolved from them.
            dat_db: Path of ``dat.db`` (machine index).
            choose_system: ``choose_system(folders) -> folder`` of the
                Batocera layout; raises ``CacheCopyCancelled``. ``None``
                takes the first one.
        """

        emulation = cls(dat_db=dat_db, choose_system=choose_system)
        emulation.apply_settings(settings, paths)
        return emulation

    def apply_settings(self, settings, paths):
        """Take over ``SharedSettings`` and the ``EmulationPaths`` resolved from them.

        A running emulator keeps its arguments; the next start uses the new
        values. LaunchPreparer holds copies, so it is updated too.
        """
        self.temp_dir = settings.rom_temp_dir
        self.mame_dir = paths.mame_working_dir
        self.mame_exe = paths.mame_exe
        self.chdman_exe = paths.chdman_exe
        self.nonmame = settings.nonmame
        self.terminal = settings.terminal
        self.mame_ini = load_mame_options(paths.mame_ini, paths.mame_working_dir)

        preparer = self.launch_preparer
        preparer.mame_exe = self.mame_exe
        preparer.mame_dir = self.mame_dir
        preparer.nonmame = self.nonmame
        preparer.mame_ini = self.mame_ini
        preparer.temp_dir = self.temp_dir
        preparer.terminal = self.terminal
        preparer.chdman_exe = self.chdman_exe
        preparer.rom_cache = settings.rom_cache
        # one layout for extracted sets and copies of all starts
        preparer.cache_layout = CacheLayout(
            self.temp_dir, settings.batocera_layout, paths.batomame, paths.fbneo)

    @property
    def snapshot_directory(self):
        return self.mame_ini.get('snapshot_directory', '')

    @property
    def state_directory(self):
        return self.mame_ini.get('state_directory', '')

    @property
    def rom_paths(self):
        return self.mame_ini.get('rompath', [])

    def run(self):
        """Run the emulator of ``emurun`` in the terminal (Fallback mode) and wait for its end.

        On Windows the program gets a console window of its own instead of a
        terminal. The other modes go through :meth:`start_managed_process`.

        Raises:
            ProcessLaunchError: When the working directory does not exist or
                the terminal fallback cannot start.
        """

        args = self._process_args()
        cwd = self.emurun.working_dir or None
        if process_module.is_windows():
            # No terminal with -e on Windows: the program gets a console
            # window of its own and Kodi waits, as for the terminal.
            torun = args
            program = args[0] if args else None
            run_kwargs = process_module.new_console_kwargs()
        else:
            # Most terminals hand the -e string to a shell; shlex.join quotes
            # every argument so names with quotes, $() or backticks stay data.
            torun = [self.terminal, '-e', shlex.join(args)]
            program = self.terminal
            run_kwargs = {}
        if cwd and not os.path.isdir(cwd):
            raise ProcessLaunchError(
                f'could not start {torun!r}: working directory {cwd!r} does not exist',
                LAUNCH_WORKING_DIR_MISSING, cwd)
        launch_id = self.emurun.launch_id or "unknown"
        started_at = monotonic()
        log(
            f'UMSA Emulation: launch={launch_id} starting terminal '
            f'fallback command={args!r} working_dir='
            f'{self.emurun.working_dir!r} terminal_command={torun!r}',
            level='debug')
        try:
            completed = subprocess.run(torun, check=False, cwd=cwd, **run_kwargs)
        except OSError as error:
            log(
                f'UMSA Emulation: launch={launch_id} could not start '
                f'terminal fallback '
                f'{torun!r}: {error}', level='error')
            if isinstance(error, FileNotFoundError):
                reason = LAUNCH_PROGRAM_MISSING
            elif isinstance(error, PermissionError):
                reason = LAUNCH_PERMISSION_DENIED
            else:
                reason = LAUNCH_FAILED
            raise ProcessLaunchError(
                f'could not start terminal fallback {torun!r}: {error}',
                reason, program if reason != LAUNCH_FAILED else None,
            ) from error
        duration = monotonic() - started_at
        log(
            f'UMSA Emulation: launch={launch_id} terminal fallback '
            f'completed with exit code {completed.returncode} after '
            f'{duration:.3f}s',
            level='debug')
        if completed.returncode != 0:
            log(
                f'UMSA Emulation: launch={launch_id} terminal fallback '
                f'exited with code {completed.returncode}: {torun!r}',
                level='error')

    def _process_args(self):
        """Return the command used by direct process launches."""

        args = []
        if isinstance(self.emurun.args, list):
            args = [self.emurun.emu_exe, *self.emurun.args]
        elif isinstance(self.emurun.args, str):
            args = [self.emurun.emu_exe, self.emurun.args]
        else:
            log(f"UMSA Emulation, run: unknown type for args = {type(self.emurun.args)}", level='warning')
        return args

    def start_managed_process(self, capture_output=False):
        """Start the emulator through the Core process runner; ``OSError`` propagates."""

        args = self._process_args()
        launch_id = self.emurun.launch_id or "unknown"
        working_dir = self.emurun.working_dir
        log(
            f"UMSA Emulation: launch={launch_id} starting managed process "
            f"command={args!r} working_dir={working_dir!r}",
            level="debug",
        )
        try:
            self.process_runner.start(
                args,
                cwd=working_dir,
                capture_output=capture_output,
                env=self.emurun.env,
            )
        except OSError as error:
            log(
                f"UMSA Emulation: launch={launch_id} managed process "
                f"startup failed: {error}",
                level="error",
            )
            raise
        log(
            f"UMSA Emulation: launch={launch_id} managed process started",
            level="debug",
        )

    def managed_process_status(self) -> ProcessStatus:
        return self.process_runner.status()

    def terminate_managed_process(self):
        self.process_runner.terminate()

    def kill_managed_process(self):
        self.process_runner.kill()

    def read_managed_process_output(self):
        return self.process_runner.read_output()

    def prepare_exodos_run(self, emu_infos):
        self.launch_preparer.prepare_exodos_run(self.emurun, emu_infos)

    def prepare_marp_run(self, emu_infos):
        self.launch_preparer.prepare_marp_run(self.emurun, emu_infos)

    def prepare_mame_run(self, ggdb, actset, dialog=None, wait=None):
        self.launch_preparer.prepare_mame_run(self.emurun, ggdb, actset, dialog, wait)

    def wait_for_completion(self, dialog=None, sleep=None, wait=None):
        """Wait for the running emulator to stop or the user to cancel.

        Returns ``(stdout, stderr)``, filled only for ``emulation_start`` 1.
        In Fallback mode :meth:`run` has already waited for the program, so
        only a stop request of the host is checked.
        ``wait`` is an abort-aware ``wait(ms) -> bool``
        (:data:`umsa_core.abort.Wait`); without it the millisecond ``sleep``
        is used and no stop request is ever seen.

        Raises:
            ShutdownRequested: When the host asks to stop while the emulator
                runs. The emulator keeps running (detached) and its output is
                not read.
        """

        wait = resolve_wait(wait, sleep)
        uses_process_runner = self.emurun.emulation_start in (0, 1)
        out, err = '', ''
        wait_cancel = True
        while wait_cancel:
            if wait(1000):
                log(
                    "UMSA Emulation: shutdown requested, leaving the emulator "
                    "running (detached)",
                    level='warning')
                raise ShutdownRequested("shutdown while the emulator runs")
            if not uses_process_runner:
                break
            if self.managed_process_status().state is not ProcessState.RUNNING:
                wait_cancel = False
            if dialog is not None and dialog.iscanceled():
                dialog.update(60, 'emulator stopping...')
                wait_cancel = False
                log("UMSA gui: run_emulator: cancel pressed, sending SIGTERM")
                self.terminate_managed_process()
                # A shutdown request ends the grace time early: kill at once.
                wait(3000)
                if self.managed_process_status().state is ProcessState.RUNNING:
                    log(
                        "UMSA gui: run_emulator: process does not terminate, sending SIGKILL")
                    self.kill_managed_process()
        if self.emurun.emulation_start == 1:
            process_out, process_err = self.read_managed_process_output()
            out = process_out.decode('utf-8', errors='ignore')
            err = process_err.decode('utf-8', errors='ignore')
        return out, err


    def after_run(self):
        """Remove the launch symlinks and reset ``emurun``."""

        emurun = self.emurun
        try:
            self.launch_preparer.cleanup_symlinks(emurun)
        finally:
            self.emurun = EmuRun()

    def find_nonmame_roms(self, exodos_shell=''):
        """Find the archive of a non-MAME set; a downloaded one in the ROM cache counts too."""
        find_nonmame_roms(self.emurun, self.nonmame, exodos_shell)
        preparer = self.launch_preparer
        use_cached_archive(self.emurun, preparer.run_layout(self.emurun))

    def choose_extract_folder(self):
        """Set ``emurun.folder``; the user chooses when the ROM cache has several folders for the set.

        Raises:
            CacheCopyCancelled: The user cancelled the choice.
        """
        self.emurun.folder = self.launch_preparer.extract_folder(self.emurun, write=True)

    def find_roms(self, swl_name=None, set_name=None, dialog=None, wait=None):
        """Find the ROM zip and CHD files in the MAME rompath.

        With ``swl_name`` and ``set_name`` (VGM) the result is returned and
        ``emurun`` is not touched; otherwise ``emurun`` is filled
        (:meth:`LaunchPreparer.find_set`: also from the ROM cache or out of
        the parent's zip, with ``dialog`` and ``wait``) and ``None`` returned.
        """
        if swl_name and set_name:
            return find_roms(EmuRun(swl_name=swl_name, set_name=set_name), self.rom_paths)
        else:
            self.launch_preparer.find_set(self.emurun, dialog, wait)
            return None

    def download_plan(self, links, machine=None):
        """Return the downloads of the missing files of ``emurun`` (:meth:`LaunchPreparer.download_plan`)."""
        return self.launch_preparer.download_plan(self.emurun, links, machine)

    def cache_archives(self, dialog=None, wait=None):
        """Put the found archives into the ROM cache (:meth:`LaunchPreparer.cache_archives`)."""
        self.launch_preparer.cache_archives(self.emurun, dialog, wait)

    def extract_rom(self, dialog=None, wait=None):
        """Extract the ROM of ``emurun`` (:func:`umsa_core.launch.rom_extractor.extract_rom`)."""
        self.emurun.hash_paths = self.mame_ini.get('hashpath', [])
        extract_rom(self.emurun, dialog, wait)

    def other_emulator(self, emu_infos, dialog=None, sleep=None, wait=None):
        """Prepare ``emurun`` for a non-MAME emulator (:meth:`LaunchPreparer.other_emulator`)."""
        self.launch_preparer.other_emulator(
            self.emurun, emu_infos, dialog, sleep, wait=wait)
