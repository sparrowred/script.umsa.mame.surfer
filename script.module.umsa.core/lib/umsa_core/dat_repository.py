"""Repository for the tables of dat.db: DAT texts, collections, machine index and found ROM sets.

Owns the schema. ``dat.file`` is the visible display category; ``origin``
records which import produced a row. Writes use
:func:`umsa_core.sqlite.write_savepoint`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from .dat_parser import DRIVER_WIP
from .gb64.names import DAT_FILE
from .scan.coordinator import scan_coordinator
from .sid_tunes import format_lengths, split_lengths
from .sqlite import require_row_connection, write_savepoint

ORIGIN_MAME_SUPPORT = "mame_support"
ORIGIN_EXODOS = "exodos"
ORIGIN_GB64 = "gb64"

# ``rom_source.swl`` of the GameBase64 folder: its sets are the ``gb64_game`` rows.
ROM_SOURCE_GB64 = "gb64"


def found_condition(column: str, schema: str) -> str:
    """Return the SQL condition that the ROM scan found the set of ``column``.

    The GameBase64 sets come straight from the GB64 scan, once the ROM scan
    has seen a configured folder.
    """

    return (f"({column} IN (SELECT set_id FROM {schema}.rom_set) OR "
            f"({column} IN (SELECT set_id FROM {schema}.gb64_game) AND EXISTS "
            f"(SELECT 1 FROM {schema}.rom_source WHERE swl = '{ROM_SOURCE_GB64}')))")


def _guard_staging_coordinated():
    """Raise ``RuntimeError`` when another thread holds the scan lock.

    Staging from outside the locked scan would corrupt the active scan's
    staging tables.
    """

    if scan_coordinator.is_locked() and not scan_coordinator.owned_by_current_thread():
        raise RuntimeError(
            "DAT staging used without the shared scan lock while another scan "
            "is running"
        )


def create_dat_tables(db_cursor: sqlite3.Cursor) -> None:
    """Create the DAT tables and upgrade old databases in place.

    Idempotent; data is never discarded. Missing ``origin``/``driver`` columns
    are added and rows without an origin get one inferred from ``file``.
    Permanent staging tables of older versions are dropped (the staging
    tables are ``TEMP`` tables now).
    """

    for table in ("dat_staging", "dat_staging_set"):
        db_cursor.execute(f"DROP TABLE IF EXISTS main.{table}")
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS dat(
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            file    VARCHAR(50),
            entry   TEXT,
            origin  TEXT,
            driver  TEXT
        )
        """
    )
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS dat_set(
            id      INTEGER,
            dat_id  INTEGER
        )
        """
    )
    _ensure_origin_column(db_cursor)
    # Lookups by set id, the dat row join and the per-origin cleanup of the
    # GB64/eXoDOS scans would otherwise scan the whole tables.
    db_cursor.execute(
        "CREATE INDEX IF NOT EXISTS dat_set_id_idx ON dat_set(id)")
    db_cursor.execute(
        "CREATE INDEX IF NOT EXISTS dat_set_dat_id_idx ON dat_set(dat_id)")
    db_cursor.execute(
        "CREATE INDEX IF NOT EXISTS dat_origin_idx ON dat(origin)")
    # Driver WIP lookup by driver name (rows with a NULL driver are the rest).
    db_cursor.execute(
        "CREATE INDEX IF NOT EXISTS dat_driver_idx ON dat(driver)")
    # One row per scanned input file: header version and counters.
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS dat_source(
            origin            TEXT NOT NULL,
            file              TEXT NOT NULL,
            version           TEXT,
            date              TEXT,
            entries           INTEGER NOT NULL DEFAULT 0,
            unmatched_entries INTEGER NOT NULL DEFAULT 0,
            unmatched_sets    INTEGER NOT NULL DEFAULT 0,
            unmatched_drivers INTEGER NOT NULL DEFAULT 0,
            scanned_at        TEXT,
            PRIMARY KEY(origin, file)
        )
        """
    )
    # Mapping of the eXoDOS import: one row per matched set.
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS exodos_game(
            set_id        INTEGER PRIMARY KEY,
            short_name    TEXT NOT NULL,
            title         TEXT NOT NULL,
            game_id       TEXT,
            app_path      TEXT NOT NULL,
            zip_name      TEXT NOT NULL,
            manual_path   TEXT,
            music_path    TEXT,
            video_url     TEXT,
            wikipedia_url TEXT
        )
        """
    )
    # Mapping of the GameBase64 import: one row per set with an archive.
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS gb64_game(
            set_id      INTEGER PRIMARY KEY,
            zip_path    TEXT NOT NULL,
            unique_id   INTEGER,
            gb_version  INTEGER,
            name        TEXT NOT NULL,
            published   TEXT,
            music       TEXT,
            screenshot  TEXT,
            sid         TEXT,
            intro_sid   TEXT
        )
        """
    )
    # HVSC song lengths of the SIDs the GameBase64 games reference.
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sid_tune(
            path     TEXT PRIMARY KEY,
            lengths  TEXT NOT NULL
        )
        """
    )
    _create_mame_index_tables(db_cursor)
    _create_rom_tables(db_cursor)
    _backfill_origin(db_cursor)


def _create_mame_index_tables(db_cursor: sqlite3.Cursor) -> None:
    """Create the machine index tables read from ``mame -listxml``."""

    for statement in (
        """
        CREATE TABLE IF NOT EXISTS mame_machine(
            name      TEXT PRIMARY KEY,
            cloneof   TEXT,
            romof     TEXT,
            is_bios   INTEGER NOT NULL,
            is_device INTEGER NOT NULL,
            has_roms  INTEGER NOT NULL,
            own_roms  INTEGER
        )
        """,
        "CREATE TABLE IF NOT EXISTS mame_device_ref(machine TEXT NOT NULL, device TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS mame_disk(machine TEXT NOT NULL, name TEXT NOT NULL, merge TEXT)",
        """
        CREATE TABLE IF NOT EXISTS mame_media(
            machine   TEXT NOT NULL,
            type      TEXT,
            tag       TEXT,
            instance  TEXT,
            briefname TEXT,
            interface TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS mame_source(
            path_or_exe TEXT PRIMARY KEY,
            version     TEXT,
            size        INTEGER,
            mtime       INTEGER,
            machines    INTEGER,
            scanned_at  TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS mame_device_ref_idx ON mame_device_ref(machine)",
        "CREATE INDEX IF NOT EXISTS mame_disk_idx ON mame_disk(machine)",
        "CREATE INDEX IF NOT EXISTS mame_media_idx ON mame_media(machine)",
    ):
        db_cursor.execute(statement)
    if _ensure_columns(db_cursor, "mame_machine", ("own_roms",), "INTEGER"):
        # An index without the column stays usable; the next scan reads its source again.
        db_cursor.execute("UPDATE mame_source SET mtime = NULL")


def _create_rom_tables(db_cursor: sqlite3.Cursor) -> None:
    """Create the tables of the ROM scan: the found sets and one row per folder and list."""

    db_cursor.execute(
        "CREATE TABLE IF NOT EXISTS rom_set(set_id INTEGER PRIMARY KEY)")
    db_cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS rom_source(
            folder     TEXT NOT NULL,
            swl        TEXT NOT NULL,
            kind       TEXT NOT NULL,
            found      INTEGER NOT NULL,
            total      INTEGER NOT NULL,
            scanned_at TEXT NOT NULL,
            PRIMARY KEY(folder, swl)
        )
        """
    )


def _ensure_origin_column(db_cursor: sqlite3.Cursor) -> None:
    """Add the ``origin`` and ``driver`` columns to an old ``dat`` table."""

    _ensure_columns(db_cursor, "dat", ("origin", "driver"))


def _ensure_columns(db_cursor: sqlite3.Cursor, table: str, names, kind: str = "TEXT") -> bool:
    """Add every missing nullable column of ``names`` to ``table``; return whether one was missing."""

    db_cursor.execute(f"PRAGMA table_info({table})")
    columns = {row[1] for row in db_cursor.fetchall()}
    missing = [name for name in names if name not in columns]
    for name in missing:
        db_cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    return bool(missing)


def _backfill_origin(db_cursor: sqlite3.Cursor) -> None:
    """Assign an origin to rows without one; an existing origin is never overwritten.

    Nothing is written when every row has an origin.
    """

    # An UPDATE takes the write lock even when it matches no row; a running
    # scan holds that lock, so every reader opening dat.db would fail with
    # "database is locked".
    if db_cursor.execute(
            "SELECT 1 FROM dat WHERE origin IS NULL LIMIT 1").fetchone() is None:
        return
    db_cursor.execute(
        "UPDATE dat SET origin = ? "
        "WHERE origin IS NULL AND file = 'eXoDOS'",
        (ORIGIN_EXODOS,),
    )
    db_cursor.execute(
        "UPDATE dat SET origin = ? "
        "WHERE origin IS NULL AND file = 'GameBase64'",
        (ORIGIN_GB64,),
    )
    db_cursor.execute(
        "UPDATE dat SET origin = ? WHERE origin IS NULL",
        (ORIGIN_MAME_SUPPORT,),
    )


def _replace_origin_rows(cursor: sqlite3.Cursor, origin: str, entries) -> int:
    """Delete the rows of ``origin`` and insert ``entries``; return the number inserted.

    Runs on the cursor of the caller's savepoint.
    """

    cursor.execute(
        "DELETE FROM dat_set WHERE dat_id IN "
        "(SELECT id FROM dat WHERE origin = ?)",
        (origin,),
    )
    cursor.execute("DELETE FROM dat WHERE origin = ?", (origin,))

    published = 0
    for entry in entries:
        cursor.execute(
            "INSERT INTO dat(file, entry, origin, driver) "
            "VALUES (?, ?, ?, ?)",
            (entry.file, entry.entry, origin,
             getattr(entry, "driver", None)),
        )
        new_id = cursor.lastrowid
        if new_id is None:
            raise RuntimeError("dat insert did not return a row id")
        for set_id in getattr(entry, "set_ids", ()):
            cursor.execute(
                "INSERT INTO dat_set(id, dat_id) VALUES (?, ?)",
                (set_id, new_id),
            )
        published += 1
    return published


class DatRepository:
    """DAT operations on a caller-owned connection.

    Never opens or closes the connection. Query methods leave transactions to
    the caller. ``schema`` qualifies the read queries: ``"main"`` for a
    scanner's own dat.db connection, ``"dat"`` for the attached schema of
    ``DBMod``.
    """

    _ALLOWED_SCHEMAS = frozenset({"main", "dat"})

    def __init__(self, connection: sqlite3.Connection, schema: str = "main") -> None:
        """Wrap a connection for the schema ``"main"`` or ``"dat"``.

        Raises:
            ValueError: If the connection does not use ``sqlite3.Row``
                (:func:`umsa_core.sqlite.require_row_connection`) or
                ``schema`` is not allowed.
        """
        require_row_connection(connection, "DatRepository")
        if schema not in self._ALLOWED_SCHEMAS:
            raise ValueError(
                f"DatRepository schema must be one of {sorted(self._ALLOWED_SCHEMAS)}, got {schema!r}"
            )
        self._conn = connection
        self._schema = schema

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @property
    def schema(self) -> str:
        return self._schema

    def _qt(self, table: str) -> str:
        """Return a schema-qualified table name."""
        return f"{self._schema}.{table}"

    def get_dat_for_set(self, set_id: int) -> dict:
        """Return a ``{display category: entry text}`` mapping for one set."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT {self._qt('dat')}.file, {self._qt('dat')}.entry FROM {self._qt('dat')} "
                f"JOIN {self._qt('dat_set')} ON {self._qt('dat')}.id = {self._qt('dat_set')}.dat_id "
                f"WHERE {self._qt('dat_set')}.id = ?",
                (set_id,),
            )
            set_dats = {}
            for row in cursor.fetchall():
                set_dats[row[0]] = row[1]
            return set_dats
        finally:
            cursor.close()

    def get_dat_for_sets(self, set_ids: Iterable[int]) -> dict:
        """Return ``{set id: {display category: entry text}}`` for many sets."""

        ids = list(set_ids)
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT {self._qt('dat_set')}.id, {self._qt('dat')}.file, {self._qt('dat')}.entry "
                f"FROM {self._qt('dat')} "
                f"JOIN {self._qt('dat_set')} ON {self._qt('dat')}.id = {self._qt('dat_set')}.dat_id "
                f"WHERE {self._qt('dat_set')}.id in ({placeholders})",
                ids,
            )
            set_file: dict[int, dict] = {}
            for row in cursor.fetchall():
                set_id = row[0]
                if set_id not in set_file:
                    set_file[set_id] = {}
                set_file[set_id][row[1]] = row[2]
            return set_file
        finally:
            cursor.close()

    def get_driver_wip(self, drivers: Iterable[str]) -> dict:
        """Return ``{driver name: WIP Driver text}`` of the drivers that have one."""

        names = list(dict.fromkeys(d for d in drivers if d))
        if not names:
            return {}
        placeholders = ",".join("?" for _ in names)
        dat = self._qt('dat')
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT driver, entry FROM {dat} "
                f"WHERE file = ? AND driver IN ({placeholders})",
                [DRIVER_WIP, *names],
            )
            return {row[0]: row[1] for row in cursor.fetchall()}
        finally:
            cursor.close()

    def get_sources(self, origin: str | None = None) -> list:
        """Return the ``dat_source`` rows as dicts, sorted by ``file``.

        ``origin`` limits the result to one origin; ``None`` returns all.
        """

        table = self._qt('dat_source')
        cursor = self._conn.cursor()
        try:
            if origin is None:
                cursor.execute(f"SELECT * FROM {table} ORDER BY file, origin")
            else:
                cursor.execute(
                    f"SELECT * FROM {table} WHERE origin = ? ORDER BY file",
                    (origin,),
                )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    # -- machine index ---------------------------------------------------

    def replace_mame_index(self, machines: Iterable, source: dict) -> int:
        """Replace the machine index and its ``mame_source`` row; return the machine count.

        ``machines`` are :class:`umsa_core.mame_xml.Machine` records. One
        savepoint: an exception raised while the iterable is consumed (a
        cancelled scan) keeps the old index. ``source`` holds ``path``,
        ``size``, ``mtime``, ``scanned_at`` and the ``build`` the iterable
        has set by the time it is exhausted.
        """

        count = 0
        with write_savepoint(self._conn, "umsa_dat_mame_index") as cursor:
            for table in ("mame_machine", "mame_device_ref", "mame_disk",
                          "mame_media", "mame_source"):
                cursor.execute(f"DELETE FROM {table}")
            for machine in machines:
                cursor.execute(
                    "INSERT OR REPLACE INTO mame_machine(name, cloneof, romof, "
                    "is_bios, is_device, has_roms, own_roms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (machine.name, machine.cloneof, machine.romof, machine.is_bios,
                     machine.is_device, machine.has_roms, machine.own_roms))
                cursor.executemany(
                    "INSERT INTO mame_device_ref(machine, device) VALUES (?, ?)",
                    [(machine.name, device) for device in machine.devices])
                cursor.executemany(
                    "INSERT INTO mame_disk(machine, name, merge) VALUES (?, ?, ?)",
                    [(machine.name, *disk) for disk in machine.disks])
                cursor.executemany(
                    "INSERT INTO mame_media(machine, type, tag, instance, "
                    "briefname, interface) VALUES (?, ?, ?, ?, ?, ?)",
                    [(machine.name, *media) for media in machine.media])
                count += 1
            # Only devices that bring ROM files matter for the cache.
            cursor.execute(
                "DELETE FROM mame_device_ref WHERE device NOT IN "
                "(SELECT name FROM mame_machine WHERE has_roms = 1)")
            cursor.execute(
                "INSERT INTO mame_source(path_or_exe, version, size, mtime, "
                "machines, scanned_at) VALUES (?, ?, ?, ?, ?, ?)",
                (source['path'], source.get('build', ''), source['size'],
                 source['mtime'], count, source['scanned_at']))
        return count

    def get_mame_source(self) -> dict | None:
        """Return the ``mame_source`` row of the machine index, ``None`` without an index."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(f"SELECT * FROM {self._qt('mame_source')} LIMIT 1")
            row = cursor.fetchone()
            return dict(row) if row is not None else None
        finally:
            cursor.close()

    def get_mame_machine(self, name: str) -> dict | None:
        """Return ``cloneof``, ``romof`` and ``has_roms`` of a machine, ``None`` when unknown."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT cloneof, romof, has_roms FROM {self._qt('mame_machine')} "
                "WHERE name = ?", (name,))
            row = cursor.fetchone()
            return dict(row) if row is not None else None
        finally:
            cursor.close()

    def get_mame_devices(self, name: str) -> list:
        """Return the devices with ROMs that a machine references."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT device FROM {self._qt('mame_device_ref')} "
                "WHERE machine = ? ORDER BY device", (name,))
            return [row[0] for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_mame_disks(self, name: str) -> list:
        """Return the ``(disk name, merge)`` pairs of a machine."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT name, merge FROM {self._qt('mame_disk')} "
                "WHERE machine = ? ORDER BY name", (name,))
            return [(row[0], row[1]) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_mame_media(self, name: str) -> list:
        """Return the ``(brief name, interface)`` pairs of the media devices of a machine.

        Ordered by brief name; the interface is ``''`` for a device without one and
        may be a comma-separated list (``c64_cart,vic10_cart``).
        """

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT briefname, COALESCE(interface, '') FROM {self._qt('mame_media')} "
                "WHERE machine = ? AND briefname IS NOT NULL ORDER BY briefname", (name,))
            return [(row[0], row[1]) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def get_mame_machines(self) -> dict:
        """Return ``{name: row dict}`` of every machine of the index.

        A row has ``cloneof``, ``romof``, ``has_roms`` and ``own_roms`` (``None``
        in an index of an older version).
        """

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT name, cloneof, romof, has_roms, own_roms FROM {self._qt('mame_machine')}")
            return {row["name"]: dict(row) for row in cursor}
        finally:
            cursor.close()

    def get_all_mame_disks(self) -> dict:
        """Return ``{machine: [(disk name, merge), ...]}`` of the index."""

        disks: dict = {}
        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT machine, name, merge FROM {self._qt('mame_disk')} ORDER BY machine, name")
            for machine, name, merge in cursor:
                disks.setdefault(machine, []).append((name, merge))
            return disks
        finally:
            cursor.close()

    # -- found ROM sets --------------------------------------------------

    def replace_rom_sets(self, set_ids: Iterable[int], sources: Iterable[dict]) -> None:
        """Replace the result of the ROM scan in one savepoint.

        ``set_ids`` are the found sets; ``sources`` are dicts of the
        ``rom_source`` columns, one per folder and software list.
        """

        with write_savepoint(self._conn, "umsa_dat_rom_sets") as cursor:
            cursor.execute("DELETE FROM rom_set")
            cursor.execute("DELETE FROM rom_source")
            cursor.executemany(
                "INSERT OR IGNORE INTO rom_set(set_id) VALUES (?)",
                ((set_id,) for set_id in set_ids))
            cursor.executemany(
                "INSERT INTO rom_source(folder, swl, kind, found, total, scanned_at) "
                "VALUES (:folder, :swl, :kind, :found, :total, :scanned_at)", sources)

    def get_rom_sources(self) -> list:
        """Return the ``rom_source`` rows as dicts, ordered by folder and list."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT * FROM {self._qt('rom_source')} ORDER BY folder, swl")
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def has_rom_scan(self) -> bool:
        """Return whether a ROM scan has stored a result."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(f"SELECT 1 FROM {self._qt('rom_source')} LIMIT 1")
            return cursor.fetchone() is not None
        finally:
            cursor.close()

    def get_found_sets(self, set_ids: Iterable[int]) -> set:
        """Return the ids of ``set_ids`` whose ROMs were found (:func:`found_condition`)."""

        cursor = self._conn.cursor()
        try:
            statement = f"SELECT 1 WHERE {found_condition('?1', self._schema)}"
            return {set_id for set_id in set_ids
                    if cursor.execute(statement, (set_id,)).fetchone()}
        finally:
            cursor.close()

    # -- staging ---------------------------------------------------------

    def create_staging_tables(
        self, db_cursor: sqlite3.Cursor | None = None
    ) -> None:
        """Create the ``TEMP`` staging tables of a DAT scan, if not present.

        A ``TEMP`` table lives in the connection only: staging, publishing and
        clearing must use this repository's connection, and nothing of it
        reaches the file of dat.db.
        """

        _guard_staging_coordinated()
        close = False
        if db_cursor is None:
            db_cursor = self._conn.cursor()
            close = True
        try:
            db_cursor.execute(
                """
                CREATE TEMP TABLE IF NOT EXISTS dat_staging(
                    stage_id  INTEGER PRIMARY KEY AUTOINCREMENT,
                    file      VARCHAR(50),
                    entry     TEXT,
                    driver    TEXT
                )
                """
            )
            db_cursor.execute(
                """
                CREATE TEMP TABLE IF NOT EXISTS dat_staging_set(
                    stage_id  INTEGER,
                    id        INTEGER
                )
                """
            )
            db_cursor.execute(
                "CREATE INDEX IF NOT EXISTS temp.idx_dat_staging_set_stage_id "
                "ON dat_staging_set(stage_id)"
            )
        finally:
            if close:
                db_cursor.close()

    def clear_staging(self, db_cursor: sqlite3.Cursor | None = None) -> None:
        """Discard every staged DAT entry without touching published data."""

        _guard_staging_coordinated()
        close = False
        if db_cursor is None:
            db_cursor = self._conn.cursor()
            close = True
        try:
            db_cursor.execute("DELETE FROM dat_staging")
            db_cursor.execute("DELETE FROM dat_staging_set")
        finally:
            if close:
                db_cursor.close()

    def stage_entry(
        self,
        file: str,
        entry: str | None,
        set_ids: Iterable[int],
        db_cursor: sqlite3.Cursor | None = None,
        driver: str | None = None,
    ) -> int:
        """Stage one parsed entry and its set relationships; return the staging id.

        ``driver`` is the MAME driver name of a ``WIP Driver`` entry. The
        caller owns the transaction. Staging tables are separate, so staged
        ids never collide with published ``dat`` rows.
        """

        close = False
        if db_cursor is None:
            db_cursor = self._conn.cursor()
            close = True
        try:
            db_cursor.execute(
                "INSERT INTO dat_staging(file, entry, driver) VALUES (?, ?, ?)",
                (file, entry, driver),
            )
            stage_id = db_cursor.lastrowid
            if stage_id is None:
                raise RuntimeError("staging insert did not return a row id")
            for set_id in set_ids:
                db_cursor.execute(
                    "INSERT INTO dat_staging_set(stage_id, id) VALUES (?, ?)",
                    (stage_id, set_id),
                )
            return stage_id
        finally:
            if close:
                db_cursor.close()

    def replace_origin_for_set(
        self, origin: str, set_id: int, file: str, entry: str | None
    ) -> int:
        """Replace the ``origin`` row of one set; return the id of the new row.

        For per-set importers (GameBase64) that must stay idempotent. In one
        savepoint the ``origin`` rows linked to ``set_id`` are unlinked (and
        deleted when no other set uses them) and a fresh row is inserted. Rows
        of other origins are never touched; on error the old rows are kept.
        """

        with write_savepoint(self._conn, "umsa_dat_replace_set") as cursor:
            cursor.execute(
                "SELECT dat.id FROM dat_set JOIN dat ON dat.id = dat_set.dat_id "
                "WHERE dat.origin = ? AND dat_set.id = ?",
                (origin, set_id),
            )
            old_ids = [row[0] for row in cursor.fetchall()]
            for dat_id in old_ids:
                cursor.execute(
                    "DELETE FROM dat_set WHERE dat_id = ? AND id = ?",
                    (dat_id, set_id),
                )
                cursor.execute(
                    "DELETE FROM dat WHERE id = ? AND NOT EXISTS "
                    "(SELECT 1 FROM dat_set WHERE dat_id = ?)",
                    (dat_id, dat_id),
                )
            cursor.execute(
                "INSERT INTO dat(file, entry, origin) VALUES (?, ?, ?)",
                (file, entry, origin),
            )
            new_id = cursor.lastrowid
            if new_id is None:
                raise RuntimeError("dat insert did not return a row id")
            cursor.execute(
                "INSERT INTO dat_set(id, dat_id) VALUES (?, ?)",
                (set_id, new_id),
            )
        return new_id

    def replace_exodos(self, games, source: dict) -> int:
        """Replace the eXoDOS rows, the game mapping and the source row; return the games stored.

        ``games`` are objects like :class:`umsa_core.exodos.parser.ExodosGame`;
        ``source`` holds the ``dat_source`` columns except ``origin``. The dat
        rows of origin ``exodos``, ``exodos_game`` and the ``dat_source`` row
        change in one savepoint; on failure every old row stays.

        Raises:
            ValueError: If ``games`` is empty, so an unmatched scan never wipes
                the data.
        """

        entries = list(games)
        if not entries:
            raise ValueError(
                "refusing to replace the eXoDOS data with an empty game list"
            )

        with write_savepoint(self._conn, "umsa_dat_replace_exodos") as cursor:
            published = _replace_origin_rows(cursor, ORIGIN_EXODOS, entries)
            cursor.execute("DELETE FROM exodos_game")
            for game in entries:
                cursor.execute(
                    "INSERT INTO exodos_game(set_id, short_name, title, "
                    "game_id, app_path, zip_name, manual_path, music_path, "
                    "video_url, wikipedia_url) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (game.set_id, game.short_name, game.title, game.game_id,
                     game.app_path, game.zip_name, game.manual_path,
                     game.music_path, game.video_url, game.wikipedia_url),
                )
            cursor.execute(
                "DELETE FROM dat_source WHERE origin = ?", (ORIGIN_EXODOS,))
            cursor.execute(
                "INSERT INTO dat_source(origin, file, version, date, entries, "
                "unmatched_entries, unmatched_sets, unmatched_drivers, "
                "scanned_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ORIGIN_EXODOS, source['file'], source.get('version'),
                 source.get('date'), source.get('entries', 0),
                 source.get('unmatched_entries', 0),
                 source.get('unmatched_sets', 0),
                 source.get('unmatched_drivers', 0),
                 source.get('scanned_at')),
            )
        return published

    def get_exodos_game(self, set_id: int) -> dict | None:
        """Return the ``exodos_game`` row of a set as a dict, or ``None``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT * FROM {self._qt('exodos_game')} WHERE set_id = ?",
                (set_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row is not None else None
        finally:
            cursor.close()

    def get_exodos_zips(self) -> dict:
        """Return ``{set_id: archive name}`` of every ``exodos_game`` row with an archive."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT set_id, zip_name FROM {self._qt('exodos_game')} WHERE zip_name != ''")
            return {row["set_id"]: row["zip_name"] for row in cursor}
        finally:
            cursor.close()

    def get_gb64_games(self) -> dict:
        """Return every ``gb64_game`` row as ``{set_id: row dict}``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(f"SELECT * FROM {self._qt('gb64_game')}")
            return {row["set_id"]: dict(row) for row in cursor.fetchall()}
        finally:
            cursor.close()

    def get_gb64_game(self, set_id: int) -> dict | None:
        """Return the ``gb64_game`` row of a set as a dict, or ``None``."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT * FROM {self._qt('gb64_game')} WHERE set_id = ?",
                (set_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row is not None else None
        finally:
            cursor.close()

    def replace_gb64_game(self, row: dict, entry: str) -> None:
        """Store the game mapping and the dat text of one set in one savepoint.

        ``row`` holds the ``gb64_game`` columns (``set_id``, ``zip_path`` and
        ``name`` are required). The dat row of origin ``gb64`` of the set is
        replaced like :meth:`replace_origin_for_set` does; on failure both
        old rows stay.
        """

        with write_savepoint(self._conn, "umsa_dat_replace_gb64") as cursor:
            self.replace_origin_for_set(
                ORIGIN_GB64, row["set_id"], DAT_FILE, entry)
            cursor.execute(
                "INSERT OR REPLACE INTO gb64_game(set_id, zip_path, "
                "unique_id, gb_version, name, published, music, screenshot, "
                "sid, intro_sid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (row["set_id"], row["zip_path"], row.get("unique_id"),
                 row.get("gb_version"), row["name"], row.get("published"),
                 row.get("music"), row.get("screenshot"), row.get("sid"),
                 row.get("intro_sid")),
            )

    def delete_gb64_sets(self, set_ids) -> int:
        """Remove the ``gb64_game`` rows and the ``gb64`` dat rows of ``set_ids``.

        One savepoint, in blocks of 500 ids. A dat row that another set still
        uses stays. Returns the number of ``gb64_game`` rows removed.
        """

        ids = list(set_ids)
        removed = 0
        with write_savepoint(self._conn, "umsa_dat_delete_gb64") as cursor:
            for start in range(0, len(ids), 500):
                block = ids[start:start + 500]
                marks = ",".join("?" * len(block))
                cursor.execute(
                    "SELECT DISTINCT dat_set.dat_id FROM dat_set "
                    "JOIN dat ON dat.id = dat_set.dat_id "
                    f"WHERE dat.origin = ? AND dat_set.id IN ({marks})",
                    (ORIGIN_GB64, *block),
                )
                dat_ids = [row[0] for row in cursor.fetchall()]
                cursor.execute(
                    f"DELETE FROM dat_set WHERE id IN ({marks}) AND dat_id IN "
                    "(SELECT id FROM dat WHERE origin = ?)",
                    (*block, ORIGIN_GB64),
                )
                for first in range(0, len(dat_ids), 500):
                    part = dat_ids[first:first + 500]
                    part_marks = ",".join("?" * len(part))
                    cursor.execute(
                        f"DELETE FROM dat WHERE id IN ({part_marks}) AND NOT "
                        "EXISTS (SELECT 1 FROM dat_set "
                        "WHERE dat_set.dat_id = dat.id)",
                        part,
                    )
                cursor.execute(
                    f"DELETE FROM gb64_game WHERE set_id IN ({marks})", block)
                removed += cursor.rowcount
        return removed

    def replace_gb64_source(self, source: dict) -> None:
        """Replace the ``dat_source`` row of origin ``gb64`` (columns as in eXoDOS)."""

        with write_savepoint(self._conn, "umsa_dat_gb64_source") as cursor:
            cursor.execute(
                "DELETE FROM dat_source WHERE origin = ?", (ORIGIN_GB64,))
            cursor.execute(
                "INSERT INTO dat_source(origin, file, version, date, entries, "
                "unmatched_entries, unmatched_sets, unmatched_drivers, "
                "scanned_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ORIGIN_GB64, source['file'], source.get('version'),
                 source.get('date'), source.get('entries', 0),
                 source.get('unmatched_entries', 0),
                 source.get('unmatched_sets', 0),
                 source.get('unmatched_drivers', 0),
                 source.get('scanned_at')),
            )

    def replace_sid_tunes(self, lengths: dict) -> None:
        """Replace every ``sid_tune`` row with ``{path: lengths}`` in one savepoint.

        ``path`` is relative to ``C64Music`` with ``/`` separators; the lengths
        are the seconds per subtune.
        """

        with write_savepoint(self._conn, "umsa_dat_sid_tunes") as cursor:
            cursor.execute(f"DELETE FROM {self._qt('sid_tune')}")
            cursor.executemany(
                f"INSERT INTO {self._qt('sid_tune')}(path, lengths) VALUES (?, ?)",
                [(path, format_lengths(values))
                 for path, values in lengths.items()])

    def get_sid_tune(self, path: str) -> tuple | None:
        """Return the song lengths of a SID path, or ``None`` when it has no row."""

        cursor = self._conn.cursor()
        try:
            cursor.execute(
                f"SELECT lengths FROM {self._qt('sid_tune')} WHERE path = ?",
                (path,))
            row = cursor.fetchone()
            return split_lengths(row[0]) if row is not None else None
        finally:
            cursor.close()

    def page_stats(self) -> tuple[int, int, int]:
        """Return ``(page_count, freelist_count, page_size)`` of dat.db."""

        cursor = self._conn.cursor()
        try:
            values = []
            for pragma in ("page_count", "freelist_count", "page_size"):
                cursor.execute(f"PRAGMA {pragma}")
                values.append(cursor.fetchone()[0])
            return values[0], values[1], values[2]
        finally:
            cursor.close()

    def vacuum(self) -> None:
        """Rebuild dat.db without its free pages.

        Needs a connection without an open transaction and no other reader of
        the file; ``sqlite3.OperationalError`` when the file is busy.
        """

        self._conn.execute("VACUUM")

    def publish_staged(self, origin: str, sources=None) -> int:
        """Replace the rows of ``origin`` with the staged data; return the count.

        One savepoint: delete the old rows, insert the staged ones with fresh
        ids, clear the staging tables. On error the old rows are kept.
        ``sources`` (dicts keyed by the ``dat_source`` columns except
        ``origin``) replaces the ``dat_source`` rows of ``origin`` in the same
        savepoint; ``None`` leaves them untouched.
        """

        _guard_staging_coordinated()
        conn = self._conn
        reader = conn.cursor()
        published = 0
        try:
            with write_savepoint(conn, "umsa_dat_publish") as cursor:
                cursor.execute(
                    "DELETE FROM dat_set WHERE dat_id IN "
                    "(SELECT id FROM dat WHERE origin = ?)",
                    (origin,),
                )
                cursor.execute("DELETE FROM dat WHERE origin = ?", (origin,))

                reader.execute(
                    "SELECT stage_id, file, entry, driver FROM dat_staging "
                    "ORDER BY stage_id"
                )
                while True:
                    batch = reader.fetchmany(500)
                    if not batch:
                        break
                    for stage_id, file, entry, driver in batch:
                        cursor.execute(
                            "INSERT INTO dat(file, entry, origin, driver) "
                            "VALUES (?, ?, ?, ?)",
                            (file, entry, origin, driver),
                        )
                        new_id = cursor.lastrowid
                        cursor.execute(
                            "INSERT INTO dat_set(id, dat_id) "
                            "SELECT id, ? FROM dat_staging_set "
                            "WHERE stage_id = ?",
                            (new_id, stage_id),
                        )
                        published += 1

                cursor.execute("DELETE FROM dat_staging")
                cursor.execute("DELETE FROM dat_staging_set")

                if sources is not None:
                    cursor.execute(
                        "DELETE FROM dat_source WHERE origin = ?", (origin,))
                    for source in sources:
                        cursor.execute(
                            "INSERT INTO dat_source(origin, file, version, "
                            "date, entries, unmatched_entries, "
                            "unmatched_sets, unmatched_drivers, scanned_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (origin, source['file'], source.get('version'),
                             source.get('date'), source.get('entries', 0),
                             source.get('unmatched_entries', 0),
                             source.get('unmatched_sets', 0),
                             source.get('unmatched_drivers', 0),
                             source.get('scanned_at')),
                        )
            return published
        finally:
            reader.close()
