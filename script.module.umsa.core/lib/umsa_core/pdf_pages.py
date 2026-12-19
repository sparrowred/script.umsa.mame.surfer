"""Page images of scanned PDF manuals.

Kodi-free: copies the JPEG images of a PDF into numbered files and, with
Pillow, converts plain Flate bitmaps to JPEG. The PDF is not rendered: text,
vector graphics and other image codecs give no pages. Where the page tree and
the resources of every page can be read, the images are written in page order
and ``ManualPages`` counts the pages that got an image; otherwise the images
are written in object order and compared with the page count of the PDF.
"""

from __future__ import annotations

import glob
import mmap
import os
import re
import zlib
from dataclasses import dataclass

try:
    from PIL import Image as _Image
except ImportError:
    _Image = None  # type: ignore[assignment]

PAGE_PREFIX = 'page_'
MIN_IMAGE_BYTES = 10000
# smaller bitmaps are logos and icons, not pages
MIN_BITMAP_PIXELS = 300 * 300
JPEG_QUALITY = 90

_OBJECT = re.compile(rb'(\d+)\s+\d+\s+obj\b\s*')
_DICT_TOKEN = re.compile(rb'<<|>>')
_STREAM = re.compile(rb'\s*stream\r?\n')
_REFERENCE = re.compile(rb'(\d+)\s+\d+\s+R')
_KIDS = re.compile(rb'/Kids\s*\[([^\]]*)\]')
_SMASK = re.compile(rb'/SMask\s+(\d+)\s+\d+\s+R')
_FILTER = re.compile(rb'/Filter\s*(/\w+|\[[^\]]*\])')
_COLOR_SPACE = re.compile(rb'/ColorSpace\s*(/\w+|\d+\s+\d+\s+R|\[[^\]]*\])')
_JPEG_START = b'\xff\xd8'
_JPEG_END = b'\xff\xd9'
_COMPONENTS = {b'DeviceGray': 1, b'DeviceRGB': 3}
_MODES = {1: 'L', 3: 'RGB'}


@dataclass
class ManualPages:
    """The page files of a manual and the page count of its PDF.

    Attributes:
        page_count: Pages of the PDF; ``None`` when it cannot be read.
        pages_with_image: Pages of the PDF that got at least one file (a
            spread has two files on one page); ``None`` when the page tree
            could not be read and the files follow the object order.
    """

    pages: list[str]
    page_count: int | None = None
    pages_with_image: int | None = None

    @property
    def complete(self) -> bool:
        """Return whether every page of the PDF has an image."""
        if self.page_count is None:
            return True
        if self.pages_with_image is not None:
            return self.pages_with_image >= self.page_count
        return len(self.pages) >= self.page_count


@dataclass
class _ImageObject:
    number: int
    info: bytes
    start: int
    end: int


def extract_page_images(
        pdf_path: str, target_dir: str, min_bytes: int = MIN_IMAGE_BYTES) -> ManualPages:
    """Write the page images of ``pdf_path`` to ``target_dir`` as ``page_<tag>_0001.jpg``, ...

    ``<tag>`` stands for the PDF (path, size, modification time), so another
    manual gets other file names. Page files of an earlier call in
    ``target_dir`` are removed first; other files stay. JPEG images smaller than ``min_bytes`` and bitmaps smaller
    than ``MIN_BITMAP_PIXELS`` are skipped, as are masks. Without Pillow only
    the JPEG images are written. The PDF is mapped, not read, so large
    manuals need little memory.

    Returns:
        The written paths in file order and the page count of the PDF.

    Raises:
        OSError: The PDF cannot be read or a page cannot be written.
    """

    os.makedirs(target_dir, exist_ok=True)
    for old in glob.glob(os.path.join(target_dir, f'{PAGE_PREFIX}*.jpg')):
        os.remove(old)
    stat = os.stat(pdf_path)
    if stat.st_size == 0:
        return ManualPages([])
    # viewers that cache pictures by path (Kodi's texture cache) would show
    # the pages of the previous manual under reused names
    key = f'{os.path.abspath(pdf_path)}|{stat.st_size}|{stat.st_mtime_ns}'
    prefix = f'{PAGE_PREFIX}{zlib.crc32(key.encode()):08x}_'
    pages: list[str] = []
    with open(pdf_path, 'rb') as handle, \
            mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        images, offsets, page_count, tree = _scan(data)
        masks = {number for image in images for number in _SMASK.findall(image.info)}
        by_page = _images_by_page(data, offsets, images, tree, page_count)
        groups = by_page if by_page is not None else [[image] for image in images]
        with_image = 0
        for group in groups:
            written = False
            for image in group:
                if (str(image.number).encode() in masks
                        or re.search(rb'/ImageMask\s+true', image.info)):
                    continue
                path = os.path.join(target_dir, f'{prefix}{len(pages) + 1:04d}.jpg')
                if _write_page(data, offsets, image, path, min_bytes):
                    pages.append(path)
                    written = True
            with_image += written
    return ManualPages(pages, page_count, with_image if by_page is not None else None)


@dataclass
class _PageTree:
    """Page and ``/Pages`` dictionaries by object number, and the root ``/Pages`` object."""

    nodes: dict[int, bytes]
    root: int | None = None
    root_count: int | None = None


def _scan(data):
    """Return the image objects, the object offsets, the page count and the page tree."""

    images = []
    offsets = {}
    page_count = None
    tree = _PageTree({})
    pos = 0
    while True:
        match = _OBJECT.search(data, pos)
        if match is None:
            break
        number = int(match.group(1))
        offsets[number] = match.end()
        pos = match.end()
        if data[pos:pos + 2] != b'<<':
            continue
        info_end = _dict_end(data, pos)
        if info_end < 0:
            break
        info = data[pos:info_end]
        pos = info_end
        count = _pages_count(info)
        if count is not None:
            page_count = max(page_count or 0, count)
        _note_tree_node(tree, number, info, count)
        stream = _STREAM.match(data, info_end)
        if stream is None:
            continue
        stream_end = data.find(b'endstream', stream.end())
        if stream_end < 0:
            break
        pos = stream_end + len(b'endstream')
        if re.search(rb'/Subtype\s*/Image\b', info):
            images.append(_ImageObject(number, info, stream.end(), stream_end))
        elif re.search(rb'/Type\s*/ObjStm\b', info):
            for count in _object_stream_counts(info, data[stream.end():stream_end]):
                page_count = max(page_count or 0, count)
    return images, offsets, page_count, tree


def _note_tree_node(tree, number, info, count):
    """Remember ``info`` when it is a ``/Page`` or ``/Pages`` dictionary."""

    if count is not None:
        if tree.root_count is None or count > tree.root_count:
            tree.root, tree.root_count = number, count
        tree.nodes[number] = info
    elif re.search(rb'/Type\s*/Page\b', info):
        tree.nodes[number] = info


def _images_by_page(data, offsets, images, tree, page_count):
    """Return the image objects of every page in page order, or ``None``.

    ``None`` when the page tree or the resources of a page cannot be read
    (page dictionaries in an object stream, missing objects, a loop in
    ``/Kids``, resources inherited from a parent) or do not add up to
    ``page_count`` pages.
    """

    if tree.root is None or tree.root_count != page_count:
        return None
    order = _page_order(tree)
    if not order or len(order) != page_count:
        return None
    by_number = {image.number: image for image in images}
    result = []
    for number in order:
        numbers = _page_xobjects(data, offsets, tree.nodes[number])
        if numbers is None:
            return None
        result.append([by_number[n] for n in dict.fromkeys(numbers) if n in by_number])
    return result


def _page_order(tree):
    """Return the object numbers of the pages in reading order, or ``None`` for a broken tree."""

    order = []
    visited = set()
    stack = [tree.root]
    while stack:
        number = stack.pop()
        info = tree.nodes.get(number)
        if info is None or number in visited:
            return None
        visited.add(number)
        if _pages_count(info) is None:
            order.append(number)
            continue
        kids = _KIDS.search(info)
        if kids is None:
            return None
        stack.extend(reversed([int(n) for n in _REFERENCE.findall(kids.group(1))]))
    return order


def _dict_value(data, offsets, text, key):
    """Return the dictionary behind ``/<key>`` in ``text`` (inline or one reference), else ``None``."""

    match = re.search(rb'/' + key + rb'(?![\w])\s*', text)
    if match is None:
        return None
    pos = match.end()
    if text[pos:pos + 2] == b'<<':
        end = _dict_end(text, pos)
        return text[pos:end] if end >= 0 else None
    reference = _REFERENCE.match(text, pos)
    offset = offsets.get(int(reference.group(1))) if reference else None
    if offset is None or data[offset:offset + 2] != b'<<':
        return None
    end = _dict_end(data, offset)
    return bytes(data[offset:end]) if end >= 0 else None


def _page_xobjects(data, offsets, info):
    """Return the object numbers in the ``/XObject`` resources of a page, else ``None``."""

    resources = _dict_value(data, offsets, info, b'Resources')
    if resources is None:
        return None
    if not re.search(rb'/XObject(?![\w])', resources):
        return []
    xobjects = _dict_value(data, offsets, resources, b'XObject')
    if xobjects is None:
        return None
    return [int(n) for n in _REFERENCE.findall(xobjects)]


def _dict_end(data, start):
    """Return the offset after the dictionary that opens at ``start``, ``-1`` if it is cut."""

    depth = 0
    pos = start
    while True:
        token = _DICT_TOKEN.search(data, pos)
        if token is None:
            return -1
        depth += 1 if token.group() == b'<<' else -1
        pos = token.end()
        if depth == 0:
            return pos


def _pages_count(info):
    """Return ``/Count`` of a ``/Type /Pages`` dictionary, else ``None``."""

    if not re.search(rb'/Type\s*/Pages\b', info):
        return None
    count = re.search(rb'/Count\s+(\d+)', info)
    return int(count.group(1)) if count else None


def _object_stream_counts(info, raw):
    """Yield the page counts of the ``/Pages`` dictionaries packed in an object stream."""

    if _filters(info) != [b'FlateDecode']:
        return
    try:
        text = zlib.decompress(raw)
    except zlib.error:
        return
    pos = 0
    while True:
        start = text.find(b'<<', pos)
        if start < 0:
            return
        end = _dict_end(text, start)
        if end < 0:
            return
        count = _pages_count(text[start:end])
        if count is not None:
            yield count
        pos = end


def _filters(info):
    """Return the filter names of a stream dictionary."""

    match = _FILTER.search(info)
    return re.findall(rb'/(\w+)', match.group(1)) if match else []


def _number(info, key):
    """Return the integer value of ``/<key>`` in ``info``, else ``None``."""

    match = re.search(rb'/' + key + rb'\s+(\d+)', info)
    return int(match.group(1)) if match else None


def _object_text(data, offsets, value):
    """Return ``value`` or, for a reference ``N G R``, the start of object ``N``."""

    reference = _REFERENCE.fullmatch(value.strip())
    if reference is None:
        return value
    offset = offsets.get(int(reference.group(1)))
    if offset is None:
        return b''
    text = data[offset:offset + 2048]
    for keyword in (b'stream', b'endobj'):
        end = text.find(keyword)
        if end >= 0:
            text = text[:end]
    return text


def _components(data, offsets, info):
    """Return the colour components of an image (1 or 3), else ``None``."""

    match = _COLOR_SPACE.search(info)
    if match is None:
        return None
    space = _object_text(data, offsets, match.group(1)).strip()
    name = re.fullmatch(rb'/(\w+)', space)
    if name:
        return _COMPONENTS.get(name.group(1))
    icc = re.fullmatch(rb'\[\s*/ICCBased\s+(\d+\s+\d+\s+R)\s*\]', space)
    if icc is None:
        return None
    count = _number(_object_text(data, offsets, icc.group(1)), b'N')
    return count if count in _MODES else None


def _write_page(data, offsets, image, path, min_bytes):
    """Write one image to ``path``; return ``False`` for an image that is no readable page."""

    filters = _filters(image.info)
    if filters == [b'DCTDecode']:
        return _write_jpeg(data, image, path, min_bytes)
    if filters == [b'FlateDecode'] and _Image is not None:
        return _write_bitmap(data, offsets, image, path)
    return False


def _write_jpeg(data, image, path, min_bytes):
    """Copy a JPEG stream to ``path``."""

    if data[image.start:image.start + 2] != _JPEG_START:
        return False
    # the stream may end with padding or a line break after the JPEG
    jpeg_end = data.rfind(_JPEG_END, image.start, image.end)
    if jpeg_end < 0 or jpeg_end + len(_JPEG_END) - image.start < min_bytes:
        return False
    with open(path, 'wb') as out:
        out.write(data[image.start:jpeg_end + len(_JPEG_END)])
    return True


def _write_bitmap(data, offsets, image, path):
    """Convert a plain 8-bit Flate bitmap to a JPEG at ``path`` (needs Pillow)."""

    info = image.info
    width, height = _number(info, b'Width'), _number(info, b'Height')
    if (not width or not height or width * height < MIN_BITMAP_PIXELS
            or _number(info, b'BitsPerComponent') != 8
            or re.search(rb'/Predictor|/Decode\b', info)):
        return False
    components = _components(data, offsets, info)
    if components is None:
        return False
    size = width * height * components
    try:
        # one byte more than needed shows a stream that does not fit the size
        raw = zlib.decompressobj().decompress(data[image.start:image.end], size + 1)
    except zlib.error:
        return False
    if len(raw) != size:
        return False
    _Image.frombytes(_MODES[components], (width, height), raw).save(
        path, 'JPEG', quality=JPEG_QUALITY)
    return True
