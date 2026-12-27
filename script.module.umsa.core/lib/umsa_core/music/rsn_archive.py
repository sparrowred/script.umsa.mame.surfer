"""List and unpack an ``.rsn`` (RAR) archive of SPC files with an archive program.

Kodi-free: the programs (7-Zip family, ``unrar``, ``unar``) run through
:class:`umsa_core.process.ProcessRunner`. Python's standard library cannot read RAR.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Callable

from ..abort import Wait, resolve_wait
from ..logging import log
from ..process import ProcessLaunchError, ProcessRunner, ProcessState
from ..spc_tunes import spc_members

RSN_EXTENSIONS = (".rsn", ".RSN")

# Programs looked up on PATH after the one of the setting.
ARCHIVER_NAMES = ("7z", "7zz", "7za", "unrar", "unar")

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
    quiet, target folder with a trailing separator), ``unar`` its own (quiet,
    overwrite, no folder around the files), every other program is taken for
    the 7-Zip family (no prompts, no progress, ``-o<dir>``).
    """

    if _is_unrar(exe):
        return [exe, "x", "-o+", "-y", "-idq", archive, target_dir + os.sep]
    if _is_unar(exe):
        return [exe, "-q", "-f", "-D", "-o", target_dir, archive]
    return [exe, "x", "-y", "-bd", f"-o{target_dir}", archive]


def _program_name(exe) -> str:
    return os.path.basename(str(exe).replace("\\", "/"))


def _is_unrar(exe) -> bool:
    return _program_name(exe).lower().startswith("unrar")


def _is_unar(exe) -> bool:
    """Return whether ``exe`` is The Unarchiver, whose program ``lsar`` lies beside it."""

    return _program_name(exe).lower().startswith("unar")


def list_command(exe, archive) -> list:
    """Return the command line that lists the members of ``archive``.

    ``unrar lb`` prints bare names, one per line, ``lsar`` too after a line
    ``<archive>: RAR``; the 7-Zip family prints ``Path = <name>`` blocks
    (``-slt``), folders carry ``Folder = +``.
    """

    if _is_unrar(exe):
        return [exe, "lb", archive]
    if _is_unar(exe):
        name = _program_name(exe)
        return [exe[:len(exe) - len(name)] + "lsar" + name[len("unar"):], archive]
    return [exe, "l", "-slt", "-ba", archive]


def member_command(exe, archive, member, target_dir) -> list:
    """Return the command line that unpacks only ``member`` into ``target_dir``.

    ``unrar`` and the 7-Zip family use their no-folders command (``e``): the
    file arrives directly in ``target_dir``, also when the member lies in a
    sub-folder (it is passed with its path). ``unar`` has none and keeps the
    sub-folder.
    """

    if _is_unrar(exe):
        return [exe, "e", "-o+", "-y", "-idq", archive, member, target_dir + os.sep]
    if _is_unar(exe):
        return [exe, "-q", "-f", "-D", "-o", target_dir, archive, member]
    return [exe, "e", "-y", "-bd", f"-o{target_dir}", archive, member]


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


def _reason(runner) -> str:
    """Return why a finished program failed: its first error line, else its last line."""

    try:
        out, err = runner.read_output()
    except (RuntimeError, OSError, ValueError):
        return ""
    errors, lines = ([line.strip() for line in part.decode("utf-8", "replace").splitlines()
                      if line.strip()] for part in (err, out))
    return errors[0] if errors else lines[-1] if lines else ""


def _run(command, runner_factory, wait, timeout, problems=None):
    """Run one command to its end and return ``(outcome, runner)``.

    ``outcome`` is ``True`` for exit code 0, ``False`` for a start error, a
    timeout or another exit code, and ``None`` when ``wait`` aborted (the
    program is killed). ``runner`` is ``None`` when the program did not start.
    ``problems`` gets the reason of a ``False``.
    """

    exe = command[0]
    problems = [] if problems is None else problems
    runner = runner_factory()
    try:
        runner.start(command, None, capture_output=True, hide_console=True, stdin_devnull=True)
    except ProcessLaunchError as error:
        log(f"UMSA rsn: cannot start {exe}: {error}", level="debug")
        problems.append(f"{_program_name(exe)}: does not start")
        return False, None
    deadline = time.monotonic() + timeout
    while runner.status().state is ProcessState.RUNNING:
        if wait(POLL_MS):
            runner.kill()
            return None, runner
        if time.monotonic() >= deadline:
            runner.kill()
            log(f"UMSA rsn: {exe} did not finish within {timeout} s", level="debug")
            problems.append(f"{_program_name(exe)}: not done after {timeout} s")
            return False, runner
    status = runner.status()
    if status.exit_code != 0:
        log(f"UMSA rsn: {exe} exit code {status.exit_code}: {_output_tail(runner)}",
            level="debug")
        problems.append(
            f"{_program_name(exe)}: {_reason(runner) or f'exit code {status.exit_code}'}")
        return False, runner
    return True, runner


def _run_one(exe, archive, target_dir, runner_factory, wait, timeout, problems) -> bool | None:
    """Run one program; return whether it succeeded, ``None`` when the wait was aborted."""

    outcome, runner = _run(extract_command(exe, archive, target_dir), runner_factory, wait,
                           timeout, problems)
    try:
        if outcome and not _spc_files(target_dir):
            log(f"UMSA rsn: {exe} unpacked no .spc file: {_output_tail(runner)}", level="debug")
            problems.append(f"{_program_name(exe)}: unpacked no .spc file")
            return False
        return outcome
    finally:
        if runner is not None:
            runner.close()


def _parse_list(exe, text) -> list:
    """Return the file names of the output of :func:`list_command` (folders left out).

    The first line of ``lsar`` comes along; it is no ``.spc`` name.
    """

    if _is_unrar(exe) or _is_unar(exe):
        return [line.strip().replace("\\", "/") for line in text.splitlines() if line.strip()]
    names = []
    path = None
    folder = False
    for line in [*text.splitlines(), ""]:
        line = line.strip()
        if not line:
            if path is not None and not folder:
                names.append(path.replace("\\", "/"))
            path = None
            folder = False
        elif line.startswith("Path = "):
            path = line[len("Path = "):]
        elif line.startswith("Folder = "):
            folder = line[len("Folder = "):] == "+"
    return names


def list_rsn(archive, candidates,
             runner_factory: Callable[[], ProcessRunner] = ProcessRunner,
             wait: Wait | None = None, timeout=30) -> tuple | None:
    """Return the ``.spc`` members of ``archive`` in natural order, listed by a program.

    The first candidate that lists without an error and finds a member wins;
    members in sub-folders come with their path. ``wait`` and ``timeout`` as
    for :func:`extract_rsn`.

    Returns:
        The member names, ``None`` when no program could list a member or the
        wait was aborted.
    """

    wait = resolve_wait(wait)
    for exe in candidates:
        outcome, runner = _run(list_command(exe, archive), runner_factory, wait, timeout)
        try:
            if outcome is None:
                return None
            if not outcome:
                continue
            try:
                out, _err = runner.read_output()
            except (RuntimeError, OSError, ValueError):
                continue
        finally:
            if runner is not None:
                runner.close()
        members = spc_members(_parse_list(exe, out.decode("utf-8", "replace")))
        if members:
            return tuple(members)
        log(f"UMSA rsn: {exe} listed no .spc member of {archive!r}", level="debug")
    return None


def extract_rsn_member(archive, member, target_dir, candidates,
                       runner_factory: Callable[[], ProcessRunner] = ProcessRunner,
                       wait: Wait | None = None, timeout=60, problems: list | None = None) -> bool:
    """Unpack only ``member`` of ``archive`` into ``target_dir`` with the first program that works.

    Like :func:`extract_rsn`, a program that fails or leaves the member empty
    (a 7-Zip without the RAR codec writes 0 bytes) counts as failed;
    ``target_dir`` is emptied and the next candidate tries. ``problems`` as there.

    Returns:
        ``True`` when the member arrived non-empty.
    """

    wait = resolve_wait(wait)
    problems = [] if problems is None else problems
    expected = os.path.join(target_dir, os.path.basename(member.replace("\\", "/")))
    for exe in candidates:
        outcome, runner = _run(
            member_command(exe, archive, member, target_dir), runner_factory, wait, timeout,
            problems)
        if runner is not None:
            runner.close()
        if outcome:
            try:
                if os.path.getsize(expected) > 0:
                    return True
            except OSError:
                pass
            log(f"UMSA rsn: {exe} did not unpack {member!r}", level="debug")
            problems.append(f"{_program_name(exe)}: did not unpack the track")
        empty_folder(target_dir)
        if outcome is None:
            return False
    return False


def extract_rsn(archive, target_dir, candidates,
                runner_factory: Callable[[], ProcessRunner] = ProcessRunner,
                wait: Wait | None = None, timeout=60, problems: list | None = None) -> bool:
    """Unpack ``archive`` into ``target_dir`` with the first program that works.

    Every candidate runs for at most ``timeout`` seconds. A program that cannot
    start, times out, ends with an exit code other than 0 or leaves no ``.spc``
    file counts as failed; ``target_dir`` is emptied and the next candidate
    tries. ``wait(milliseconds) -> bool`` (:data:`umsa_core.abort.Wait`) is
    the pause between two status polls: when it returns ``True`` the running
    program is killed and the call returns ``False``. ``problems`` gets a text
    ``<program>: <why>`` for every one that failed.

    Returns:
        ``True`` when a program unpacked at least one ``.spc`` file.
    """

    wait = resolve_wait(wait)
    problems = [] if problems is None else problems
    for exe in candidates:
        outcome = _run_one(exe, archive, target_dir, runner_factory, wait, timeout, problems)
        if outcome:
            return True
        empty_folder(target_dir)
        if outcome is None:
            return False
    return False
