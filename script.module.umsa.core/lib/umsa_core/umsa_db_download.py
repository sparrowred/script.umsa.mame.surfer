"""Download of umsa.db from umsa.info.

Only the ``umsa.db`` member is extracted to a temporary file, checked, given
its indexes and moved into place with ``os.replace``; a failed download never
touches the existing ``umsa.db`` or any other file of the profile. When the
server publishes ``umsa_db.zip.sha256``, the archive is verified against it
before it is opened.
"""

import hashlib
import http.client
import os
import shutil
import sqlite3
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

from . import umsa_db_indexes
from .http_fetch import open_url
from .logging import log
from .media_files import damaged_member_as_bad_zip

UMSA_DB_URL = "https://umsa.info/umsa_db.zip"
UMSA_DB_SHA256_URL = UMSA_DB_URL + ".sha256"
UMSA_DB_NAME = "umsa.db"
CHUNK_SIZE = 102400


class UmsaDbDownloadError(RuntimeError):
    """Raised when the UMSA database cannot be downloaded or validated."""


def _content_length(response):
    """Return the announced size in bytes, or ``None`` when unknown."""

    try:
        value = int(response.info()['Content-Length'])
    except (KeyError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def _download(progress, title):
    """Return the whole archive; an empty read ends the download.

    Raises:
        UmsaDbDownloadError: If fewer bytes than announced or none arrived,
            or the answer breaks off.
    """

    data = bytearray()
    with open_url(UMSA_DB_URL, timeout=10) as response:
        size = _content_length(response)
        while True:
            try:
                chunk = response.read(CHUNK_SIZE)
            except http.client.HTTPException as error:
                raise UmsaDbDownloadError(f"download incomplete: {error}") from error
            if not chunk:
                break
            data.extend(chunk)
            if size:
                progress(min(int(len(data) / size * 99), 99), title, None)
    if size and len(data) < size:
        raise UmsaDbDownloadError(
            f"download incomplete: got {len(data)} of {size} bytes")
    if not data:
        raise UmsaDbDownloadError("download returned no data")
    return data


def _expected_sha256():
    """Return the published SHA-256 (lower case hex) of the archive, or ``None``.

    A missing file (404) or a network error means no check. The file holds
    the ``sha256sum`` format or the bare hash.

    Raises:
        UmsaDbDownloadError: If the answer does not start with a hash.
    """

    try:
        with open_url(UMSA_DB_SHA256_URL, timeout=10) as response:
            body = response.read(4096)
    except HTTPError as error:
        if error.code == 404:
            log("UMSA db: no checksum published", level="debug")
        else:
            log(f"UMSA db: checksum not available ({error})", level="warning")
        return None
    except (OSError, http.client.HTTPException) as error:
        log(f"UMSA db: checksum not available ({error})", level="warning")
        return None
    if isinstance(body, bytes):
        body = body.decode('utf-8', errors='replace')
    tokens = body.split()
    token = tokens[0].lower() if tokens else ""
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise UmsaDbDownloadError("checksum file does not hold a SHA-256 hash")
    return token


def _verify_checksum(data):
    """Raise when ``data`` differs from the published SHA-256 (if there is one)."""

    expected = _expected_sha256()
    if expected is None:
        return
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise UmsaDbDownloadError(
            f"checksum mismatch: expected {expected}, got {actual}")


def _extract_db(data, target):
    """Write the ``umsa.db`` member of the archive ``data`` to ``target``.

    Raises:
        UmsaDbDownloadError: If the archive or the member is damaged or the
            member is missing.
        OSError: If ``target`` cannot be written.
    """

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            try:
                member = archive.getinfo(UMSA_DB_NAME)
            except KeyError as error:
                raise UmsaDbDownloadError(
                    f"archive does not contain {UMSA_DB_NAME}") from error
            # Not around getinfo: UmsaDbDownloadError is a RuntimeError, which
            # the helper would turn into a damaged member.
            with damaged_member_as_bad_zip(UMSA_DB_NAME), \
                    archive.open(member) as source, open(target, 'wb') as dest:
                shutil.copyfileobj(source, dest)
    except zipfile.BadZipFile as error:
        raise UmsaDbDownloadError(f"invalid archive: {error}") from error


def _check_integrity(path):
    """Raise when ``path`` is not an intact SQLite database."""

    try:
        connection = sqlite3.connect(os.fspath(path))
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
        finally:
            connection.close()
    except sqlite3.DatabaseError as error:
        raise UmsaDbDownloadError(
            f"downloaded {UMSA_DB_NAME} is not a valid database: {error}"
        ) from error
    if rows != [('ok',)]:
        raise UmsaDbDownloadError(
            f"downloaded {UMSA_DB_NAME} failed integrity check: {rows[:3]}")


def _build_indexes(path, progress):
    """Build the missing umsa.db indexes on the database file ``path``.

    ``progress(index, total)`` is called before every index; an exception it
    raises (a cancel) propagates as it is.
    """

    try:
        connection = sqlite3.connect(os.fspath(path))
        try:
            umsa_db_indexes.build_indexes(connection, progress)
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise UmsaDbDownloadError(
            f"building the indexes of {UMSA_DB_NAME} failed: {error}"
        ) from error


def _remove_stale_parts(data_dir):
    """Remove the ``.part`` files (and their SQLite side files) of earlier downloads.

    A killed Kodi leaves ``.umsa.db.<random>.part`` and maybe its journal
    behind. Only one download runs at a time (one frontend instance), so
    every file matching these patterns is stale. Only these patterns are
    touched, never ``umsa.db`` or other files; a removal failure is logged
    and ignored.
    """

    removed = 0
    for suffix in ('.part', '.part-journal', '.part-wal', '.part-shm'):
        for stale in data_dir.glob(f'.{UMSA_DB_NAME}.*{suffix}'):
            try:
                stale.unlink()
                removed += 1
            except OSError as error:
                log(f"UMSA db: cannot remove stale file {stale.name} ({error})",
                    level="debug")
    if removed:
        log(f"UMSA db: removed {removed} stale file(s) of an earlier download",
            level="info")


def download_and_update_umsa_db(data_dir, progress, title='Updating UMSA database'):
    """Download the UMSA database archive and replace ``data_dir/umsa.db``.

    ``progress`` is called as ``progress(percent, title, message)``; ``message``
    is ``None`` for the plain percentage updates during download (only sent
    when the server announces a ``Content-Length``). Steps: download, verify the
    SHA-256 of the archive when the server publishes one, unzip
    ``umsa.db`` into a ``.part`` file, integrity check, build the missing
    indexes (``progress`` is called before every index, so it can cancel the
    build by raising), ``os.replace`` onto ``umsa.db``.

    In every error case the existing ``umsa.db`` stays untouched and the
    ``.part`` file is removed. Network errors (``OSError``) and exceptions
    raised by ``progress`` propagate as they are.

    Raises:
        UmsaDbDownloadError: When the download is incomplete, the checksum
            file is not a hash or the archive differs from it, the archive is
            broken or lacks ``umsa.db``, the integrity check fails or
            building the indexes fails (an index whose table or column is
            missing is only skipped).
    """

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    data = _download(progress, title)
    _verify_checksum(data)

    progress(99, title, 'unzip file...')
    _remove_stale_parts(data_dir)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{UMSA_DB_NAME}.', suffix='.part', dir=data_dir)
    os.close(fd)
    tmp_db = Path(tmp_name)
    try:
        _extract_db(data, tmp_db)
        _check_integrity(tmp_db)
        progress(99, title, 'building indexes...')
        _build_indexes(
            tmp_db,
            lambda index, total: progress(99, title, 'building indexes...'))
        os.replace(tmp_db, data_dir / UMSA_DB_NAME)
    finally:
        if tmp_db.exists():
            tmp_db.unlink()
