"""Extract a MAME CHD CD-ROM to CUE/BIN or GDI with chdman (cancellable).

Every disc gets its own folder next to the ROM extraction of the set
(``<extract_dir>.chd/<disc>/``), so a CHD never touches the extracted ROM
files and each disc of a multi-disc set is extracted on its own.
"""

import contextlib
import os
import re
import shutil
import subprocess

from umsa_core import log

from .. import process as process_module
from ..abort import ShutdownRequested, resolve_wait
from .rom_cache import staged_dir

CHD_PROCESS_STOP_TIMEOUT = 2


class CHDExtractionCancelled(Exception):
    """Raised when the user cancels a running CHD extraction."""


class CHDExtractionError(RuntimeError):
    """Raised when chdman fails to extract a CHD."""


def _terminate_and_reap_process(process):
    """Stop a child process and reap it, killing it if it ignores terminate."""
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            process.wait(timeout=CHD_PROCESS_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            process.wait()
    else:
        process.wait()


# Appended to the ROM extraction folder of the set: the parent of the disc folders.
CHD_FOLDER_SUFFIX = '.chd'
_PROGRESS = re.compile(r'(\d+(?:\.\d+)?)\s*%')


def parse_chdman_progress(text):
    """Return the last percentage of a chdman progress output, ``None`` without one."""

    found = _PROGRESS.findall(text)
    if not found:
        return None
    return min(100, int(float(found[-1])))


def disc_folder(set_folder, chd_path):
    """Return the folder of one extracted disc: ``<set_folder>.chd/<CHD name without .chd>``."""

    stem = os.path.splitext(os.path.basename(chd_path))[0]
    return os.path.join(set_folder + CHD_FOLDER_SUFFIX, stem)


def _reusable_launch_file(set_folder, folder, launch_file):
    """Return the launch file of an earlier extraction of this disc, ``None`` without one.

    Only the exact launch file counts, so another disc is never handed out.
    Extractions of earlier versions lie directly in the set folder.
    """

    for candidate in (os.path.join(folder, launch_file),
                      os.path.join(set_folder, launch_file)):
        if os.path.isfile(candidate):
            return candidate
    return None


def extract_chd(emurun, chdman_exe, sleep=None, dialog=None, wait=None):
    """Extract the first CHD of ``emurun`` into its disc folder; return ``''``.

    The disc folder is :func:`disc_folder` of ``emurun.folder``; the ROM
    extraction in ``emurun.folder`` is never touched. A finished earlier
    extraction of the same disc is reused. ``emurun.extractcd`` gets the
    absolute path of the launch file (``.gdi`` for Dreamcast, else ``.cue``).
    Any failure removes the partial output.

    Args:
        sleep: Millisecond sleep, used when ``wait`` is ``None``.
        dialog: Optional dialog for progress and cancel.
        wait: Abort-aware ``wait(ms) -> bool``; ``True`` stops chdman.

    Raises:
        CHDExtractionCancelled: If the user cancels via the dialog.
        ShutdownRequested: If the host asks to stop during the extraction.
        CHDExtractionError: If chdman fails.
    """
    wait = resolve_wait(wait, sleep)

    log("UMSA Emu: starting chd extract", level='info')
    folder = disc_folder(emurun.folder, emurun.chds[0])
    chd_name = os.path.basename(emurun.chds[0])
    file_ext = '.gdi' if emurun.swl_name == 'dc' else '.cue'
    launch_file = chd_name + file_ext
    reused = _reusable_launch_file(emurun.folder, folder, launch_file)
    if reused:
        emurun.extractcd = [reused]
        return ""
    if os.path.isdir(folder):
        # Only this disc's own folder, never the ROM extraction of the set.
        log(f"UMSA Emu: removing chd folder without {launch_file}: {folder}",
            level='warning')
        shutil.rmtree(folder)

    proc = None
    try:
        # The folder gets its name only when chdman finished.
        with staged_dir(folder) as staging:
            proc = subprocess.Popen(
                [chdman_exe, 'extractcd', '-i', emurun.chds[0], '-o',
                 os.path.join(staging, launch_file)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                **process_module.hidden_console_kwargs())
            percent = 0
            while proc.poll() is None:
                progress = parse_chdman_progress(
                    proc.stderr.read(34).decode('utf-8', errors='ignore'))
                if progress is not None:
                    percent = progress
                if dialog:
                    dialog.update(percent, f'extracting chd: {percent}')
                if dialog and dialog.iscanceled():
                    _terminate_and_reap_process(proc)
                    raise CHDExtractionCancelled("CHD extraction canceled")
                if wait(250):
                    log("UMSA Emu: shutdown requested, stopping chdman",
                        level='warning')
                    _terminate_and_reap_process(proc)
                    raise ShutdownRequested("shutdown during CHD extraction")
            return_code = proc.wait()
            log(f"UMSA Emu: chd extract: RC = {return_code}", level='debug')
            if return_code != 0:
                raise CHDExtractionError(
                    f"chdman extraction failed with exit code {return_code}")
        emurun.extractcd = [os.path.join(folder, launch_file)]
        return ""
    except (CHDExtractionCancelled, ShutdownRequested, CHDExtractionError):
        raise
    except Exception:
        if proc is not None:
            _terminate_and_reap_process(proc)
        raise
    finally:
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
