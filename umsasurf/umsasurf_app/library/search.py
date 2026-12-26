"""The search of the frontend."""

from __future__ import annotations

from dataclasses import dataclass

# a search while typing starts with this many letters: one finds up to a quarter of all games
LIVE_LETTERS = 2


@dataclass(frozen=True)
class Found:
    """What a search found.

    Attributes:
        rows: The best games, best first.
        count: Number of all games found.
        fuzzy: Nothing matches, these are similar names.
        hidden: Number of games that the filter hides, only counted without a visible one.
    """

    rows: list
    count: int = 0
    fuzzy: bool = False
    hidden: int = 0


def search_games(gamelist, text: str) -> Found:
    """Search ``text`` in the games of the filter that ``gamelist`` (``Gamelist``) has defined."""

    found = gamelist.search(text)
    if found.rows:
        return Found(found.rows, found.count, found.fuzzy)
    if not any(gamelist.filter_lists.values()):
        return Found([])
    gamelist.set_filter_enabled(False)
    try:
        hidden = gamelist.search(text)
    finally:
        gamelist.set_filter_enabled(True)
    return Found([], hidden=0 if hidden.fuzzy else hidden.count)
