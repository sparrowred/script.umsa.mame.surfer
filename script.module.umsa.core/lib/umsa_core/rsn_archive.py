"""Unpack an ``.rsn`` (RAR) archive of SPC files with an archive program.

Kodi-free: the programs (7-Zip family, ``unrar``) run through
:class:`umsa_core.process.ProcessRunner`. Python's standard library cannot read RAR.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Callable

from .abort import Wait, resolve_wait
from .logging import log
from .process import ProcessLaunchError, ProcessRunner, ProcessState
from .spc_tunes import spc_members

RSN_EXTENSIONS = (".rsn", ".RSN")

# Programs looked up on PATH after the one of the setting.
ARCHIVER_NAMES = ("7z", "7zz", "7za", "unrar")

POLL_MS = 100


def rsn_path(spcsets_dir, set_name) -> str | None:
    """Return ``<dir>/<set_name>.rsn`` (or ``.RSN``) when it is a file.

    ``None`` for an empty folder setting or a missing file.
    """

    if not spcsets_dir:
        return None
    for extension in RSN_EXTENSIONS:
        path = os.path.join(spcsets_dir, set_name + extension)
        if os.path.isfile(path):
            return path
    return None


def archiver_candidates(setting) -> list:
    """Return the archive programs to try: the ``setting``, then ``PATH`` programs.

    The setting counts only when it is a file. Programs that resolve to the
    same file appear once.
    """

    found = []
    seen = set()
    paths = [setting] if setting and os.path.isfile(setting) else []
    paths.extend(shutil.which(name) for name in ARCHIVER_NAMES)
    for path in paths:
        if not path:
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        found.append(path)
    return found


def extract_command(exe, archive, target_dir) -> list:
    """Return the command line that unpacks ``archive`` into ``target_dir``.

    Only this function knows the arguments of the programs: a program name
    starting with ``unrar`` gets the ``unrar`` syntax (overwrite, no prompts,
    quiet, target folder with a trailing separator), every other program is
    taken for the 7-Zip family (no prompts, no progress, ``-o<dir>``).
    """

    name = os.path.basename(str(exe).replace("\\", "/")).lower()
    if name.startswith("unrar"):
        return [exe, "x", "-o+", "-y", "-idq", archive, target_dir + os.sep]
    return [exe, "x", "-y", "-bd", f"-o{target_dir}", archive]


def _spc_files(folder) -> list:
    """Return the paths of the non-empty ``.spc`` files below ``folder`` (any depth).

    Empty files do not count: a 7-Zip without the RAR codec creates every
    member with 0 bytes.
    """

    names: list[str] = []
    for root, _dirs, files in os.walk(folder):
        for name in spc_members(files):
            path = os.path.join(root, name)
            try:
                if os.path.getsize(path) > 0:
                    names.append(path)
            except OSError:
                continue
    return names


def empty_folder(folder) -> None:
    """Delete everything inside ``folder``; errors are ignored."""

    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        path = os.path.join(folder, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError as error:
                log(f"UMSA rsn: cannot remove {path}: {error}", level="debug")


def _output_tail(runner) -> str:
    """Return the last output lines of a finished program for the log."""

    try:
        out, err = runner.read_output()
    except (RuntimeError, OSError, ValueError):
        return ""
    lines = [line.strip() for line in (out + b"\n" + err).decode("utf-8", "replace").splitlines()
             if line.strip()]
    return " | ".join(lines[-3:])


def _run_one(exe, archive, target_dir, runner_factory, wait, timeout) -> bool | None:
    """Run one program; return whether it succeeded, ``None`` when the wait was aborted."""

    runner = runner_factory()
    try:
        runner.start(extract_command(exe, archive, target_dir), None, capture_output=True,
                     hide_console=True, stdin_devnull=True)
    except ProcessLaunchError as error:
        log(f"UMSA rsn: cannot start {exe}: {error}", level="debug")
        return False
    deadline = time.monotonic() + timeout
    while runner.status().state is ProcessState.RUNNING:
        if wait(POLL_MS):
            runner.kill()
            return None
        if time.monotonic() >= deadline:
            runner.kill()
            log(f"UMSA rsn: {exe} did not finish within {timeout} s", level="debug")
            return False
    status = runner.status()
    if status.exit_code != 0:
        log(f"UMSA rsn: {exe} exit code {status.exit_code}: {_output_tail(runner)}",
            level="debug")
        return False
    if not _spc_files(target_dir):
        log(f"UMSA rsn: {exe} unpacked no .spc file: {_output_tail(runner)}", level="debug")
        return False
    return True


def extract_rsn(archive, target_dir, candidates,
                runner_factory: Callable[[], ProcessRunner] = ProcessRunner,
                wait: Wait | None = None, timeout=60) -> bool:
    """Unpack ``archive`` into ``target_dir`` with the first program that works.

    Every candidate runs for at most ``timeout`` seconds. A program that cannot
    start, times out, ends with an exit code other than 0 or leaves no ``.spc``
    file counts as failed; ``target_dir`` is emptied and the next candidate
    tries. ``wait(milliseconds) -> bool`` (:data:`umsa_core.abort.Wait`) is
    the pause between two status polls: when it returns ``True`` the running
    program is killed and the call returns ``False``.

    Returns:
        ``True`` when a program unpacked at least one ``.spc`` file.
    """

    wait = resolve_wait(wait)
    for exe in candidates:
        outcome = _run_one(exe, archive, target_dir, runner_factory, wait, timeout)
        if outcome:
            return True
        empty_folder(target_dir)
        if outcome is None:
            return False
    return False
