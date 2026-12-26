"""Download of missing ROM archives into the ROM cache (:mod:`umsa_core.launch.rom_links`)."""

from __future__ import annotations

import os
import socket
import tempfile
import zipfile
from http.client import HTTPException
from urllib.error import URLError

from ..abort import ShutdownRequested, resolve_wait
from ..http_fetch import open_url
from ..logging import log

DOWNLOAD_BLOCK_SIZE = 256 * 1024
# seconds without data until a download gives up
DOWNLOAD_TIMEOUT = 30
PART_SUFFIX = '.part'


class DownloadRejected(ValueError):
    """The server answered, but not with the complete archive."""


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        log(f'UMSA romlinks: could not remove {path}: {error}', level='warning')


def _header(response, name):
    """Return the header ``name`` of ``response``, ``None`` when it is not there."""

    headers = getattr(response, 'headers', None)
    return headers.get(name) if headers is not None else None


def _expected_size(response):
    """Return the ``Content-Length`` of ``response`` in bytes, ``None`` when unknown."""

    try:
        return int(_header(response, 'Content-Length'))
    except (TypeError, ValueError):
        return None


def _check(response, part, size, target):
    """Raise :class:`DownloadRejected` when ``part`` is not the complete archive ``target``."""

    if not size:
        raise DownloadRejected('no data')
    # http.client ends a body cut short by the server without an error
    expected = _expected_size(response)
    if expected is not None and size != expected:
        raise DownloadRejected(f'{size} of {expected} bytes')
    if target.lower().endswith('.zip') and not zipfile.is_zipfile(part):
        raise DownloadRejected('not a zip archive')


def _fetch(url, target, wait, progress):
    """Download ``url`` into a new part file beside ``target``; return its path and size.

    The part file has a unique name, so two downloads of one archive never
    write the same file; it is removed when the download fails. ``progress``
    as in :func:`download_file`.

    Raises:
        ShutdownRequested: ``wait`` reported the abort request.
        DownloadRejected: The answer is an HTML page, empty, cut short or no zip.
        OSError, URLError, HTTPException: The download failed.
    """

    with open_url(url, timeout=DOWNLOAD_TIMEOUT) as response:
        content_type = str(_header(response, 'Content-Type') or '').lower()
        if content_type.startswith('text/html'):
            raise DownloadRejected('an HTML page instead of the archive')
        handle, part = tempfile.mkstemp(
            prefix=os.path.basename(target) + '.', suffix=PART_SUFFIX,
            dir=os.path.dirname(target))
        try:
            size, expected = 0, _expected_size(response)
            with os.fdopen(handle, 'wb') as stream:
                while True:
                    block = response.read(DOWNLOAD_BLOCK_SIZE)
                    if not block:
                        break
                    stream.write(block)
                    size += len(block)
                    if progress is not None:
                        progress(size, expected)
                    # 1 ms: only asks for the abort request
                    if wait(1):
                        raise ShutdownRequested('shutdown during ROM download')
            _check(response, part, size, target)
        except BaseException:
            _remove(part)
            raise
    return part, size


def _publish(publish, part, target):
    """Move ``part`` to ``target``; a target another download published meanwhile also counts."""

    try:
        publish(part, target)
    except OSError:
        if not os.path.isfile(target):
            raise
        _remove(part)
        log(f'UMSA romlinks: {target} was published by another download', level='debug')


def download_file(download, wait=None, publish=os.replace, progress=None):
    """Download the :class:`umsa_core.launch.rom_links.RomDownload` ``download``; return whether it worked.

    A target that exists already (another download brought it) counts as
    done. The URLs are tried in their order; the data goes to a part file
    with a unique name beside the target and ``publish(part, target)`` moves
    it to its place once it is checked: an HTML page, an empty or cut-short
    answer (``Content-Length``) and, for a ``.zip`` target, a file that is
    no zip archive count as failures. Network and file errors are logged
    and give ``False``; a part file is always removed. ``progress(done,
    total)`` gets the bytes after every block, ``total`` is ``None`` when the
    server does not tell it; the next URL starts at the beginning again.

    Raises:
        ShutdownRequested: ``wait`` (:data:`umsa_core.abort.Wait`) reported
            the abort request; the part file is removed.
    """

    wait = resolve_wait(wait, None)
    target = download.target
    if os.path.isfile(target):
        log(f'UMSA romlinks: {download.name} is there already', level='debug')
        return True
    for url in download.urls:
        log(f'UMSA romlinks: downloading {url} -> {target}', level='info')
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            part, size = _fetch(url, target, wait, progress)
            try:
                _publish(publish, part, target)
            except OSError:
                _remove(part)
                raise
            log(f'UMSA romlinks: {download.name} downloaded ({size} bytes)', level='info')
            return True
        except ShutdownRequested:
            raise
        except DownloadRejected as error:
            log(f'UMSA romlinks: {url} rejected: {error}', level='warning')
        except (OSError, URLError, HTTPException, socket.timeout, ValueError) as error:
            log(f'UMSA romlinks: download of {url} failed: {error}', level='warning')
    return False


def download_all(downloads, wait=None, publish=os.replace):
    """Download every entry of ``downloads`` (:func:`download_file`); return the names that failed.

    Raises:
        ShutdownRequested: Like :func:`download_file`; later entries are skipped.
    """

    return [entry.name for entry in downloads
            if not download_file(entry, wait, publish)]
