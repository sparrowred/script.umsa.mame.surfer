"""Repository for play status, further media and favourites in status.db.

Owns the table schema. Writes use :func:`umsa_core.sqlite.write_savepoint`;
reads return ``sqlite3.Row``. Formatting lives in
:mod:`umsa_core.software_details`.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable

from .sqlite import require_row_connection, write_savepoint

# Sort columns of the play status list.
PLAY_STATUS_ORDERS = ('time_played', 'last_played', 'play_count')
PLAY_STATUS_DEFAULT = 'time_played'

# Ids per ``IN (...)`` statement, below the 999-variable limit of older SQLite.
_IN_BLOCK = 500


def create_status_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``sets`` table if it does not exist.

    Schema changes go through :mod:`umsa_core.status_migrations`.
    """

    cursor.execute(
        # last_played = YYYY-MM-DD HH:MM
        # time_played = seconds
        """
        CREATE TABLE IF NOT EXISTS sets(
            id             INT PRIMARY KEY NOT NULL,
            last_played    DATETIME,
            time_played    BIGINT DEFAULT 0,
            play_count     INT DEFAULT 0,
            options        TEXT,
            emu_id         INT,
            marp           TEXT,
            youtube        TEXT
        )
        """
    )


def create_favorite_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``favorites`` table if it does not exist.

    One row per favourite set (``sets.id`` of umsa.db); "one favourite per
    software" is enforced by :meth:`StatusRepository.replace_favorite`.
    """

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS favorites(
            set_id         INT PRIMARY KEY NOT NULL
        )
        """
    )


def create_vgm_favorite_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``vgm_favorites`` table if it does not exist.

    One row per favourite VGM track: the vgmplay set (``sets.id`` of umsa.db)
    and the zip member name of the track. The track number of MAME's
    ``-quik <set>:<track>`` is the member's position in the zip, looked up
    when the track is played.
    """

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS vgm_favorites(
            set_id         INT NOT NULL,
            member         TEXT NOT NULL,
            PRIMARY KEY (set_id, member)
        )
        """
    )


def create_sid_favorite_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``sid_favorites`` table if it does not exist.

    One row per favourite SID tune: the GameBase64 set, the SID path relative
    to ``C64Music`` (as in dat.db ``sid_tune``) and the 1-based tune number.
    """

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sid_favorites(
            set_id         INT NOT NULL,
            sid_path       TEXT NOT NULL,
            tune           INT NOT NULL,
            PRIMARY KEY (set_id, sid_path, tune)
        )
        """
    )


def create_spc_favorite_tables(cursor: sqlite3.Cursor) -> None:
    """Create the ``spc_favorites`` table if it does not exist.

    One row per favourite SPC track: the ``snes_spcsets`` set (``sets.id`` of
    umsa.db) and the member path of the track inside the archive.
    """

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS spc_favorites(
            set_id         INT NOT NULL,
            member         TEXT NOT NULL,
            PRIMARY KEY (set_id, member)
        )
        """
    )


class StatusRepository:
    """Play-history and further-media operations on a caller-owned connection.

    Never opens or closes the connection.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap a ``status.db`` connection.

        Raises:
            ValueError: If the connection does not use ``sqlite3.Row``
                (:func:`umsa_core.sqlite.require_row_connection`).
        """

        require_row_connection(connection, "StatusRepository")
        self._conn = connection

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def get_status_for_set(self, set_id) -> sqlite3.Row | None:
        """Return the raw status row (``SELECT *``) for ``set_id``, or ``None``.

        ``software_details.status_dict`` reads it by position.
        """

        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT * FROM sets WHERE ID = ?", (set_id,))
            return cursor.fetchone()
        finally:
            cursor.close()

    def get_status_for_sets(self, set_ids: Iterable) -> dict:
        """Return ``{set id: status row}`` for the ids that have a status row.

        The batch form of :meth:`get_status_for_set`. The ids are queried in
        blocks so a large software never exceeds SQLite's variable limit.
        """

        ids = list(set_ids)
        result = {}
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"SELECT * FROM sets WHERE id IN ({placeholders})", block
                )
                for row in cursor.fetchall():
                    result[row["id"]] = row
            return result
        finally:
            cursor.close()

    def get_played_sets(self, order, limit=250) -> list:
        """Return the status rows of the played sets, highest ``order`` first.

        Rows carry ``id``, ``last_played``, ``play_count`` and ``time_played``.

        Raises:
            ValueError: If ``order`` is not in :data:`PLAY_STATUS_ORDERS`; the
                column name is interpolated into the statement.
        """

        if order not in PLAY_STATUS_ORDERS:
            raise ValueError(f"unknown play status order: {order!r}")

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT id, last_played, play_count, time_played FROM sets "
                f"WHERE time_played > 0 ORDER BY {order} DESC LIMIT ?",
                (limit,),
            )
            return cursor.fetchall()
        finally:
            cursor.close()

    def get_overview_rows(self) -> list[dict]:
        """Return all played-set status rows needed for dashboard aggregates."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT id, last_played, play_count, time_played, emu_id "
                "FROM sets WHERE time_played > 0"
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_further_media(self, set_id) -> dict | None:
        """Return ``{'marp': …, 'youtube': …}`` for ``set_id``, or ``None``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT marp, youtube FROM sets WHERE sets.id = ?", (set_id,)
            )
            row = cursor.fetchone()
            return None if row is None else dict(row)
        finally:
            cursor.close()

    def get_latest_by_set_ids(self, set_ids: Iterable) -> int | None:
        """Return the latest played set id among ``set_ids``, or ``None``.

        Uses ``ORDER BY last_played DESC LIMIT 1``, so a status row with a
        ``NULL`` ``last_played`` is still a candidate. Empty ``set_ids``
        return ``None`` without a query.
        """

        ids = list(set_ids)
        if not ids:
            return None

        placeholders = ",".join(["?"] * len(ids))
        select_statement = (
            f"SELECT id FROM sets WHERE id IN ({placeholders}) "
            "ORDER BY last_played DESC LIMIT 1"
        )
        cursor = self._conn.cursor()
        try:
            cursor.execute(select_statement, ids)
            row = cursor.fetchone()
        finally:
            cursor.close()
        if row is None:
            return None
        return row[0]

    def write_status_after_play(self, set_id, played_seconds) -> None:
        """Record one play session of ``played_seconds`` for ``set_id``.

        Sets ``last_played`` (``%Y-%m-%d %H:%M``), adds to ``time_played``
        and increments ``play_count``, inserting the row if needed. The read
        and the write run in one savepoint.
        """

        date = time.strftime("%Y-%m-%d %H:%M")

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "SELECT time_played, play_count FROM sets WHERE id = ?",
                (set_id,),
            )
            set_fetch = cursor.fetchone()
            if set_fetch:
                set_data = (
                    date,
                    played_seconds + set_fetch[0],
                    set_fetch[1] + 1,
                    set_id,
                )
                cursor.execute(
                    "UPDATE sets "
                    "SET last_played = ?, time_played = ?, play_count = ? "
                    "WHERE id = ?",
                    (set_data),
                )
            else:
                set_data = (set_id, date, played_seconds, 1)
                cursor.execute(
                    "INSERT INTO sets (id, last_played, time_played, play_count) "
                    "VALUES (?,?,?,?)",
                    (set_data),
                )

    def save_further_media(
        self, set_id, marp: str | None = None, youtube: str | None = None
    ) -> None:
        """Save MARP or Youtube entries for ``set_id``.

        Only truthy values are written; an existing value is never cleared.
        A missing row gets one INSERT holding both columns.
        """

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute("SELECT sets.id FROM sets WHERE id = ?", (set_id,))
            if cursor.fetchone():
                if marp:
                    cursor.execute(
                        "UPDATE sets SET marp = ? WHERE id = ?", (marp, set_id)
                    )
                if youtube:
                    cursor.execute(
                        "UPDATE sets SET youtube = ? WHERE id = ?",
                        (youtube, set_id),
                    )
            elif marp or youtube:
                # A second INSERT would reuse the same primary key.
                cursor.execute(
                    "INSERT INTO sets (id, marp, youtube) VALUES(?,?,?)",
                    (set_id, marp or None, youtube or None),
                )

    def clear_further_media(
        self, set_id, marp: bool = False, youtube: bool = False
    ) -> None:
        """Set the chosen further-media columns of ``set_id`` to ``NULL``.

        Both columns go in one savepoint; a missing row is a no-op.
        """

        columns = [name for name, chosen in (("marp", marp), ("youtube", youtube)) if chosen]
        if not columns:
            return
        assignments = ", ".join(f"{name} = NULL" for name in columns)
        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(f"UPDATE sets SET {assignments} WHERE id = ?", (set_id,))

    def get_favorite(self, set_ids: Iterable) -> int | None:
        """Return the favourite set id among ``set_ids``, or ``None``."""

        ids = list(set_ids)
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"SELECT set_id FROM favorites WHERE set_id IN ({placeholders}) "
                    "LIMIT 1",
                    block,
                )
                row = cursor.fetchone()
                if row is not None:
                    return row[0]
            return None
        finally:
            cursor.close()

    def get_favorites_among(self, set_ids: Iterable) -> set[int]:
        """Return the favourite set ids among ``set_ids``."""

        ids = list(set_ids)
        found: set[int] = set()
        cursor = self._conn.cursor()
        try:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"SELECT set_id FROM favorites WHERE set_id IN ({placeholders})", block
                )
                found.update(row[0] for row in cursor.fetchall())
            return found
        finally:
            cursor.close()

    def get_favorite_set_ids(self) -> list:
        """Return the set ids of all favourites."""

        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT set_id FROM favorites")
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def count_game_favorites(self) -> int:
        """Return the number of favourite software sets."""

        cursor = self._conn.cursor()
        try:
            return cursor.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
        finally:
            cursor.close()

    def replace_favorite(self, set_id, software_set_ids: Iterable) -> None:
        """Make ``set_id`` the only favourite among ``software_set_ids``.

        ``software_set_ids`` are all sets of the software of ``set_id``; their
        favourites are deleted and ``set_id`` is inserted in one savepoint.
        """

        ids = list(software_set_ids)
        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            for start in range(0, len(ids), _IN_BLOCK):
                block = ids[start:start + _IN_BLOCK]
                placeholders = ",".join(["?"] * len(block))
                cursor.execute(
                    f"DELETE FROM favorites WHERE set_id IN ({placeholders})", block
                )
            cursor.execute(
                "INSERT OR REPLACE INTO favorites (set_id) VALUES (?)", (set_id,)
            )

    def delete_favorite(self, set_id) -> None:
        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute("DELETE FROM favorites WHERE set_id = ?", (set_id,))

    def add_vgm_favorite(self, set_id, member) -> bool:
        """Save a favourite VGM track; ``False`` if it is a favourite already."""

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "INSERT OR IGNORE INTO vgm_favorites (set_id, member) VALUES (?, ?)",
                (set_id, member),
            )
            return cursor.rowcount == 1

    def delete_vgm_favorite(self, set_id, member) -> None:
        """Remove a favourite VGM track; no error if it is not a favourite."""

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "DELETE FROM vgm_favorites WHERE set_id = ? AND member = ?",
                (set_id, member),
            )

    def toggle_vgm_favorite(self, set_id, member) -> bool:
        """Remove a favourite VGM track, or save it when it is none.

        Returns:
            ``True`` if the track is a favourite afterwards.
        """

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "SELECT 1 FROM vgm_favorites WHERE set_id = ? AND member = ?",
                (set_id, member),
            )
            if cursor.fetchone() is not None:
                cursor.execute(
                    "DELETE FROM vgm_favorites WHERE set_id = ? AND member = ?",
                    (set_id, member),
                )
                return False
            cursor.execute(
                "INSERT INTO vgm_favorites (set_id, member) VALUES (?, ?)",
                (set_id, member),
            )
            return True

    def get_vgm_favorites(self) -> list:
        """Return the favourite VGM tracks as rows ``set_id``, ``member``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT set_id, member FROM vgm_favorites")
            return cursor.fetchall()
        finally:
            cursor.close()

    def get_vgm_favorite_members(self, set_id) -> list:
        """Return the member names of the favourite tracks of one vgmplay set."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT member FROM vgm_favorites WHERE set_id = ?", (set_id,))
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def count_vgm_favorites(self) -> int:
        """Return the number of favourite VGM tracks."""

        cursor = self._conn.cursor()
        try:
            return cursor.execute("SELECT COUNT(*) FROM vgm_favorites").fetchone()[0]
        finally:
            cursor.close()

    def toggle_sid_favorite(self, set_id, sid_path, tune) -> bool:
        """Remove a favourite SID tune, or save it when it is none.

        Returns:
            ``True`` if the tune is a favourite afterwards.
        """

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "DELETE FROM sid_favorites "
                "WHERE set_id = ? AND sid_path = ? AND tune = ?",
                (set_id, sid_path, tune),
            )
            if cursor.rowcount == 1:
                return False
            cursor.execute(
                "INSERT INTO sid_favorites (set_id, sid_path, tune) VALUES (?, ?, ?)",
                (set_id, sid_path, tune),
            )
            return True

    def get_sid_favorite_tunes(self, set_id, sid_path) -> set:
        """Return the favourite tune numbers of one SID file of a set."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT tune FROM sid_favorites WHERE set_id = ? AND sid_path = ?",
                (set_id, sid_path),
            )
            return {row[0] for row in cursor.fetchall()}
        finally:
            cursor.close()

    def get_sid_favorites(self) -> list:
        """Return the favourite SID tunes as rows ``set_id``, ``sid_path``, ``tune``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT set_id, sid_path, tune FROM sid_favorites")
            return cursor.fetchall()
        finally:
            cursor.close()

    def count_sid_favorites(self) -> int:
        """Return the number of favourite SID tunes."""

        cursor = self._conn.cursor()
        try:
            return cursor.execute("SELECT COUNT(*) FROM sid_favorites").fetchone()[0]
        finally:
            cursor.close()

    def toggle_spc_favorite(self, set_id, member) -> bool:
        """Remove a favourite SPC track, or save it when it is none.

        Returns:
            ``True`` if the track is a favourite afterwards.
        """

        with write_savepoint(self._conn, "umsa_status_write") as cursor:
            cursor.execute(
                "DELETE FROM spc_favorites WHERE set_id = ? AND member = ?",
                (set_id, member),
            )
            if cursor.rowcount == 1:
                return False
            cursor.execute(
                "INSERT INTO spc_favorites (set_id, member) VALUES (?, ?)",
                (set_id, member),
            )
            return True

    def get_spc_favorite_members(self, set_id) -> set:
        """Return the member paths of the favourite tracks of one SPC set."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT member FROM spc_favorites WHERE set_id = ?", (set_id,))
            return {row[0] for row in cursor.fetchall()}
        finally:
            cursor.close()

    def list_spc_favorites(self) -> list:
        """Return the favourite SPC tracks as dicts ``set_id``, ``member``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT set_id, member FROM spc_favorites")
            return [{'set_id': row[0], 'member': row[1]} for row in cursor.fetchall()]
        finally:
            cursor.close()

    def count_spc_favorites(self) -> int:
        """Return the number of favourite SPC tracks."""

        cursor = self._conn.cursor()
        try:
            return cursor.execute("SELECT COUNT(*) FROM spc_favorites").fetchone()[0]
        finally:
            cursor.close()
