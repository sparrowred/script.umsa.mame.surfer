"""Repository for history, saved filters and metadata in status.db.

Owns the schema of its tables. Writes use :func:`umsa_core.sqlite.write_savepoint`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from typing import Any

from .sqlite import require_row_connection, write_savepoint

# On/off entries of a filter instead of a list of ids: on is ``SWITCH_ON``, off
# an empty list. Only sets whose ROMs the ROM scan found, and only games with a
# cover or flyer, with a snapshot or title picture, with music.
FILTER_SCRAPED = "Scraped"
FILTER_COVERS = "Covers"
FILTER_SNAPS = "Snaps"
FILTER_MUSIC = "Music"
FILTER_SWITCHES = (FILTER_SCRAPED, FILTER_COVERS, FILTER_SNAPS, FILTER_MUSIC)
SWITCH_ON = ("1",)

FILTER_CATEGORY_INTERNAL = {
    "Softwarelists": "softwarelists",
    "Game Categories": "game_categories",
    "Machine Categories": "machine_categories",
    "Years": "years",
    "Players": "players",
    FILTER_SCRAPED: "scraped",
    FILTER_COVERS: "covers",
    FILTER_SNAPS: "snaps",
    FILTER_MUSIC: "music",
}

FILTER_CATEGORY_PUBLIC = {
    "softwarelists": "Softwarelists",
    "game_categories": "Game Categories",
    "machine_categories": "Machine Categories",
    "years": "Years",
    "players": "Players",
    "scraped": FILTER_SCRAPED,
    "covers": FILTER_COVERS,
    "snaps": FILTER_SNAPS,
    "music": FILTER_MUSIC,
}

FILTER_CATEGORY_ORDER = [
    "Softwarelists",
    "Game Categories",
    "Machine Categories",
    "Years",
    "Players",
    *FILTER_SWITCHES,
]

FILTER_CATEGORY_INTERNAL_ORDER = [
    "softwarelists",
    "game_categories",
    "machine_categories",
    "years",
    "players",
    "scraped",
    "covers",
    "snaps",
    "music",
]

# Reserved internal category holding the "this filter exists" marker row.
# It is deliberately absent from every mapping above: it is never selectable,
# never returned to a caller, and never written by anything but
# ``save_filter_selections``. Its single row is what lets a filter with only
# empty categories keep its name - ``list_filter_names`` reads names from
# ``filter_selections``, and an all-empty selection set would otherwise leave
# that table with no rows for the filter at all.
FILTER_DEFINITION_CATEGORY = "__filter_definition__"

# At most this many *distinct* sets are kept in the screensaver display
# history, pruned past the newest ones.
SCREENSAVER_HISTORY_LIMIT = 100

# status_meta key of the last-games index shown when the frontend closed.
LASTGAMES_POSITION_KEY = "lastgames_position"

# ``sets.id`` is a positive SQLite rowid; only plain decimal integers count
# (same token rule as the legacy import).
_SET_ID_RE = re.compile(r"^[0-9]+$")


def normalize_set_id(value: Any) -> int:
    """Return ``value`` as a positive ``sets.id`` integer.

    The screensaver video path carries the set id as string metadata
    (``umsa_set_id``), so every value entering the history is normalised here
    first: an ``int`` must already be positive, a ``str`` must be a
    whitespace-stripped non-empty decimal integer. Anything else (``None``,
    ``0``, negatives, ``"abc"``, ``"12.0"``, non-string/non-int types)
    raises ``ValueError`` and no history row is written.
    """

    if isinstance(value, bool):
        raise ValueError(f"invalid set id {value!r}")
    if isinstance(value, int):
        set_id = value
    elif isinstance(value, str):
        stripped = value.strip()
        if _SET_ID_RE.match(stripped) is None:
            raise ValueError(f"invalid set id {value!r}")
        set_id = int(stripped)
    else:
        raise ValueError(f"invalid set id {value!r}")
    if set_id <= 0:
        raise ValueError(f"invalid set id {value!r}")
    return set_id


def create_history_tables(cursor: sqlite3.Cursor) -> None:
    """Create the history and metadata tables for status.db."""

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS gui_lastgames (
            position    INTEGER PRIMARY KEY,
            software_id INTEGER NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS filter_selections (
            filter_name TEXT    NOT NULL,
            category    TEXT    NOT NULL,
            position    INTEGER NOT NULL,
            value       TEXT    NOT NULL,
            PRIMARY KEY (filter_name, category, position)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS screensaver_history (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            set_id       INTEGER NOT NULL UNIQUE,
            software_id  INTEGER,
            displayed_at DATETIME
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS status_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


def create_filter_usage_tables(cursor: sqlite3.Cursor) -> None:
    """Declare ``filter_usage``, the "last used" counter of each saved filter.

    ``last_used`` is a monotonic counter (``MAX(last_used) + 1``), not a time,
    so the order stays stable when the clock jumps. 0 means never used.
    """
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS filter_usage (
            filter_name TEXT    PRIMARY KEY,
            last_used   INTEGER NOT NULL DEFAULT 0
        )
        """
    )


class HistoryRepository:
    """History and filter persistence operations on a caller-owned connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap a ``status.db`` connection.

        Raises:
            ValueError: If the connection does not use ``sqlite3.Row``
                (:func:`umsa_core.sqlite.require_row_connection`).
        """
        require_row_connection(connection, "HistoryRepository")
        self._conn = connection

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def load_lastgames(self) -> list[int]:
        """Return the software ids of the last-games list, oldest first."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT software_id FROM gui_lastgames ORDER BY position ASC"
            )
            return [int(row["software_id"]) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def save_lastgames(
        self, software_list: list[int], position: int | None = None
    ) -> None:
        """Replace the last-games list with the newest 100 ids of ``software_list``.

        Args:
            software_list: Software ids, oldest first.
            position: Index into ``software_list`` of the software shown when
                the frontend closed; stored shifted to the kept ids. ``None``
                or an index outside the kept ids deletes a stored position,
                so a stored one always belongs to the stored list.
        """
        all_ids = list(software_list) if software_list else []
        ids_list = all_ids[-100:]
        kept_position = None
        if position is not None:
            kept_position = position - (len(all_ids) - len(ids_list))
            if not 0 <= kept_position < len(ids_list):
                kept_position = None

        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute("DELETE FROM gui_lastgames")
            for pos, software_id in enumerate(ids_list):
                cursor.execute(
                    "INSERT INTO gui_lastgames (position, software_id) VALUES (?, ?)",
                    (pos, int(software_id)),
                )
            if kept_position is None:
                cursor.execute(
                    "DELETE FROM status_meta WHERE key = ?",
                    (LASTGAMES_POSITION_KEY,),
                )
            else:
                cursor.execute(
                    "INSERT OR REPLACE INTO status_meta (key, value) VALUES (?, ?)",
                    (LASTGAMES_POSITION_KEY, str(kept_position)),
                )

    def load_lastgames_position(self) -> int | None:
        """Return the stored index into the last-games list, ``None`` if unset or invalid."""
        value = self.get_meta(LASTGAMES_POSITION_KEY)
        try:
            return None if value is None else int(value)
        except ValueError:
            return None

    def list_filter_names(self) -> list[str]:
        """Return the names of the saved filters, most recently used first.

        Filters with the same ``last_used`` (never used: 0) are sorted by name.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT s.filter_name AS filter_name "
                "FROM (SELECT DISTINCT filter_name FROM filter_selections) AS s "
                "LEFT JOIN filter_usage AS u ON u.filter_name = s.filter_name "
                "ORDER BY COALESCE(u.last_used, 0) DESC, s.filter_name ASC"
            )
            return [row["filter_name"] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def load_filter_selections(self, filter_name: str) -> dict[str, list[str]]:
        """Return the selections of a filter keyed by public category name.

        Every category of :data:`FILTER_CATEGORY_ORDER` is present; an unknown
        filter gives empty lists.
        """
        result: dict[str, list[str]] = {
            "Softwarelists": [],
            "Game Categories": [],
            "Machine Categories": [],
            "Years": [],
            "Players": [],
            **{switch: [] for switch in FILTER_SWITCHES},
        }
        cursor = self._conn.cursor()
        try:
            for internal in FILTER_CATEGORY_INTERNAL_ORDER:
                public = FILTER_CATEGORY_PUBLIC[internal]
                cursor.execute(
                    "SELECT value FROM filter_selections "
                    "WHERE filter_name = ? AND category = ? "
                    "ORDER BY position ASC",
                    (filter_name, internal),
                )
                result[public] = [row["value"] for row in cursor.fetchall()]
        finally:
            cursor.close()
        return result

    def save_filter_selections(
        self, filter_name: str, filter_lists: dict[str, list[str]],
        used: bool = False
    ) -> None:
        """Replace the stored selections of ``filter_name`` in one savepoint.

        ``filter_lists`` is keyed by public category name; missing categories
        are stored empty. The filter keeps its name even when all are empty.
        With ``used`` it also becomes the most recently used filter, in the
        same savepoint; otherwise an existing ``last_used`` stays and a new
        filter starts unused (0).
        """
        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "DELETE FROM filter_selections WHERE filter_name = ?",
                (filter_name,),
            )
            # Definition marker: keeps the name discoverable even when every
            # category is empty. Replaced atomically with the selections below.
            cursor.execute(
                "INSERT INTO filter_selections "
                "(filter_name, category, position, value) "
                "VALUES (?, ?, 0, '1')",
                (filter_name, FILTER_DEFINITION_CATEGORY),
            )
            for public_key in FILTER_CATEGORY_ORDER:
                internal_key = FILTER_CATEGORY_INTERNAL[public_key]
                values = filter_lists.get(public_key, [])
                for pos, value in enumerate(values):
                    cursor.execute(
                        "INSERT INTO filter_selections "
                        "(filter_name, category, position, value) "
                        "VALUES (?, ?, ?, ?)",
                        (filter_name, internal_key, pos, str(value)),
                    )
            cursor.execute(
                "INSERT OR IGNORE INTO filter_usage (filter_name, last_used) "
                "VALUES (?, 0)",
                (filter_name,),
            )
            if used:
                self._mark_used(cursor, filter_name)

    @staticmethod
    def _mark_used(cursor: sqlite3.Cursor, filter_name: str) -> None:
        cursor.execute(
            "INSERT OR IGNORE INTO filter_usage (filter_name, last_used) "
            "VALUES (?, 0)",
            (filter_name,),
        )
        cursor.execute(
            "UPDATE filter_usage SET last_used = "
            "(SELECT COALESCE(MAX(last_used), 0) + 1 FROM filter_usage) "
            "WHERE filter_name = ?",
            (filter_name,),
        )

    def mark_filter_used(self, filter_name: str) -> None:
        """Make ``filter_name`` the most recently used filter."""
        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            self._mark_used(cursor, filter_name)

    def rename_filter(self, old_name: str, new_name: str) -> None:
        """Rename a saved filter in both tables, keeping its ``last_used``.

        Raises:
            ValueError: If ``new_name`` exists or ``old_name`` is missing.
        """
        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "SELECT 1 FROM filter_selections WHERE filter_name = ? LIMIT 1",
                (old_name,),
            )
            if cursor.fetchone() is None:
                raise ValueError(f"filter {old_name!r} does not exist")
            cursor.execute(
                "SELECT 1 FROM filter_selections WHERE filter_name = ? LIMIT 1",
                (new_name,),
            )
            if cursor.fetchone() is not None:
                raise ValueError(f"filter {new_name!r} already exists")
            cursor.execute(
                "UPDATE filter_selections SET filter_name = ? WHERE filter_name = ?",
                (new_name, old_name),
            )
            cursor.execute(
                "DELETE FROM filter_usage WHERE filter_name = ?", (new_name,))
            cursor.execute(
                "UPDATE filter_usage SET filter_name = ? WHERE filter_name = ?",
                (new_name, old_name),
            )
            cursor.execute(
                "INSERT OR IGNORE INTO filter_usage (filter_name, last_used) "
                "VALUES (?, 0)",
                (new_name,),
            )

    def delete_filter(self, filter_name: str, successor: str | None = None) -> None:
        """Delete a saved filter from both tables (no protection of any name).

        ``successor`` becomes the most recently used filter in the same
        savepoint.
        """
        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "DELETE FROM filter_selections WHERE filter_name = ?",
                (filter_name,),
            )
            cursor.execute(
                "DELETE FROM filter_usage WHERE filter_name = ?", (filter_name,))
            if successor is not None:
                self._mark_used(cursor, successor)

    def last_used_filter(self, excluding: str | None = None) -> str | None:
        """Return the existing filter with the highest ``last_used`` above 0, else ``None``.

        The filter ``excluding`` does not count.
        """
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT u.filter_name AS filter_name FROM filter_usage AS u "
                "WHERE u.last_used > 0 AND EXISTS ("
                "SELECT 1 FROM filter_selections AS s "
                "WHERE s.filter_name = u.filter_name) "
                "AND u.filter_name IS NOT ? "
                "ORDER BY u.last_used DESC LIMIT 1",
                (excluding,),
            )
            row = cursor.fetchone()
            return None if row is None else row["filter_name"]
        finally:
            cursor.close()

    def record_screensaver_display(
        self, set_id: Any, software_id: Any = None
    ) -> None:
        """Record one *successfully displayed* set.

        One row per distinct set, ordered by the monotonic ``id`` (never by
        ``displayed_at``, advisory local ``YYYY-MM-DD HH:MM``): a known set is
        re-inserted as the newest; rows past
        :data:`SCREENSAVER_HISTORY_LIMIT` are pruned, all in one savepoint.
        ``software_id`` (the context-menu handoff value) is refreshed.

        Raises:
            ValueError: If ``set_id`` (:func:`normalize_set_id`) or
                ``software_id`` is not a valid id.
            sqlite3.Error: If the write failed; nothing partial survives.
        """

        normalized_set_id = normalize_set_id(set_id)
        normalized_software_id = (
            None if software_id is None else int(software_id)
        )
        # Local (advisory) wall-clock time, not UTC: the column is declared as a
        # timezone-naive DATETIME and displayed_at is never used for ordering.
        displayed_at = datetime.now().strftime("%Y-%m-%d %H:%M")

        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            # Move the set to the newest position: the old row keeps its
            # UNIQUE set_id, so it must go before the re-insert.
            cursor.execute(
                "DELETE FROM screensaver_history WHERE set_id = ?",
                (normalized_set_id,),
            )
            cursor.execute(
                "INSERT INTO screensaver_history "
                "(set_id, software_id, displayed_at) VALUES (?, ?, ?)",
                (normalized_set_id, normalized_software_id, displayed_at),
            )
            # Retention: drop everything beyond the newest 100 ids.
            cursor.execute(
                "DELETE FROM screensaver_history "
                "WHERE id NOT IN (SELECT id FROM screensaver_history "
                "ORDER BY id DESC LIMIT ?)",
                (SCREENSAVER_HISTORY_LIMIT,),
            )

    def list_screensaver_history(
        self, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Return the screensaver display history, **newest first**.

        One dict per distinct set (``set_id``, ``software_id``,
        ``displayed_at``) ordered by the monotonic ``id`` descending, limited
        to ``limit`` rows (:data:`SCREENSAVER_HISTORY_LIMIT` by default).

        Rows are returned as stored: a ``set_id`` that no longer exists in
        ``umsa.db`` (the two databases are updated independently) is reported
        as-is, never dropped by this reader.
        """

        effective_limit = (
            SCREENSAVER_HISTORY_LIMIT if limit is None else int(limit)
        )
        if effective_limit <= 0:
            return []
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT set_id, software_id, displayed_at "
                "FROM screensaver_history ORDER BY id DESC LIMIT ?",
                (effective_limit,),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_import_marker(self) -> dict[str, Any] | None:
        """Return the stored legacy-import marker, or ``None`` if unset or not JSON."""
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                "SELECT value FROM status_meta WHERE key = 'legacy_import'"
            )
            row = cursor.fetchone()
            if not row:
                return None
            try:
                return json.loads(row["value"])
            except (ValueError, TypeError):
                return None
        finally:
            cursor.close()

    def record_import_marker(self, marker: dict[str, Any]) -> None:
        """Store ``marker`` as JSON as the legacy-import marker."""
        value = json.dumps(marker, ensure_ascii=False)

        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "INSERT OR REPLACE INTO status_meta (key, value) VALUES (?, ?)",
                ("legacy_import", value),
            )

    def get_meta(self, key: str) -> str | None:
        """Return the ``status_meta`` value for ``key`` (``None`` if unset)."""
        cursor = self._conn.cursor()
        try:
            cursor.execute("SELECT value FROM status_meta WHERE key = ?", (key,))
            row = cursor.fetchone()
            return row["value"] if row else None
        finally:
            cursor.close()

    def set_meta(self, key: str, value: str) -> None:
        """Store ``value`` for ``key`` in ``status_meta``."""

        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "INSERT OR REPLACE INTO status_meta (key, value) VALUES (?, ?)",
                (key, value),
            )

    def clear_import_marker(self) -> None:
        """Delete the legacy-import marker."""
        with write_savepoint(self._conn, "umsa_history_write") as cursor:
            cursor.execute(
                "DELETE FROM status_meta WHERE key = 'legacy_import'"
            )
