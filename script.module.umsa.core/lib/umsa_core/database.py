"""Connections and lifecycle of the UMSA databases (:class:`DBMod`).

``umsa.db`` is read-only, with ``artwork.db`` and ``dat.db`` attached
read-only as ``art`` and ``dat``; ``status.db`` is migrated when it is opened.
``DBMod`` owns only connections; queries live in the repositories behind its
accessor properties, scans in :class:`umsa_core.scan.scans.Scans`.
"""

import os
import sqlite3
from urllib.request import pathname2url

from .artwork_queries import ArtworkQueries
from .artwork_repository import ArtworkRepository, create_artwork_tables
from .dat_repository import DatRepository, create_dat_tables
from .data_paths import CoreDataPaths
from .default_filter import ensure_default_filter, reset_default_filter
from .emulator_repository import EmulatorRepository
from .game_repository import GameRepository
from .gamelist_filter import Gamelist
from .history_import import run_legacy_import as _run_legacy_import
from .history_repository import HistoryRepository
from .logging import log
from .software_details import SoftwareDetails
from .sqlite import connect_sqlite, connect_sqlite_readonly
from .status_migrations import apply_migrations
from .status_repository import StatusRepository


def attach_source_databases(cursor, paths):
    """Attach artwork.db as ``art`` and dat.db as ``dat``, both read-only.

    ``cursor`` belongs to a umsa.db connection opened with ``uri=True``,
    ``paths`` are the :class:`~umsa_core.data_paths.CoreDataPaths` of the
    profile.
    """

    for _alias, statement, params in _attach_statements(paths):
        cursor.execute(statement, params)


def _attach_statements(paths):
    """Return ``(alias, statement, params)`` attaching artwork.db/dat.db read-only.

    The URI is a bound parameter (the umsa.db connection is opened with
    ``uri=True``, so ``mode=ro`` applies); the alias is part of the
    statement text because identifiers cannot be bound.
    """

    statements = []
    for alias, path in (('art', paths.artwork_db), ('dat', paths.dat_db)):
        uri = f'file:{pathname2url(os.fspath(path))}?mode=ro'
        statements.append((alias, f"ATTACH DATABASE ? AS {alias}", (uri,)))
    return statements


def _core_data_paths(db_path):
    """Adapt legacy database-directory arguments to explicit Core paths."""

    return CoreDataPaths(os.path.abspath(db_path))


class DBMod:
    """Persistent connections to umsa.db and status.db and their accessors.

    Programs open it with :func:`umsa_core.library.open_library`, which also
    applies the settings.

    Attributes:
        nonmame: Folders of the non-MAME collections (``SharedSettings.nonmame``).
        region_preferences: Preferred regions, the most important first.
    """

    def __init__(self, db_path):

        self.nonmame = None
        self.region_preferences = ()
        # filter, order and selector state of the game lists; asks for the
        # connection on every call because open_db() replaces it
        self.gamelist = Gamelist(lambda: self.gdb)
        # artwork joined with the game tables; nonmame can change later
        self.art_queries = ArtworkQueries(
            lambda: self.gdb, self.gamelist, lambda: self.nonmame)

        # Clean up whatever was opened if setup fails partway through. The
        # connection attributes may not all exist yet at that point, so the
        # cleanup helpers look them up defensively.
        try:
            self._open_persistent_databases(db_path)
        except Exception:
            self.close()
            raise

    def _open_persistent_databases(self, db_path):
        """Open the persistent umsa.db/status.db connections and prepare them."""

        self.db_paths = _core_data_paths(db_path)
        self.art_queries.set_cabinet_pack(self.db_paths.cabinet_pack)

        self._ensure_source_databases()

        self.gdb = connect_sqlite_readonly(self.db_paths.umsa_db, row_factory=sqlite3.Row)
        self.gdbc = self.gdb.cursor()

        attach_source_databases(self.gdbc, self.db_paths)

        self.sdb = connect_sqlite(self.db_paths.status_db)
        self.sdb.row_factory = sqlite3.Row
        self.sdbc = self.sdb.cursor()

        # The count reads the game tables: a umsa.db without them fails here,
        # not at the first list.
        self.gamelist.define_filter({})

        # One transaction; a failure propagates.
        apply_migrations(self.sdb)

    def open_db(self, db_path):
        """Reopen umsa.db read-only after a download and reattach art/dat.

        The status.db connection is left untouched. Any previous umsa.db
        connection is closed first so it can never be silently overwritten.
        No artwork/DAT data is copied into umsa.db. The active filter is built
        again from its selections: entries the new umsa.db added are inactive.

        If opening or attaching fails, every cleanup step is attempted
        independently and logged; the original exception is re-raised. An
        error while the filter is built propagates too, the new connection
        and the previous filter stay.
        """

        self.close_umsa_db()

        self.db_paths = _core_data_paths(db_path)
        self.art_queries.set_cabinet_pack(self.db_paths.cabinet_pack)

        self._ensure_source_databases()

        gdb = None
        gdbc = None
        attached = set()
        try:
            gdb = connect_sqlite_readonly(self.db_paths.umsa_db, row_factory=sqlite3.Row)
            gdbc = gdb.cursor()

            for alias, statement, params in _attach_statements(self.db_paths):
                gdbc.execute(statement, params)
                attached.add(alias)

            self.gdb = gdb
            self.gdbc = gdbc
        except Exception:
            if gdbc is not None:
                for alias in ('art', 'dat'):
                    if alias not in attached:
                        continue
                    try:
                        gdbc.execute(f"DETACH DATABASE '{alias}'")
                    except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                        log(f"UMSA database open_db: could not detach "
                            f"'{alias}' schema during cleanup: {exc}",
                            level='error')
                try:
                    gdbc.close()
                except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                    log(f"UMSA database open_db: could not close umsa cursor "
                        f"during cleanup: {exc}", level='error')
            if gdb is not None:
                try:
                    gdb.close()
                except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                    log(f"UMSA database open_db: could not close umsa "
                        f"connection during cleanup: {exc}", level='error')
            raise

        self.gamelist.define_filter(self.gamelist.filter_lists)

    def close_umsa_db(self):
        """Close the persistent umsa.db connection, keeping status.db open.

        Safe to call more than once and even if __init__ failed before the
        connection was opened. The connection objects are left in a closed
        state rather than cleared so callers holding a reference see the
        connection they closed. Cursor and connection cleanup are independent;
        failures are logged without preventing the other close attempt.
        Successfully closed handle pairs are not retried.
        """

        gdbc = getattr(self, 'gdbc', None)
        gdb = getattr(self, 'gdb', None)
        closed_handles = getattr(self, '_umsa_closed_handles', None)
        if (closed_handles is not None
                and closed_handles[0] is gdbc
                and closed_handles[1] is gdb):
            return

        cleanup_failed = False
        if gdbc is not None:
            try:
                gdbc.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                cleanup_failed = True
                log(f"UMSA database close_umsa_db: could not close umsa "
                    f"cursor: {exc}", level='error')
        if gdb is not None:
            try:
                gdb.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                cleanup_failed = True
                log(f"UMSA database close_umsa_db: could not close umsa "
                    f"connection: {exc}", level='error')
        if not cleanup_failed:
            self._umsa_closed_handles = (gdbc, gdb)

    def close(self):
        """Close every persistent database connection owned by DBMod.

        Safe to call more than once and even if __init__ failed before both
        connections were opened. Cleanup is best-effort: failures are logged
        without preventing the remaining resources from being closed.
        """

        try:
            self.close_umsa_db()
        except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
            log(f"UMSA database close: umsa cleanup failed: {exc}",
                level='error')

        sdbc = getattr(self, 'sdbc', None)
        sdb = getattr(self, 'sdb', None)
        closed_handles = getattr(self, '_status_closed_handles', None)
        if (closed_handles is not None
                and closed_handles[0] is sdbc
                and closed_handles[1] is sdb):
            return

        cleanup_failed = False
        if sdbc is not None:
            try:
                sdbc.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                cleanup_failed = True
                log(f"UMSA database close: could not close status cursor: "
                    f"{exc}", level='error')
        if sdb is not None:
            try:
                sdb.close()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
                cleanup_failed = True
                log(f"UMSA database close: could not close status connection: "
                    f"{exc}", level='error')
        if not cleanup_failed:
            self._status_closed_handles = (sdbc, sdb)

    def _ensure_source_databases(self):
        """Create or upgrade the artwork.db and dat.db schemas, keeping their data."""

        for path, create_tables in (
                (self.db_paths.artwork_db, create_artwork_tables),
                (self.db_paths.dat_db, create_dat_tables)):
            conn = connect_sqlite(path, row_factory=sqlite3.Row)
            try:
                create_tables(conn.cursor())
                conn.commit()
            finally:
                conn.close()

    # Repositories are built per access, never cached: they can never hold a
    # connection that open_db() has replaced, and they never own or close it.

    @property
    def games(self):
        return GameRepository(self.gdb)

    @property
    def artwork(self):
        return ArtworkRepository(self.gdb, schema="art")

    @property
    def dats(self):
        return DatRepository(self.gdb, schema="dat")

    @property
    def status(self):
        return StatusRepository(self.sdb)

    @property
    def emulators(self):
        return EmulatorRepository(self.sdb)

    @property
    def history(self):
        return HistoryRepository(self.sdb)

    @property
    def software(self):
        return SoftwareDetails(
            self.games, self.status, self.dats, self.artwork,
            self.region_preferences)

    def ensure_default_filter(self):
        """Create the default filter when missing; never raises.

        Returns ``True`` when the filter was written now, see
        :func:`umsa_core.default_filter.ensure_default_filter`.
        """

        return ensure_default_filter(self.history, self.gdb, self.nonmame)

    def reset_default_filter(self):
        """Rewrite the default filter from the spec and return its selections.

        Errors propagate, see
        :func:`umsa_core.default_filter.reset_default_filter`.
        """

        return reset_default_filter(self.history, self.gdb, self.nonmame)

    def run_legacy_import(self):
        return _run_legacy_import(self.sdb, self.db_paths)
