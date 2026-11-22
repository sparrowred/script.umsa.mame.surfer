"""Extract a MAME CHD CD-ROM to CUE/BIN or GDI with chdman (cancellable)."""

import os
import re
import shutil
import subprocess

from umsa_core import log

from . import process as process_module
from .abort import ShutdownRequested, resolve_wait
from .rom_cache import staged_dir

CHD_PROCESS_STOP_TIMEOUT = 2


class CHDExtractionCancelled(Exception):
    """Raised when the user cancels a running CHD extraction."""


class CHDExtractionError(RuntimeError):
    """Raised when chdman fails to extract a CHD."""


def _terminate_and_reap_process(process):
    """Stop a child process and reap it, killing it if it ignores terminate."""
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=CHD_PROCESS_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait()
    else:
        process.wait()


# Launch files chdman writes for a CD image.
LAUNCH_EXTENSIONS = ('.cue', '.gdi')
_PROGRESS = re.compile(r'(\d+(?:\.\d+)?)\s*%')


def parse_chdman_progress(text):
    """Return the last percentage of a chdman progress output, ``None`` without one."""

    found = _PROGRESS.findall(text)
    if not found:
        return None
    return min(100, int(float(found[-1])))


def _extracted_files(folder, launch_file):
    """Return the extracted files, launch file first; ``[]`` without one."""

    names = sorted(os.listdir(folder))
    if launch_file in names:
        return [launch_file]
    launch = [name for name in names if name.lower().endswith(LAUNCH_EXTENSIONS)]
    if not launch:
        return []
    return launch + [name for name in names if name not in launch]


def extract_chd(emurun, chdman_exe, sleep=None, dialog=None, wait=None):
    """Extract the first CHD of ``emurun`` into ``emurun['folder']``; return ``''``.

    A finished earlier extraction is reused. ``emurun['extractcd']`` gets the
    files, launch file first (``.gdi`` for Dreamcast, else ``.cue``). Any
    failure removes the partial output.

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
    folder = emurun['folder']
    chd_name = os.path.basename(emurun['chds'][0])
    if emurun['swl_name'] == 'dc':
        file_ext = '.gdi'
    else:
        file_ext = '.cue'
    launch_file = chd_name + file_ext
    if os.path.isdir(folder):
        extracted = _extracted_files(folder, launch_file)
        if extracted:
            emurun['extractcd'] = extracted
            return ""
        # Leftover without a launch file: extract again.
        log(f"UMSA Emu: removing incomplete chd folder {folder}", level='warning')
        shutil.rmtree(folder)

    proc = None
    try:
        # The folder gets its name only when chdman finished.
        with staged_dir(folder) as staging:
            proc = subprocess.Popen(
                [chdman_exe, 'extractcd', '-i', emurun['chds'][0], '-o',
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
        emurun['extractcd'] = [launch_file]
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
