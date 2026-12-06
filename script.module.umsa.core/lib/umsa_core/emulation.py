"""Emulator launches (:class:`Emulation`).

VGM playback belongs to :class:`~umsa_core.vgm_playback.VgmPlayback`, whose
``stop_vgm`` is the only way to stop it; ``Emulation`` delegates its VGM members.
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
from umsa_core.chd_extractor import (
    CHDExtractionCancelled,  # noqa: F401
    CHDExtractionError,  # noqa: F401
    extract_chd,
)
from umsa_core.emurun import EmuRun
from umsa_core.launch_preparer import LaunchPreparer
from umsa_core.process import (
    LAUNCH_FAILED,
    LAUNCH_PERMISSION_DENIED,
    LAUNCH_PROGRAM_MISSING,
    LAUNCH_WORKING_DIR_MISSING,
    launch_popen,
)
from umsa_core.rom_extractor import extract_rom
from umsa_core.rom_finder import (
    NONMAME,  # noqa: F401
    find_nonmame_roms,
    find_roms,
)
from umsa_core.savestates import state_directory
from umsa_core.vgm_header import (
    MAX_PLAYBACK_SECONDS,
    format_vgm_title,  # noqa: F401  (re-exported for the GUI)
)
from umsa_core.vgm_playback import (
    VGM_CONNECT_TIMEOUT,  # noqa: F401
    VGM_KILL_JOIN_TIMEOUT,  # noqa: F401
    VGM_STOP_TIMEOUT,
    VOLUME_COMMANDS,  # noqa: F401
    VOLUME_STEP_INTERVAL,  # noqa: F401
    VgmPlayback,
)

CHD_PROCESS_STOP_TIMEOUT = 2


def parse_mame_ini(ini_file):
    """Return the ``path`` (lists) and ``directory`` options of mame.ini.

    ``$HOME`` is expanded; an undecodable byte becomes U+FFFD; a missing or
    unreadable file gives ``{}``.
    """

    mame_ini = {}
    try:
        with open(ini_file, encoding='utf-8', errors='replace') as fobj:
            for line in fobj:
                line = line.strip()
                if len(line) == 0:
                    continue
                if line[0] == '#':
                    continue
                option = line.split(' ', 1)
                if len(option) > 0:
                    home_dir = os.path.expanduser('~')
                    if 'path' in option[0]:
                        mame_ini[option[0].strip()] = option[1].replace('$HOME', home_dir).strip().split(';')
                    if 'directory' in option[0]:
                        mame_ini[option[0].strip()] = option[1].replace('$HOME', home_dir).strip()
    except OSError:
        return mame_ini
    return mame_ini


def resolve_mame_paths(mame_ini, mame_dir):
    """Resolve mame.ini path/directory options against the MAME directory.

    ``path`` options are semicolon-separated lists, ``directory`` options are
    single values. Absolute entries are kept as they are (os.path.join
    semantics), matching the cwd (mame_dir) MAME is launched with.
    Environment variables and ``~`` are expanded first, like MAME does
    (the mame.ini of some distributions uses ``$HOME/.mame/...``).
    """

    def resolve(entry):
        return os.path.join(
            mame_dir, os.path.expanduser(os.path.expandvars(entry)))

    resolved = {}
    for key, value in mame_ini.items():
        if isinstance(value, list):
            resolved[key] = [resolve(entry) for entry in value]
        elif 'directory' in key:
            resolved[key] = resolve(value)
        else:
            resolved[key] = value
    return resolved


class Emulation:
    """Launch emulators and own their process; VGM playback goes to ``vgm``."""

    def __init__(self, temp_dir='.', mame_ini_file=None, mame_dir='.', mame_exe=None,  # noqa: PLR0913 - one parameter per emulator setting
                    chdman_exe=None, vgmlua_script=None, vgm_info_callback=None, nonmame=None,
                    terminal='', vgmplay_exe='', vgm_stopped_callback=None,
                    vgm_max_duration=MAX_PLAYBACK_SECONDS, rom_cache=False,
                    cache_layout=None, vgm_port=None, dat_db=None):
        self.percent = 0 # chd convert
        self.mame_exe = mame_exe
        self.mame_dir = mame_dir
        self.chdman_exe = chdman_exe
        self.process = None
        self.process_runner = ProcessRunner()
        self.temp_dir = temp_dir
        self.emurun = EmuRun()
        # A fresh dict per instance, so instances never share one default.
        self.nonmame = nonmame if nonmame is not None else {}
        self.terminal = terminal

        self.mame_ini = self._load_mame_ini(mame_ini_file, mame_dir)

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
        )

        self.vgm = VgmPlayback(
            mame_exe=mame_exe,
            mame_dir=mame_dir,
            vgmplay_exe=vgmplay_exe,
            vgmlua_script=vgmlua_script,
            rom_paths=self.mame_ini.get('rompath', []),
            vgm_info_callback=vgm_info_callback,
            vgm_stopped_callback=vgm_stopped_callback,
            max_vgm_duration=vgm_max_duration,
            vgm_port=vgm_port,
        )

    @staticmethod
    def _load_mame_ini(mame_ini_file, mame_dir):
        """Return mame.ini parsed with its paths resolved, ``{}`` without a file.

        ``hashpath`` defaults to ``hash`` in the MAME working directory, like
        MAME's own default.
        """
        if not mame_ini_file:
            return {}
        options = resolve_mame_paths(parse_mame_ini(mame_ini_file), mame_dir)
        options.setdefault('hashpath', [os.path.join(mame_dir, 'hash')])
        return options

    def apply_settings(self, temp_dir, mame_ini_file, mame_dir, mame_exe, chdman_exe,  # noqa: PLR0913 - one parameter per emulator setting
                       nonmame, terminal, vgmplay_exe, vgm_max_duration,
                       rom_cache=False, cache_layout=None, vgm_port=None):
        """Take over changed settings without recreating the instance.

        A running emulator or VGM track keeps its arguments; the next start
        uses the new values. LaunchPreparer and VgmPlayback hold copies, so
        they are updated too.
        """
        self.temp_dir = temp_dir
        self.mame_dir = mame_dir
        self.mame_exe = mame_exe
        self.chdman_exe = chdman_exe
        self.nonmame = nonmame if nonmame is not None else {}
        self.terminal = terminal
        self.mame_ini = self._load_mame_ini(mame_ini_file, mame_dir)

        preparer = self.launch_preparer
        preparer.mame_exe = mame_exe
        preparer.mame_dir = mame_dir
        preparer.nonmame = self.nonmame
        preparer.mame_ini = self.mame_ini
        preparer.temp_dir = temp_dir
        preparer.terminal = terminal
        preparer.chdman_exe = chdman_exe
        preparer.rom_cache = rom_cache
        preparer.cache_layout = cache_layout

        self.vgm.apply_settings(
            mame_exe, mame_dir, vgmplay_exe, self.mame_ini.get('rompath', []),
            vgm_max_duration, vgm_port)

    @property
    def vgm_player(self):
        return self.vgm.player

    @property
    def vgm_socket(self):
        return self.vgm.vgm_socket

    @property
    def on_vgm_error(self):
        return self.vgm.on_vgm_error

    @on_vgm_error.setter
    def on_vgm_error(self, callback):
        self.vgm.on_vgm_error = callback

    @property
    def playvgm(self):
        return self.vgm.playvgm

    @playvgm.setter
    def playvgm(self, value):
        self.vgm.playvgm = value

    @property
    def playintrovgm(self):
        return self.vgm.playintrovgm

    @playintrovgm.setter
    def playintrovgm(self, value):
        self.vgm.playintrovgm = value

    @property
    def vgm_stop_requested(self):
        return self.vgm.vgm_stop_requested

    def send_vgmaction(self, data):
        return self.vgm.send_vgmaction(data)

    def stop_vgm(self, timeout=VGM_STOP_TIMEOUT):
        return self.vgm.stop_vgm(timeout)

    def play_vgm_thread(self, vgm, sec2run=90, intro=False, plan=None, info=None):
        return self.vgm.play_vgm_thread(vgm, sec2run, intro, plan=plan, info=info)

    def play_vgm(self, vgm, sec2run=90, intro=False, info=None, plan=None):
        return self.vgm.play_vgm(vgm, sec2run, intro, info=info, plan=plan)

    @property
    def snapshot_directory(self):
        return self.mame_ini.get('snapshot_directory', '')

    @property
    def state_directory(self):
        return state_directory(self.mame_ini, self.mame_dir)

    @property
    def rom_paths(self):
        return self.mame_ini.get('rompath', [])

    def run(self):
        """Start the emulator of ``emurun``.

        ``emulation_start`` 0/1 starts a process without pipes in
        ``self.process``; 2 runs it in the terminal - on Windows in a console
        window of its own - and blocks until it ends.

        Raises:
            ProcessLaunchError: When the terminal fallback cannot start.
        """

        args = self._process_args()
        popen_env = {}
        if self.emurun.env is not None:
            popen_env['env'] = self.emurun.env
        # Watch has no pipes here: nothing reads the output of this process
        # (captured launches go through start_managed_process).
        if self.emurun.emulation_start in (0, 1): # Normal, Watch
            self.process = launch_popen(
                args, self.emurun.working_dir,
                hide_console=self.emurun.hide_console, **popen_env)
        elif self.emurun.emulation_start == 2: # Fallback
            self.process = None
            if process_module.is_windows():
                # No terminal with -e on Windows: the program gets a console
                # window of its own and Kodi waits, as for the terminal.
                torun = args
                program = args[0] if args else None
                cwd = self.emurun.working_dir or None
                if cwd and not os.path.isdir(cwd):
                    raise ProcessLaunchError(
                        f'could not start {torun!r}: working directory {cwd!r} does not exist',
                        LAUNCH_WORKING_DIR_MISSING, cwd)
                run_kwargs = {'cwd': cwd, **process_module.new_console_kwargs()}
            else:
                # Most terminals hand the -e string to a shell; shlex.join quotes
                # every argument so names with quotes, $() or backticks stay data.
                torun = [self.terminal, '-e', shlex.join(args)]
                program = self.terminal
                run_kwargs = {}
            launch_id = self.emurun.launch_id or "unknown"
            started_at = monotonic()
            log(
                f'UMSA Emulation: launch={launch_id} starting terminal '
                f'fallback command={args!r} working_dir='
                f'{self.emurun.working_dir!r} terminal_command={torun!r}',
                level='debug')
            try:
                completed = subprocess.run(torun, check=False, **run_kwargs)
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
            if uses_process_runner:
                if self.managed_process_status().state is not ProcessState.RUNNING:
                    wait_cancel = False
            else:
                wait_cancel = False
            if dialog is not None and dialog.iscanceled():
                dialog.update(60, 'emulator stopping...')
                wait_cancel = False
                log("UMSA gui: run_emulator: cancel pressed, sending SIGTERM")
                if uses_process_runner:
                    self.terminate_managed_process()
                else:
                    self.terminate()
                # A shutdown request ends the grace time early: kill at once.
                wait(3000)
                if (uses_process_runner and
                        self.managed_process_status().state is ProcessState.RUNNING):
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

    def terminate(self):
        if self.process:
            self.process.terminate()

    def kill(self):
        if self.process:
            self.process.kill()

    def find_nonmame_roms(self, exodos_shell=''):
        find_nonmame_roms(self.emurun, self.nonmame, exodos_shell)

    def find_roms(self, swl_name=None, set_name=None):
        """Find the ROM zip and CHD files in the MAME rompath.

        With ``swl_name`` and ``set_name`` (VGM) the result is returned and
        ``emurun`` keeps its names; otherwise ``emurun`` is filled and
        ``None`` returned.
        """
        if swl_name and set_name:
            old_swl = self.emurun.swl_name
            old_set = self.emurun.set_name
            self.emurun.swl_name = swl_name
            self.emurun.set_name = set_name
            result = find_roms(self.emurun, self.rom_paths)
            self.emurun.swl_name = old_swl
            self.emurun.set_name = old_set
            return result
        else:
            find_roms(self.emurun, self.rom_paths)
            return None

    def extract_chd(self, sleep=None, dialog=None, wait=None):
        return extract_chd(self.emurun, self.chdman_exe, sleep, dialog, wait)

    def extract_rom(self):
        self.emurun.hash_paths = self.mame_ini.get('hashpath', [])
        return extract_rom(self.emurun)

    def demul(self):
        """Set the Demul arguments: ``-run=[dc,naomi,awave,...] -rom=``."""
        return self.launch_preparer.demul(self.emurun)

    def fsuae(self):
        """Set the FS-UAE arguments.

        args: --floppies_dir=<temp_dir> --floppy_drive_0=disk1 ...
              --floppy_image_0=disk1 --floppy_image_1=disk2 ...
        or    --cdrom-drive-0=path/to/cd-image = cue/iso
        """
        self.launch_preparer.fsuae(self.emurun)

    def other_emulator(self, emu_infos, dialog=None, sleep=None, wait=None):
        return self.launch_preparer.other_emulator(
            self.emurun, emu_infos, dialog, sleep, wait=wait)
