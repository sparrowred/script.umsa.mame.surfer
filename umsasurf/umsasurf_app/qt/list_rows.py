"""The two long lists of the window: what a folder, a text and a column leave of them. Without Qt."""

from __future__ import annotations


class ListRows:
    """A whole list in memory and the part of it that is shown.

    A folder is a ``folder_tree.Node``, ``None`` stands for the whole list.

    Attributes:
        shown: The rows in the order of the screen.
    """

    HEADERS: tuple[str, ...] = ()

    def __init__(self, rows: list) -> None:
        self._all = [(row, self._search_text(row)) for row in rows]
        self._folder = None
        self._in_folder = self._all
        # what folder and text leave, in the order of the list or of the search
        self._matching = rows
        self.shown = rows

    def __len__(self) -> int:
        return len(self._all)

    def limit(self, folder) -> None:
        """Keep only the rows of ``folder``; :meth:`contain` shows them."""

        if folder is self._folder:
            return
        self._folder = folder
        if folder is None:
            self._in_folder = self._all
        else:
            belongs = self._members(folder)
            self._in_folder = [entry for entry in self._all if belongs(entry[0])]

    def contain(self, text: str) -> None:
        """Show the rows of the folder that contain every word of ``text``, in the order of the list."""

        words = text.casefold().split()
        self._matching = [row for row, name in self._in_folder if all(word in name for word in words)]
        self.shown = self._matching

    def sort(self, column: int, descending: bool) -> None:
        """Order by a column number; one that does not exist restores the order of the list."""

        if 0 <= column < len(self.HEADERS):
            self.shown = sorted(
                self._matching, key=lambda row: self.cell(row, column).casefold(), reverse=descending)
        else:
            self.shown = self._matching

    def index(self, row_id: int | None) -> int | None:
        """Return the shown position of the row ``row_id``, ``None`` when it is not shown."""

        return next((position for position, row in enumerate(self.shown)
                     if self._row_id(row) == row_id), None)

    def cell(self, row, column: int) -> str:
        """Return the text of a column."""
        raise NotImplementedError

    def is_missing(self, _row) -> bool:
        """Return whether the ROM scan did not find it."""
        return False

    def _row_id(self, row) -> int:
        raise NotImplementedError

    def _search_text(self, row) -> str:
        """Return what :meth:`contain` searches, in lower case."""
        raise NotImplementedError

    def _members(self, folder):
        """Return the function that tells whether a row belongs to ``folder``."""
        raise NotImplementedError


class SoftwareRows(ListRows):
    """The rows of ``Gamelist.all_software``."""

    HEADERS = ('Title', 'Systems', 'Year', 'Company')

    def __init__(self, rows: list) -> None:
        super().__init__(rows)
        self._by_id = {row['id']: row for row in rows}
        # the set a search result was found by
        self._set_ids: dict = {}

    def contain(self, text: str) -> None:
        self._set_ids = {}
        super().contain(text)

    def add_found(self, found) -> None:
        """Put the result of the search (``library.search.Found``) before the titles that contain the text.

        Similar names (``found.fuzzy``) stand alone.
        """

        self._set_ids = {row['id']: row['set_id'] for row in found.rows}
        in_folder = {row['id'] for row, _name in self._in_folder}
        rows = [self._by_id[row['id']] for row in found.rows if row['id'] in in_folder]
        others = [] if found.fuzzy else [
            row for row in self._matching if row['id'] not in self._set_ids]
        self._matching = rows + others
        self.shown = self._matching

    def set_id(self, software_id: int) -> int | None:
        """Return the set the search found ``software_id`` by, ``None`` for the usual one."""

        return self._set_ids.get(software_id)

    def systems(self) -> dict[int, tuple[str, ...]]:
        """Return the systems of every software, whatever is shown."""

        return {software_id: row['systems'] for software_id, row in self._by_id.items()}

    def cell(self, row, column: int) -> str:
        return (row['name'], ', '.join(row['systems']), row['year'], row['company'])[column]

    def _row_id(self, row) -> int:
        return row['id']

    def _search_text(self, row) -> str:
        return row['name'].casefold()

    def _members(self, folder):
        software_ids = folder.software_ids()
        return lambda row: row['id'] in software_ids


class SetRows(ListRows):
    """The rows of ``Gamelist.all_sets``."""

    HEADERS = ('Title', 'System', 'Also on', 'Set', 'List', 'Year', 'Publisher', 'Driver',
               'Parent', 'Emulation')
    # ``None`` is the column "Also on"
    _FIELDS = ('title', 'system', None, 'name', 'list_name', 'year', 'publisher', 'driver',
               'parent', 'status')

    def __init__(self, rows: list, systems: dict[int, tuple[str, ...]]) -> None:
        """Take the sets and the systems of every software (``SoftwareRows.systems``)."""

        self._systems = systems
        super().__init__(rows)

    def cell(self, row, column: int) -> str:
        field = self._FIELDS[column]
        if field is None:
            return ', '.join(
                system for system in self._systems.get(row.software_id, ()) if system != row.system)
        return getattr(row, field)

    def is_missing(self, row) -> bool:
        return not row.found

    def _row_id(self, row) -> int:
        return row.id

    def _search_text(self, row) -> str:
        return f'{row.title}\n{row.name}'.casefold()

    def _members(self, folder):
        field, values = folder.field, folder.values()
        return lambda row: getattr(row, field) in values
