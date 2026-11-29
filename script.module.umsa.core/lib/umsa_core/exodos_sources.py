"""Where the eXoDOS inputs live inside an installation.

The metadata XML, the image tree, the GameData archives and the unpacked media
folders, each as an inventory that says whether it was read completely.
"""

from __future__ import annotations

import os
import stat
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import IO
from zipfile import BadZipFile, ZipFile

from .logging import log

METADATA_ZIP = ("Content", "XODOSMetadata.zip")
XML_MEMBER = "xml/all/MS-DOS.xml"
XML_UNPACKED = ("xml", "all", "MS-DOS.xml")

IMAGES_UNPACKED = ("Images", "MS-DOS")
IMAGES_MEMBER_PREFIX = "Images/MS-DOS/"
GAMEDATA_DIR = ("Content", "GameData", "eXoDOS")
UNPACKED_MEDIA_DIRS = ("Videos", "Manuals", "Music")
DOS_DIR = ("eXo", "eXoDOS", "!dos")
EXTRAS_DIR = "Extras"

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

_CRC_CHUNK = 1 << 20
PROGRESS_EVERY = 250


@dataclass(frozen=True)
class SourceFile:
    """One file of an inventory.

    Attributes:
        relative: Path below the inventory base with ``/`` separators.
        stored_path: Value for ``art_set.relative_path``: the file or the
            archive, relative to the eXoDOS root.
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


@contextmanager
def open_metadata_xml(root) -> Iterator[tuple[str, IO[bytes]]]:
    """Open the metadata XML of the eXoDOS installation at ``root``.

    The unpacked file wins over the zip member. Yields ``(label, binary
    stream)``; the label is the file path, or ``<zip path>:<member>``.

    Raises:
        FileNotFoundError: If neither source exists. ``OSError``, ``KeyError``
            and ``BadZipFile`` of an unreadable source pass through.
    """

    unpacked = os.path.join(root, *XML_UNPACKED)
    if os.path.isfile(unpacked):
        with open(unpacked, "rb") as stream:
            yield unpacked, stream
        return

    zip_path = os.path.join(root, *METADATA_ZIP)
    if not os.path.isfile(zip_path):
        raise FileNotFoundError(
            f"no {XML_MEMBER} in '{root}' (unpacked or in {METADATA_ZIP[-1]})")
    with ZipFile(zip_path, "r") as archive, archive.open(XML_MEMBER) as stream:
        yield f"{zip_path}:{XML_MEMBER}", stream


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


def _walk_inventory(base, root, is_cancelled, relative_to=None, *,
                    with_size=True, progress=None) -> Inventory:
    """Walk ``base`` once and record its files, directories and the final state.

    ``relative`` of a file is relative to ``relative_to`` (default ``base``),
    ``stored_path`` relative to ``root``. Cancellation is checked per file:
    one folder can hold very many.

    With ``with_size=False`` no file is examined with ``stat`` (one network
    round trip each on a share) and ``size`` stays ``None``. ``progress(count)``
    is called every ``PROGRESS_EVERY`` listed files and once at the end.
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

    def onerror(exc):
        """Mark the walk incomplete and log the error."""
        nonlocal failed
        failed = True
        log(f"UMSA exodos sources: cannot read "
            f"'{getattr(exc, 'filename', base)}': {exc}", level="error")

    for dirpath, _dirnames, filenames in os.walk(base, onerror=onerror):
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
                    onerror(exc)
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


def _zip_image_inventory(zip_path, is_cancelled) -> Inventory:
    """List the image members of the metadata zip (central directory only)."""

    result = Inventory(label=f"{zip_path}:{IMAGES_MEMBER_PREFIX}")
    stored = os.path.join(*METADATA_ZIP)
    try:
        with ZipFile(zip_path, "r") as archive:
            for info in archive.infolist():
                if is_cancelled():
                    result.state = STATE_CANCELLED
                    return result
                name = info.filename
                if not name.startswith(IMAGES_MEMBER_PREFIX):
                    continue
                relative = name[len(IMAGES_MEMBER_PREFIX):]
                if name.endswith("/"):
                    if relative.strip("/"):
                        result.dirs.append(relative.rstrip("/"))
                elif relative:
                    result.files.append(SourceFile(
                        relative, stored, name, info.file_size, info.CRC))
    except (BadZipFile, OSError) as exc:
        log(f"UMSA exodos sources: cannot read '{zip_path}': {exc}",
            level="error")
        result.state = STATE_INCOMPLETE
        return result
    # A zip without the image folder holds no images at all: "complete" would
    # let the cleanup delete every stored image unit.
    if not result.files and not result.dirs:
        result.state = STATE_MISSING
        return result
    result.state = STATE_COMPLETE
    return result


def image_inventory(root, is_cancelled) -> Inventory:
    """Return the image files below ``Images/MS-DOS``.

    The unpacked folder wins. Only when it does not exist are the members of
    ``Content/XODOSMetadata.zip`` listed; a folder that exists but cannot be
    read gives its state and never falls back to the zip.
    """

    if not root:
        return Inventory(label="")
    folder = os.path.join(root, *IMAGES_UNPACKED)
    state = probe_root(folder)
    if state == STATE_COMPLETE:
        return _walk_inventory(folder, root, is_cancelled)
    if state != STATE_MISSING:
        return Inventory(label=folder, state=state)
    zip_path = os.path.join(root, *METADATA_ZIP)
    if os.path.isfile(zip_path):
        return _zip_image_inventory(zip_path, is_cancelled)
    return Inventory(label=folder, state=STATE_MISSING)


def gamedata_archives(root, is_cancelled, progress=None) -> Inventory:
    """Return the ``*.zip`` files below ``Content/GameData/eXoDOS``, one entry each.

    The entries have no size. ``progress(count)`` reports the files listed so far.
    """

    if not root:
        return Inventory(label="")
    result = _walk_inventory(
        os.path.join(root, *GAMEDATA_DIR), root, is_cancelled,
        with_size=False, progress=progress)
    result.files = [
        item for item in result.files
        if item.relative.lower().endswith(".zip")]
    return result


def archive_members(archive_path, root) -> list:
    """Return every member of a GameData archive from one central-directory read.

    Raises:
        BadZipFile: If the archive is damaged. ``OSError`` passes through.
    """

    stored = os.path.relpath(archive_path, root)
    with ZipFile(archive_path, "r") as archive:
        return [
            SourceFile(info.filename, stored, info.filename,
                       info.file_size, info.CRC)
            for info in archive.infolist()]


def unpacked_media(root, is_cancelled, progress=None) -> Inventory:
    """Return the files of ``<root>/Videos|Manuals|Music/MS-DOS``, without sizes.

    ``progress(count)`` reports the files listed so far over all three folders.

    ``relative`` is relative to the root, so the folder names the type. An
    absent folder is no error; one that cannot be read makes the inventory
    ``incomplete``. All three absent gives ``missing``.
    """

    result = Inventory(
        label=f"{root}/{'|'.join(UNPACKED_MEDIA_DIRS)}/MS-DOS")
    if not root:
        return result
    present = False
    failed = False
    for name in UNPACKED_MEDIA_DIRS:
        folder = os.path.join(root, name, "MS-DOS")
        base_count = len(result.files)
        part = _walk_inventory(
            folder, root, is_cancelled, relative_to=root, with_size=False,
            progress=(None if progress is None else
                      lambda n, base=base_count: progress(base + n)))
        if part.state == STATE_CANCELLED:
            result.state = STATE_CANCELLED
            return result
        if part.state == STATE_MISSING:
            continue
        present = True
        failed = failed or part.state != STATE_COMPLETE
        result.files.extend(part.files)
        result.dirs.extend(part.dirs)
    if not present:
        return result
    result.state = STATE_INCOMPLETE if failed else STATE_COMPLETE
    return result


def unpacked_extras(root, short_name) -> list:
    """Return the files below ``!dos/<short_name>/Extras``, recursive, without sizes.

    ``relative`` is relative to the root. A game without an Extras folder
    gives ``[]``.

    Raises:
        OSError: If the folder cannot be read.
    """

    base = os.path.join(root, *DOS_DIR, short_name, EXTRAS_DIR)
    if not os.path.isdir(base):
        return []

    def onerror(exc):
        raise exc

    files = []
    for dirpath, _dirnames, filenames in os.walk(base, onerror=onerror):
        for name in filenames:
            path = os.path.join(dirpath, name)
            files.append(SourceFile(
                _posix_relative(path, root), os.path.relpath(path, root),
                None, None, None))
    return files


def file_crc32(path) -> int:
    """Return the CRC32 of a file (read in chunks)."""

    crc = 0
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(_CRC_CHUNK), b""):
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF
