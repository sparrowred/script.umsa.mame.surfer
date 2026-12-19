"""Ranking of the sets of a software and the choice of the preselected set.

Region and quality come from the set detail (group texts and versions, see
:func:`umsa_core.game_labels.split_gamename`), so both are heuristics on whole
words. Sets inside a machine are ordered by :func:`set_rank`, the machines by
:func:`machine_order_key`, and :func:`default_position` picks the set that opens when nothing was played.
"""

from __future__ import annotations

import re

# Option value -> (whole-word tokens of the set detail, fallback option).
REGIONS = {
    "USA": (("usa", "us", "america", "ntsc-u"), "World"),
    "Europe": (("europe", "euro", "eur", "pal"), "World"),
    "Japan": (("japan", "jpn", "jp", "ntsc-j"), None),
    "World": (("world",), None),
    "UK": (("uk", "gb"), "Europe"),
    "Germany": (("germany", "ger", "deu", "german"), "Europe"),
    "France": (("france", "fra", "french"), "Europe"),
    "Spain": (("spain", "spa"), "Europe"),
    "Italy": (("italy", "ita"), "Europe"),
    "Netherlands": (("netherlands", "ned", "dutch"), "Europe"),
    "Sweden": (("sweden", "swe", "scandinavia"), "Europe"),
    "Australia": (("australia", "aus"), "Europe"),
    "Brazil": (("brazil", "bra"), "World"),
    "Korea": (("korea", "kor"), None),
    "China": (("china", "chn"), None),
}

# Sets with one of these words are not a clean release and rank last.
QUALITY_TOKENS = frozenset((
    "prototype", "proto", "beta", "demo", "sample", "pirate", "hack",
    "hacked", "bootleg", "alt", "overdump", "overdumped", "cracked", "crack",
    "ripped", "trained",
))

UNKNOWN_YEAR = "????"

_SPLIT = re.compile(r"[,/()\s;:]+")


def detail_tokens(detail) -> frozenset:
    """Return the lower-case words of a set detail text (``None`` gives none).

    Matching whole words keeps ``us`` from hitting ``bonus``.
    """

    words = (word.strip(".") for word in _SPLIT.split((detail or "").lower()))
    return frozenset(word for word in words if word)


def preference_order(prefs) -> list:
    """Return the token sets of the preferred regions, best first.

    The explicit ``prefs`` come first, then their fallback regions (Germany
    falls back to Europe, Europe to World), each region once. Unknown names
    are ignored.
    """

    names = []
    for pref in prefs:
        if pref in REGIONS and pref not in names:
            names.append(pref)
    for pref in list(names):
        fallback = REGIONS[pref][1]
        while fallback and fallback not in names:
            names.append(fallback)
            fallback = REGIONS[fallback][1]
    return [frozenset(REGIONS[name][0]) for name in names]


def region_rank(tokens, order) -> int:
    """Return the index of the first preferred region in ``tokens``, else ``len(order)``."""

    for index, region_tokens in enumerate(order):
        if tokens & region_tokens:
            return index
    return len(order)


def is_clean(detail) -> bool:
    """Return ``True`` unless ``detail`` marks a prototype, pirate, hack, bad dump ..."""

    text = (detail or "").lower()
    return not (detail_tokens(text) & QUALITY_TOKENS) and "bad dump" not in text


def set_rank(set_info, order) -> tuple:
    """Return the sort key of a set: clean, region, parent, year, name.

    ``set_info`` is a set dict of ``get_all_for_software`` (``detail``,
    ``clone``, ``year``, ``gamename``); ``order`` comes from
    :func:`preference_order`.
    """

    return (
        0 if is_clean(set_info["detail"]) else 1,
        region_rank(detail_tokens(set_info["detail"]), order),
        1 if set_info["clone"] else 0,
        str(set_info["year"] or UNKNOWN_YEAR),
        set_info["gamename"] or "",
    )


def release_year(setlist) -> str:
    """Return the earliest year of the clean sets with a known year.

    Without such a set the earliest year of all sets counts; a set without a
    year counts as ``????``.
    """

    years = [(str(item["year"] or UNKNOWN_YEAR), is_clean(item["detail"]))
             for item in setlist]
    known = [year for year, clean in years if clean and "?" not in year]
    if known:
        return min(known)
    return min((year for year, _clean in years), default=UNKNOWN_YEAR)


def machine_order_key(rank, software_year, setlist, system_year, insertion) -> tuple:
    """Return the sort key of a machine of ``get_all_for_software``.

    ``rank`` is 0 for the requested software (it stays first), else the
    position of another software of the same name, ordered by its
    ``software_year``. Within a software the machine whose first release is
    older comes first; equal years are decided by the year of the system
    itself, then by ``insertion``.
    """

    return (rank != 0, software_year if rank else "", rank,
            release_year(setlist), system_year, insertion)


def default_position(machines, order, skip_swls) -> tuple:
    """Return ``(machine index, set index)`` of the set to open first.

    ``machines`` are the ordered setlists, each sorted by :func:`set_rank`.
    The first machine with a set in a preferred region wins, else the first
    machine; machines of the software lists in ``skip_swls`` (music) only
    count when every machine is one.
    """

    candidates = [index for index, setlist in enumerate(machines)
                  if setlist and setlist[0]["swl_name"] not in skip_swls]
    for index in candidates:
        if any(region_rank(detail_tokens(item["detail"]), order) < len(order)
               for item in machines[index]):
            return index, 0
    if candidates:
        return candidates[0], 0
    return 0, 0
