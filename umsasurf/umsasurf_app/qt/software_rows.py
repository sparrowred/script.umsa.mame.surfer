"""The software list of the window: what a text and a column leave of it. Without Qt."""

from __future__ import annotations

COLUMNS = ('name', 'systems', 'year', 'company')


class SoftwareRows:
    """The whole list in memory and the part that is shown.

    Attributes:
        shown: The rows of ``Gamelist.all_software`` in the order of the screen.
    """

    def __init__(self, rows: list) -> None:
        self._all = [(row, row['name'].casefold()) for row in rows]
        self._by_id = {row['id']: row for row in rows}
        # what the text leaves, in the order of the list or of the search
        self._matching = rows
        # the set a search result was found by
        self._set_ids: dict = {}
        self.shown = rows

    def __len__(self) -> int:
        return len(self._all)

    def contain(self, text: str) -> None:
        """Show the titles that contain every word of ``text``, by name."""

        self._set_ids = {}
        words = text.casefold().split()
        self._matching = [row for row, name in self._all if all(word in name for word in words)]
        self.shown = self._matching

    def add_found(self, found) -> None:
        """Put the result of the search (``library.search.Found``) before the titles that contain the text.

        Similar names (``found.fuzzy``) stand alone.
        """

        rows = [self._by_id[row['id']] for row in found.rows if row['id'] in self._by_id]
        self._set_ids = {row['id']: row['set_id'] for row in found.rows}
        others = [] if found.fuzzy else [
            row for row in self._matching if row['id'] not in self._set_ids]
        self._matching = rows + others
        self.shown = self._matching

    def set_id(self, software_id: int) -> int | None:
        """Return the set the search found ``software_id`` by, ``None`` for the usual one."""

        return self._set_ids.get(software_id)

    def sort(self, column: int, descending: bool) -> None:
        """Order by a column number of ``COLUMNS``; another number restores the order of the list."""

        if not 0 <= column < len(COLUMNS):
            self.shown = self._matching
            return
        name = COLUMNS[column]
        if name == 'systems':
            self.shown = sorted(self._matching, key=lambda row: row['systems'], reverse=descending)
        else:
            self.shown = sorted(
                self._matching, key=lambda row: row[name].casefold(), reverse=descending)

    def index(self, software_id: int | None) -> int | None:
        """Return the shown position of ``software_id``, ``None`` when it is not shown."""

        return next((position for position, row in enumerate(self.shown)
                     if row['id'] == software_id), None)
