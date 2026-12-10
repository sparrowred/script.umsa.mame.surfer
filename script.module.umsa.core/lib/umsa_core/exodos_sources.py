"""Where the eXoDOS inputs live inside an installation.

The metadata XML, the image tree, the GameData archives and the unpacked media
folders, each as an inventory that says whether it was read completely.
"""

from __future__ import annotations

import os
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from typing import IO
from zipfile import BadZipFile, ZipFile

from .logging import log
from .scan_inventory import (
    PROGRESS_EVERY,
    STATE_CANCELLED,
    STATE_COMPLETE,
    STATE_INACCESSIBLE,  # noqa: F401 - re-export
    STATE_INCOMPLETE,
    STATE_MISSING,
    STATE_NOT_A_DIRECTORY,  # noqa: F401 - re-export
    STATE_SKIPPED,  # noqa: F401 - re-export
    Inventory,
    SourceFile,
    _posix_relative,
    probe_root,  # noqa: F401 - re-export
    walk_inventory,
)

METADATA_ZIP = ("Content", "XODOSMetadata.zip")
XML_MEMBER = "xml/all/MS-DOS.xml"
XML_UNPACKED = ("Content", "xml", "all", "MS-DOS.xml")

IMAGES_UNPACKED = ("Content", "Images", "MS-DOS")
IMAGES_MEMBER_PREFIX = "Images/MS-DOS/"
GAMEDATA_DIR = ("Content", "GameData", "eXoDOS")
UNPACKED_MEDIA_DIRS = ("Videos", "Manuals", "Music")
DOS_DIR = ("eXo", "eXoDOS", "!dos")
EXTRAS_DIR = "Extras"

_CRC_CHUNK = 1 << 20

_walk_inventory = partial(walk_inventory, label="UMSA exodos sources")


@contextmanager
def open_metadata_xml(root) -> Iterator[tuple[str, IO[bytes]]]:
    """Open the metadata XML of the eXoDOS installation at ``root``.

    The unpacked file under ``Content`` wins over the zip member. Yields
    ``(label, binary stream)``; the label is the file path, or
    ``<zip path>:<member>``.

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


def _zip_image_inventory(zip_path, is_cancelled, progress=None) -> Inventory:
    """List the image members of the metadata zip (central directory only)."""

    result = Inventory(label=f"{zip_path}:{IMAGES_MEMBER_PREFIX}")
    stored = os.path.join(*METADATA_ZIP)
    count = 0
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
                    count += 1
                    if progress and count % PROGRESS_EVERY == 0:
                        progress(count)
    except (BadZipFile, OSError) as exc:
        log(f"UMSA exodos sources: cannot read '{zip_path}': {exc}",
            level="error")
        result.state = STATE_INCOMPLETE
        return result
    if progress:
        progress(count)
    # A zip without the image folder holds no images at all: "complete" would
    # let the cleanup delete every stored image unit.
    if not result.files and not result.dirs:
        result.state = STATE_MISSING
        return result
    result.state = STATE_COMPLETE
    return result


def image_inventory(root, is_cancelled, progress=None) -> Inventory:
    """Return the image files below ``Images/MS-DOS``.

    The unpacked ``Content/Images/MS-DOS`` folder wins and is listed without
    per-file size stats. Only when it does not exist or lists no file are the
    members of ``Content/XODOSMetadata.zip`` listed (an image extraction that
    has just created the folder must not hide the zip); a folder that exists
    but cannot be read gives its state and never falls back to the zip. ``progress(count)``
    reports files listed so far.
    """

    if not root:
        return Inventory(label="")
    folder = os.path.join(root, *IMAGES_UNPACKED)
    inventory = _walk_inventory(
        folder, root, is_cancelled, with_size=False, progress=progress)
    empty = inventory.state == STATE_COMPLETE and not inventory.files
    if inventory.state != STATE_MISSING and not empty:
        return inventory
    zip_path = os.path.join(root, *METADATA_ZIP)
    if os.path.isfile(zip_path):
        return _zip_image_inventory(zip_path, is_cancelled, progress)
    return inventory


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


def file_crc32_and_size(path) -> tuple[int, int]:
    """Return the CRC32 and byte size of a file in one chunked read."""

    crc = 0
    size = 0
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(_CRC_CHUNK), b""):
            crc = zlib.crc32(chunk, crc)
            size += len(chunk)
    return crc & 0xFFFFFFFF, size


def file_crc32(path) -> int:
    """Return the CRC32 of a file (read in chunks)."""

    return file_crc32_and_size(path)[0]
