"""Emulation status of umsa.db sets (``sets.emulation_status``).

The column holds MAME's driver status for machines and the ``supported``
state for software list entries: 1 good, 2 imperfect, 3 preliminary.
"""

from __future__ import annotations

EMULATION_GOOD = 1
EMULATION_IMPERFECT = 2
EMULATION_PRELIMINARY = 3

EMULATION_STATUS_NAMES = {
    EMULATION_GOOD: 'good',
    EMULATION_IMPERFECT: 'imperfect',
    EMULATION_PRELIMINARY: 'preliminary',
}


def combined_status(set_status, system_status=None) -> int | None:
    """Return the worse of a set's status and the status of its system.

    Unknown values (``None``, old databases, values outside 1..3) are
    ignored; ``None`` when neither value is known.
    """

    known = [status for status in (set_status, system_status)
             if status in EMULATION_STATUS_NAMES]
    return max(known) if known else None


def status_name(status) -> str:
    """Return ``'good'``, ``'imperfect'`` or ``'preliminary'``, ``''`` when unknown."""
    return EMULATION_STATUS_NAMES.get(status, '')


def marker_names(set_status, system_status=None) -> tuple[str, str]:
    """Return the status names of the upper and lower half of the focus marker.

    Both halves differ only when the set's and the system's status are known
    and not equal: the set's name above, the system's below. Otherwise the
    upper name is the one of :func:`combined_status` and the lower one ``''``.
    """

    if (set_status in EMULATION_STATUS_NAMES and system_status in EMULATION_STATUS_NAMES
            and set_status != system_status):
        return status_name(set_status), status_name(system_status)
    return status_name(combined_status(set_status, system_status)), ''
