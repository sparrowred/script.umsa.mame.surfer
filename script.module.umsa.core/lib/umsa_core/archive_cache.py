"""Cache of archive members extracted into a size-limited folder.

Kodi before 22 cannot read ZIP64 archives, and no Kodi plays or opens every member.
:class:`ArchiveCache` extracts such members on demand and reuses them;
:func:`kodi_reads_zip` tells whether Kodi's ``zip://`` can read an archive.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import threading
import time
import uuid
import zipfile
from collections import OrderedDict

from .logging import log

PART_SUFFIX = ".part"

# A .part file older than this is the leftover of a killed extraction.
STALE_PART_SECONDS = 3600

# Pruning stops below this share of the size limit, so the next extraction
# does not prune again.
PRUNE_TARGET = 0.9

# End-of-central-directory record (22 bytes) plus the longest ZIP comment.
_TAIL_BYTES = 65557
_EOCD_SIGNATURE = b"PK\x05\x06"
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_EOCD_SIZE = 22
_ZIP64_LOCATOR_SIZE = 20

_MAX_OPEN_ARCHIVES = 2
_MAX_MEMO = 64

_kodi_reads_memo: dict[tuple, bool] = {}


class ArchiveCache:
    """Extract archive members into a size-limited folder and reuse them.

    The folder may be shared by several processes (frontend and screensaver);
    files are published with an atomic rename and a failed delete is ignored.
    ``kodi_reads_zip64`` tells callers whether the running Kodi reads ZIP64
    archives through ``zip://`` (Kodi 22 and later).
    """

    def __init__(self, cache_dir, max_bytes, keep_recent_s=600, clock=time.time,
                 kodi_reads_zip64=False) -> None:
        self._cache_dir = cache_dir
        self._max_bytes = max_bytes
        self._keep_recent_s = keep_recent_s
        self._clock = clock
        self._kodi_reads_zip64 = kodi_reads_zip64
        self._lock = threading.Lock()
        self._archives: OrderedDict = OrderedDict()

    @property
    def kodi_reads_zip64(self) -> bool:
        """Whether the running Kodi reads ZIP64 archives through ``zip://``."""
        return self._kodi_reads_zip64

    def extract(self, archive_path, member) -> str:
        """Return the path of ``member`` extracted from ``archive_path``.

        A cached file is reused and its modification time refreshed. The file
        name depends on the archive's path, size and modification time, so a
        changed archive never serves stale data.

        Raises:
            OSError: The archive or the cache folder cannot be used.
            KeyError: The member is not in the archive.
            zipfile.BadZipFile: The archive is damaged.
        """

        stat = os.stat(archive_path)
        key = (os.path.realpath(archive_path), stat.st_size, stat.st_mtime_ns)
        digest = hashlib.sha1(
            f"{key[0]}\0{key[1]}\0{key[2]}\0{member}".encode("utf-8", errors="replace")
        ).hexdigest()[:32]
        target = os.path.join(self._cache_dir, digest + os.path.splitext(member)[1].lower())

        if os.path.isfile(target):
            now = self._clock()
            try:
                os.utime(target, (now, now))
            except OSError as error:
                log(f"UMSA archive cache: cannot touch {target}: {error}", level="debug")
            return target

        os.makedirs(self._cache_dir, exist_ok=True)
        part = f"{target}.{os.getpid()}.{uuid.uuid4().hex[:8]}{PART_SUFFIX}"
        done = False
        try:
            with self._lock:
                archive = self._open_archive(archive_path, key)
                with archive.open(member) as source, open(part, "wb") as destination:
                    shutil.copyfileobj(source, destination)
            os.replace(part, target)
            done = True
        finally:
            if not done:
                _remove_quietly(part)
        self.prune()
        return target

    def prune(self) -> int:
        """Delete old files until the folder is within the size limit.

        Starts when the folder is larger than ``max_bytes`` and deletes the
        least recently used files until it is at 90 % of it. Files used within
        ``keep_recent_s`` stay (a playing video), as do ``.part`` files of a
        running extraction. Returns the bytes removed.
        """

        now = self._clock()
        try:
            names = os.listdir(self._cache_dir)
        except OSError:
            return 0
        removed = 0
        total = 0
        candidates = []
        for name in names:
            full = os.path.join(self._cache_dir, name)
            try:
                stat = os.stat(full)
            except OSError:
                continue
            if name.endswith(PART_SUFFIX):
                if now - stat.st_mtime > STALE_PART_SECONDS and _remove_quietly(full):
                    removed += stat.st_size
                continue
            total += stat.st_size
            candidates.append((stat.st_mtime, full, stat.st_size))

        if total <= self._max_bytes:
            return removed
        target = self._max_bytes * PRUNE_TARGET
        candidates.sort()
        for mtime, full, size in candidates:
            if total <= target:
                break
            if now - mtime < self._keep_recent_s:
                continue
            if _remove_quietly(full):
                total -= size
                removed += size
        return removed

    def close(self) -> None:
        """Close the open archive handles."""

        with self._lock:
            for archive in self._archives.values():
                archive.close()
            self._archives.clear()

    def _open_archive(self, archive_path, key):
        """Return the open ``ZipFile`` of an archive; the caller holds the lock."""

        archive = self._archives.get(key)
        if archive is not None:
            self._archives.move_to_end(key)
            return archive
        archive = zipfile.ZipFile(archive_path, "r")
        self._archives[key] = archive
        while len(self._archives) > _MAX_OPEN_ARCHIVES:
            _key, oldest = self._archives.popitem(last=False)
            oldest.close()
        return archive


def _remove_quietly(path) -> bool:
    """Delete a file; return whether it is gone. Errors are ignored."""

    try:
        os.remove(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def kodi_reads_zip(archive_path, zip64_ok=False) -> bool:
    """Return whether Kodi's ``zip://`` can read the ZIP archive.

    Kodi before 22 reads only the 32-bit fields of the end-of-central-directory
    record and gives up on a ZIP64 archive; pass ``zip64_ok=True`` for a Kodi
    that reads ZIP64. ``False`` for a ZIP64 archive (unless ``zip64_ok``) and
    for a file without such a record or that cannot be read. The result is
    remembered per path, size, modification time and ``zip64_ok``.
    """

    try:
        stat = os.stat(archive_path)
    except OSError:
        return False
    key = (archive_path, stat.st_size, stat.st_mtime_ns, zip64_ok)
    result = _kodi_reads_memo.get(key)
    if result is None:
        try:
            with open(archive_path, "rb") as handle:
                handle.seek(max(0, stat.st_size - _TAIL_BYTES))
                tail = handle.read(_TAIL_BYTES)
        except OSError:
            return False
        result = _tail_readable_by_kodi(tail, zip64_ok)
        if len(_kodi_reads_memo) >= _MAX_MEMO:
            _kodi_reads_memo.clear()
        _kodi_reads_memo[key] = result
    return result


def _tail_readable_by_kodi(tail: bytes, zip64_ok: bool) -> bool:
    """Return whether the last bytes of a ZIP describe an archive Kodi reads.

    A ZIP64 locator before the end-of-central-directory record makes the
    archive readable only with ``zip64_ok``; 32-bit placeholder fields without
    that locator are a damaged archive.
    """

    index = tail.rfind(_EOCD_SIGNATURE)
    if index < 0 or len(tail) < index + _EOCD_SIZE:
        return False
    if index >= _ZIP64_LOCATOR_SIZE and (
            tail[index - _ZIP64_LOCATOR_SIZE:index - _ZIP64_LOCATOR_SIZE + 4]
            == _ZIP64_LOCATOR_SIGNATURE):
        return zip64_ok
    _sig, _disk, _cd_disk, entries_disk, entries_total, cd_size, cd_offset, _comment = (
        struct.unpack("<4sHHHHIIH", tail[index:index + _EOCD_SIZE]))
    if 0xFFFF in (entries_disk, entries_total):
        return False
    return 0xFFFFFFFF not in (cd_size, cd_offset)
