"""eXoDOS image phase: the ``Images/MS-DOS`` tree, unpacked or inside the metadata zip.

One scan unit per image category. Region sub-folders need no handling: the
category is the first path component, the name is the basename. A Box - Front
identical to a title screenshot is dropped; unpacked files are compared by
size first and read only on an equal size.
"""

from __future__ import annotations

import os
import posixpath
from collections import Counter

from .exodos_artwork import SOURCE, PhaseResult, UnitWriter
from .exodos_names import (
    BOX_FRONT_CATEGORY,
    IMAGE_EXTENSIONS,
    IMAGE_TYPES,
    TITLE_CATEGORY,
)
from .exodos_sources import (
    STATE_CANCELLED,
    STATE_COMPLETE,
    STATE_INCOMPLETE,
    STATE_MISSING,
    file_crc32_and_size,
    image_inventory,
)
from .logging import log
from .scan_inventory import PROGRESS_EVERY


def _category(item):
    """Return the category (first path component) of an inventory file, or ``None``.

    A file directly in the image root has no category.
    """

    parts = item.relative.split("/")
    return parts[0] if len(parts) > 1 else None


def _is_image(item) -> bool:
    """Return whether the file has an image extension."""

    return posixpath.splitext(item.relative)[1].lower() in IMAGE_EXTENSIONS


def _observed_categories(inventory) -> set:
    """Return the mapped categories that exist, empty folders included.

    An empty category is still an observed unit, so its stale rows are cleared
    by the normal replacement.
    """

    observed = set()
    for directory in inventory.dirs:
        category = directory.split("/")[0]
        if category in IMAGE_TYPES:
            observed.add(category)
    for item in inventory.files:
        if _is_image(item) and _category(item) in IMAGE_TYPES:
            observed.add(_category(item))
    return observed


def _file_size(path) -> int:
    """Return the size of a file (one ``stat``, nothing is read)."""

    return os.stat(path).st_size


def _size(item, root) -> int:
    """Return the size of an image: from the inventory or a ``stat``."""

    if item.size is not None:
        return item.size
    return _file_size(os.path.join(root, item.stored_path))


def _crc(item, root) -> int:
    """Return the CRC32 of an image: from the zip directory or by reading the file."""

    if item.crc is not None:
        return item.crc
    return file_crc32_and_size(os.path.join(root, item.stored_path))[0]


class _TitleIdentities:
    """The title screenshots by size; their CRC is read only for a Box - Front of equal size.

    Every file is read at most once. ``OSError`` of a late read reaches the caller.
    """

    def __init__(self, root=""):
        self._root = root
        self._by_size: dict = {}
        self._crcs: dict = {}

    def add(self, item) -> None:
        """Add a title screenshot (``OSError`` when its size cannot be read)."""

        self._by_size.setdefault(_size(item, self._root), []).append(item)

    def contains(self, item) -> bool:
        """Return whether ``item`` has the size and CRC of a title screenshot."""

        size = _size(item, self._root)
        titles = self._by_size.get(size)
        if not titles:
            return False
        crcs = self._crcs.get(size)
        if crcs is None:
            crcs = self._crcs[size] = {_crc(title, self._root) for title in titles}
        return _crc(item, self._root) in crcs


def _title_identities(inventory, root, result, report, is_cancelled):
    """Return the sizes of every title screenshot, or ``None`` when stopped.

    ``None`` means cancelled (``result.aborted``) or unreadable (``result.errors``);
    nothing may be replaced then.
    """

    titles = [
        item for item in inventory.files
        if _is_image(item) and _category(item) == TITLE_CATEGORY]
    total = len(titles)
    report(0, f"check title screenshots... (0/{total})")
    identities = _TitleIdentities(root)
    for count, item in enumerate(titles, 1):
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
            return None
        try:
            identities.add(item)
        except OSError as exc:
            result.errors += 1
            log(f"UMSA exodos images: cannot read title screenshot "
                f"'{item.stored_path}': {exc}", level="error")
            return None
        if count % PROGRESS_EVERY == 0 or count == total:
            report(int(count / total * 20),
                   f"check title screenshots... ({count}/{total})")
    if not total:
        report(20, "check title screenshots... (0/0)")
    return identities


def _name_of(item) -> str:
    """Return the image name without the trailing ``-<number>`` and extension."""

    stem = posixpath.splitext(posixpath.basename(item.relative))[0]
    name, separator, _number = stem.rpartition("-")
    return name if separator else stem


def _log_lines(counter) -> list:
    """Return ``"<name> (<files>)"`` lines of a counter, sorted by name."""

    return [f"{name} ({files})" for name, files in sorted(counter.items())]


class _RowCollector:
    """Group the image rows per category and count what is not stored.

    A Box - Front identical to a title screenshot is dropped. A category whose
    identity cannot be read is recorded as failed and leaves no rows.
    """

    def __init__(self, observed, titles, index, root_key, writer):
        self.rows = {category: [] for category in observed}
        self.failed = set()
        self.unmatched = Counter()
        self.ambiguous = Counter()
        self.other_extensions = Counter()
        self._titles = titles
        self._index = index
        self._root_key = root_key
        self._writer = writer

    def add(self, item, skipped) -> None:
        """Add the row of one inventory file; count it in ``skipped`` when unmapped."""

        category = _category(item)
        if not _is_image(item):
            self.other_extensions[
                posixpath.splitext(item.relative)[1].lower() or "(none)"] += 1
            return
        if category is None or category in self.failed:
            return
        if category not in IMAGE_TYPES:
            skipped[category] += 1
            return
        stem = posixpath.splitext(posixpath.basename(item.relative))[0]
        set_id, reason = self._index.set_for_image(stem)
        if set_id is None:
            counter = self.ambiguous if reason == "ambiguous" else self.unmatched
            counter[_name_of(item)] += 1
            return
        try:
            if category == BOX_FRONT_CATEGORY and self._titles.contains(item):
                return
        except OSError as exc:
            self.failed.add(category)
            self.rows.pop(category, None)
            self._writer.record_error(category, exc)
            return
        extension = posixpath.splitext(item.relative)[1].lower()[1:]
        self.rows[category].append(
            (set_id, SOURCE, self._root_key, category, IMAGE_TYPES[category],
             extension, item.stored_path, item.member))

    def log_ignored(self) -> None:
        """Log the count of files with other extensions."""

        if self.other_extensions:
            log("UMSA exodos images: ignored files with other extensions: "
                + ", ".join(f"{name} {count}" for name, count
                            in sorted(self.other_extensions.items())),
                level="debug")


def _replace_units(rows, writer, result, is_cancelled) -> bool:
    """Replace one unit per category; return ``False`` when cancelled in between."""

    for category in sorted(rows):
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
            return False
        writer.replace(category, rows[category])
    return True


def scan_images(root, index, art_repo, root_key, report, is_cancelled):
    """Index the eXoDOS images and replace one scan unit per image category.

    The source is the unpacked ``Images/MS-DOS`` or, without it, the same tree
    inside ``Content/XODOSMetadata.zip``. An inventory that was not read in
    full replaces and cleans up nothing; a cancel stops without publishing a
    partial unit. Box - Front images with the identity (CRC32 and size) of a
    title screenshot are dropped.

    Args:
        root: The eXoDOS folder.
        index: The :class:`~umsa_core.exodos_names.ExodosIndex`.
        art_repo: The artwork repository.
        root_key: Root key of ``root``.
        report: ``report(percent, what)`` progress callback. The image phase
            reports counts during inventory, title identity checks and indexing.
        is_cancelled: Predicate that returns ``True`` to stop.

    Returns:
        The :class:`~umsa_core.exodos_artwork.PhaseResult`.
    """

    result = PhaseResult()
    report(None, "scan all exodos art...")
    inventory = image_inventory(
        root, is_cancelled,
        progress=lambda count: report(
            None, f"reading exodos images... ({count} files)"))
    result.label = inventory.label
    if inventory.state == STATE_CANCELLED:
        result.aborted = True
        result.state = STATE_CANCELLED
        return result
    if inventory.state != STATE_COMPLETE:
        result.state = inventory.state
        if inventory.state == STATE_INCOMPLETE:
            result.errors += 1
            log("UMSA exodos images: incomplete image inventory, keeping "
                "existing image artwork", level="error")
        else:
            log(f"UMSA exodos images: {inventory.label} is "
                f"{inventory.state}, skipping image scan", level="debug")
        return result

    writer = UnitWriter(art_repo, root_key, result)
    if not inventory.files and writer.keeps_unavailable(
            lambda unit: unit in IMAGE_TYPES, inventory.label or "the image source"):
        result.state = STATE_MISSING
        return result

    observed = _observed_categories(inventory)
    has_box_front_images = any(
        _is_image(item) and _category(item) == BOX_FRONT_CATEGORY
        for item in inventory.files)
    if has_box_front_images:
        titles = _title_identities(
            inventory, root, result, report, is_cancelled)
        if titles is None:
            return result
    else:
        titles = _TitleIdentities()
        report(20, "check title screenshots... (skipped: no Box - Front images)")

    collector = _RowCollector(observed, titles, index, root_key, writer)
    total = len(inventory.files)
    report(20, f"indexing exodos images... (0/{total} files)")
    for count, item in enumerate(inventory.files, 1):
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
            return result
        collector.add(item, result.skipped)
        if count % PROGRESS_EVERY == 0 or count == total:
            report(20 + int(count / total * 75),
                   f"indexing exodos images... ({count}/{total} files)")
    if not total:
        report(95, "indexing exodos images... (0/0 files)")
    result.unmatched = _log_lines(collector.unmatched)
    result.ambiguous = _log_lines(collector.ambiguous)
    collector.log_ignored()

    if not _replace_units(collector.rows, writer, result, is_cancelled):
        return result
    if result.errors == 0:
        if is_cancelled():
            result.aborted = True
            result.state = STATE_CANCELLED
        else:
            writer.cleanup(observed, lambda unit: unit in IMAGE_TYPES)
    if not result.aborted:
        report(100, f"exodos images complete ({total} files)")
    return result
