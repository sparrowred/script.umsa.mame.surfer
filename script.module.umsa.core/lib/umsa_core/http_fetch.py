"""HTTP(S) access of Core: HTTPS first, with a logged HTTP fallback."""

from __future__ import annotations

import http.client
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .logging import log

_PLAIN_HTTP_HOSTS: set = set()

_FALLBACK_REQUEST = "request"
_FALLBACK_HOST = "host"


def _http_variant(url: str) -> str:
    """Return ``url`` with the ``http://`` scheme."""

    parts = urlsplit(url)
    return urlunsplit(("http", *parts[1:]))


def _target(url: str, headers: dict | None):
    """Return what ``urlopen`` gets: ``url`` itself, or a ``Request`` carrying ``headers``."""

    return Request(url, headers=headers) if headers else url


def _fallback_kind(error: BaseException) -> str | None:
    """Return how to fall back after ``error``: ``None``, ``"request"`` or ``"host"``.

    ``"host"`` means the TLS connection itself failed, so later requests to
    the host skip HTTPS. Timeouts never fall back: the server is then most
    likely down for both schemes.
    """

    if isinstance(error, HTTPError):
        return _FALLBACK_REQUEST
    if isinstance(error, ssl.SSLError):
        return _FALLBACK_HOST
    if isinstance(error, URLError):
        reason = error.reason
        if isinstance(reason, socket.timeout):
            return None
        if isinstance(reason, (ssl.SSLError, ConnectionRefusedError)):
            return _FALLBACK_HOST
    return None


def open_url(url: str, data: bytes | None = None, timeout: float = 10,
             headers: dict | None = None):
    """Open ``url`` over HTTPS and fall back to HTTP when HTTPS is not served.

    The certificate is always verified; a certificate error leads to the
    logged HTTP request, never to an unverified connection. After a TLS or
    connection-refused error the host is requested over HTTP directly.

    Args:
        url: An ``https://`` URL.
        data: Optional POST body.
        timeout: Seconds for each attempt.
        headers: Optional request headers, sent with the HTTPS and the HTTP attempt.

    Returns:
        The response object of ``urlopen`` (a context manager).

    Raises:
        ValueError: If ``url`` is not an ``https://`` URL.
        OSError: The ``urlopen`` errors; of the HTTP attempt when both fail,
            chained to the HTTPS error. An ``http.client.HTTPException`` (a
            broken status line or header) is raised as ``OSError``.
    """

    try:
        return _open_url(url, data=data, timeout=timeout, headers=headers)
    except http.client.HTTPException as error:
        raise OSError(f"{url}: {type(error).__name__}: {error}") from error


def _open_url(url: str, data: bytes | None = None, timeout: float = 10,
              headers: dict | None = None):
    """Open ``url`` as :func:`open_url` does, without mapping ``HTTPException``."""

    if not url.startswith("https://"):
        raise ValueError(f"open_url needs an https:// URL, got {url!r}")
    host = urlsplit(url).netloc
    if host in _PLAIN_HTTP_HOSTS:
        return urlopen(_target(_http_variant(url), headers), data=data, timeout=timeout)
    try:
        return urlopen(_target(url, headers), data=data, timeout=timeout)
    except (HTTPError, URLError, ssl.SSLError) as error:
        kind = _fallback_kind(error)
        if kind is None:
            raise
        log(f"UMSA http: {url} failed over HTTPS ({error}), falling back to HTTP",
            level="warning")
        if kind == _FALLBACK_HOST:
            _PLAIN_HTTP_HOSTS.add(host)
        https_error = error
    try:
        return urlopen(_target(_http_variant(url), headers), data=data, timeout=timeout)
    except Exception as http_error:
        raise http_error from https_error
