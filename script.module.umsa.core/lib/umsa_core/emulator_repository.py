"""Repository for the emulator configuration in status.db (``emu``, ``emu_conn``, ``emu_default``).

Owns the table schema. Writes use :func:`umsa_core.sqlite.write_savepoint`.
``save_emulator`` and ``delete_emulator`` commit in two steps, so a failure in
the second step leaves the first one applied.
"""

from __future__ import annotations

import sqlite3

from .launch.emulator_choice import SCOPE_SET, SCOPE_SOURCE, SCOPE_SWL
from .logging import log
from .sqlite import require_row_connection, write_savepoint


def create_emulator_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``emu`` and ``emu_conn`` tables if they do not exist."""

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS emu(
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            name      VARCHAR(100) NOT NULL,
            exe       VARCHAR(100) NOT NULL,
            dir       VARCHAR(200) NOT NULL,
            zip       INT NOT NULL,
            mode      INT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS emu_conn(
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            emu_id    INT NOT NULL,
            swl       VARCHAR(50),
            source    VARCHAR(100)
        )
        """
    )


def create_emulator_default_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``emu_default`` table if it does not exist."""

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS emu_default(
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            scope    VARCHAR(10) NOT NULL,
            swl      VARCHAR(50) NOT NULL DEFAULT '',
            set_name VARCHAR(100) NOT NULL DEFAULT '',
            source   VARCHAR(100) NOT NULL DEFAULT '',
            builtin  VARCHAR(20),
            emu_id   INT,
            game_client VARCHAR(100) NOT NULL DEFAULT '',
            UNIQUE(scope, swl, set_name, source)
        )
        """
    )


class EmulatorRepository:
    """Emulator-configuration operations on a caller-owned connection.

    Never opens or closes the connection; rows are returned as plain dicts.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap a ``status.db`` connection.

        Raises:
            ValueError: If the connection does not use ``sqlite3.Row``
                (:func:`umsa_core.sqlite.require_row_connection`).
        """

        require_row_connection(connection, "EmulatorRepository")
        self._conn = connection

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def get_emulators(self, source=None, swl_name=None) -> list[dict]:
        """Return the emulators of a source or software list, ordered by name.

        A truthy ``source`` wins over ``swl_name``; with neither, every
        emulator is returned. The filtered queries add the connection id as
        ``emu_conn_id``.
        """

        cursor = self._conn.cursor()
        try:
            if source:
                cursor.execute(
                    "SELECT emu.id, emu.name, emu.exe, emu.dir, emu.zip, emu.mode, \
                            emu_conn.id as emu_conn_id \
                     FROM emu JOIN emu_conn ON emu.id = emu_conn.emu_id \
                     WHERE emu_conn.source = ? ORDER BY emu.name", (source,))
            elif swl_name:
                cursor.execute(
                    "SELECT emu.id, emu.name, emu.exe, emu.dir, emu.zip, emu.mode, \
                            emu_conn.id as emu_conn_id \
                     FROM emu JOIN emu_conn ON emu.id = emu_conn.emu_id \
                     WHERE emu_conn.swl = ? ORDER BY emu.name", (swl_name,))
            else:
                cursor.execute(
                    "SELECT id, name, exe, dir, zip, mode FROM emu ORDER BY name")
            rows = cursor.fetchall()
        finally:
            cursor.close()
        return [dict(row) for row in rows] if rows else []

    def get_connections(self) -> list[dict]:
        """Return configured emulator links to software lists and sources."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT emu_conn.id AS connection_id, emu.id AS emu_id, "
                "emu.name AS emulator_name, emu_conn.swl, emu_conn.source "
                "FROM emu_conn JOIN emu ON emu.id = emu_conn.emu_id "
                "ORDER BY emu.name, emu_conn.swl, emu_conn.source"
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_default_mappings(self) -> list[dict]:
        """Return all configured default-emulator mappings."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT scope, swl, set_name, source, builtin, emu_id, game_client "
                "FROM emu_default ORDER BY scope, swl, source, set_name"
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_emulator_connections(self, emu_id) -> list[dict]:
        """Return the links of one emulator to software lists and sources."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT id, swl, source FROM emu_conn WHERE emu_id = ? "
                "ORDER BY swl, source", (emu_id,))
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_emulator_defaults(self, emu_id) -> list[dict]:
        """Return the default mappings that point to one emulator."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT id, scope, swl, set_name, source FROM emu_default "
                "WHERE emu_id = ? ORDER BY scope, swl, source, set_name", (emu_id,))
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_emulator(self, emu_id=None, emu_conn_id=None) -> dict | None:
        """Return one emulator by ``emu_id`` or ``emu_conn_id``, or ``None``.

        A truthy ``emu_id`` wins; with neither, no query runs.
        """

        cursor = self._conn.cursor()
        try:
            if emu_id:
                cursor.execute(
                    "SELECT id, name, exe, dir, zip, mode FROM emu WHERE id = ?",
                    (emu_id,))
            elif emu_conn_id:
                cursor.execute(
                    "SELECT id, name, exe, dir, zip, mode FROM emu WHERE id = \
                     (SELECT emu_id FROM emu_conn WHERE id = ?)", (emu_conn_id,))
            else:
                return None
            row = cursor.fetchone()
        finally:
            cursor.close()
        return dict(row) if row is not None else None

    def save_emulator(self, emu_info, reconfigure, source=None, swl_name=None) -> int:
        """Insert or update an emulator and, unless ``reconfigure``, connect it.

        The ``emu`` row is committed first; the connection is created
        afterwards by :meth:`connect_emulator` in its own unit, so a failing
        connection insert leaves the saved emulator in place. An update takes
        the id from ``emu_info['id']``. Returns the id of the emulator.
        """

        if "id" in emu_info:
            emu_id = emu_info["id"]
            with write_savepoint(self._conn, "umsa_emu_write") as cursor:
                cursor.execute(
                    "UPDATE emu SET name = ?, exe = ?, dir = ?, zip = ?, mode = ? "
                    "WHERE id = ?",
                    (emu_info["name"], emu_info["exe"], emu_info["dir"],
                     emu_info["zip"], emu_info["mode"], emu_id))
        else:
            with write_savepoint(self._conn, "umsa_emu_write") as cursor:
                cursor.execute(
                    "INSERT INTO emu (name, exe, dir, zip, mode) VALUES (?, ?, ?, ?, ?)",
                    (emu_info["name"], emu_info["exe"], emu_info["dir"],
                     emu_info["zip"], emu_info["mode"]))
                # Read it now, before a later write can change lastrowid.
                emu_id = cursor.lastrowid

        if not reconfigure:
            self.connect_emulator(emu_id, source=source, swl_name=swl_name)
        return emu_id

    def connect_emulator(self, emu_id, source=None, swl_name=None) -> None:
        """Connect an emulator to a source or software list.

        A truthy ``source`` wins over ``swl_name``; with neither, nothing is
        inserted and a debug message is logged. An existing connection stays
        the only one.
        """

        if source:
            column, value = "source", source
        elif swl_name:
            column, value = "swl", swl_name
        else:
            log("UMSA database: connect_emulator error", level='debug')
            return

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute(
                f"INSERT INTO emu_conn (emu_id, {column}) SELECT ?, ? WHERE NOT EXISTS "
                f"(SELECT 1 FROM emu_conn WHERE emu_id = ? AND {column} = ?)",
                (emu_id, value, emu_id, value))

    def delete_emulator_connection(self, emu_conn_id):
        """Delete one emulator connection to a software list or source.

        The read and the delete run in one unit. Returns the emulator id only
        when the deleted connection was its last one, otherwise ``None``.
        """

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute(
                "SELECT emu_id FROM emu_conn WHERE emu_id IN "
                "(SELECT emu_id FROM emu_conn WHERE id = ?)", (emu_conn_id,))
            connected_emus = cursor.fetchall()
            cursor.execute("DELETE FROM emu_conn WHERE id = ?", (emu_conn_id,))
        return connected_emus[0][0] if len(connected_emus) == 1 else None

    def get_default_emulators(self, swl_name, set_name, source) -> dict:
        """Return the default emulators that match a set, keyed by scope.

        The result maps a scope (``set``, ``swl``, ``source``) to
        ``{'builtin': ..., 'emu_id': ..., 'game_client': ...}``; scopes
        without a row are missing. Empty names match nothing.
        """

        clauses = []
        params: list = []
        if swl_name and set_name:
            clauses.append("(scope = ? AND swl = ? AND set_name = ?)")
            params += [SCOPE_SET, swl_name, set_name]
        if swl_name:
            clauses.append("(scope = ? AND swl = ?)")
            params += [SCOPE_SWL, swl_name]
        if source:
            clauses.append("(scope = ? AND source = ?)")
            params += [SCOPE_SOURCE, source]
        if not clauses:
            return {}

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT scope, builtin, emu_id, game_client FROM emu_default "
                "WHERE " + " OR ".join(clauses), params)
            rows = cursor.fetchall()
        finally:
            cursor.close()
        return {row["scope"]: {"builtin": row["builtin"], "emu_id": row["emu_id"],
                               "game_client": row["game_client"]}
                for row in rows}

    def set_default_emulator(self, scope, *, swl='', set_name='', source='',
                             builtin=None, emu_id=None, game_client='') -> None:
        """Store or replace the default emulator of one scope key.

        Exactly one of ``builtin`` and ``emu_id`` is given. ``game_client`` is
        the Kodi game add-on id of a RetroPlayer default.

        Raises:
            ValueError: If the scope is unknown or not exactly one of
                ``builtin`` and ``emu_id`` is given.
        """

        if scope not in (SCOPE_SET, SCOPE_SWL, SCOPE_SOURCE):
            raise ValueError(f"unknown default emulator scope: {scope!r}")
        if (builtin is None) == (emu_id is None):
            raise ValueError("exactly one of builtin and emu_id is required")

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            # REPLACE instead of an upsert: the unique key decides the whole
            # row, and ON CONFLICT ... DO UPDATE needs SQLite 3.24.
            cursor.execute(
                "INSERT OR REPLACE INTO emu_default "
                "(scope, swl, set_name, source, builtin, emu_id, game_client) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (scope, swl, set_name, source, builtin, emu_id, game_client))

    def clear_default_emulator(self, scope, *, swl='', set_name='', source='') -> bool:
        """Delete the default emulator of one scope key; return whether there was one."""

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute(
                "DELETE FROM emu_default "
                "WHERE scope = ? AND swl = ? AND set_name = ? AND source = ?",
                (scope, swl, set_name, source))
            return cursor.rowcount > 0

    def delete_default_emulator(self, default_id) -> None:
        """Delete one default-emulator mapping."""

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute("DELETE FROM emu_default WHERE id = ?", (default_id,))

    def delete_emulator(self, emu_id) -> None:
        """Delete an emulator and all of its connections and defaults.

        The connection and default rows are deleted and committed first, the
        emulator row in a second unit, so a failed emulator delete leaves them
        removed.
        """

        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute("DELETE FROM emu_conn WHERE emu_id = ?", (emu_id,))
            cursor.execute("DELETE FROM emu_default WHERE emu_id = ?", (emu_id,))
        with write_savepoint(self._conn, "umsa_emu_write") as cursor:
            cursor.execute("DELETE FROM emu WHERE id = ?", (emu_id,))
