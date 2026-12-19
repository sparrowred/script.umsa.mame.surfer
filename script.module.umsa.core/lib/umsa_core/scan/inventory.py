"""Inventories of scan sources: the files of one folder tree and whether it was read completely.

Shared by the eXoDOS and GameBase64 scans. ``walk_inventory`` lists a tree once
(optionally without a ``stat`` per file, which costs a network round trip each
on a share) and retries a folder that fails transiently.
"""

from __future__ import annotations

import os
import stat
import time
from dataclasses import dataclass, field

from ..logging import log
from .fs_retry import ListingCancelled, list_dir_with_retry

# Inventory outcomes. Only ``complete`` (possibly empty) allows stale-unit
# cleanup; every other value means the source was not read in full.
# ``inaccessible``: exists but cannot be examined; ``incomplete``: the read hit
# an error; ``skipped``: the phase never started.
STATE_COMPLETE = "complete"
STATE_MISSING = "missing"
STATE_INACCESSIBLE = "inaccessible"
STATE_NOT_A_DIRECTORY = "not_a_directory"
STATE_INCOMPLETE = "incomplete"
STATE_CANCELLED = "cancelled"
STATE_SKIPPED = "skipped"

PROGRESS_EVERY = 250


@dataclass(frozen=True)
class SourceFile:
    """One file of an inventory.

    Attributes:
        relative: Path below the inventory base with ``/`` separators.
        stored_path: Value for ``art_set.relative_path``: the file or the
            archive, relative to the collection root.
        member: Archive member, ``None`` for a plain file.
        size: Size in bytes (uncompressed for a member); ``None`` for an
            inventory listed without size.
        crc: CRC32 from the zip directory; ``None`` for a plain file.
    """

    relative: str
    stored_path: str
    member: str | None
    size: int | None
    crc: int | None


@dataclass
class Inventory:
    """The files of one source and whether they were read completely.

    ``state`` starts at ``missing`` so an unclassified source is never taken
    for a successful empty one.

    Attributes:
        label: Source shown in the log: a folder path or ``<zip>:<prefix>``.
        files: The :class:`SourceFile` entries.
        dirs: Relative directory paths (observed categories).
    """

    label: str
    state: str = STATE_MISSING
    files: list = field(default_factory=list)
    dirs: list = field(default_factory=list)


def probe_root(root) -> str:
    """Classify a folder before walking it.

    ``complete`` here only means an existing, statable directory. A permission
    error or a file is never taken for an empty tree.
    """

    try:
        info = os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        return STATE_MISSING
    except OSError:
        return STATE_INACCESSIBLE
    if not stat.S_ISDIR(info.st_mode):
        return STATE_NOT_A_DIRECTORY
    return STATE_COMPLETE


def _posix_relative(path, start) -> str:
    """Return ``path`` relative to ``start`` with ``/`` separators."""

    return os.path.relpath(path, start).replace(os.sep, "/")


def _wait_unless_cancelled(seconds, is_cancelled) -> bool:
    """Sleep ``seconds`` in short slices; return ``True`` when cancelled meanwhile."""

    deadline = time.monotonic() + seconds
    while True:
        if is_cancelled():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))


def _split_entries(entries) -> tuple:
    """Return ``(file names, sub-folder names)`` of the entries of one folder.

    Like ``os.walk``: an entry whose type cannot be read counts as a file and
    a link to a folder is not entered.
    """

    names = []
    subdirs = []
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            is_dir = False
        if not is_dir:
            names.append(entry.name)
            continue
        try:
            is_link = entry.is_symlink()
        except OSError:
            is_link = False
        if not is_link:
            subdirs.append(entry.name)
    return names, subdirs


def walk_inventory(base, root, is_cancelled, relative_to=None, *,
                   with_size=True, progress=None,
                   label="scan sources") -> Inventory:
    """Walk ``base`` once and record its files, directories and the final state.

    ``relative`` of a file is relative to ``relative_to`` (default ``base``),
    ``stored_path`` relative to ``root``. Cancellation is checked per file:
    one folder can hold very many, and also while a retry waits.

    Every folder is listed with the bounded retry of
    :func:`~umsa_core.scan.fs_retry.list_dir_with_retry`, so a share that
    drops out for a moment costs a delay, not the scan. A folder that still
    fails after the retries (or a file whose size cannot be read) makes the
    inventory ``incomplete``: its files are missing, so the source must not be
    cleaned up.

    With ``with_size=False`` no file is examined with ``stat`` (one network
    round trip each on a share) and ``size`` stays ``None``. ``progress(count)``
    is called every ``PROGRESS_EVERY`` listed files and once at the end.
    ``label`` prefixes the log lines of retries and read errors.
    """

    result = Inventory(label=base)
    if not base:
        return result
    state = probe_root(base)
    if state != STATE_COMPLETE:
        result.state = state
        return result

    start = relative_to or base
    failed = False

    def onerror(exc, where):
        """Mark the walk incomplete and log the error."""
        nonlocal failed
        failed = True
        log(f"{label}: cannot read "
            f"'{getattr(exc, 'filename', None) or where}': {exc}", level="error")

    def wait(seconds):
        return _wait_unless_cancelled(seconds, is_cancelled)

    folders = [base]
    while folders:
        dirpath = folders.pop()
        try:
            entries = list_dir_with_retry(
                dirpath, wait, scandir=os.scandir, what="folder", log_prefix=label)
        except ListingCancelled:
            result.state = STATE_CANCELLED
            return result
        except OSError as exc:
            onerror(exc, dirpath)
            continue
        filenames, subdirs = _split_entries(entries)
        folders.extend(os.path.join(dirpath, name) for name in reversed(subdirs))
        if is_cancelled():
            result.state = STATE_CANCELLED
            return result
        if dirpath != base:
            result.dirs.append(_posix_relative(dirpath, start))
        for name in filenames:
            if is_cancelled():
                result.state = STATE_CANCELLED
                return result
            path = os.path.join(dirpath, name)
            size = None
            if with_size:
                try:
                    size = os.path.getsize(path)
                except OSError as exc:
                    onerror(exc, path)
                    continue
            result.files.append(SourceFile(
                _posix_relative(path, start), os.path.relpath(path, root),
                None, size, None))
            if progress and len(result.files) % PROGRESS_EVERY == 0:
                progress(len(result.files))

    if progress:
        progress(len(result.files))
    result.state = STATE_INCOMPLETE if failed else STATE_COMPLETE
    return result
