"""Play one music track through a command line player (``sidplayfp``, ffplay, mpv).

Kodi-free: the process handling is :class:`umsa_core.process.ProcessRunner`.
"""

from __future__ import annotations

import math
import os
import threading
import time
from typing import Callable

from .process import ProcessRunner, ProcessState

# a stopped process gets this long to end before it is killed
KILL_GRACE_SECONDS = 2.0
EXIT_TAIL_LINES = 5


def sidplay_command(exe, path, tune, seconds) -> list:
    """Return the command line that plays the 1-based ``tune`` of ``path`` for ``seconds``.

    Only this function knows the arguments of the player: ``-o<n>`` selects
    the tune, ``-os`` plays that tune only, ``-t<s>`` is the play length in
    whole seconds (rounded up, at least 1) and ``-q`` silences the console.
    """

    return [exe, f'-o{tune}', '-os', f'-t{max(1, math.ceil(seconds))}', '-q', path]


def spcplay_command(exe, path, tune, seconds) -> list:
    """Return the command line that plays the SPC file ``path`` for ``seconds``.

    ``tune`` is ignored: one SPC file is one track. Only this function knows
    the arguments of the players; the lower-cased program name without
    extension picks the player: ``mpv`` gets ``--no-video --no-terminal
    --length=<s>``, everything else is taken for ffplay and gets ``-nodisp
    -autoexit -loglevel error -t <s>``. ``<s>`` is whole seconds, rounded up,
    at least 1.
    """

    length = max(1, math.ceil(seconds))
    name = os.path.splitext(str(exe).replace('\\', '/').rsplit('/', 1)[-1])[0].lower()
    if name.startswith('mpv'):
        return [exe, '--no-video', '--no-terminal', f'--length={length}', path]
    return [exe, '-nodisp', '-autoexit', '-loglevel', 'error', '-t', str(length), path]


class MusicProcessPlayer:
    """Own the player process of one music track; a new track ends the old one.

    ``stop`` and ``play`` never wait (they run in Kodi callbacks): a process
    that was asked to end is remembered and killed by :meth:`kill_if_alive`
    once its grace time is over. Safe to call from several threads.
    """

    def __init__(self, command: Callable[..., list],
                 runner_factory: Callable[[], ProcessRunner] = ProcessRunner,
                 clock: Callable[[], float] = time.monotonic,
                 grace: float = KILL_GRACE_SECONDS) -> None:
        self._command = command
        self._runner_factory = runner_factory
        self._clock = clock
        self._grace = grace
        self._lock = threading.Lock()
        self._runner: ProcessRunner | None = None
        self._started = 0.0
        self._tune = 0
        self._dying: list = []

    def play(self, exe, path, tune, seconds) -> None:
        """Start the player for ``tune`` after asking a running one to end.

        The command line comes from the ``command`` builder of the player.

        Raises:
            ProcessLaunchError: The program is missing or cannot be started;
                a running tune was ended anyway.
        """

        command = self._command(exe, path, tune, seconds)
        with self._lock:
            self._retire()
            runner = self._runner_factory()
            runner.start(command, None, capture_output=True,
                         hide_console=True, stdin_devnull=True)
            self._runner = runner
            self._started = self._clock()
            self._tune = tune

    def stop(self) -> None:
        """Ask the process to end; never waits."""

        with self._lock:
            self._retire()

    def kill_if_alive(self, force: bool = False) -> bool:
        """Kill the stopped processes whose grace time is over (all with ``force``).

        Returns:
            Whether a stopped process is still alive afterwards.
        """

        with self._lock:
            now = self._clock()
            alive = []
            for runner, deadline in self._dying:
                if runner.status().state is not ProcessState.RUNNING:
                    continue
                if force or now >= deadline:
                    runner.kill()
                alive.append((runner, deadline))
            self._dying = alive
            return bool(alive)

    @property
    def running(self) -> bool:
        """Return whether the current process runs."""

        with self._lock:
            return (self._runner is not None
                    and self._runner.status().state is ProcessState.RUNNING)

    @property
    def tune(self) -> int:
        """Return the tune of the current process, ``0`` after a stop."""

        return self._tune

    def elapsed(self) -> float:
        """Return the seconds since the current process was started."""

        return self._clock() - self._started if self._runner is not None else 0.0

    def exit_tail(self) -> str:
        """Return the last output lines of a process that ended with a code other than 0.

        Empty while it runs, after a clean end and after :meth:`stop`.
        """

        with self._lock:
            runner = self._runner
            if runner is None:
                return ''
            status = runner.status()
            if status.state is not ProcessState.STOPPED or status.exit_code == 0:
                return ''
            try:
                out, err = runner.read_output()
            except (RuntimeError, OSError, ValueError):
                return ''
        text = (out + b'\n' + err).decode('utf-8', 'replace')
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return '\n'.join(lines[-EXIT_TAIL_LINES:])

    def _retire(self) -> None:
        """Ask the current process to end and remember it for the kill (lock held)."""

        runner, self._runner, self._tune = self._runner, None, 0
        if runner is None or runner.status().state is not ProcessState.RUNNING:
            return
        runner.terminate()
        self._dying.append((runner, self._clock() + self._grace))
