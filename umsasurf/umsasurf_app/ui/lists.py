"""A list with a selected line."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .rows import SELECTED, Row

_STEPS = {'up': -1, 'down': 1}


@dataclass(frozen=True)
class Item:
    """A line of a :class:`ListView`; one without a ``value`` cannot be selected (a heading)."""

    row: Row
    value: Any = None


class ListView:
    """Lines, the selected one and the part that is shown."""

    def __init__(self) -> None:
        self._items: list = []
        self._position = -1
        self._top = 0
        self._height = 1

    @property
    def value(self) -> Any:
        """The value of the selected line, ``None`` without one."""

        return self._items[self._position].value if self._position >= 0 else None

    @property
    def at_top(self) -> bool:
        """Whether no line above the selected one can be selected."""

        return self._next(-1) == self._position

    def fill(self, items, value=None) -> None:
        """Show ``items`` and select ``value``, else the first line that can be selected.

        With ``value`` in ``items`` the same part of the list stays in the window.
        """

        self._items = list(items)
        choices = [index for index, item in enumerate(self._items) if item.value is not None]
        wanted = [index for index in choices if value is not None
                  and self._items[index].value == value]
        self._position = (wanted or choices or [-1])[0]
        if not wanted:
            self._top = 0

    def key(self, name: str) -> bool:
        """Move with the key ``name``; return whether it is one of the list."""

        if name in _STEPS:
            self._position = self._next(_STEPS[name])
        elif name in ('pageup', 'pagedown'):
            step = 1 if name == 'pagedown' else -1
            for _line in range(max(self._height - 1, 1)):
                self._position = self._next(step)
        elif name in ('home', 'end'):
            step = 1 if name == 'end' else -1
            while (position := self._next(step)) != self._position:
                self._position = position
        elif name in ('left', 'right'):
            self._next_section(1 if name == 'right' else -1)
        else:
            return False
        return True

    def rows(self, height: int) -> list[Row]:
        """Return at most ``height`` lines, the selected one among them."""

        self._height = height
        if self._position >= 0:
            # with the heading above the first line
            first = 0 if self.at_top else self._position
            if first < self._top:
                self._top = first
            self._top = max(self._top, self._position - height + 1)
        self._top = max(0, min(self._top, len(self._items) - height))
        return [replace(item.row, style=SELECTED) if index == self._position else item.row
                for index, item in enumerate(self._items[self._top:self._top + height], self._top)]

    def _next(self, step: int, start: int | None = None) -> int:
        """Return the next line that can be selected, the selected one at the end of the list."""

        position = (self._position if start is None else start) + step
        while 0 <= position < len(self._items):
            if self._items[position].value is not None:
                return position
            position += step
        return self._position

    def _next_section(self, step: int) -> None:
        """Go to the first line behind the next heading, or behind the previous one."""

        headings = [index for index, item in enumerate(self._items) if item.value is None]
        firsts = sorted({self._next(1, heading) for heading in headings})
        found = ([first for first in firsts if first > self._position] if step > 0
                 else [first for first in firsts if first < self._position][::-1])
        if found:
            self._position = found[0]
