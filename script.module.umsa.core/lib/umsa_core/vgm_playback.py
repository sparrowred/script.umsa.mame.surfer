"""MAME VGM playback (:class:`VgmPlayback`): one track at a time in a worker thread.

Owns its own run state, MAME process, socket server and worker; it never
touches the run state of a game launch. ``stop_vgm`` is the only way to stop a
playback.
"""

from __future__ import annotations

import os
import subprocess
import traceback
from collections.abc import Callable
from threading import Event, Lock, Thread, current_thread
from time import monotonic
from typing import Any

from umsa_core import log
from umsa_core.emurun import EmuRun
from umsa_core.process import launch_popen
from umsa_core.vgm_header import MAX_PLAYBACK_SECONDS
from umsa_core.vgm_player import VgmPlayer
from umsa_core.vgm_socket import VgmSocketServer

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


class VgmPlayback:
    """Play VGM tracks with MAME and vgmplay.lua; owns the VGM process and worker."""

    def __init__(self, mame_exe, mame_dir, vgmplay_exe, vgmlua_script, rom_paths,  # noqa: PLR0913 - one parameter per VGM setting
                 vgm_info_callback: Callable[[str], None] | None = None,
                 vgm_stopped_callback: Callable[[], None] | None = None,
                 max_vgm_duration=MAX_PLAYBACK_SECONDS, vgm_port=None,
                 clock: Callable[[], float] = monotonic):
        """Create an idle playback.

        Args:
            vgm_port: Control port setting; ``None``: ``VGMPLAY_PORT`` of the
                environment, else the default port.
            clock: Seconds source of the volume step throttle.
        """
        self.vgm_port = vgm_port
        self.lua_script = vgmlua_script
        self.vgmplay_exe = vgmplay_exe
        # Called with the exception when a VGM worker fails (GUI notification).
        self.on_vgm_error: Callable[[BaseException], Any] | None = None
        # Whether the last playback failed (MAME broke before vgmplay.lua
        # connected, a timeout, an error); set before the stopped callback runs.
        self.last_failed = False
        self._emurun = EmuRun()
        # The last started MAME; _vgm_process is the running one that the
        # stop paths end and that the worker clears when it is done.
        self.process: Any = None
        self._vgm_process: Any = None
        self._vgm_stop = Event()
        # The start lock makes "is a playback running?" and starting its
        # worker one step.
        self._vgm_start_lock = Lock()
        self.pvgm_thread: Thread | None = None
        self.player = VgmPlayer(
            mame_exe=mame_exe,
            mame_dir=mame_dir,
            vgmplay_exe=vgmplay_exe,
            vgmlua_script=vgmlua_script,
            rom_paths=rom_paths,
            vgm_info_callback=vgm_info_callback,
            vgm_stopped_callback=vgm_stopped_callback,
            max_vgm_duration=max_vgm_duration,
        )
        self._clock = clock
        self._volume_lock = Lock()
        self._last_volume_step: float | None = None
        self.vgm_socket = VgmSocketServer(
            logger=log,
            process_exited=lambda: self.process is not None and self.process.poll() is not None,
            # gain_db/state of the level frames feed the music info.
            frame_listener=self.player.on_lua_log,
        )

    def apply_settings(self, mame_exe, mame_dir, vgmplay_exe, rom_paths,
                       max_vgm_duration, vgm_port) -> None:
        """Take over changed settings; a running track keeps its arguments and listener."""
        self.vgmplay_exe = vgmplay_exe
        self.vgm_port = vgm_port
        player = self.player
        player.mame_exe = mame_exe
        player.mame_dir = mame_dir
        player.vgmplay_exe = vgmplay_exe
        player.rom_paths = rom_paths
        player.max_vgm_duration = max_vgm_duration

    @property
    def playvgm(self):
        return self.player.playvgm

    @playvgm.setter
    def playvgm(self, value):
        self.player.playvgm = value

    @property
    def playintrovgm(self):
        return self.player.playintrovgm

    @playintrovgm.setter
    def playintrovgm(self, value):
        self.player.playintrovgm = value

    def _configured_vgm_port(self) -> str | None:
        """Return the VGM control port as a string, ``None`` for the default.

        The setting ``vgm_port`` wins; without one (use outside Kodi) the
        environment variable ``VGMPLAY_PORT`` is used.
        """
        if self.vgm_port:
            return str(self.vgm_port)
        return os.environ.get('VGMPLAY_PORT')

    def _start_vgm_server(self) -> bool:
        """Start the socket server for vgmplay.lua; ``False`` when it failed."""
        if not self.vgm_socket.start_server(self._configured_vgm_port()):
            log("UMSA VGM: failed to start socket server, VGM playback disabled", level='warning')
            self.vgm_socket.close_server()
            return False
        return True

    def _accept_vgm_conn(self) -> bool:
        """Wait up to ``VGM_CONNECT_TIMEOUT`` for vgmplay.lua; return whether it came.

        Logs how long the connection took (data for slower devices).
        """
        started = monotonic()
        connected = self.vgm_socket.wait_for_connection(
            timeout=VGM_CONNECT_TIMEOUT, token=self.player.vgm_token)
        elapsed = monotonic() - started
        if connected:
            log(f'UMSA VGM: Lua connected after {elapsed:.2f} s', level='debug')
        else:
            log(f'UMSA VGM: no Lua connection after {elapsed:.2f} s '
                f'(limit {VGM_CONNECT_TIMEOUT:.0f} s)', level='debug')
        return connected

    def _close_vgm_sockets(self) -> None:
        """Close the VGM socket server and its client."""
        self.vgm_socket.close_server()

    def send_vgmaction(self, data: bytes) -> bool:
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

    def _vgm_workers(self) -> list[Thread]:
        """Return the running VGM worker threads, without the calling thread."""
        return [
            thread for thread in (self.pvgm_thread,)
            if thread is not None and thread is not current_thread()
            and thread.is_alive()]

    def _vgm_busy(self) -> bool:
        """Return ``True`` while a VGM playback runs or its worker still ends.

        A worker stopped with ``stop_vgm(timeout=0)`` keeps running for a
        moment; its ``finally`` resets the playback state and closes the
        socket server, so no new playback may start before it ended.
        """
        return bool(self.playvgm or self._vgm_workers())

    @property
    def vgm_stop_requested(self) -> bool:
        """Return whether :meth:`stop_vgm` ran since the last VGM start."""

        return self._vgm_stop.is_set()

    def _end_vgm_process(self, how: str) -> None:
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

    def stop_vgm(self, timeout: float = VGM_STOP_TIMEOUT) -> bool:
        """Stop the VGM playback in every state.

        ``exit`` over the Lua socket ends a connected track. Without a
        connection (MAME still starting) the process is terminated.
        The workers get ``timeout`` seconds to end; the process is killed
        when they do not. ``timeout=0`` does not wait (Kodi window handlers).

        Returns True when no VGM worker runs any more. Never raises.
        """
        self._vgm_stop.set()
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

    def _wait_vgm_process(self, process, connected: bool) -> tuple[int | None, bool]:
        """Wait for MAME, at most ``VgmPlayer.process_timeout()`` seconds.

        A MAME that does not end on its own (hangs, runs much slower than
        real time) is ended like ``stop_vgm`` does: ``exit`` over the socket,
        then terminate, then kill. The stop request stays unset, so the caller
        sees an ended track, not a stop.

        Returns ``(returncode, timed_out)``; returncode is None when even
        kill did not end the process.
        """
        timeout = self.player.process_timeout()
        try:
            return process.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            pass
        log(f'UMSA Emu: MAME vgmplay did not end within {timeout:.0f} s, stopping it',
            level='warning')
        steps: list[tuple[str | None, float]] = [
            ('terminate', VGM_STOP_TIMEOUT), ('kill', VGM_KILL_JOIN_TIMEOUT)]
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

    def _start_process(self) -> None:
        """Start MAME for the prepared track and keep it in ``process``.

        Raises:
            ProcessLaunchError: When MAME cannot start.
        """
        emurun = self._emurun
        # No terminal fallback: prepare_vgm_run always sets emulation_start 0.
        self.process = launch_popen(
            [emurun.emu_exe, *emurun.args], emurun.working_dir,
            hide_console=emurun.hide_console, env=emurun.env)

    def play_vgm_thread(self, vgm, sec2run=90, intro=False, plan=None, info=None) -> bool:
        """Play one VGM track in the calling (worker) thread.

        ``info`` is the music info title; once vgmplay.lua connected the info
        counts the remaining time down. The end of every playback, also one
        without ``info`` (intro), is reported through ``vgm_stopped_callback``.

        Returns ``False`` when MAME failed before vgmplay.lua connected
        (broken setup or script) or had to be stopped because it did not end
        in time, else ``True``. Never raises; errors go to ``on_vgm_error``.
        """
        port = self.vgm_socket.bound_port
        port_str = str(port) if port is not None else None
        self.player.prepare_vgm_run(self._emurun, vgm, sec2run, intro, plan, info, port_str)
        ok = False
        try:
            ok = self._run_vgm_process()
            return ok
        except Exception as error:  # noqa: BLE001 - a worker must not die silently
            self._report_vgm_error(error)
            return False
        finally:
            self._vgm_process = None
            self.player.stop_info_ticker()
            self.playvgm = False
            self._close_vgm_sockets()
            self.last_failed = not ok
            self.player._notify_vgm_stopped()

    def _run_vgm_process(self) -> bool:
        """Start MAME for the prepared track and wait for its end; the result of :meth:`play_vgm_thread`."""

        if self._vgm_stop.is_set():
            # Stopped while the track was prepared: do not start MAME.
            return True
        self._start_process()
        process = self._vgm_process = self.process
        if self._vgm_stop.is_set():
            # stop_vgm() ran before the process existed.
            self._end_vgm_process('terminate')
        connected = self._accept_vgm_conn()
        if connected:
            self.player.start_info_ticker()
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
            log(f'UMSA Emu: MAME vgmplay has not returned a process: {self._start_process}',
                level='debug')
        return True

    def _report_vgm_error(self, error: BaseException) -> None:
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

    def play_vgm(self, vgm, sec2run=90, intro=False, info=None, plan=None) -> bool:
        """Start a single VGM track in a thread.

        Returns False when a VGM playback runs (or still ends) or the socket
        server or the worker could not start. A start that returns False
        reports no end through ``vgm_stopped_callback``: the caller decides.
        """
        with self._vgm_start_lock:
            if self._vgm_busy():
                log(f'UMSA Emu: play vgm {vgm} - a VGM playback runs, not started',
                    level='debug')
                return False
            self._vgm_stop.clear()
            self.player.begin_vgm_playback()
            if not self._start_vgm_server():
                self.playvgm = False
                return False
            thread = Thread(target=self.play_vgm_thread,
                args=(vgm, sec2run, intro), kwargs={'info': info, 'plan': plan})
            try:
                thread.start()
            except RuntimeError as error:
                log(f'UMSA Emu: play vgm {vgm} - worker did not start: {error}',
                    level='warning')
                self._close_vgm_sockets()
                return False
            self.pvgm_thread = thread
            return True
