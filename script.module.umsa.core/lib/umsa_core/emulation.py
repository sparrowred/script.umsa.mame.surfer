"""Emulator launches and VGM playback (:class:`Emulation`).

``stop_vgm`` is the only way to stop a VGM playback; only one runs at a time.
"""

import os
import shlex
import subprocess
import traceback
from threading import Event, Lock, Thread, current_thread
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
from umsa_core.vgm_player import (
    VGM_MODE_ALL,
    VGM_RANDOM_BATCH_SIZE,  # noqa: F401  (re-exported)
    VGM_RANDOM_MAX_CONSECUTIVE_UNPLAYABLE,  # noqa: F401  (re-exported)
    VgmPlayer,
)
from umsa_core.vgm_socket import VgmSocketServer

CHD_PROCESS_STOP_TIMEOUT = 2
# stop_vgm(): seconds the VGM workers get to end after the stop request, and
# after the kill that follows when they did not.
VGM_STOP_TIMEOUT = 3.0
VGM_KILL_JOIN_TIMEOUT = 1.0
# Longest wait in seconds for vgmplay.lua to connect after MAME was started.
# Measured connects took 0.44-0.79 s; a MAME that fails to start ends the
# wait early (process exit check), so this only bounds a MAME that hangs
# before the script runs.
VGM_CONNECT_TIMEOUT = 10.0
# Shortest gap in seconds between two volume steps sent to vgmplay.lua: Kodi
# raises the volume actions of an analog trigger in bursts, one step per
# action would change the gain by many dB at once (about 5 dB/s while held).
VOLUME_STEP_INTERVAL = 0.2
VOLUME_COMMANDS = (b'volume_up', b'volume_down')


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
    """Launch emulators and play VGM tracks with MAME; owns the processes."""

    def __init__(self, temp_dir='.', mame_ini_file=None, mame_dir='.', mame_exe=None,  # noqa: PLR0913 - one parameter per emulator setting
                    chdman_exe=None, vgmlua_script=None, vgm_info_callback=None, nonmame=None,
                    terminal='', vgmplay_exe='', vgm_stopped_callback=None,
                    vgm_max_duration=MAX_PLAYBACK_SECONDS, rom_cache=False,
                    cache_layout=None, vgm_port=None):
        self.percent = 0 # chd convert
        # None: VGMPLAY_PORT of the environment, else the default port.
        self.vgm_port = vgm_port
        self.mame_exe = mame_exe
        self.mame_dir = mame_dir
        self.chdman_exe = chdman_exe
        self.process = None
        # Called with the exception when a VGM worker fails (GUI notification).
        self.on_vgm_error = None
        # The start lock makes "is a playback running?" and starting its
        # worker one step.
        self._vgm_process = None
        self._vgm_stop = Event()
        self._vgm_start_lock = Lock()
        self.rvgm_thread = None
        self.pvgm_thread = None
        self.process_runner = ProcessRunner()
        self.temp_dir = temp_dir
        self.emurun = EmuRun()
        self.lua_script = vgmlua_script
        # A fresh dict per instance, so instances never share one default.
        self.nonmame = nonmame if nonmame is not None else {}
        self.terminal = terminal
        self.vgmplay_exe = vgmplay_exe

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
        )

        self.vgm_player = VgmPlayer(
            mame_exe=mame_exe,
            mame_dir=mame_dir,
            vgmplay_exe=vgmplay_exe,
            vgmlua_script=vgmlua_script,
            rom_paths=self.mame_ini.get('rompath', []),
            vgm_info_callback=vgm_info_callback,
            vgm_stopped_callback=vgm_stopped_callback,
            max_vgm_duration=vgm_max_duration,
        )

        self._clock = monotonic
        self._volume_lock = Lock()
        self._last_volume_step = None

        self.vgm_socket = VgmSocketServer(
            logger=log,
            process_exited=lambda: self.process is not None and self.process.poll() is not None,
            # gain_db/state of the level frames feed the music info.
            frame_listener=self.vgm_player.on_lua_log,
        )

    @staticmethod
    def _load_mame_ini(mame_ini_file, mame_dir):
        """Return mame.ini parsed with its paths resolved, ``{}`` without a file."""
        if not mame_ini_file:
            return {}
        return resolve_mame_paths(parse_mame_ini(mame_ini_file), mame_dir)

    def apply_settings(self, temp_dir, mame_ini_file, mame_dir, mame_exe, chdman_exe,  # noqa: PLR0913 - one parameter per emulator setting
                       nonmame, terminal, vgmplay_exe, vgm_max_duration,
                       rom_cache=False, cache_layout=None, vgm_port=None):
        """Take over changed settings without recreating the instance.

        A running emulator or VGM track keeps its arguments; the next start
        uses the new values. LaunchPreparer and VgmPlayer hold copies, so they
        are updated too.
        """
        self.temp_dir = temp_dir
        self.mame_dir = mame_dir
        self.mame_exe = mame_exe
        self.chdman_exe = chdman_exe
        self.nonmame = nonmame if nonmame is not None else {}
        self.terminal = terminal
        self.vgmplay_exe = vgmplay_exe
        # Used by the next playback: a running one keeps its listener.
        self.vgm_port = vgm_port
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

        player = self.vgm_player
        player.mame_exe = mame_exe
        player.mame_dir = mame_dir
        player.vgmplay_exe = vgmplay_exe
        player.rom_paths = self.mame_ini.get('rompath', [])
        player.max_vgm_duration = vgm_max_duration

    @property
    def playvgm(self):
        return self.vgm_player.playvgm

    @playvgm.setter
    def playvgm(self, value):
        self.vgm_player.playvgm = value

    @property
    def playintrovgm(self):
        return self.vgm_player.playintrovgm

    @playintrovgm.setter
    def playintrovgm(self, value):
        self.vgm_player.playintrovgm = value

    @property
    def playrandomvgm(self):
        return self.vgm_player.playrandomvgm

    @playrandomvgm.setter
    def playrandomvgm(self, value):
        self.vgm_player.playrandomvgm = value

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

    def prepare_mame_run(self, ggdb, actset, dialog=None):
        self.launch_preparer.prepare_mame_run(self.emurun, ggdb, actset, dialog)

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

    def _configured_vgm_port(self):
        """Return the VGM control port as a string, ``None`` for the default.

        The setting ``vgm_port`` wins; without one (use outside Kodi) the
        environment variable ``VGMPLAY_PORT`` is used.
        """
        if self.vgm_port:
            return str(self.vgm_port)
        return os.environ.get('VGMPLAY_PORT')

    def _start_vgm_server(self):
        """Start the socket server for vgmplay.lua; ``False`` when it failed."""
        if not self.vgm_socket.start_server(self._configured_vgm_port()):
            log("UMSA VGM: failed to start socket server, VGM playback disabled", level='warning')
            self.vgm_socket.close_server()
            return False
        return True

    def _accept_vgm_conn(self):
        """Wait up to ``VGM_CONNECT_TIMEOUT`` for vgmplay.lua; return whether it came.

        Logs how long the connection took (data for slower devices).
        """
        started = monotonic()
        connected = self.vgm_socket.wait_for_connection(
            timeout=VGM_CONNECT_TIMEOUT, token=self.vgm_player.vgm_token)
        elapsed = monotonic() - started
        if connected:
            log(f'UMSA VGM: Lua connected after {elapsed:.2f} s', level='debug')
        else:
            log(f'UMSA VGM: no Lua connection after {elapsed:.2f} s '
                f'(limit {VGM_CONNECT_TIMEOUT:.0f} s)', level='debug')
        return connected

    def _close_vgm_sockets(self):
        """Close the VGM socket server and its client."""
        self.vgm_socket.close_server()

    def send_vgmaction(self, data):
        """Send a command to vgmplay.lua; return ``False`` when it was not sent.

        A volume step within ``VOLUME_STEP_INTERVAL`` of the last sent one is
        dropped and returns ``True``, so a burst of volume actions changes the
        gain by one step only.
        """
        if data.rstrip(b'\n') not in VOLUME_COMMANDS:
            return self.vgm_socket.send_command(data)
        with self._volume_lock:
            now = self._clock()
            if (self._last_volume_step is not None
                    and now - self._last_volume_step < VOLUME_STEP_INTERVAL):
                log('UMSA VGM: volume step skipped', level='debug')
                return True
            sent = self.vgm_socket.send_command(data)
            if sent:
                self._last_volume_step = now
            return sent

    def _vgm_workers(self):
        """Return the running VGM worker threads, without the calling thread."""
        return [
            thread for thread in (self.rvgm_thread, self.pvgm_thread)
            if thread is not None and thread is not current_thread()
            and thread.is_alive()]

    def _vgm_busy(self):
        """Return ``True`` while a VGM playback runs or its worker still ends.

        A worker stopped with ``stop_vgm(timeout=0)`` keeps running for a
        moment; its ``finally`` resets the playback state and closes the
        socket server, so no new playback may start before it ended.
        """
        return bool(self.playvgm or self.playrandomvgm or self._vgm_workers())

    @property
    def vgm_stop_requested(self):
        """Return whether :meth:`stop_vgm` ran since the last VGM start."""

        return self._vgm_stop.is_set()

    def _end_vgm_process(self, how):
        """Terminate or kill the MAME process of the running track."""
        process = self._vgm_process
        if process is None or process.poll() is not None:
            return
        log(f'UMSA Emu: stop vgm - {how} MAME vgmplay', level='debug')
        try:
            getattr(process, how)()
        except Exception as error:  # noqa: BLE001 - stop path; must not mask the original error, logged
            log(f'UMSA Emu: stop vgm - could not {how} MAME vgmplay: {error}',
                level='warning')

    def stop_vgm(self, timeout=VGM_STOP_TIMEOUT):
        """Stop the VGM playback (random and single track) in every state.

        ``exit`` over the Lua socket ends a connected track. Without a
        connection (MAME still starting) the process is terminated, and a
        random playback that sits between two tracks starts no further one.
        The workers get ``timeout`` seconds to end; the process is killed
        when they do not. ``timeout=0`` does not wait (Kodi window handlers).

        Returns True when no VGM worker runs any more. Never raises.
        """
        self._vgm_stop.set()
        self.playrandomvgm = False
        try:
            sent = self.send_vgmaction(b'exit')
        except Exception as error:  # noqa: BLE001 - stop path; falls back to terminate, logged
            log(f'UMSA Emu: stop vgm - exit command failed: {error}', level='warning')
            sent = False
        if not sent:
            self._end_vgm_process('terminate')
        if timeout <= 0:
            return not self._vgm_workers()

        deadline = monotonic() + timeout
        for thread in self._vgm_workers():
            thread.join(max(0.0, deadline - monotonic()))
        if self._vgm_workers():
            self._end_vgm_process('kill')
            deadline = monotonic() + VGM_KILL_JOIN_TIMEOUT
            for thread in self._vgm_workers():
                thread.join(max(0.0, deadline - monotonic()))
        if self._vgm_workers():
            log('UMSA Emu: stop vgm - playback thread still running', level='warning')
            return False
        return True

    def _wait_vgm_process(self, process, connected):
        """Wait for MAME, at most ``VgmPlayer.process_timeout()`` seconds.

        A MAME that does not end on its own (hangs, runs much slower than
        real time) is ended like ``stop_vgm`` does: ``exit`` over the socket,
        then terminate, then kill. The stop request stays unset, so a random
        playback goes on with the next track.

        Returns ``(returncode, timed_out)``; returncode is None when even
        kill did not end the process.
        """
        timeout = self.vgm_player.process_timeout()
        try:
            return process.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            pass
        log(f'UMSA Emu: MAME vgmplay did not end within {timeout:.0f} s, stopping it',
            level='warning')
        steps = [('terminate', VGM_STOP_TIMEOUT), ('kill', VGM_KILL_JOIN_TIMEOUT)]
        if connected:
            try:
                self.send_vgmaction(b'exit')
            except Exception as error:  # noqa: BLE001 - stop path; falls back to terminate, logged
                log(f'UMSA Emu: stop vgm - exit command failed: {error}', level='warning')
            steps.insert(0, (None, VGM_STOP_TIMEOUT))
        for how, wait_seconds in steps:
            if how:
                self._end_vgm_process(how)
            try:
                return process.wait(timeout=wait_seconds), True
            except subprocess.TimeoutExpired:
                pass
        log('UMSA Emu: MAME vgmplay still running after kill', level='warning')
        return None, True

    def play_vgm_thread(self, vgm, sec2run=90, intro=False, close_server=True,
                    plan=None, info=None, title=None):
        """Play one VGM track in the calling (worker) thread.

        ``info`` (single track) and ``title`` (random playback, no stop
        notification per track) are the music info title; once vgmplay.lua
        connected the info counts the remaining time down.

        Returns ``False`` when MAME failed before vgmplay.lua connected
        (broken setup or script) or had to be stopped because it did not end
        in time, else ``True``. Never raises; errors go to ``on_vgm_error``.
        """
        port = self.vgm_socket.bound_port
        port_str = str(port) if port is not None else None
        self.vgm_player.prepare_vgm_run(self.emurun, vgm, sec2run, intro, plan, info, port_str,
                                        title=title)
        try:
            if self._vgm_stop.is_set():
                # Stopped while the track was prepared: do not start MAME.
                return True
            self.run()
            # Kept separately: self.process also serves emulator launches.
            process = self._vgm_process = self.process
            if self._vgm_stop.is_set():
                # stop_vgm() ran before the process existed.
                self._end_vgm_process('terminate')
            connected = self._accept_vgm_conn()
            if connected:
                self.vgm_player.start_info_ticker()
            if process:
                my_rc, timed_out = self._wait_vgm_process(process, connected)
                log(f'UMSA Emu: MAME vgmplay returncode = {my_rc}', level='debug')
                if timed_out:
                    return False
                if not connected and my_rc != 0 and not self._vgm_stop.is_set():
                    log(
                        f'UMSA Emu: MAME vgmplay failed before the Lua script '
                        f'connected (returncode {my_rc})', level='warning')
                    return False
            else:
                log(f'UMSA Emu: MAME vgmplay has not returned a process: {self.run}', level='debug')
            return True
        except Exception as error:  # noqa: BLE001 - a worker must not die silently
            self._report_vgm_error(error)
            return False
        finally:
            self._vgm_process = None
            self.vgm_player.stop_info_ticker()
            self.playvgm = False
            if close_server:
                self._close_vgm_sockets()
            else:
                self.vgm_socket.close_client()
            if info:
                self.vgm_player._notify_vgm_stopped()

    def play_random_vgm_thread(self, textinfo=None, db_path=None, mode=VGM_MODE_ALL):
        """Play random VGM tracks until ``stop_vgm``; runs in the worker thread.

        ``mode`` is one of ``vgm_player.VGM_MODES``.
        """
        self.vgm_player.begin_vgm_playback()
        if not self._start_vgm_server():
            self.playrandomvgm = False
            self.vgm_player._notify_vgm_stopped()
            return
        def run_func(vgm, close_server=True, plan=None, info=None, title=None):
            return self.play_vgm_thread(
                vgm, sec2run=90, intro=False,
                close_server=close_server, plan=plan, info=info, title=title)

        try:
            self.vgm_player.play_random_vgm_thread(
                self.emurun, textinfo, db_path,
                find_roms_func=lambda emurun, rom_paths: self.find_roms(),
                run_func=run_func,
                stop_requested=self._vgm_stop.is_set,
                mode=mode)
        except Exception as error:  # noqa: BLE001 - a worker must not die silently
            self._report_vgm_error(error)
        finally:
            self._close_vgm_sockets()

    def _report_vgm_error(self, error):
        """Log a failed VGM playback and hand it to ``on_vgm_error``."""

        log(f'UMSA VGM: playback failed: {error}\n{traceback.format_exc()}',
            level='error')
        if self.on_vgm_error is None:
            return
        try:
            self.on_vgm_error(error)
        except Exception as callback_error:  # noqa: BLE001 - only a report
            log(f'UMSA VGM: error callback failed: {callback_error}',
                level='warning')

    def play_random_vgm(self, textinfo=None, db_path=None, mode=VGM_MODE_ALL):
        """Start random VGM playback in a worker thread.

        ``mode`` is one of ``vgm_player.VGM_MODES``. Returns ``False`` when a
        VGM playback runs (or still ends) or the worker did not start.
        """
        with self._vgm_start_lock:
            if self._vgm_busy():
                log('UMSA Emu: play random vgm - a VGM playback runs, not started',
                    level='debug')
                return False
            self._vgm_stop.clear()
            self.vgm_player.begin_vgm_playback()
            # Visible at once: a stop before the worker runs must end it.
            self.playrandomvgm = True
            thread = Thread(target=self.play_random_vgm_thread,
                args=(textinfo, db_path, mode))
            try:
                thread.start()
            except RuntimeError as error:
                log(f'UMSA Emu: play random vgm - worker did not start: {error}',
                    level='warning')
                self.playrandomvgm = False
                return False
            self.rvgm_thread = thread
            return True

    def toggle_vgm_favorite(self):
        """Save or remove the playing random track as favourite (``VgmPlayer.toggle_favorite``)."""

        return self.vgm_player.toggle_favorite()

    def play_vgm(self, vgm, sec2run=90, intro=False, info=None, plan=None):
        """Start a single VGM track in a thread.

        Returns False when a VGM playback runs (or still ends) or the socket
        server or the worker could not start.
        """
        with self._vgm_start_lock:
            if self._vgm_busy():
                log(f'UMSA Emu: play vgm {vgm} - a VGM playback runs, not started',
                    level='debug')
                return False
            self._vgm_stop.clear()
            self.vgm_player.begin_vgm_playback()
            if not self._start_vgm_server():
                self.playvgm = False
                if info:
                    self.vgm_player._notify_vgm_stopped()
                return False
            thread = Thread(target=self.play_vgm_thread,
                args=(vgm, sec2run, intro), kwargs={'info': info, 'plan': plan})
            try:
                thread.start()
            except RuntimeError as error:
                log(f'UMSA Emu: play vgm {vgm} - worker did not start: {error}',
                    level='warning')
                self._close_vgm_sockets()
                if info:
                    self.vgm_player._notify_vgm_stopped()
                return False
            self.pvgm_thread = thread
            return True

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
