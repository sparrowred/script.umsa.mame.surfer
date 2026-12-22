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
import threading

from umsa_core import log

from ..abort import ShutdownRequested, resolve_wait
from ..process import LAUNCH_PROGRAM_MISSING, ProcessLaunchError, launch_popen
from .rom_cache import staged_dir

CHD_PROCESS_STOP_TIMEOUT = 2
# Wait for the end of the output after chdman ended.
CHD_OUTPUT_TIMEOUT = 2
# Characters of the chdman output that are kept for the progress and the log.
CHD_OUTPUT_TAIL = 200


class CHDExtractionCancelled(Exception):
    """Raised when the user cancels a running CHD extraction."""


class CHDExtractionError(RuntimeError):
    """Raised when chdman fails to extract a CHD."""


class ChdmanMissingError(CHDExtractionError):
    """Raised when there is no chdman to extract a CHD with."""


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


class _ChdmanOutput:
    """Read the stderr of chdman in a thread, so the launch never waits for output.

    The thread closes ``stream`` when it ends: another thread cannot close it
    while a read blocks.

    Attributes:
        percent: Last progress chdman reported.
        text: End of the output, at most ``CHD_OUTPUT_TAIL`` characters.
    """

    def __init__(self, stream):
        self.percent = 0
        self.text = ''
        self._stream = stream
        self._thread = threading.Thread(
            target=self._read, name='umsa-chdman-output', daemon=True)
        self._thread.start()

    def _read(self):
        with self._stream:
            while True:
                # Not by line: chdman rewrites its progress line with "\r".
                chunk = self._stream.read1(1024)
                if not chunk:
                    return
                text = self.text + chunk.decode('utf-8', errors='ignore')
                progress = parse_chdman_progress(text)
                if progress is not None:
                    self.percent = progress
                self.text = text[-CHD_OUTPUT_TAIL:]

    def join(self):
        """Wait briefly for the rest of the output; a child of chdman may keep the pipe open."""

        self._thread.join(CHD_OUTPUT_TIMEOUT)


def _run_chdman(command, dialog, wait):
    """Run ``command`` and wait for its end; cancel and shutdown stop it."""

    try:
        proc = launch_popen(command, None, hide_console=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except ProcessLaunchError as error:
        if error.reason == LAUNCH_PROGRAM_MISSING:
            raise ChdmanMissingError(str(error)) from error
        raise
    output = _ChdmanOutput(proc.stderr)
    try:
        while proc.poll() is None:
            if dialog:
                dialog.update(output.percent, f'extracting chd: {output.percent}')
                if dialog.iscanceled():
                    raise CHDExtractionCancelled("CHD extraction canceled")
            if wait(250):
                log("UMSA Emu: shutdown requested, stopping chdman", level='warning')
                raise ShutdownRequested("shutdown during CHD extraction")
    except BaseException:
        _terminate_and_reap_process(proc)
        raise
    finally:
        output.join()
    return_code = proc.wait()
    log(f"UMSA Emu: chd extract: RC = {return_code}", level='debug')
    if return_code != 0:
        lines = ' | '.join(output.text.split('\r')[-1].split('\n')).strip(' |')
        log(f"UMSA Emu: chdman output: {lines}", level='warning')
        raise CHDExtractionError(
            f"chdman extraction failed with exit code {return_code}")


def _is_missing(chdman_exe):
    """Return whether there is no program ``chdman_exe`` (a path or a name in the PATH)."""

    return not chdman_exe or not (os.path.isfile(chdman_exe) or shutil.which(chdman_exe))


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
        ChdmanMissingError: If there is no chdman; no folder is touched.
        CHDExtractionError: If chdman fails.
        ProcessLaunchError: If the system refuses to start chdman.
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
    if _is_missing(chdman_exe):
        raise ChdmanMissingError(f"chdman not found: {chdman_exe!r}")
    if os.path.isdir(folder):
        # Only this disc's own folder, never the ROM extraction of the set.
        log(f"UMSA Emu: removing chd folder without {launch_file}: {folder}",
            level='warning')
        shutil.rmtree(folder)

    # The folder gets its name only when chdman finished.
    with staged_dir(folder) as staging:
        _run_chdman([chdman_exe, 'extractcd', '-i', emurun.chds[0], '-o',
                     os.path.join(staging, launch_file)], dialog, wait)
    emurun.extractcd = [os.path.join(folder, launch_file)]
    return ""
