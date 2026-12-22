"""Where the GameBase64 inputs live and how the NFO of an archive is read.

The inventories list each tree once and never ``stat`` a file; ``read_nfo``
reads the ``VERSION.NFO`` of one archive with as few reads as possible. Both
are made for a slow network share.
"""

from __future__ import annotations

import os
from zipfile import ZipFile

from ..scan.inventory import Inventory, walk_inventory
from ..sid_tunes import C64MUSIC_DIR, SongLengths, parse_songlengths
from .names import (
    COVER_DIR,
    EXTRAS_DIR,
    GAMES_DIR,
    NFO_MEMBER,
    SCREENSHOT_DIR,
    SONGLENGTHS,
)

NFO_TAIL_BYTES = 8192
_LABEL = "UMSA gb64 sources"


def _inventory(root, parts, is_cancelled, progress) -> Inventory:
    """List every file below ``<root>/<parts>`` once, without sizes."""

    if not root:
        return Inventory(label="")
    return walk_inventory(
        os.path.join(root, *parts), root, is_cancelled, with_size=False,
        progress=progress, label=_LABEL)


def games_inventory(root, is_cancelled, progress=None) -> Inventory:
    """Return the ``*.zip`` files below ``Games``.

    ``relative`` is ``<folder>/<file>``, ``stored_path`` ``Games/<folder>/<file>``.
    ``progress(count)`` reports the files listed so far.
    """

    result = _inventory(root, (GAMES_DIR,), is_cancelled, progress)
    result.files = [
        item for item in result.files
        if item.relative.lower().endswith(".zip")]
    return result


def screenshot_inventory(root, is_cancelled, progress=None) -> Inventory:
    """Return every file below ``Screenshots``."""

    return _inventory(root, (SCREENSHOT_DIR,), is_cancelled, progress)


def cover_inventory(root, is_cancelled, progress=None) -> Inventory:
    """Return every file below ``Extras/Cover``."""

    return _inventory(root, COVER_DIR, is_cancelled, progress)


def extras_inventory(root, folder, is_cancelled, progress=None) -> Inventory:
    """Return every file below ``Extras/<folder>``, without a ``stat``."""

    return _inventory(root, (EXTRAS_DIR, folder), is_cancelled, progress)


def zip_members(path) -> list:
    """Return the member names of a zip (one central-directory read), directories left out.

    Raises:
        BadZipFile: If the archive is damaged. ``OSError`` passes through.
    """

    with ZipFile(path, "r") as archive:
        return [info.filename for info in archive.infolist()
                if not info.is_dir()]


def list_names(folder) -> set | None:
    """Return the names in one folder (names only, no ``stat``); ``None`` when it is missing.

    Raises:
        OSError: If the folder exists but cannot be read, also when it is a
            file (``NotADirectoryError``).
    """

    try:
        with os.scandir(folder) as entries:
            return {entry.name for entry in entries}
    except FileNotFoundError:
        return None


def read_songlengths(root, wanted) -> tuple[str, SongLengths] | None:
    """Parse the first existing songlength file below ``C64Music``.

    Returns ``(label, result)`` with the lengths of the ``wanted`` paths, or
    ``None`` when there is no such file. ``OSError`` passes through.
    """

    for relative in SONGLENGTHS:
        path = os.path.join(root, C64MUSIC_DIR, *relative.split("/"))
        if not os.path.isfile(path):
            continue
        with open(path, encoding="latin-1") as stream:
            return relative, parse_songlengths(stream, wanted)
    return None


class _TailFile:
    """Read-only file object over the last bytes of a file that are already in memory.

    Reads inside ``[start, size)`` come from ``tail``; a read that starts
    before ``start`` goes to the real file, so ``ZipFile`` parses as usual and
    an archive whose members lie further in front only costs extra reads.
    """

    def __init__(self, raw, start, tail, size):
        self._raw = raw
        self._start = start
        self._tail = tail
        self._size = size
        self._pos = 0

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset, whence=0) -> int:
        """Move the position; ``whence=2`` counts back from the end of the file."""

        if whence == os.SEEK_SET:
            self._pos = offset
        elif whence == os.SEEK_CUR:
            self._pos += offset
        else:
            self._pos = self._size + offset
        self._pos = max(0, self._pos)
        return self._pos

    def read(self, count=-1) -> bytes:
        """Read up to ``count`` bytes: from memory inside the tail, else from the file."""

        if count is None or count < 0:
            count = self._size - self._pos
        end = min(self._pos + count, self._size)
        if end <= self._pos:
            return b""
        if self._pos >= self._start:
            data = self._tail[self._pos - self._start:end - self._start]
        else:
            self._raw.seek(self._pos)
            data = self._raw.read(end - self._pos)
        self._pos += len(data)
        return data


def read_nfo(path) -> bytes:
    """Return the ``VERSION.NFO`` member (any case) of one archive.

    The end of the file is read once and handed to ``ZipFile``: on a share
    every seek and read of the default path is a round trip (end record,
    central directory, local header, data), and the NFO, the directory and the
    end record normally lie within the last 8 KB.

    Raises:
        KeyError: If the archive has no ``VERSION.NFO``.
        BadZipFile: If the archive is damaged. ``OSError`` passes through.
    """

    with open(path, "rb", buffering=0) as raw:
        size = raw.seek(0, os.SEEK_END)
        start = max(0, size - NFO_TAIL_BYTES)
        raw.seek(start)
        tail = raw.read(size - start)
        with ZipFile(_TailFile(raw, start, tail, size)) as archive:
            wanted = NFO_MEMBER.lower()
            for name in archive.namelist():
                if name.lower() == wanted:
                    return archive.read(name)
    raise KeyError(NFO_MEMBER)
