"""Stored MARP replay lists: JSON format and paging.

The list of a set lives as JSON text in ``status.db`` (``sets.marp``), the
replays of a MAME version range in ``status_meta`` (``VERSIONS_CACHE_KEY``);
the GUI reads and writes them only through these helpers.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

PAGE_SIZE = 50

# status_meta key and lifetime of the replays of a MAME version range
VERSIONS_CACHE_KEY = 'marp_versions_cache'
VERSIONS_CACHE_SECONDS = 7 * 24 * 3600


@dataclass
class MarpList:
    """The replays stored for a set.

    Attributes:
        replays: Result rows of ``support.marp_search``.
        more: Whether the last page was full, so another page may exist.
        valid: ``False`` when the stored text could not be read.
    """

    replays: list[dict] = field(default_factory=list)
    more: bool = False
    valid: bool = True


def parse_stored(text) -> MarpList:
    """Return the list stored as ``text``.

    Reads the format ``{"replays": [...], "more": bool}`` and the older one,
    a bare JSON list (``more`` is then false). ``None`` gives an empty list;
    invalid JSON or any other shape give an empty list with ``valid`` false.
    """

    if not text:
        return MarpList()
    try:
        data = json.loads(text)
    except ValueError:
        return MarpList(valid=False)
    if isinstance(data, list):
        return MarpList(replays=data)
    if isinstance(data, dict) and isinstance(data.get('replays'), list):
        return MarpList(replays=data['replays'], more=bool(data.get('more')))
    return MarpList(valid=False)


def dump_stored(marp_list: MarpList) -> str:
    """Return the JSON text of ``marp_list`` for ``status.db``."""

    return json.dumps({'replays': marp_list.replays, 'more': marp_list.more})


def next_window(marp_list: MarpList) -> tuple[int, int]:
    """Return the ``(first_rank, last_rank)`` of the page after the stored replays."""

    stored = len(marp_list.replays)
    return stored + 1, stored + PAGE_SIZE


def append_page(marp_list: MarpList, hits: list[dict]) -> MarpList:
    """Return ``marp_list`` plus the ``hits`` of a fetched page.

    Hits whose ``download`` is already stored are dropped. ``more`` is true
    when the page was full.
    """

    known = {replay.get('download') for replay in marp_list.replays}
    fresh = [hit for hit in hits if hit.get('download') not in known]
    return MarpList(replays=marp_list.replays + fresh, more=len(hits) == PAGE_SIZE)


def parse_versions_cache(text, versions, now, max_age=VERSIONS_CACHE_SECONDS):
    """Return the stored replays of the version range ``versions``, or ``None``.

    ``versions`` is ``(first, last)``, ``now`` the Unix time. ``None`` when
    nothing is stored, the text cannot be read, it holds another range or no
    replay, or it is older than ``max_age`` seconds (or from the future).
    """

    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    replays = data.get('replays')
    fetched = data.get('fetched')
    if (data.get('versions') != list(versions) or not isinstance(replays, list)
            or not replays or not isinstance(fetched, (int, float))
            or not 0 <= now - fetched <= max_age):
        return None
    return replays


def dump_versions_cache(versions, fetched, replays) -> str:
    """Return the JSON text of the ``replays`` of ``versions`` fetched at Unix time ``fetched``."""

    return json.dumps({'versions': list(versions), 'fetched': fetched, 'replays': replays})
