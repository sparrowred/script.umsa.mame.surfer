"""Shared base of the eXoDOS artwork phases: result, unit writer and root cleanup.

Thin wrappers over :mod:`umsa_core.scan.units` that fix the eXoDOS source and
log prefix.
"""

from __future__ import annotations

from ..scan import units as scan_units
from ..scan.units import PhaseResult, split_unit

SOURCE = "exodos"
_LABEL = "UMSA exodos artwork"

__all__ = ["SOURCE", "PhaseResult", "UnitWriter", "delete_other_roots", "split_unit"]


class UnitWriter(scan_units.UnitWriter):
    """Replace the scan units of one eXoDOS phase and record their errors.

    Args:
        art_repo: The :class:`~umsa_core.artwork_repository.ArtworkRepository`.
        root_key: Root key of the eXoDOS folder.
        result: The phase result that counts units, rows and errors.
    """

    def __init__(self, art_repo, root_key, result):
        super().__init__(art_repo, root_key, result, source=SOURCE, label=_LABEL)


def delete_other_roots(art_repo, root_key, summary) -> None:
    """Delete the rows of eXoDOS folders other than ``root_key``."""

    scan_units.delete_other_roots(art_repo, SOURCE, root_key, summary, _LABEL)
