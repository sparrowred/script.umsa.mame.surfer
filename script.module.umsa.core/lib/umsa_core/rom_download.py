"""Download of missing ROM archives into the ROM cache (:mod:`umsa_core.rom_links`)."""

from __future__ import annotations

import os
import socket
from http.client import HTTPException
from urllib.error import URLError

from .abort import ShutdownRequested, resolve_wait
from .http_fetch import open_url
from .logging import log

DOWNLOAD_BLOCK_SIZE = 256 * 1024
# seconds without data until a download gives up
DOWNLOAD_TIMEOUT = 30
PART_SUFFIX = '.part'


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        log(f'UMSA romlinks: could not remove {path}: {error}', level='warning')


def _fetch(url, part, wait):
    """Write ``url`` to ``part``; return the byte count.

    Raises:
        ShutdownRequested: ``wait`` reported the abort request.
        OSError, URLError, HTTPException: The download failed.
    """

    size = 0
    with open_url(url, timeout=DOWNLOAD_TIMEOUT) as response, open(part, 'wb') as target:
        while True:
            block = response.read(DOWNLOAD_BLOCK_SIZE)
            if not block:
                break
            target.write(block)
            size += len(block)
            # 1 ms: only asks for the abort request
            if wait(1):
                raise ShutdownRequested('shutdown during ROM download')
    return size


def download_file(download, wait=None, publish=os.replace):
    """Download the :class:`umsa_core.rom_links.RomDownload` ``download``; return whether it worked.

    The URLs are tried in their order; the data goes to ``target + '.part'``
    and ``publish(part, target)`` moves the complete file to its place. An
    empty answer counts as a failure. Network and file errors are logged and
    give ``False``; a partial file is always removed.

    Raises:
        ShutdownRequested: ``wait`` (:data:`umsa_core.abort.Wait`) reported
            the abort request; the partial file is removed.
    """

    wait = resolve_wait(wait, None)
    target = download.target
    part = target + PART_SUFFIX
    for url in download.urls:
        log(f'UMSA romlinks: downloading {url} -> {target}', level='info')
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            size = _fetch(url, part, wait)
            if size:
                publish(part, target)
                log(f'UMSA romlinks: {download.name} downloaded ({size} bytes)', level='info')
                return True
            log(f'UMSA romlinks: {url} sent no data', level='warning')
        except ShutdownRequested:
            _remove(part)
            raise
        except (OSError, URLError, HTTPException, socket.timeout, ValueError) as error:
            log(f'UMSA romlinks: download of {url} failed: {error}', level='warning')
        _remove(part)
    return False


def download_all(downloads, wait=None, publish=os.replace):
    """Download every entry of ``downloads`` (:func:`download_file`); return the names that failed.

    Raises:
        ShutdownRequested: Like :func:`download_file`; later entries are skipped.
    """

    return [entry.name for entry in downloads
            if not download_file(entry, wait, publish)]
