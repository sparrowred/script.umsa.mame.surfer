"""The whole library in one go, for a program that keeps it in memory.

Queries behind :meth:`umsa_core.gamelist_filter.Gamelist.all_software`,
``all_sets``, ``folders`` and ``passing_sets``. The connection needs ``sqlite3.Row`` rows; it is
never closed or committed.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import NamedTuple

from .emulation_status import combined_status, status_name
from .machine_type import machine_type_of_row
from .music_lists import MUSIC_LISTS

_CATEGORY_SEPARATOR = ' / '
_DECADE = re.compile(r'(19|20)\d')
_LEADING_NUMBER = re.compile(r'\d+')
# heading of the systems that are no software list but the type of a MAME set
_MAME_HEADING = 'MAME'

# Kinds of folders and the field of ``SetRow`` that holds ``Folder.value``.
FOLDER_KINDS = {'Systems': 'system', 'Genres': 'category', 'Machines': 'category',
                'Years': 'year', 'Players': 'players'}


class SetRow(NamedTuple):
    """One set.

    Attributes:
        name: Short name, ``title`` the full one.
        system: Its label in the ``systems`` of ``Gamelist.all_software``.
        driver: Source file of a MAME set, else ``''``.
        parent: Short name of the set it is a clone of, in the same list.
        status: ``good``, ``imperfect``, ``preliminary`` or ``''``; the worse
            one of the set and the system it runs on.
        found: Whether the ROM scan found it; ``True`` without a scan.
    """

    id: int
    software_id: int
    title: str
    name: str
    system: str
    list_name: str
    year: str
    publisher: str
    driver: str
    category: str
    players: str
    parent: str
    status: str
    found: bool


class Folder(NamedTuple):
    """Software that has something in common.

    Attributes:
        path: Heading and name, for example ``('Computer', 'C64')``; the name
            alone when it belongs to no heading or is one itself.
        value: What the sets of the folder hold in their field of ``FOLDER_KINDS``.
        software_ids: The members.
    """

    path: tuple[str, ...]
    value: str
    software_ids: frozenset[int]


class _Names:
    """The small tables of umsa.db by id: every row shares their texts."""

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        def table(sql) -> dict:
            return {row[0]: row[1] or '' for row in cursor.execute(sql)}

        self.years = table("SELECT id, name FROM year")
        self.companies = table("SELECT id, name FROM company")
        self.players = table("SELECT id, name FROM nplayers")
        self.categories = {row['id']: (row['name'], row['flag'])
                           for row in cursor.execute("SELECT id, name, flag FROM category")}
        self.lists = {row['id']: row for row in cursor.execute(
            "SELECT swl.id, swl.name, swl.system_abbr, "
            "system_set.classification_id AS category_id, parent_set.classification_id AS parent_category_id "
            "FROM swl LEFT JOIN sets AS system_set ON system_set.id = swl.system_id "
            "LEFT JOIN sets AS parent_set ON parent_set.id = system_set.cloneof_id")}
        self._types: dict = {}
        # the label of a MAME set names a type itself
        self._headings = {
            swl['system_abbr'] or swl['name']:
            self.machine_type(swl['category_id'], swl['parent_category_id'])
            for swl in self.lists.values() if swl['name'] != 'mame'}

    def machine_type(self, category_id, parent_category_id) -> str:
        """Return the label of the machine type of a set."""

        key = (category_id, parent_category_id)
        if key not in self._types:
            category, flag = self.categories.get(category_id, (None, None))
            parent, parent_flag = self.categories.get(parent_category_id, (None, None))
            self._types[key] = machine_type_of_row({
                'category': category, 'category_flag': flag,
                'parent_category': parent, 'parent_category_flag': parent_flag}).label
        return self._types[key]

    def system(self, row) -> str:
        """Return the system label of a set.

        ``row`` needs ``swllink_id``, ``classification_id`` and ``parent_category_id``.
        """

        swl = self.lists[row['swllink_id']]
        if swl['name'] == 'mame':
            return self.machine_type(row['classification_id'], row['parent_category_id'])
        return swl['system_abbr'] or swl['name']

    def system_path(self, label: str) -> tuple[str, ...]:
        """Return the type of machine and the ``label`` of a system."""

        return self._headings.get(label, _MAME_HEADING), label


def _without_tunes() -> tuple[str, list]:
    """Return the condition ``(sql, params)`` that leaves out the sets of the music lists.

    They count only for software that has no other set.
    """

    music = f"(SELECT id FROM swl WHERE name IN ({', '.join('?' * len(MUSIC_LISTS))}))"
    return (f"(sets.swllink_id NOT IN {music} OR sets.softwarelink_id NOT IN "
            f"(SELECT softwarelink_id FROM sets WHERE swllink_id NOT IN {music} "
            "AND softwarelink_id IS NOT NULL))", [*MUSIC_LISTS, *MUSIC_LISTS])


def _systems_by_software(cursor: sqlite3.Cursor) -> dict[int, tuple[str, ...]]:
    """Return the sorted labels of the systems of every software."""

    names = _Names(cursor)
    condition, params = _without_tunes()
    systems = defaultdict(set)
    for row in cursor.execute(
            "SELECT DISTINCT sets.softwarelink_id, sets.swllink_id, sets.classification_id, "
            "parent_set.classification_id AS parent_category_id "
            "FROM sets LEFT JOIN sets AS parent_set ON parent_set.id = sets.cloneof_id "
            f"WHERE {condition}", params):
        systems[row['softwarelink_id']].add(names.system(row))
    return {software_id: tuple(sorted(labels)) for software_id, labels in systems.items()}


def all_software(connection: sqlite3.Connection, condition: str, params: list) -> list[dict]:
    """Return the software that ``condition`` on ``software`` lets pass, by name."""

    cursor = connection.cursor()
    try:
        systems = _systems_by_software(cursor)
        # titles without a year or a company stay in the list
        cursor.execute(
            "SELECT software.id, software.name, year.name AS year, company.name AS company "
            "FROM software LEFT JOIN year ON year.id = software.year_id "
            "LEFT JOIN company ON company.id = software.developer_id "
            f"WHERE {condition} ORDER BY software.name, software.id", params)
        return [{'id': row['id'], 'name': row['name'] or '', 'year': row['year'] or '',
                 'company': row['company'] or '', 'systems': systems.get(row['id'], ())}
                for row in cursor]
    finally:
        cursor.close()


def all_sets(connection: sqlite3.Connection, conditions: list, params: list,
             found: str, tunes: bool) -> list[SetRow]:
    """Return the sets that all ``conditions`` on ``sets`` let pass, by title.

    Args:
        found: SQL expression of ``SetRow.found``.
        tunes: Whether the music lists count for software with other sets too.
    """

    conditions = ['sets.softwarelink_id IS NOT NULL', *conditions]
    if not tunes:
        condition, values = _without_tunes()
        conditions, params = [*conditions, condition], [*params, *values]
    cursor = connection.cursor()
    try:
        names = _Names(cursor)
        # an older umsa.db does not have the column
        has_status = any(row['name'] == 'emulation_status'
                         for row in cursor.execute('PRAGMA table_info("sets")'))
        status = 'sets.emulation_status' if has_status else 'NULL'
        statuses = {row[0]: row[1] for row in cursor.execute(
            f"SELECT swl.id, {status} FROM swl JOIN sets ON sets.id = swl.system_id "
            "WHERE swl.name <> 'mame'")}
        cursor.execute(
            "SELECT sets.id, sets.softwarelink_id, sets.name, sets.gamename, sets.swllink_id, "
            "sets.year_id, sets.publisher_id, sets.source, sets.classification_id, sets.nplayers_id, "
            f"{status} AS status, {found} AS found, parent_set.name AS parent, "
            "parent_set.classification_id AS parent_category_id "
            "FROM sets LEFT JOIN sets AS parent_set ON parent_set.id = sets.cloneof_id "
            f"WHERE {' AND '.join(conditions)} ORDER BY sets.gamename, sets.id", params)
        # many rows share the text of their driver
        drivers: dict = {}
        return [SetRow(
            row['id'], row['softwarelink_id'], row['gamename'] or '', row['name'],
            names.system(row), names.lists[row['swllink_id']]['name'],
            names.years.get(row['year_id'], ''), names.companies.get(row['publisher_id'], ''),
            drivers.setdefault(row['source'], row['source'] or ''),
            names.categories.get(row['classification_id'], ('',))[0],
            names.players.get(row['nplayers_id'], ''), row['parent'] or '',
            status_name(combined_status(row['status'], statuses.get(row['swllink_id']))),
            bool(row['found'])) for row in cursor]
    finally:
        cursor.close()


def passing_sets(connection: sqlite3.Connection, conditions: list, params: list) -> dict[int, int]:
    """Return the software id by set id for the sets that all ``conditions`` on ``sets`` let pass."""

    conditions = ['softwarelink_id IS NOT NULL', *conditions]
    cursor = connection.cursor()
    try:
        cursor.execute(
            f"SELECT id, softwarelink_id FROM sets WHERE {' AND '.join(conditions)}", params)
        return {row[0]: row[1] for row in cursor}
    finally:
        cursor.close()


def folders(connection: sqlite3.Connection, software: list[dict]) -> dict[str, list[Folder]]:
    """Return the folders of the rows ``software`` of :func:`all_software` per kind."""

    members: dict = {kind: defaultdict(set) for kind in FOLDER_KINDS}
    for row in software:
        for label in row['systems']:
            members['Systems'][label].add(row['id'])
    listed = {row['id'] for row in software}
    condition, params = _without_tunes()
    cursor = connection.cursor()
    try:
        names = _Names(cursor)
        for software_id, category_id, year_id, players_id in cursor.execute(
                "SELECT DISTINCT softwarelink_id, classification_id, year_id, nplayers_id "
                f"FROM sets WHERE {condition}", params):
            if software_id not in listed:
                continue
            category, is_machine = names.categories.get(category_id, ('', 0))
            members['Machines' if is_machine else 'Genres'][category].add(software_id)
            members['Years'][names.years.get(year_id)].add(software_id)
            members['Players'][names.players.get(players_id)].add(software_id)
    finally:
        cursor.close()
    paths = {'Systems': names.system_path, 'Genres': _category_path, 'Machines': _category_path,
             'Years': _year_path, 'Players': lambda name: (name,)}
    return {kind: sorted((Folder(paths[kind](name), name, frozenset(ids))
                          for name, ids in found.items() if name), key=_folder_order)
            for kind, found in members.items()}


def _category_path(name: str) -> tuple[str, ...]:
    return tuple(name.split(_CATEGORY_SEPARATOR, 1))


def _year_path(name: str) -> tuple[str, ...]:
    """Return ``('1980s', '1985?')``; a year without a decade stands alone."""

    return (f'{name[:3]}0s', name) if _DECADE.match(name) else (name,)


def _folder_order(folder: Folder) -> list[tuple]:
    """Sort key: by name, numbers at its start by value (``2P`` before ``10P``)."""

    numbers = (_LEADING_NUMBER.match(part) for part in folder.path)
    return [(int(number.group()) if number else float('inf'), part.casefold())
            for number, part in zip(numbers, folder.path)]
