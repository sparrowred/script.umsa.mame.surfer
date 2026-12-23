"""Tell merged, split and non-merged ROM sets apart by looking into a few zips.

Only the file lists of the sampled zips are read; nothing is unpacked.
"""

from __future__ import annotations

from collections import Counter
from typing import Callable, Sequence

from ..launch.rom_cache import archive_members

KIND_MERGED = 'merged'
KIND_SPLIT = 'split'
KIND_NONMERGED = 'non-merged'
KIND_UNKNOWN = 'unknown'

SAMPLES = 5


def zip_crcs(path) -> set:
    """Return the CRC32 of every file in the zip ``path``; empty when it cannot be read."""

    return {info.CRC for info in archive_members(path)}


def _spread(items: Sequence) -> list:
    """Return up to ``SAMPLES`` items, evenly spread over ``items``."""

    count = min(SAMPLES, len(items))
    return [items[index * len(items) // count] for index in range(count)]


def _own_zip_kind(clone_zip, parent_zip):
    """Return the kind a clone with a zip of its own speaks for, ``None`` when a zip is unreadable."""

    clone, parent = zip_crcs(clone_zip), zip_crcs(parent_zip)
    if not clone or not parent:
        return None
    return KIND_NONMERGED if clone & parent else KIND_SPLIT


def detect_kind(with_zip: Sequence[tuple], without_zip: Sequence[str],
                in_parent: Callable[[str], bool]) -> str:
    """Return the kind of the ROM sets of one folder; the majority of the samples decides.

    The larger group of clones is sampled first, the other one only when no
    sample of it says anything (a split folder that lacks most clones).

    Args:
        with_zip: ``(clone zip, parent zip)`` of the clones that have a zip.
        without_zip: Clones with files of their own and without a zip, whose
            parent has one.
        in_parent: ``in_parent(clone)`` tells whether the zip of the parent
            holds the clone's own files.
    """

    def own_zips():
        kinds = (_own_zip_kind(*pair) for pair in _spread(with_zip))
        return Counter(kind for kind in kinds if kind)

    def parent_zips():
        return Counter(KIND_MERGED for clone in _spread(without_zip) if in_parent(clone))

    groups = [own_zips, parent_zips]
    if len(without_zip) > len(with_zip):
        groups.reverse()
    votes = groups[0]() or groups[1]()
    if not votes:
        return KIND_UNKNOWN
    # A clone may share no file with its parent, so of a tie only "shares files" is a proof.
    return max(votes, key=lambda kind: (votes[kind], kind == KIND_NONMERGED))
