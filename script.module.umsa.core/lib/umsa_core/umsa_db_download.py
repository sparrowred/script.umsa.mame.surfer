"""Download of umsa.db from umsa.info.

Only the ``umsa.db`` member is extracted to a temporary file, checked, given
its indexes and moved into place with ``os.replace``; a failed download never
touches the existing ``umsa.db`` or any other file of the profile. When the
server publishes ``umsa_db.zip.sha256``, an archive that is already installed
is not downloaded again, and a new one is verified before it is opened.
:mod:`umsa_core.cabinet_pack` uses the same steps.
"""

import hashlib
import http.client
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

from . import umsa_db_indexes
from .http_fetch import open_url
from .logging import log
from .media_files import damaged_member_as_bad_zip
from .sqlite import connect_sqlite_readonly

UMSA_DB_URL = "https://umsa.info/umsa_db.zip"
UMSA_DB_NAME = "umsa.db"
CHUNK_SIZE = 102400


class UmsaDbDownloadError(RuntimeError):
    """Raised when a file of umsa.info cannot be downloaded or validated."""


def _content_length(response):
    """Return the announced size in bytes, or ``None`` when unknown."""

    try:
        value = int(response.info()['Content-Length'])
    except (KeyError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def download_archive(url, progress, title):
    """Return the whole archive ``url``; an empty read ends the download.

    Raises:
        UmsaDbDownloadError: If fewer bytes than announced or none arrived,
            or the answer breaks off.
    """

    data = bytearray()
    with open_url(url, timeout=10) as response:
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


def published_sha256(url):
    """Return the SHA-256 (lower case hex) published for the archive ``url``.

    ``None`` when the server has no ``<url>.sha256`` (404). The file holds the
    ``sha256sum`` format or the bare hash.

    Raises:
        UmsaDbDownloadError: If the answer does not start with a hash.
        OSError: The request failed.
        http.client.HTTPException: The answer breaks off.
    """

    try:
        with open_url(url + ".sha256", timeout=10) as response:
            body = response.read(4096)
    except HTTPError as error:
        if error.code == 404:
            log(f"UMSA db: no checksum published for {url}", level="debug")
            return None
        raise
    if isinstance(body, bytes):
        body = body.decode('utf-8', errors='replace')
    tokens = body.split()
    token = tokens[0].lower() if tokens else ""
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise UmsaDbDownloadError("checksum file does not hold a SHA-256 hash")
    return token


def _expected_sha256():
    """Return the published SHA-256 of the database archive, ``None`` for no check.

    Not published or a network error means no check.

    Raises:
        UmsaDbDownloadError: If the answer does not start with a hash.
    """

    try:
        return published_sha256(UMSA_DB_URL)
    except (OSError, http.client.HTTPException) as error:
        log(f"UMSA db: checksum not available ({error})", level="warning")
        return None


def _installed_sha256(path):
    """Return the SHA-256 of the archive the database ``path`` came from.

    ``None`` when there is no database or it does not say.
    """

    try:
        with closing(connect_sqlite_readonly(path)) as connection:
            row = connection.execute("SELECT archive_sha256 FROM umsa_download").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def _store_sha256(path, archive_sha256):
    """Note the archive the database file ``path`` came from in the file itself.

    The indexes change the file, so its own hash says nothing about the archive.
    """

    try:
        with closing(sqlite3.connect(os.fspath(path))) as connection:
            connection.execute("CREATE TABLE umsa_download (archive_sha256 TEXT NOT NULL)")
            connection.execute("INSERT INTO umsa_download VALUES (?)", (archive_sha256,))
            connection.commit()
    except sqlite3.Error as error:
        raise UmsaDbDownloadError(
            f"writing the checksum to {UMSA_DB_NAME} failed: {error}") from error


def verify_checksum(data, expected):
    """Raise ``UmsaDbDownloadError`` when the SHA-256 of ``data`` is not ``expected``."""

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


def remove_stale_parts(data_dir, name):
    """Remove the ``.part`` files (and their SQLite side files) of earlier downloads.

    ``name`` is the file the download installs. A killed Kodi leaves
    ``.<name>.<random>.part`` and maybe its journal
    behind. Only one download runs at a time (one frontend instance), so
    every file matching these patterns is stale. Only these patterns are
    touched, never ``name`` itself or other files; a removal failure is logged
    and ignored.
    """

    removed = 0
    for suffix in ('.part', '.part-journal', '.part-wal', '.part-shm'):
        for stale in data_dir.glob(f'.{name}.*{suffix}'):
            try:
                stale.unlink()
                removed += 1
            except OSError as error:
                log(f"UMSA db: cannot remove stale file {stale.name} ({error})",
                    level="debug")
    if removed:
        log(f"UMSA db: removed {removed} stale file(s) of an earlier download",
            level="info")


def download_and_update_umsa_db(data_dir, progress, title='Updating UMSA database',
                                force=False):
    """Download the UMSA database archive and replace ``data_dir/umsa.db``.

    Nothing is downloaded when the installed ``umsa.db`` came from the
    published archive, unless ``force`` is set. Without a published checksum
    the archive is always downloaded.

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

    Returns:
        Whether a new ``umsa.db`` was installed.

    Raises:
        UmsaDbDownloadError: When the download is incomplete, the checksum
            file is not a hash or the archive differs from it, the archive is
            broken or lacks ``umsa.db``, the integrity check fails or
            building the indexes fails (an index whose table or column is
            missing is only skipped).
    """

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / UMSA_DB_NAME

    expected = _expected_sha256()
    if expected is not None and not force and _installed_sha256(target) == expected:
        log("UMSA db: the installed database is current", level="info")
        return False

    data = download_archive(UMSA_DB_URL, progress, title)
    if expected is not None:
        verify_checksum(data, expected)

    progress(99, title, 'unzip file...')
    remove_stale_parts(data_dir, UMSA_DB_NAME)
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
        if expected is not None:
            _store_sha256(tmp_db, expected)
        os.replace(tmp_db, target)
    finally:
        if tmp_db.exists():
            tmp_db.unlink()
    return True
