"""The two long lists of all games: what filter, folder, text and order leave of them."""

from __future__ import annotations

from umsa_core.game_labels import make_time_nice

from .personal import NEVER, Personal, PlayTime

_PLAY_HEADERS = ('Played', 'Play time', 'Last played')
# the orders by name with their columns in the two lists
ORDERS = {'title': ('Title',), 'year': ('Year',), 'company': ('Company', 'Publisher'),
          'played': ('Played',), 'time': ('Play time',), 'last': ('Last played',)}
PLAY_ORDERS = ('played', 'time', 'last')


class ListRows:
    """A whole list in memory and the part of it that is shown.

    A folder is a ``folder_tree.Node`` or ``SetFolder``, ``None`` stands for the whole list.

    Attributes:
        shown: The rows in the order of the screen.
        personal: Favourites and play times of the rows.
    """

    HEADERS: tuple[str, ...] = ()

    def __init__(self, rows: list) -> None:
        self._all = [(row, self._search_text(row)) for row in rows]
        self._passing: dict[int, int] | None = None
        self._folder = None
        self._in_folder = self._all
        # what filter, folder and text leave, in the order of the list or of the search
        self._matching = rows
        self.shown = rows
        self.personal = Personal()

    def __len__(self) -> int:
        return len(self._all)

    def limit(self, passing: dict[int, int] | None, folder) -> None:
        """Keep only the rows of a filter and a folder; :meth:`contain` shows them.

        Args:
            passing: ``Gamelist.passing_sets`` of the filter, ``None`` without one.
        """

        if passing is self._passing and folder is self._folder:
            return
        self._passing, self._folder = passing, folder
        self._in_folder = self._all
        if passing is not None:
            ids = self._passing_ids(passing)
            self._in_folder = [entry for entry in self._in_folder if self._row_id(entry[0]) in ids]
        if folder is not None:
            key, members = self._members(folder)
            self._in_folder = [entry for entry in self._in_folder if key(entry[0]) in members]
            if folder.ordered:
                places = {member: place for place, member in enumerate(members)}
                self._in_folder.sort(key=lambda entry: places[key(entry[0])])

    def contain(self, text: str) -> None:
        """Show the remaining rows that contain every word of ``text``, in the order of the list."""

        words = text.casefold().split()
        self._matching = [row for row, name in self._in_folder if all(word in name for word in words)]
        self._show(self._matching)

    def sort(self, column: int, descending: bool) -> None:
        """Order by a column number; one that does not exist restores the order of the list."""

        rows = self._matching
        if 0 <= column < len(self.HEADERS):
            rows = sorted(rows, key=lambda row: self._sort_key(row, column), reverse=descending)
        self._show(rows)

    def order_column(self, name: str) -> int:
        """Return the number of the column that the order ``name`` of :data:`ORDERS` uses."""

        return next(number for number, header in enumerate(self.HEADERS) if header in ORDERS[name])

    def order(self, name: str) -> None:
        """Order by a name of :data:`ORDERS`, what was played most or last comes first."""

        ordered = self._folder is not None and self._folder.ordered
        # that is the order of the list already
        column = -1 if name == 'title' and not ordered else self.order_column(name)
        self.sort(column, descending=name in PLAY_ORDERS)

    def index(self, row_id: int | None) -> int | None:
        """Return the shown position of the row ``row_id``, ``None`` when it is not shown."""

        return next((position for position, row in enumerate(self.shown)
                     if self._row_id(row) == row_id), None)

    def ids(self, row) -> tuple[int, int | None]:
        """Return software and set id, ``None`` for the usual set."""
        raise NotImplementedError

    def cell(self, row, column: int) -> str:
        """Return the text of a column."""

        first = len(self.HEADERS) - len(_PLAY_HEADERS)
        if column < first:
            return self._field(row, column)
        time = self._play_time(row)
        if time is NEVER:
            return ''
        return (str(time.count), make_time_nice(time.seconds), time.last)[column - first]

    def is_missing(self, _row) -> bool:
        """Return whether the ROM scan did not find it."""
        return False

    def is_indented(self, _row) -> bool:
        """Return whether it stands below its parent."""
        return False

    def is_favourite(self, row) -> bool:
        raise NotImplementedError

    def _show(self, rows: list) -> None:
        self.shown = rows

    def _sort_key(self, row, column: int):
        first = len(self.HEADERS) - len(_PLAY_HEADERS)
        if column < first:
            return self._field(row, column).casefold()
        time = self._play_time(row)
        return (time.count, time.seconds, time.last)[column - first]

    def _field(self, row, column: int) -> str:
        """Return the text of a column that comes from the list itself."""
        raise NotImplementedError

    def _play_time(self, row) -> PlayTime:
        raise NotImplementedError

    def _row_id(self, row) -> int:
        raise NotImplementedError

    def _search_text(self, row) -> str:
        """Return what :meth:`contain` searches, in lower case."""
        raise NotImplementedError

    def _passing_ids(self, passing: dict[int, int]):
        """Return the ids of the rows that ``passing`` leaves."""
        raise NotImplementedError

    def _members(self, folder) -> tuple:
        """Return a function for the key of a row, and the keys that belong to ``folder``."""
        raise NotImplementedError


class SoftwareRows(ListRows):
    """The rows of ``Gamelist.all_software``."""

    HEADERS = ('Title', 'Systems', 'Year', 'Company', *_PLAY_HEADERS)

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
        self._show(self._matching)

    def set_id(self, software_id: int) -> int | None:
        """Return the set the search found ``software_id`` by, ``None`` for the usual one."""

        return self._set_ids.get(software_id)

    def systems(self) -> dict[int, tuple[str, ...]]:
        """Return the systems of every software, whatever is shown."""

        return {software_id: row['systems'] for software_id, row in self._by_id.items()}

    def ids(self, row) -> tuple[int, int | None]:
        return row['id'], None

    def is_favourite(self, row) -> bool:
        return row['id'] in self.personal.favourite_software

    def _field(self, row, column: int) -> str:
        return (row['name'], ', '.join(row['systems']), row['year'], row['company'])[column]

    def _play_time(self, row) -> PlayTime:
        return self.personal.software_times.get(row['id'], NEVER)

    def _row_id(self, row) -> int:
        return row['id']

    def _search_text(self, row) -> str:
        return row['name'].casefold()

    def _passing_ids(self, passing: dict[int, int]):
        return frozenset(passing.values())

    def _members(self, folder) -> tuple:
        return self._row_id, folder.software_ids()


class SetRows(ListRows):
    """The rows of ``Gamelist.all_sets``.

    Attributes:
        clones_below: Whether clones stand below their parent, else every set
            has its own place. Counts from the next change of the rows on.
    """

    HEADERS = ('Title', 'System', 'Also on', 'Set', 'List', 'Year', 'Publisher', 'Driver',
               'Parent', 'Emulation', *_PLAY_HEADERS)
    # ``None`` is the column "Also on"
    _FIELDS = ('title', 'system', None, 'name', 'list_name', 'year', 'publisher', 'driver',
               'parent', 'status')

    def __init__(self, rows: list, systems: dict[int, tuple[str, ...]]) -> None:
        """Take the sets and the systems of every software (``SoftwareRows.systems``)."""

        self._systems = systems
        self.clones_below = True
        ids = {(row.list_name, row.name): row.id for row in rows if not row.parent}
        self._parents = {row.id: ids.get((row.list_name, row.parent)) for row in rows if row.parent}
        self._indented: frozenset[int] = frozenset()
        super().__init__(rows)

    def ids(self, row) -> tuple[int, int | None]:
        return row.software_id, row.id

    def is_missing(self, row) -> bool:
        return not row.found

    def is_indented(self, row) -> bool:
        return row.id in self._indented

    def is_favourite(self, row) -> bool:
        return row.id in self.personal.favourites

    def _show(self, rows: list) -> None:
        """Put the clones below their parent; one whose parent is not there keeps its place."""

        self._indented = frozenset()
        # a folder with an order of its own has no place for the clones
        if self.clones_below and not (self._folder is not None and self._folder.ordered):
            shown = {row.id for row in rows}
            clones: dict[int, list] = {}
            for row in rows:
                parent = self._parents.get(row.id)
                if parent in shown:
                    clones.setdefault(parent, []).append(row)
            if clones:
                self._indented = frozenset(row.id for found in clones.values() for row in found)
                rows = [one for row in rows if row.id not in self._indented
                        for one in (row, *clones.get(row.id, ()))]
        self.shown = rows

    def _field(self, row, column: int) -> str:
        field = self._FIELDS[column]
        if field is None:
            return ', '.join(
                system for system in self._systems.get(row.software_id, ()) if system != row.system)
        return getattr(row, field)

    def _play_time(self, row) -> PlayTime:
        return self.personal.set_times.get(row.id, NEVER)

    def _row_id(self, row) -> int:
        return row.id

    def _search_text(self, row) -> str:
        return f'{row.title}\n{row.name}'.casefold()

    def _passing_ids(self, passing: dict[int, int]):
        return passing

    def _members(self, folder) -> tuple:
        field = folder.field
        return lambda row: getattr(row, field), folder.values()
