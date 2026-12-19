"""Kinds of media files, text reading and YouTube links for the media menu.

Kodi-free: file names, archive members and URLs in, plain text and ids out.
"""

from __future__ import annotations

import codecs
import os
import re
import zipfile
import zlib
from contextlib import contextmanager
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

from .gb64.names import SOURCE as GB64_SOURCE

VIDEO_EXTENSIONS = ('.mp4', '.mkv', '.avi', '.webm', '.mov')
AUDIO_EXTENSIONS = ('.mp3', '.ogg', '.flac', '.wav', '.mp2')
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.jfif')
TEXT_EXTENSIONS = ('.txt', '.htm', '.html')
SID_EXTENSIONS = ('.sid',)
MEDIA_KINDS = ('video', 'audio', 'image', 'text', 'pdf')

_HTML_EXTENSIONS = ('.htm', '.html')
_DOS_FALLBACK = 'cp437'
_GB64_FALLBACK = 'cp1252'
_META_SCAN_BYTES = 2048
_META_CHARSET = re.compile(
    rb'<meta\b[^>]*?charset\s*=\s*["\']?\s*([A-Za-z0-9_.:-]+)', re.IGNORECASE)
_TRUNCATED = '\n[truncated]'
_YOUTUBE_ID = re.compile(r'^[A-Za-z0-9_-]{6,20}$')
_YOUTUBE_HOSTS = ('youtube.com', 'www.youtube.com', 'm.youtube.com')
_BLOCK_TAGS = frozenset((
    'br', 'p', 'li', 'div', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'))
_SKIPPED_TAGS = frozenset(('script', 'style'))


def media_kind(name: str | None) -> str | None:
    """Return the kind of a file name or archive member, or ``None``.

    The kind is ``video``, ``audio``, ``image``, ``text`` or ``pdf`` (see
    ``MEDIA_KINDS``), chosen by the lower-case extension.
    """

    if not name:
        return None
    extension = os.path.splitext(name)[1].lower()
    if extension in VIDEO_EXTENSIONS:
        return 'video'
    if extension in AUDIO_EXTENSIONS:
        return 'audio'
    if extension in IMAGE_EXTENSIONS:
        return 'image'
    if extension in TEXT_EXTENSIONS:
        return 'text'
    if extension == '.pdf':
        return 'pdf'
    return None


def is_sid(name: str | None) -> bool:
    """Return whether a file name is a SID tune file (``.sid``, any case)."""

    if not name:
        return False
    return os.path.splitext(name)[1].lower() in SID_EXTENSIONS


def art_file_name(art: dict) -> str:
    """Return the file name of an artwork row: its member, relative path or extension.

    Rows of progettosnaps carry only ``extension``; the result is then
    ``file.<extension>``, enough for :func:`media_kind`.
    """

    return (art.get('archive_member') or art.get('relative_path')
            or 'file.' + (art.get('extension') or ''))


class _TextExtractor(HTMLParser):
    """Collect the visible text of an HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def _html_to_text(html: str) -> str:
    """Return the text of ``html`` without tags, scripts and styles."""

    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    text = ''.join(extractor.parts)
    return re.sub(r'\n{3,}', '\n\n', text).strip('\n')


def text_fallback(source: str | None) -> str:
    """Return the code page of a source's texts that are not UTF-8.

    ``cp1252`` for GameBase64, ``cp437`` (DOS manuals) for every other source.
    """

    return _GB64_FALLBACK if source == GB64_SOURCE else _DOS_FALLBACK


def _declared_charset(data: bytes) -> str | None:
    """Return the codec named by a ``<meta charset>`` in the head of HTML bytes, or ``None``."""

    match = _META_CHARSET.search(data[:_META_SCAN_BYTES])
    if match is None:
        return None
    try:
        name = codecs.lookup(match.group(1).decode('ascii')).name
    except LookupError:
        return None
    # UTF-8 is tried first anyway; a UTF-16/32 label cannot be right in ASCII bytes
    return None if name.startswith('utf') else name


def _decode(data: bytes, truncated: bool = False, fallback: str = _DOS_FALLBACK) -> str:
    """Decode UTF-8 (BOM allowed), else ``fallback``.

    In ``truncated`` data an incomplete UTF-8 sequence at the very end is
    dropped instead of switching the whole text to the fallback. Bytes the
    fallback does not define become U+FFFD.
    """

    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        # The cut at the size limit can split one multi-byte character.
        if truncated and error.start >= len(data) - 3 and error.end == len(data):
            try:
                return data[:error.start].decode('utf-8-sig')
            except UnicodeDecodeError:
                pass
        return data.decode(fallback, errors='replace')


@contextmanager
def damaged_member_as_bad_zip(member):
    """Raise ``zipfile.BadZipFile`` for the errors of a damaged member read in the block.

    ``zipfile`` raises ``zlib.error`` for a corrupt deflate stream,
    ``EOFError`` for a truncated one, ``RuntimeError`` for an encrypted
    member and ``NotImplementedError`` for an unknown compression method.
    """

    try:
        yield
    except (zlib.error, EOFError, RuntimeError, NotImplementedError) as error:
        raise zipfile.BadZipFile(f"damaged member {member}: {error}") from error


def read_text(path: str | None = None, archive: str | None = None,
              member: str | None = None, limit: int = 1_000_000,
              fallback: str = _DOS_FALLBACK) -> str:
    """Return the text of a file or of an archive member (nothing is extracted).

    UTF-8 is tried first, then ``fallback``; an HTML page that declares
    another charset in a ``<meta>`` tag uses that instead of ``fallback``. Line ends become ``\\n``, a DOS ``\\x1a``
    end mark and what follows are dropped, HTML loses its tags. Text longer
    than ``limit`` bytes is cut and ends with ``[truncated]``.

    Args:
        path: File to read; used when ``archive`` is ``None``.
        archive: ZIP archive that holds ``member``.
        member: Name of the member in ``archive``.
        limit: Largest number of bytes that is read and shown.
        fallback: Codec used when the text is not UTF-8 (see
            :func:`text_fallback`).

    Raises:
        ValueError: Neither ``path`` nor ``archive`` and ``member`` are given.
        OSError: The file or archive cannot be read.
        KeyError: ``member`` is not in ``archive``.
        zipfile.BadZipFile: ``archive`` is not a valid ZIP file or
            ``member`` is damaged.
    """

    if archive is not None:
        if member is None:
            raise ValueError("member is required with archive")
        with zipfile.ZipFile(archive) as zip_file, damaged_member_as_bad_zip(member), \
                zip_file.open(member) as handle:
            data = handle.read(limit + 1)
        name = member
    else:
        if path is None:
            raise ValueError("path or archive is required")
        with open(path, 'rb') as handle:
            data = handle.read(limit + 1)
        name = path
    truncated = len(data) > limit
    data = data[:limit]
    is_html = os.path.splitext(name or '')[1].lower() in _HTML_EXTENSIONS
    if is_html:
        fallback = _declared_charset(data) or fallback
    text = _decode(data, truncated, fallback).replace('\r\n', '\n').replace('\r', '\n')
    end_mark = text.find('\x1a')
    if end_mark >= 0:
        text = text[:end_mark]
    if is_html:
        text = _html_to_text(text)
    if truncated:
        text += _TRUNCATED
    return text


def youtube_video_id(url: str | None) -> str | None:
    """Return the video id of a YouTube link, or ``None``.

    Accepts ``youtube.com/watch?v=``, ``youtu.be/<id>`` and
    ``youtube.com/embed/<id>`` over http or https, also with ``www.`` or ``m.``.
    """

    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ('http', 'https'):
        return None
    host = (parsed.hostname or '').lower()
    video_id = None
    if host in _YOUTUBE_HOSTS:
        if parsed.path == '/watch':
            values = parse_qs(parsed.query).get('v')
            video_id = values[0] if values else None
        elif parsed.path.startswith('/embed/'):
            video_id = parsed.path[len('/embed/'):].split('/')[0]
    elif host in ('youtu.be', 'www.youtu.be'):
        video_id = parsed.path.lstrip('/').split('/')[0]
    if video_id and _YOUTUBE_ID.match(video_id):
        return video_id
    return None
