"""Cabinet pack: small cut-out machine pictures published beside umsa.db.

``umsa_cabinets.zip`` holds one ``<MAME set name>.png`` per machine in the size
of the machine tiles. It stays packed in the profile, Kodi reads the pictures
through ``zip://`` URLs.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

from .artwork import kodi_zip_url
from .data_paths import CoreDataPaths, PathInput
from .logging import log
from .umsa_db_download import (
    UmsaDbDownloadError,
    download_archive,
    published_sha256,
    remove_stale_parts,
    verify_checksum,
)

CABINET_PACK_URL = "https://umsa.info/umsa_cabinets.zip"
# ``source`` of the artwork rows of the pack
CABINET_PACK = "cabinet_pack"
_PICTURE_SUFFIX = ".png"


def _picture_names(archive: zipfile.ZipFile) -> frozenset:
    """Return the set names of the pictures in the top folder of ``archive``."""

    return frozenset(
        name[:-len(_PICTURE_SUFFIX)] for name in archive.namelist()
        if name.endswith(_PICTURE_SUFFIX) and '/' not in name)


class CabinetPack:
    """The pictures of the pack file ``path``; a missing or broken pack is empty.

    ``path`` may be ``None`` (no pack). Call :meth:`refresh` before
    :meth:`rows`, the file can be replaced while Kodi runs.
    """

    def __init__(self, path: PathInput | None) -> None:
        self._path = None if path is None else os.fspath(path)
        self._state: tuple | None = None
        self._names: frozenset = frozenset()

    def refresh(self) -> tuple | None:
        """Read the picture names again if the file changed; return its state.

        The state (mtime and size) changes with the file, ``None`` means that
        there is no pack. Never raises.
        """

        state = None
        if self._path is not None:
            try:
                info = os.stat(self._path)
                state = (info.st_mtime_ns, info.st_size)
            except OSError:
                pass
        if state != self._state:
            self._state = state
            self._names = self._read_names() if state else frozenset()
        return state

    def _read_names(self) -> frozenset:
        """Return the set names in the pack, none when it cannot be read."""

        try:
            with zipfile.ZipFile(str(self._path)) as archive:
                return _picture_names(archive)
        except (OSError, zipfile.BadZipFile) as error:
            log(f"UMSA artwork: cannot read the cabinet pack {self._path}: {error}",
                level='warning')
            return frozenset()

    def rows(self, set_name: str) -> list:
        """Return the artwork rows of the MAME set ``set_name``: one or none.

        A row holds the finished ``path`` instead of a location below an
        artwork root.
        """

        if set_name not in self._names:
            return []
        return [{
            "source": CABINET_PACK,
            "type": "cabinets",
            "path": kodi_zip_url(str(self._path), set_name + _PICTURE_SUFFIX),
        }]


def _file_sha256(path: Path) -> str | None:
    """Return the SHA-256 (lower case hex) of ``path``, ``None`` if it cannot be read."""

    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _check_pack(data: bytes) -> None:
    """Raise ``UmsaDbDownloadError`` when ``data`` is no ZIP archive with pictures."""

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            names = _picture_names(archive)
    except zipfile.BadZipFile as error:
        raise UmsaDbDownloadError(f"invalid cabinet pack: {error}") from error
    if not names:
        raise UmsaDbDownloadError("the cabinet pack holds no pictures")


def update_cabinet_pack(data_dir: PathInput, progress, title='Updating cabinet pictures') -> bool:
    """Download the cabinet pack into ``data_dir`` unless the installed one is current.

    The published SHA-256 decides: without one (404) the server has no pack
    and nothing happens. ``progress`` as in
    :func:`umsa_core.umsa_db_download.download_and_update_umsa_db`; it cancels
    the download by raising. An error leaves the installed pack untouched.

    Returns:
        Whether a new pack was installed.

    Raises:
        UmsaDbDownloadError: The download is incomplete, differs from the
            published checksum or is no archive with pictures.
        OSError: The server is not reachable or the pack cannot be written.
    """

    target = CoreDataPaths(data_dir).cabinet_pack
    try:
        expected = published_sha256(CABINET_PACK_URL)
    except http.client.HTTPException as error:
        raise UmsaDbDownloadError(f"checksum incomplete: {error}") from error
    if expected is None or _file_sha256(target) == expected:
        return False

    data = download_archive(CABINET_PACK_URL, progress, title)
    verify_checksum(data, expected)
    _check_pack(data)

    remove_stale_parts(target.parent, target.name)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.name}.', suffix='.part', dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as part:
            part.write(data)
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    log(f"UMSA artwork: installed a new cabinet pack ({len(data)} bytes)", level='info')
    return True
