"""Cache of archive members and single files copied into a size-limited folder.

Kodi before 22 cannot read ZIP64 archives, and no Kodi plays or opens every member.
:class:`ArchiveCache` extracts such members on demand and reuses them; depending
on its mode it also serves readable members and single files from the cache
(artwork on a slow network share), copying them in the background or on demand.
:func:`kodi_reads_zip` tells whether Kodi's ``zip://`` can read an archive.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import struct
import threading
import time
import uuid
import zipfile
from collections import OrderedDict, deque

from .abort import ShutdownRequested
from .logging import log
from .media_files import damaged_member_as_bad_zip

PART_SUFFIX = ".part"

# Bytes a copy with a ``wait`` moves between two questions to the host.
COPY_BLOCK_SIZE = 1024 * 1024

# Values of the setting ``media_cache_mode``. VIDEOS comes last so stored values
# keep their meaning; the settings list shows it second.
MEDIA_CACHE_NEEDED = 0
MEDIA_CACHE_ARCHIVES = 1
MEDIA_CACHE_ALWAYS = 2
MEDIA_CACHE_VIDEOS = 3
MEDIA_CACHE_MODES = (
    MEDIA_CACHE_NEEDED, MEDIA_CACHE_ARCHIVES, MEDIA_CACHE_ALWAYS, MEDIA_CACHE_VIDEOS)

# The stat of a source file is remembered this long, so
# showing a software again does not stat a network share again.
STAT_MEMO_SECONDS = 600

# Pending background copies; further requests are dropped.
WARM_QUEUE_MAX = 200

# close() waits at most this long for the background worker.
CLOSE_JOIN_SECONDS = 0.5

# A .part file older than this is the leftover of a killed extraction.
STALE_PART_SECONDS = 3600

# Pruning stops below this share of the size limit, so the next extraction
# does not prune again.
PRUNE_TARGET = 0.9

# Entries used within this window are never pruned. An SPC album, or the
# subtunes of one SID, play from a single entry for much longer than ten
# minutes without anyone touching it again.
KEEP_RECENT_SECONDS = 3600

# A fill prunes only when this long has passed since the last prune of the
# cache, or when it wrote more than ``PRUNE_WRITTEN_SHARE`` of the size limit
# since then: listing a large cache costs milliseconds in the window thread.
PRUNE_INTERVAL_SECONDS = 60
PRUNE_WRITTEN_SHARE = 0.05

# End-of-central-directory record (22 bytes) plus the longest ZIP comment.
_TAIL_BYTES = 65557
_EOCD_SIGNATURE = b"PK\x05\x06"
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_EOCD_SIZE = 22
_ZIP64_LOCATOR_SIZE = 20

_MAX_OPEN_ARCHIVES = 2
_MAX_MEMO = 64
_MAX_STAT_MEMO = 512

_kodi_reads_memo: dict[tuple, bool] = {}


class _Handle:
    """An open archive of the foreground with the number of copies that use it."""

    __slots__ = ("retired", "users", "zip")

    def __init__(self, archive) -> None:
        self.zip = archive
        self.users = 0
        self.retired = False


class ArchiveCache:
    """Copy archive members and single files into a size-limited folder and reuse them.

    The folder may be shared by several processes (frontend and screensaver);
    files are published with an atomic rename and a failed delete is ignored.
    ``kodi_reads_zip64`` tells callers whether the running Kodi reads ZIP64
    archives through ``zip://`` (Kodi 22 and later); ``mode`` is one of the
    ``MEDIA_CACHE_*`` values and tells the artwork resolver what to serve from
    the cache.

    The ``stat`` of a source (size and modification time name its cache files)
    is remembered for ``STAT_MEMO_SECONDS`` when it succeeds: an archive that
    changes within that window is noticed at the next expiry of the memo, in
    :meth:`extract` as in :meth:`cached` and :meth:`warm`. A failed ``stat`` is
    not remembered; the next call checks again.

    ``publish(part, target)`` moves a finished file to its place (default
    :func:`os.replace`). A Kodi process passes a rename through Kodi's VFS:
    Kodi caches the listing of a folder it has read (for example when it
    plays a video from it) and cannot open a file created there behind its
    back until it restarts.
    """

    def __init__(self, cache_dir, max_bytes, keep_recent_s=KEEP_RECENT_SECONDS,
                 clock=time.time,
                 kodi_reads_zip64=False, mode=MEDIA_CACHE_NEEDED, publish=None) -> None:
        self._cache_dir = cache_dir
        self._max_bytes = max_bytes
        self._keep_recent_s = keep_recent_s
        self._clock = clock
        self._kodi_reads_zip64 = kodi_reads_zip64
        self._mode = mode
        self._publish = publish if publish is not None else os.replace
        # guards _archives (open _Handle objects of the foreground, LRU); held
        # only to take or give back a handle, never during a copy
        self._lock = threading.Lock()
        self._archives: OrderedDict = OrderedDict()
        self._stat_lock = threading.Lock()
        self._stat_memo: dict[str, tuple] = {}
        self._warm_cond = threading.Condition()
        self._pending: deque = deque()
        self._queued: set = set()
        self._worker: threading.Thread | None = None
        # open archives of the background worker, touched only by its thread
        self._worker_archives: OrderedDict = OrderedDict()
        self._stopped = False
        # guards the two prune counters only, never held while pruning
        self._prune_lock = threading.Lock()
        self._last_prune: float | None = None
        self._written_since_prune = 0

    @property
    def kodi_reads_zip64(self) -> bool:
        """Whether the running Kodi reads ZIP64 archives through ``zip://``."""
        return self._kodi_reads_zip64

    @property
    def mode(self) -> int:
        """The ``MEDIA_CACHE_*`` mode."""
        return self._mode

    def kodi_reads_zip(self, archive_path) -> bool:
        """Return whether Kodi's ``zip://`` reads the archive (ZIP64 as this cache knows it).

        Like :func:`kodi_reads_zip`, but the stat of the archive comes from the
        memo shared with :meth:`extract`.
        """

        key = self._source_key(archive_path)
        if key is None:
            return False
        return _kodi_reads_zip_for(archive_path, key[1], key[2], self._kodi_reads_zip64)

    def extract(self, archive_path, member, wait=None) -> str:
        """Return the path of ``member`` extracted from ``archive_path``.

        A cached file is reused and its modification time refreshed. The file
        name depends on the archive's path, size and modification time, so a
        changed archive never serves stale data.

        ``wait`` (:data:`umsa_core.abort.Wait`) is asked after every block with
        0 ms, so the host can stop a long extraction.

        Raises:
            OSError: The archive or the cache folder cannot be used.
            KeyError: The member is not in the archive.
            zipfile.BadZipFile: The archive or the member is damaged.
            ShutdownRequested: ``wait`` reported a stop request; nothing is left.
        """

        return self._extract(archive_path, member, background=False, wait=wait)

    def _extract(self, archive_path, member, background, wait=None) -> str:
        """Extract ``member``; the background worker uses archive handles of its own.

        So an extraction for the user never waits for a background copy.
        Foreground extractions share the open archives and copy at the same
        time: none waits for the copy of another.
        """

        key = self._source_key(archive_path)
        if key is None:
            raise FileNotFoundError(
                errno.ENOENT, os.strerror(errno.ENOENT), archive_path)
        target = self._target(key, member)
        if self._reuse(target):
            return target

        def write(part):
            if background:
                archive = _open_archive(self._worker_archives, archive_path, key)
                _copy_member(archive, member, part)
                return
            handle = self._acquire(archive_path, key)
            try:
                # ZipFile reads several members at once: every open() seeks
                # through its own view of the shared file
                _copy_member(handle.zip, member, part, wait)
            finally:
                self._release(handle)

        self._fill(target, write)
        return target

    def copy_file(self, path, wait=None) -> str:
        """Return the path of the cached copy of the single file ``path``.

        Named like :meth:`extract` (path, size and modification time), so a
        changed file is copied again. ``wait`` works as in :meth:`extract`.

        Raises:
            OSError: The file or the cache folder cannot be used.
            ShutdownRequested: ``wait`` reported a stop request; nothing is left.
        """

        key = _key_of(path, os.stat(path))
        target = self._target(key, "", path)
        if self._reuse(target):
            return target
        self._fill(target, lambda part: _copy_single_file(path, part, wait))
        return target

    def cached(self, path, member=None) -> str | None:
        """Return the cached copy of a file or member, ``None`` if there is none.

        Never copies. The cached copy is touched like in :meth:`extract`. The
        stat of ``path`` is remembered for ``STAT_MEMO_SECONDS`` (when it succeeds).
        """

        key = self._source_key(path)
        if key is None:
            return None
        target = self._target(key, member or "", member or path)
        return target if self._reuse(target) else None

    def warm(self, path, member=None) -> None:
        """Queue a background copy of a file or member; never raises, never blocks.

        One daemon worker per cache copies in the order of the calls. A request
        for something already pending is ignored, and so is one that finds the
        queue full, the cache closed or a source that is missing (the stat is
        not remembered when it fails, see :meth:`cached`).
        """

        if self._source_key(path) is None:
            return
        item = (path, member)
        with self._warm_cond:
            if self._stopped or item in self._queued:
                return
            if len(self._pending) >= WARM_QUEUE_MAX:
                log(f"UMSA archive cache: warm queue full, dropped {path}", level="debug")
                return
            self._queued.add(item)
            self._pending.append(item)
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._warm_loop, name="umsa-cache-warm", daemon=True)
                self._worker.start()
            self._warm_cond.notify()

    def extract_tree(self, archive_path, fill, part_name="") -> str:
        """Return a cache folder filled by ``fill(part_dir)`` for ``archive_path``.

        The folder is named like the files of :meth:`extract` (path, size and
        modification time of the archive) and reused, with its modification
        time refreshed, while it exists. Otherwise ``fill`` writes into a
        ``.part`` folder that is renamed to the target when it succeeds; a
        concurrent winner keeps its folder and ours is dropped. When ``fill``
        raises, the ``.part`` folder is removed and the error propagates.

        ``part_name`` selects a folder inside the archive's own: the empty
        default is the folder of the whole archive, a member name gives a
        separate folder that holds only that member.

        ``fill`` may take long (a copy through Kodi's VFS, an archive
        program): call this from a thread that may wait.

        Raises:
            OSError: The archive or the cache folder cannot be used.
        """

        key = _key_of(archive_path, os.stat(archive_path))
        target = self._target(key, "\0tree" + part_name, name="")
        if self._reuse_tree(target):
            return target
        os.makedirs(self._cache_dir, exist_ok=True)
        part = f"{target}.{os.getpid()}.{uuid.uuid4().hex[:8]}{PART_SUFFIX}"
        os.mkdir(part)
        try:
            fill(part)
            try:
                os.replace(part, target)
            except OSError:
                # another process published the folder first
                if not os.path.isdir(target):
                    raise
                _remove_tree_quietly(part)
        except BaseException:
            _remove_tree_quietly(part)
            raise
        self._prune_after_fill(_tree_size(target))
        return target

    def prune(self) -> int:
        """Delete old files and folders until the cache is within the size limit.

        Starts when the cache is larger than ``max_bytes`` and deletes the
        least recently used entries until it is at 90 % of it; a folder (an
        :meth:`extract_tree` result) counts with the sum of its file sizes
        and the age of the folder. Entries used within ``keep_recent_s`` stay
        (a playing video or album), as do ``.part`` entries of a running
        extraction. Always runs; the fill methods call it through
        :meth:`_prune_after_fill`, which throttles it.
        Returns the bytes removed.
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
            size = _tree_size(full) if os.path.isdir(full) else stat.st_size
            if name.endswith(PART_SUFFIX):
                if now - stat.st_mtime > STALE_PART_SECONDS and _remove_entry(full):
                    removed += size
                continue
            total += size
            candidates.append((stat.st_mtime, full, size))

        if total <= self._max_bytes:
            return removed
        target = self._max_bytes * PRUNE_TARGET
        candidates.sort()
        for mtime, full, size in candidates:
            if total <= target:
                break
            if now - mtime < self._keep_recent_s:
                continue
            if _remove_entry(full):
                total -= size
                removed += size
        return removed

    def close(self) -> None:
        """Stop the background worker and close the open archive handles.

        Does not wait for a copy in progress: a background copy finishes on
        its daemon thread and leaves at most a ``.part`` file that
        :meth:`prune` removes later; the archive of a foreground copy is
        closed when that copy ends.
        """

        with self._warm_cond:
            self._stopped = True
            self._pending.clear()
            self._queued.clear()
            worker = self._worker
            self._warm_cond.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(CLOSE_JOIN_SECONDS)
        if not self._lock.acquire(timeout=CLOSE_JOIN_SECONDS):
            log("UMSA archive cache: extraction in progress, archives stay open",
                level="debug")
            return
        try:
            for handle in self._archives.values():
                handle.retired = True
                if not handle.users:
                    handle.zip.close()
            self._archives.clear()
        finally:
            self._lock.release()

    def _acquire(self, archive_path, key) -> _Handle:
        """Return the open archive of ``key`` for one foreground copy (LRU of ``_archives``).

        Give it back with :meth:`_release`. An archive pushed out of the LRU
        while copies use it is closed by the last of them.

        Raises:
            OSError: The archive cannot be opened.
            zipfile.BadZipFile: The archive is damaged.
        """

        with self._lock:
            handle = self._archives.get(key)
            if handle is not None:
                self._archives.move_to_end(key)
            else:
                handle = _Handle(zipfile.ZipFile(archive_path, "r"))
                self._archives[key] = handle
                while len(self._archives) > _MAX_OPEN_ARCHIVES:
                    _key, oldest = self._archives.popitem(last=False)
                    oldest.retired = True
                    if not oldest.users:
                        oldest.zip.close()
            handle.users += 1
            return handle

    def _release(self, handle) -> None:
        """Give back a handle of :meth:`_acquire`; close it when it is retired and unused."""

        with self._lock:
            handle.users -= 1
            if handle.retired and not handle.users:
                handle.zip.close()

    def _target(self, key, member, name=None) -> str:
        """Return the cache path of a source ``key`` and ``member`` ('' for a file).

        The extension comes from ``name`` (default ``member``).
        """

        digest = hashlib.sha1(
            f"{key[0]}\0{key[1]}\0{key[2]}\0{member}".encode("utf-8", errors="replace")
        ).hexdigest()[:32]
        extension = os.path.splitext(member if name is None else name)[1].lower()
        return os.path.join(self._cache_dir, digest + extension)

    def _reuse(self, target) -> bool:
        """Return whether ``target`` exists; refresh its modification time."""

        if not os.path.isfile(target):
            return False
        now = self._clock()
        try:
            os.utime(target, (now, now))
        except OSError as error:
            log(f"UMSA archive cache: cannot touch {target}: {error}", level="debug")
        return True

    def _reuse_tree(self, target) -> bool:
        """Return whether the folder ``target`` exists; refresh its modification time."""

        if not os.path.isdir(target):
            return False
        now = self._clock()
        try:
            os.utime(target, (now, now))
        except OSError as error:
            log(f"UMSA archive cache: cannot touch {target}: {error}", level="debug")
        return True

    def _fill(self, target, write) -> None:
        """Create ``target`` through ``write(part)``, publish it atomically, then prune."""

        os.makedirs(self._cache_dir, exist_ok=True)
        part = f"{target}.{os.getpid()}.{uuid.uuid4().hex[:8]}{PART_SUFFIX}"
        done = False
        try:
            write(part)
            self._publish(part, target)
            done = True
        finally:
            if not done:
                _remove_quietly(part)
        try:
            written = os.path.getsize(target)
        except OSError:
            written = 0
        self._prune_after_fill(written)

    def _prune_after_fill(self, written) -> None:
        """Prune after a fill of ``written`` bytes, unless one ran recently.

        The first fill prunes. Later ones prune after ``PRUNE_INTERVAL_SECONDS``
        or when ``PRUNE_WRITTEN_SHARE`` of the size limit was written since the
        last prune.
        """

        now = self._clock()
        with self._prune_lock:
            self._written_since_prune += written
            due = (self._last_prune is None
                   or now - self._last_prune >= PRUNE_INTERVAL_SECONDS
                   or self._written_since_prune > PRUNE_WRITTEN_SHARE * self._max_bytes)
            if due:
                self._last_prune = now
                self._written_since_prune = 0
        if due:
            self.prune()

    def _source_key(self, path):
        """Return ``(abspath, size, mtime_ns)`` of ``path``, ``None`` if it cannot be read.

        A success is remembered for ``STAT_MEMO_SECONDS``. A failure is not
        (a share that is not mounted yet may be back a moment later): it drops
        the memo entry and the next call stats again.
        """

        now = time.monotonic()
        with self._stat_lock:
            entry = self._stat_memo.get(path)
            if entry is not None and now - entry[0] < STAT_MEMO_SECONDS:
                return entry[1]
        try:
            key = _key_of(path, os.stat(path))
        except OSError:
            with self._stat_lock:
                self._stat_memo.pop(path, None)
            return None
        with self._stat_lock:
            if len(self._stat_memo) >= _MAX_STAT_MEMO:
                self._stat_memo.clear()
            self._stat_memo[path] = (now, key)
        return key

    def _warm_loop(self) -> None:
        """Copy the queued items one by one until the cache is closed."""

        while True:
            with self._warm_cond:
                while not self._pending and not self._stopped:
                    self._warm_cond.wait()
                if self._stopped:
                    _close_all(self._worker_archives)
                    return
                item = self._pending.popleft()
            path, member = item
            try:
                if member is None:
                    self.copy_file(path)
                else:
                    self._extract(path, member, background=True)
            except Exception as error:  # noqa: BLE001 - a background copy must never kill the worker
                log(f"UMSA archive cache: background copy of {path} failed: {error}",
                    level="debug")
            finally:
                with self._warm_cond:
                    self._queued.discard(item)



def _key_of(path, stat) -> tuple:
    """Return the cache key of a source: absolute path, size and mtime.

    ``abspath``, not ``realpath``: ``realpath`` runs one ``lstat`` per path
    component, a network round trip each on a share.
    """

    return (os.path.abspath(path), stat.st_size, stat.st_mtime_ns)


def _open_archive(archives, archive_path, key):
    """Return the open ``ZipFile`` of an archive from the LRU ``archives``.

    The caller makes sure only one thread uses ``archives`` at a time.
    """

    archive = archives.get(key)
    if archive is not None:
        archives.move_to_end(key)
        return archive
    archive = zipfile.ZipFile(archive_path, "r")
    archives[key] = archive
    while len(archives) > _MAX_OPEN_ARCHIVES:
        _key, oldest = archives.popitem(last=False)
        oldest.close()
    return archive


def _copy_member(archive, member, part, wait=None) -> None:
    """Write ``member`` of the open ``archive`` to the file ``part``.

    Raises:
        zipfile.BadZipFile: The member is damaged.
        ShutdownRequested: ``wait`` reported a stop request.
    """

    with damaged_member_as_bad_zip(member), archive.open(member) as source, \
            open(part, "wb") as destination:
        if wait is None:
            shutil.copyfileobj(source, destination)
        else:
            _copy_blocks(source, destination, wait)


def _copy_single_file(path, part, wait) -> None:
    """Copy the file ``path`` to ``part``, with a ``wait`` in blocks."""

    if wait is None:
        shutil.copyfile(path, part)
        return
    with open(path, "rb") as source, open(part, "wb") as destination:
        _copy_blocks(source, destination, wait)


def _copy_blocks(source, destination, wait) -> None:
    """Copy block by block; ``ShutdownRequested`` as soon as ``wait(0)`` is true."""

    while True:
        if wait(0):
            raise ShutdownRequested("shutdown during a copy into the media cache")
        block = source.read(COPY_BLOCK_SIZE)
        if not block:
            return
        destination.write(block)


def _close_all(archives) -> None:
    """Close and forget every archive of the LRU ``archives``."""

    for archive in archives.values():
        archive.close()
    archives.clear()


def _remove_quietly(path) -> bool:
    """Delete a file; return whether it is gone. Errors are ignored."""

    try:
        os.remove(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _remove_tree_quietly(path) -> bool:
    """Delete a folder with its content; return whether it is gone. Errors are ignored."""

    shutil.rmtree(path, ignore_errors=True)
    return not os.path.exists(path)


def _remove_entry(path) -> bool:
    """Delete a file or a folder; return whether it is gone."""

    if os.path.isdir(path) and not os.path.islink(path):
        return _remove_tree_quietly(path)
    return _remove_quietly(path)


def _tree_size(path) -> int:
    """Return the summed size of the files below the folder ``path``."""

    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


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
    return _kodi_reads_zip_for(archive_path, stat.st_size, stat.st_mtime_ns, zip64_ok)


def _kodi_reads_zip_for(archive_path, size, mtime_ns, zip64_ok) -> bool:
    """Return :func:`kodi_reads_zip` for an archive whose stat the caller already has."""

    key = (archive_path, size, mtime_ns, zip64_ok)
    result = _kodi_reads_memo.get(key)
    if result is None:
        try:
            with open(archive_path, "rb") as handle:
                handle.seek(max(0, size - _TAIL_BYTES))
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
