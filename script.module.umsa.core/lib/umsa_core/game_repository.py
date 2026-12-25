"""Read-only queries over the game tables of umsa.db that need no filter state.

Public methods return plain dicts, tuples or scalars; the few methods that
return ``sqlite3.Row`` say so and are used inside Core only (command line,
software details).
"""

from __future__ import annotations

import sqlite3

from .dat_parser import split_text_lines
from .default_filter import filter_entry_names
from .game_labels import split_gamename
from .sqlite import require_row_connection

# Ids per ``IN (...)`` statement, below the 999-variable limit of older SQLite.
_IN_BLOCK = 500

# Display columns of ``sets``; softwarelist sets take them from their system.
_DISPLAY_COLUMNS = ("display_type", "display_rotation", "display_aspect")

# Columns and joins read by ``machine_type.machine_type_of_row``; the query names the
# tables ``sets`` and ``category`` and appends the joins to its FROM clause.
MACHINE_TYPE_COLUMNS = (
    "category.name AS category, category.flag AS category_flag, "
    "parent_category.name AS parent_category, parent_category.flag AS parent_category_flag"
)
PARENT_CATEGORY_JOINS = (
    "LEFT JOIN sets AS parent_set ON parent_set.id = sets.cloneof_id "
    "LEFT JOIN category AS parent_category ON parent_category.id = parent_set.classification_id "
)

# Shared by the series list and its count, so both always agree.
_SERIES_FROM_WHERE = (
    "FROM series_seq "
    "JOIN software ON software.id = series_seq.software_id "
    "LEFT JOIN year ON year.id = software.year_id "
    "LEFT JOIN company ON company.id = software.developer_id "
    "WHERE series_seq.series_id = ? "
    "AND software.id IN (SELECT softwarelink_id FROM sets)"
)


def _dict_or_none(row):
    """Return ``row`` as a plain dict, or ``None`` when the row is missing."""
    return None if row is None else dict(row)


# Columns of :func:`_set_info_from_row`; callers append ``AND <condition>``.
_SET_INFO_QUERY = (
    "SELECT v.id, v.gamename, y.name, co.name, s.id, swl.name, swl.description "
    "FROM software s, sets v, swl, year y, company co "
    "WHERE s.id = v.softwarelink_id AND v.swllink_id = swl.id "
    "AND y.id = v.year_id AND co.id = v.publisher_id"
)


def _set_info_from_row(row) -> dict:
    """Build the set info dict from a row of :data:`_SET_INFO_QUERY`."""
    return {
        'software_id'   : row[4],
        'set_id'        : row[0],
        'name'          : row[1],
        'year'          : row[2],
        'company'       : row[3],
        'swl'           : row[5],
        'swl_description': row[6],
        'label'         : f"{row[2]} - {row[1]}, {row[3]}",
    }


class GameRepository:
    """Read-only game-table queries on a caller-owned connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap a umsa.db connection.

        Raises:
            ValueError: If the connection does not use ``sqlite3.Row``
                (:func:`umsa_core.sqlite.require_row_connection`).
        """
        require_row_connection(connection, "GameRepository")
        self._conn = connection
        self._set_columns: set | None = None

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def _set_column(self, table_alias: str, column: str) -> str:
        """Return ``<alias>.<column>`` of ``sets``, or ``NULL`` on a umsa.db without the column."""
        if self._set_columns is None:
            self._set_columns = {
                row[1] for row in self._conn.execute('PRAGMA table_info("sets")')}
        return f"{table_alias}.{column}" if column in self._set_columns else "NULL"

    def _machine_display_columns(self) -> str:
        """Return the select list of the display columns of the machine of a set.

        That is the set itself in the list ``mame``, else the system of its
        list. Needs the tables ``sets``, ``swl`` and ``system_set``.
        """
        return ", ".join(
            f"CASE WHEN swl.name = 'mame' THEN {self._set_column('sets', column)} "
            f"ELSE {self._set_column('system_set', column)} END as {column}"
            for column in _DISPLAY_COLUMNS)

    @staticmethod
    def _as_dicts(rows) -> list:
        """Return the given rows as plain dicts."""
        return [dict(row) for row in rows]

    def _fetch_dicts(self, sql: str, params: tuple = ()) -> list:
        """Execute a read and return its rows as plain dicts."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(sql, params)
            return self._as_dicts(cursor.fetchall())
        finally:
            cursor.close()

    def get_company(self) -> list:
        """Return the companies (clones excluded) as ``{'id', 'name'}``, ordered by name."""
        return self._fetch_dicts(
            "SELECT name as id, name FROM company "
            "WHERE cloneof_id IS NULL ORDER BY name"
        )

    def get_swl(self) -> list:
        return self._fetch_dicts(
            "SELECT name as id, description as name FROM swl ORDER BY name"
        )

    def get_source(self) -> list:
        return self._fetch_dicts("SELECT DISTINCT source FROM sets ORDER BY source")

    def get_year(self) -> list:
        return self._fetch_dicts("SELECT name as id, name FROM year ORDER BY name")

    def get_players(self) -> list:
        return self._fetch_dicts(
            "SELECT name as id, name FROM nplayers ORDER BY name"
        )

    def get_categories(self) -> list:
        return self._fetch_dicts("SELECT name as id, name FROM category ORDER BY name")

    def get_set_name(self, set_id) -> str | None:
        """Return the set name for a set id, or ``None`` for a falsy id.

        Raises:
            TypeError: If a truthy id matches no set.
        """
        if not set_id:
            return None
        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT name FROM sets WHERE id = ?", (set_id,))
            return cursor.fetchone()[0]
        finally:
            cursor.close()

    def get_set_source(self, set_id) -> str | None:
        """Return the driver source file of a set, or ``None`` if unknown or empty."""
        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT source FROM sets WHERE id = ?", (set_id,))
            row = cursor.fetchone()
            return (row[0] or None) if row else None
        finally:
            cursor.close()

    def get_driver_parents(self, source) -> list:
        """Return the parent machines of a MAME driver source, ordered by name.

        Sets of the ``mame`` list with ``sets.source = source`` that are no
        clone, as dicts with ``id``, ``software_id`` and ``gamename``.
        """
        return self._fetch_dicts(
            "SELECT sets.id AS id, sets.softwarelink_id AS software_id, "
            "sets.gamename AS gamename FROM sets "
            "JOIN swl ON swl.id = sets.swllink_id "
            "WHERE swl.name = 'mame' AND sets.source = ? AND sets.cloneof_id IS NULL "
            "ORDER BY sets.gamename COLLATE NOCASE",
            (source,),
        )

    def get_machine_name(self, machine_id) -> tuple | None:
        """Return the ``(name, gamename)`` tuple of a set id, ``None`` when no set has it.

        ``None`` also for ``machine_id`` ``None``: some software lists have
        no system (``swl.system_id IS NULL``).
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT name, gamename FROM sets WHERE id = ?", (machine_id,)
            )
            machine = cursor.fetchone()
            return (machine[0], machine[1]) if machine else None
        finally:
            cursor.close()

    def get_set_info_by_id(self, set_id) -> dict | None:
        """Return the info dict of a set, or ``None`` if it does not exist.

        Keys: ``software_id``, ``set_id``, ``name``, ``year``, ``company``,
        ``label``.
        """
        if not set_id:
            return None
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"{_SET_INFO_QUERY} AND v.id = ?",
                (set_id,)
            )
            db_fetch = cursor.fetchone()
            if db_fetch is None:
                return None
            return _set_info_from_row(db_fetch)
        finally:
            cursor.close()

    def get_set_infos_by_ids(self, set_ids) -> dict:
        """Return ``{set id: info dict}`` for every existing set of ``set_ids``.

        The dicts are those of :meth:`get_set_info_by_id`; unknown and falsy
        ids are missing. The ids are queried in blocks below SQLite's
        variable limit.
        """
        ids = [set_id for set_id in set_ids if set_id]
        result = {}
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"{_SET_INFO_QUERY} AND v.id IN ({placeholders})",
                    block,
                )
                for db_fetch in cursor.fetchall():
                    result[db_fetch[0]] = _set_info_from_row(db_fetch)
            return result
        finally:
            cursor.close()

    def get_existing_set_ids(self, set_ids) -> set:
        """Return the requested ids that still exist in ``umsa.db``."""

        ids = list(set_ids)
        existing: set[int] = set()
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"SELECT id FROM sets WHERE id IN ({placeholders})", block
                )
                existing.update(row[0] for row in cursor.fetchall())
            return existing
        finally:
            cursor.close()

    def get_existing_software_ids(self, software_ids) -> set:
        """Return the requested software ids that have a set in ``umsa.db``."""

        ids = list(software_ids)
        existing: set[int] = set()
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    "SELECT DISTINCT softwarelink_id FROM sets "
                    f"WHERE softwarelink_id IN ({placeholders})", block
                )
                existing.update(row[0] for row in cursor.fetchall())
            return existing
        finally:
            cursor.close()

    def get_set_ids_for_software(self, software_id) -> list:
        """Return all set ids belonging to a software id, in row order."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT id FROM sets WHERE softwarelink_id = ?",
                (software_id,),
            )
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_overview_counts(self) -> dict:
        """Return the total software and set counts in ``umsa.db``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT (SELECT COUNT(*) FROM software) AS software, "
                "(SELECT COUNT(*) FROM sets) AS sets"
            )
            row = cursor.fetchone()
            return {"software": row["software"], "sets": row["sets"]}
        finally:
            cursor.close()

    def count_source(self, source) -> int:
        """Count the distinct software shipped by one source file."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT COUNT(DISTINCT software.id) FROM sets "
                "JOIN software ON software.id = sets.softwarelink_id "
                "WHERE sets.source = ?",
                (source,),
            )
            return cursor.fetchone()[0]
        finally:
            cursor.close()

    def count_machines_for_swl(self, swl_name) -> int:
        """Count the distinct machines linked to one software list."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT COUNT(DISTINCT sets.id) FROM swl_status "
                "JOIN sets ON sets.id = swl_status.system_id "
                "JOIN swl ON swl.id = swl_status.swl_id "
                "WHERE swl.name = ?",
                (swl_name,),
            )
            return cursor.fetchone()[0]
        finally:
            cursor.close()

    def search_single(self, my_search, exact=False):
        """Return the first software with a set name starting with ``my_search``.

        With ``exact`` the set name must equal ``my_search``. Both compare
        ASCII letters case-insensitively (``LIKE``). Of several matching sets
        the first of the arcade list ``mame`` wins (the DAT names MAME
        machines), then one named exactly ``my_search``, then a parent, then
        the first software by name: the clone ``Donkey Kong (Spanish bootleg
        of Crazy Kong)`` must not turn ``Donkey Kong`` into ``Crazy Kong``.
        The dict has ``id``, ``name``, ``year`` and ``company``; ``None`` if
        none.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT software.id, software.name, "
                "year.name as year, company.name as company "
                "FROM software "
                "JOIN year ON software.year_id = year.id "
                "JOIN company ON software.developer_id = company.id "
                "JOIN sets ON software.id = sets.softwarelink_id "
                "JOIN swl ON swl.id = sets.swllink_id "
                "WHERE sets.gamename LIKE ? "
                "ORDER BY swl.name = 'mame' DESC, sets.gamename LIKE ? DESC, "
                "sets.cloneof_id IS NULL DESC, software.name LIMIT 1",
                # a trailing space only marks the end of a word
                (my_search if exact else my_search + "%", my_search.rstrip()),
            )
            row = cursor.fetchone()
            return None if row is None else dict(row)
        finally:
            cursor.close()

    def get_series(self, software_id):
        """Return the entries of the first series the software belongs to.

        ``None`` when the software has no series. See
        :meth:`get_series_entries`.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT series_id "
                "FROM series_seq WHERE software_id = ?", (software_id,)
            )
            series_ids = cursor.fetchall()
        finally:
            cursor.close()
        if not series_ids:
            return None
        return self.get_series_entries(series_ids[0]['series_id'])

    def get_series_entries(self, series_id):
        """Return the software entries (``id``, ``name``, ``year``, ``company``) of a series.

        Ordered by ``seqno``, then year; ``[]`` for an unknown series id. Only
        software that has a set is listed (the others cannot be opened); a
        software without a year or company row stays, with ``None`` there.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT software.id, software.name, year.name AS year, "
                "company.name AS company " + _SERIES_FROM_WHERE +
                " ORDER BY series_seq.seqno, year.name",
                (series_id,),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def find_series(self) -> list:
        """Return ``id`` and ``name`` of every series, ordered by name."""
        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT id, name FROM series ORDER BY name")
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_swl_sets_for_software(self, software_id, swl_name) -> list:
        """Return ``id``, ``name``, ``source`` and ``cloneof_id`` of a software's sets in one list.

        Only the sets of the software list ``swl_name``; parents first, then
        by name.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT sets.id, sets.name, sets.source, sets.cloneof_id "
                "FROM sets JOIN swl ON swl.id = sets.swllink_id "
                "WHERE sets.softwarelink_id = ? AND swl.name = ? "
                "ORDER BY sets.cloneof_id IS NOT NULL, sets.name",
                (software_id, swl_name))
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def filter_entry_names(self) -> dict:
        """Return every filter entry by category (:func:`umsa_core.default_filter.filter_entry_names`)."""
        return filter_entry_names(self._conn)

    def has_software(self) -> bool:
        """Return whether umsa.db holds any software with a set.

        False for a database without rows (a broken download) or of an older
        schema without the table ``company``; the GUI then fetches umsa.db
        again.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'company'")
            if cursor.fetchone() is None:
                return False
            cursor.execute(
                "SELECT 1 FROM sets JOIN software "
                "ON software.id = sets.softwarelink_id LIMIT 1")
            return cursor.fetchone() is not None
        finally:
            cursor.close()

    def check_series(self, software_id) -> int | None:
        """Return the number of entries in the software's first series, or ``None``.

        The count equals ``len(get_series_entries(...))`` of that series.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT series_id "
                "FROM series_seq WHERE software_id = ?", (software_id,)
            )
            series_exists = cursor.fetchone()
            if series_exists:
                cursor.execute(
                    "SELECT COUNT(*) " + _SERIES_FROM_WHERE,
                    (series_exists['series_id'],),
                )
                return cursor.fetchone()[0]
            return None
        finally:
            cursor.close()

    def check_compilation(self, software_id) -> int:
        """Return how a software id connects to a compilation.

        2 = Software is on a compilation (a ``compilations.compilation_id``
        row), 1 = Software is a compilation (a ``compilations.software_id``
        row), 0 = no connection found.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT software.id FROM software "
                "JOIN compilations ON compilations.software_id = software.id "
                "WHERE software.id = ?", (software_id,))
            if cursor.fetchone():
                return 1

            cursor.execute(
                "SELECT software.id FROM software "
                "JOIN compilations ON compilations.compilation_id = software.id "
                "WHERE software.id = ?", (software_id,))
            if cursor.fetchone():
                return 2

            return 0
        finally:
            cursor.close()

    def get_all_dbentries(self, cat):
        """Return ``{'id', 'name', 'count'}`` per entry of a filter category.

        ``count`` is the number of distinct software; ``None`` for an unknown
        category.
        """
        if cat == "Softwarelists":
            select_placeholders = (
                'description', 'swl', 'swllink', '', 'description'
            )
        elif cat == "Game Categories":
            select_placeholders = (
                'name', 'category', 'classification',
                'AND t.flag = 0', 'name'
            )
        elif cat == "Machine Categories":
            select_placeholders = (
                'name', 'category', 'classification',
                'AND t.flag = 1', 'name'
            )
        elif cat == "Years":
            select_placeholders = (
                'name', 'year', 'year', '', 'name'
            )
        elif cat == "Players":
            select_placeholders = (
                'name', 'nplayers', 'nplayers', '', 'name'
            )
        else:
            return None

        label_column = select_placeholders[0]
        select_statement = "SELECT t.id, t.{}, count(distinct s.id) \
                            FROM {} t, software s, sets v \
                            WHERE t.id = v.{}_id and s.id = v.softwarelink_id {} \
                            GROUP BY t.id ORDER BY t.{}".format(*select_placeholders)
        cursor = self._conn.cursor()
        try:
            cursor.execute(select_statement)
            return [
                {'id': row['id'], 'name': row[label_column], 'count': row[2]}
                for row in cursor.fetchall()
            ]
        finally:
            cursor.close()

    def get_machines(self, swl_name, machine=None):
        """Return ``(machines, pos)`` for a software list.

        Each machine is a dict with ``id``, ``name``, ``label2``, ``setname``,
        ``detail``, ``fullname``, ``status``, ``filter``, ``year``, ``source``
        (driver file), ``company``, ``category`` and ``display_type`` (``''``
        when unknown). ``pos`` is the index whose set name equals
        ``machine``, else 0.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT DISTINCT "
                "   s.id, s.name, s.gamename, s.source, "
                "   y.name as year, co.name as company, ss.status, ss.filtr, "
                "   c.name as category, s.display_type "
                "FROM "
                "   sets s JOIN swl_status ss ON s.id = ss.system_id "
                "   JOIN swl sw ON sw.id = ss.swl_id "
                "   JOIN year y ON y.id = s.year_id "
                "   JOIN company co ON co.id = s.publisher_id "
                "   LEFT JOIN category c ON c.id = s.classification_id "
                "WHERE "
                "   sw.name = ? "
                "ORDER BY "
                "   ss.status DESC, y.name, s.name",
                (swl_name,)
            )

            machines = []
            pos = 0
            for count, db_result in enumerate(cursor.fetchall()):
                machines.append(
                    {
                        'id'       : db_result['id'],
                        'name'     : db_result['gamename'],
                        'label2'   : db_result['gamename'],
                        'setname'  : db_result['name'],
                        'detail'   : split_gamename(db_result['gamename'])[1],
                        'fullname' : db_result['gamename'],
                        'status'   : db_result['status'],
                        'filter'   : db_result['filtr'],
                        'year'     : db_result['year'],
                        'source'   : db_result['source'],
                        'company'  : db_result['company'],
                        'category' : db_result['category'] or '',
                        'display_type': db_result['display_type'] or '',
                    }
                )
                if machine == db_result['name']:
                    pos = count

            return machines, pos
        finally:
            cursor.close()

    def get_software_for_sets(self, set_ids) -> dict:
        """Return ``{set id: {'id', 'name', 'year', 'company'}}`` of each set's software.

        Set ids without software are missing. The ids are queried in blocks
        below SQLite's variable limit.
        """
        ids = list(set_ids)
        result = {}
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    "SELECT sets.id AS set_id, software.id, software.name, "
                    "       year.name AS year, company.name AS company "
                    "FROM software "
                    "   JOIN year ON software.year_id = year.id "
                    "   JOIN company ON software.developer_id = company.id "
                    "   JOIN sets ON software.id = sets.softwarelink_id "
                    f"WHERE sets.id IN ({placeholders})",
                    block,
                )
                for row in cursor.fetchall():
                    result[row["set_id"]] = {
                        'id': row["id"],
                        'name': row["name"],
                        'year': row["year"],
                        'company': row["company"],
                    }
            return result
        finally:
            cursor.close()

    def get_info_by_set_and_swl(self, setname, swlname) -> dict:
        """Return the info dict of a set name inside a software list.

        Same keys as :meth:`get_set_info_by_id`.

        Raises:
            TypeError: If the combination matches no row.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"{_SET_INFO_QUERY} AND v.name = ? AND swl.name = ?",
                (setname, swlname)
            )
            db_fetch = cursor.fetchone()

            return _set_info_from_row(db_fetch)
        finally:
            cursor.close()

    def find_sets(self, set_name, swl_name=None) -> list:
        """Return the info dicts of every set with this name, the arcade set first.

        Same keys as :meth:`get_set_info_by_id`; the others follow by software
        list. ``swl_name`` limits the search to one list, where a name is unique.
        """
        condition, params = "AND v.name = ?", [set_name]
        if swl_name is not None:
            condition += " AND swl.name = ?"
            params.append(swl_name)
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"{_SET_INFO_QUERY} {condition} ORDER BY swl.name <> 'mame', swl.name", params)
            return [_set_info_from_row(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_set_names(self, prefix, swl_name, limit) -> list:
        """Return ``(name, gamename)`` of the sets of a list whose name starts with ``prefix``.

        Ordered by name, at most ``limit``. When there are more, the last name
        of all ends the list: so what the returned names have in common at their
        start is common to all of them.
        """
        query = ("SELECT sets.name, sets.gamename FROM sets JOIN swl ON swl.id = sets.swllink_id "
                 "WHERE swl.name = ? AND sets.name >= ? AND sets.name < ? ORDER BY sets.name")
        params = (swl_name, prefix, f"{prefix}\U0010ffff")
        cursor = self._conn.cursor()
        try:
            rows = cursor.execute(f"{query} LIMIT ?", (*params, limit + 1)).fetchall()
            if len(rows) > limit:
                last = cursor.execute(f"{query} DESC LIMIT 1", params).fetchone()
                rows = [*rows[:limit - 1], last]
            return [tuple(row) for row in rows]
        finally:
            cursor.close()

    def get_sets_for_software(self, software_id):
        """Return every set of a software with its joined display columns.

        Returns ``sqlite3.Row`` (Core only), ordered by year, clone parent and
        gamename. ``emulation_status`` is the set's own status,
        ``system_emulation_status`` the one of the software list's system
        (``swl.system_id``); both ``None`` on a umsa.db without the column.
        ``display_type``, ``display_rotation`` and ``display_aspect`` are
        those of the machine: the set itself in ``mame``, else the system
        (``None`` without one). ``parent_category`` and
        ``parent_category_flag`` are ``None`` without a parent.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT "
                "   sets.id, sets.name, sets.gamename, sets.source, "
                "   year.name as year, company.name as company, swl.name as swl, swl.system_abbr, swl.system_id, "
                "   swl.description as swl_description, "
                f"   {self._machine_display_columns()}, "
                f"   {MACHINE_TYPE_COLUMNS}, "
                "   nplayers.name as nplayers, sets.cloneof_id, "
                f"   {self._set_column('sets', 'emulation_status')} as emulation_status, "
                f"   {self._set_column('system_set', 'emulation_status')} as system_emulation_status "
                "FROM sets "
                "JOIN year ON sets.year_id = year.id "
                "JOIN company ON sets.publisher_id = company.id "
                "JOIN swl ON sets.swllink_id = swl.id "
                "JOIN category ON sets.classification_id = category.id "
                "JOIN nplayers ON sets.nplayers_id = nplayers.id "
                "LEFT JOIN sets AS system_set ON system_set.id = swl.system_id "
                f"{PARENT_CATEGORY_JOINS}"
                "WHERE "
                "   sets.softwarelink_id = ? "
                "ORDER BY "
                "   year.name, sets.cloneof_id, sets.gamename",
                (software_id,)
            )
            return cursor.fetchall()
        finally:
            cursor.close()

    def get_display_info(self, machine_id) -> dict:
        """Return ``display_type``, ``display_rotation`` and ``display_aspect`` of a machine.

        An unknown id or ``None`` (a list without a system) gives the values
        of a 4:3 screen. ``display_aspect`` is ``None`` on a umsa.db without
        the column.
        """
        columns = ", ".join(
            f"{self._set_column('sets', column)} as {column}" for column in _DISPLAY_COLUMNS)
        cursor = self._conn.cursor()
        try:
            cursor.execute(f"SELECT {columns} FROM sets WHERE id = ?", (machine_id,))
            return _dict_or_none(cursor.fetchone()) or {
                'display_type': '', 'display_rotation': 0, 'display_aspect': ''}
        finally:
            cursor.close()

    def get_swl_info(self, name) -> dict | None:
        """Return ``name``, ``system_abbr`` and ``description`` of a software list, or ``None``."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT name, system_abbr, description FROM swl WHERE name = ?",
                (name,)
            )
            return _dict_or_none(cursor.fetchone())
        finally:
            cursor.close()

    def get_software_name(self, software_id) -> str:
        """Return the name of a software id.

        Raises:
            TypeError: If the id matches no software.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT name FROM software WHERE id = ?", (software_id,)
            )
            return cursor.fetchone()[0]
        finally:
            cursor.close()

    def get_software_ids_for_name(self, name) -> list:
        """Return every software id carrying the exact name, in row order."""
        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT id FROM software WHERE name = ?", (name,))
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    # --- reads feeding the command line --------

    def get_swl_options(self, swl_name):
        """Return the ``options`` row of a software list, or ``None`` if unknown.

        Returns ``sqlite3.Row`` (Core only); a ``NULL`` value stays ``None``
        inside the row.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT options FROM swl WHERE name = ?", (swl_name,))
            return cursor.fetchone()
        finally:
            cursor.close()


def _find_recommended_game(games, name):
    """Return ``(hit, shortened)`` for a recommended game; ``hit`` is ``None`` if none.

    mameinfo.dat writes a qualifier the set name lacks or spells otherwise
    (``Super Mario Brothers (Pinball)`` for ``Super Mario Brothers (pinball,
    set 1)``, ``FamicomBox (Donkey Kong)`` for the multi-game ``FamicomBox``).
    Without a hit for the whole name the search tries the open qualifier,
    then the name before it as a whole word of the set name (a plain prefix
    would find ``Volleyball`` for ``Volley``); ``shortened`` tells such a hit.
    """

    found = games.search_single(name)
    if found is not None:
        return found, False
    base, separator, qualifier = name.rpartition(' (')
    if not (separator and base and name.endswith(')')):
        return None, False
    found = (games.search_single(f"{base} ({qualifier[:-1]}")
             or games.search_single(base, exact=True)
             or games.search_single(f"{base} "))
    return found, found is not None


def parse_recommended_games(rec_text, games):
    """Parse the 'Rec' DAT field into popup entries; return ``(rec_list, pos)``.

    Separator entries (names starting with ``-``) are
    ``{'name', 'id': 0, 'year', 'company'}``; found games are
    ``{'id', 'name', 'year', 'company'}``, under the software name, or under the
    DAT name when only a shortened name found them (see
    :func:`_find_recommended_game`). Games not found are
    ``{'name', 'id': 0, 'year': '', 'company': '', 'missing': True}``.
    ``pos`` is the first game; ``0`` without a game.
    """

    rec_list = []
    for rec_gamename in split_text_lines(rec_text):
        if rec_gamename == '':
            continue
        if rec_gamename[0] == '-':
            rec_list.append({'name': rec_gamename, 'id': 0, 'year': '', 'company': ''})
            continue
        found, shortened = _find_recommended_game(games, rec_gamename)
        if found is None:
            rec_list.append({'name': rec_gamename, 'id': 0, 'year': '', 'company': '',
                             'missing': True})
            continue
        rec_list.append({'id': found['id'],
                         'name': rec_gamename if shortened else found['name'],
                         'year': found['year'], 'company': found['company']})
    games_at = [index for index, entry in enumerate(rec_list) if not entry['name'].startswith('-')]
    return rec_list, games_at[0] if games_at else 0
