"""Start emulator processes and own one (:class:`ProcessRunner`)."""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from os import SEEK_END, PathLike
from subprocess import Popen
from tempfile import TemporaryFile
from typing import BinaryIO, Sequence, Union

ProcessCommand = Union[str, Sequence[str]]
WorkingDirectory = Union[str, PathLike]

# read_output() returns at most this many bytes from the end of each stream.
OUTPUT_TAIL_BYTES = 1024 * 1024


class ProcessState(Enum):
    """Observable state of a managed process."""

    UNKNOWN = "unknown"
    RUNNING = "running"
    STOPPED = "stopped"


@dataclass(frozen=True)
class ProcessStatus:
    """Process state and exit code when the process has stopped.

    ``UNKNOWN`` means this runner has no successfully started process.
    """

    state: ProcessState
    exit_code: int | None = None


# ProcessLaunchError.reason: why a start failed (machine-readable).
LAUNCH_WORKING_DIR_MISSING = 'working_dir_missing'
LAUNCH_PROGRAM_MISSING = 'program_missing'
LAUNCH_PERMISSION_DENIED = 'permission_denied'
LAUNCH_FAILED = 'launch_failed'

# subprocess defines these only on Windows.
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_CONSOLE = 0x00000010
_WM_CLOSE = 0x0010


def is_windows() -> bool:
    return os.name == 'nt'


def hidden_console_kwargs() -> dict:
    """Return the ``Popen`` arguments that start a console program without a window.

    Kodi has no console, so Windows would open a visible one for every
    console program it starts. ``{}`` on other systems.
    """

    if not is_windows():
        return {}
    return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', _CREATE_NO_WINDOW)}


def new_console_kwargs() -> dict:
    """Return the ``Popen`` arguments that give a console program a window of its own.

    Windows only (the replacement of a terminal); ``{}`` elsewhere.
    """

    if not is_windows():
        return {}
    return {'creationflags': getattr(subprocess, 'CREATE_NEW_CONSOLE', _CREATE_NEW_CONSOLE)}


class ProcessLaunchError(OSError):
    """Raised when the operating system cannot start a requested process.

    An ``OSError``, like the ``Popen`` failure it wraps. ``reason`` is one of
    the ``LAUNCH_*`` constants, ``path`` the path concerned (working directory
    or program), when known.
    """

    def __init__(self, message, reason=LAUNCH_FAILED, path=None):
        super().__init__(message)
        self.reason = reason
        self.path = path


def launch_popen(command: ProcessCommand, cwd: WorkingDirectory | None,
                 hide_console: bool = False, **popen_kwargs) -> Popen:
    """Start ``command`` with ``Popen``; the one place that starts emulators.

    A missing working directory is reported before anything is started.
    Every ``OSError`` of ``Popen`` becomes a ``ProcessLaunchError`` whose
    ``reason`` tells a missing working directory, a missing program and a
    missing permission apart. An empty program is reported as
    ``LAUNCH_PROGRAM_MISSING`` without starting anything. ``hide_console``:
    on Windows no console window for a console program (flags are OR-ed
    into ``creationflags``). ``cwd`` ``''`` or ``None`` means the current
    directory of Kodi.
    """

    cwd = cwd or None
    if cwd and not os.path.isdir(cwd):
        raise ProcessLaunchError(
            f"could not start process {command!r}: working directory "
            f"{cwd!r} does not exist",
            LAUNCH_WORKING_DIR_MISSING, cwd)
    program = _program(command)
    if program is None or not str(os.fsdecode(program)).strip():
        raise ProcessLaunchError(
            f"could not start process {command!r}: no program configured",
            LAUNCH_PROGRAM_MISSING, '')
    if hide_console:
        for key, value in hidden_console_kwargs().items():
            popen_kwargs[key] = popen_kwargs.get(key, 0) | value
    try:
        return Popen(command, cwd=cwd, **popen_kwargs)
    except OSError as error:
        if cwd is not None and error.filename == cwd:
            reason, path = LAUNCH_WORKING_DIR_MISSING, cwd
        elif isinstance(error, FileNotFoundError):
            reason, path = LAUNCH_PROGRAM_MISSING, _program(command)
        elif isinstance(error, PermissionError):
            reason, path = LAUNCH_PERMISSION_DENIED, _program(command)
        else:
            reason, path = LAUNCH_FAILED, None
        raise ProcessLaunchError(
            f"could not start process {command!r}: {error}", reason, path,
        ) from error


def _post_wm_close(pid: int) -> int:
    """Post ``WM_CLOSE`` to the visible top-level windows of ``pid``; return their number.

    Windows only: a program that gets ``WM_CLOSE`` ends normally (MAME saves
    NVRAM and cfg), ``TerminateProcess`` does not.
    """

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL('user32', use_last_error=True)  # type: ignore[attr-defined]  # Windows-only API
    windows = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]  # Windows-only API
    def collect(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            windows.append(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    for hwnd in windows:
        user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
    return len(windows)


def _program(command: ProcessCommand):
    """Return the program of ``command`` (its first element)."""

    if isinstance(command, (str, bytes, PathLike)):
        return command
    return command[0] if command else None


class ProcessRunner:
    """Own one child process without exposing ``Popen``; not thread-safe.

    A successful start after exit replaces the previous process and its
    output; a failed start keeps the previous one. Captured output goes to
    anonymous temporary files, not pipes, so the child never blocks on a full
    pipe buffer; a process that outlives its owner keeps writing to them.
    """

    def __init__(self) -> None:
        self._process: Popen | None = None
        self._capture_output = False
        self._stdout_file: BinaryIO | None = None
        self._stderr_file: BinaryIO | None = None

    def start(
        self,
        command: ProcessCommand,
        cwd: WorkingDirectory | None,
        capture_output: bool = False,
        env: Mapping[str, str] | None = None,
        hide_console: bool = False,
        stdin_devnull: bool = False,
    ) -> None:
        """Start a process.

        ``cwd`` ``''`` or ``None`` means the current directory of Kodi.
        ``hide_console`` starts a console program without a window (Windows),
        ``stdin_devnull`` gives it no standard input.

        Raises:
            RuntimeError: If the owned process still runs.
            ProcessLaunchError: If the process cannot start.
        """

        if self.status().state is ProcessState.RUNNING:
            raise RuntimeError("a process is already running")

        stdout_file: BinaryIO | None = None
        stderr_file: BinaryIO | None = None
        extra: dict = {'stdin': subprocess.DEVNULL} if stdin_devnull else {}
        try:
            if capture_output:
                # The runner owns both files beyond this call.
                stdout_file = TemporaryFile()  # noqa: SIM115
                stderr_file = TemporaryFile()  # noqa: SIM115
                process = launch_popen(
                    command, cwd, hide_console=hide_console,
                    stdout=stdout_file, stderr=stderr_file, env=env, **extra,
                )
            else:
                process = launch_popen(
                    command, cwd, hide_console=hide_console, env=env, **extra)
        except ProcessLaunchError:
            _close_files(stdout_file, stderr_file)
            raise
        except OSError as error:
            # The capture files could not be created.
            _close_files(stdout_file, stderr_file)
            raise ProcessLaunchError(
                f"could not start process {command!r}: {error}"
            ) from error
        _close_files(self._stdout_file, self._stderr_file)
        self._process = process
        self._capture_output = capture_output
        self._stdout_file = stdout_file
        self._stderr_file = stderr_file

    def status(self) -> ProcessStatus:
        """Return the state of the owned process (``UNKNOWN`` without one)."""

        if self._process is None:
            return ProcessStatus(ProcessState.UNKNOWN)

        exit_code = self._process.poll()
        if exit_code is None:
            return ProcessStatus(ProcessState.RUNNING)
        return ProcessStatus(ProcessState.STOPPED, exit_code)

    def terminate(self) -> None:
        """Ask the owned process to end.

        Windows: ``WM_CLOSE`` to its windows first, because ``Popen.terminate``
        is ``TerminateProcess`` there; without a window ``Popen.terminate``.
        """

        if self._process is None:
            return
        if is_windows() and self._process.poll() is None:
            try:
                if _post_wm_close(self._process.pid):
                    return
            except (OSError, AttributeError, ValueError):
                pass
        self._process.terminate()

    def kill(self) -> None:
        if self._process is not None:
            self._process.kill()

    def close(self) -> None:
        """Close the capture files; never raises.

        Idempotent and without effect on the process. Afterwards
        :meth:`read_output` raises ``RuntimeError``.
        """

        stdout, stderr = self._stdout_file, self._stderr_file
        self._stdout_file = None
        self._stderr_file = None
        _close_files(stdout, stderr)

    def read_output(self) -> tuple[bytes, bytes]:
        """Return the last ``OUTPUT_TAIL_BYTES`` of the captured stdout and stderr.

        Never blocks. Call it after the process stopped: parent and child
        share the file offset, a read while the child writes can misplace its
        output. Raises ``RuntimeError`` after :meth:`close`.
        """

        if self._process is None or not self._capture_output:
            raise RuntimeError("no captured process output is available")
        stdout = self._stdout_file
        stderr = self._stderr_file
        if stdout is None or stderr is None:
            raise RuntimeError("captured process streams are unavailable")
        return _read_tail(stdout), _read_tail(stderr)


def _read_tail(stream: BinaryIO) -> bytes:
    """Return at most the last ``OUTPUT_TAIL_BYTES`` of a captured stream."""

    size = stream.seek(0, SEEK_END)
    stream.seek(max(0, size - OUTPUT_TAIL_BYTES))
    return stream.read()


def _close_files(*files: BinaryIO | None) -> None:
    """Close the capture files that were opened."""

    for file in files:
        if file is not None:
            with contextlib.suppress(OSError):
                file.close()
