"""Start of the UMSA library, shared by the programs that show it.

``open_library`` serves the programs that also write (frontend, screensaver),
``open_catalog`` and ``open_profile`` the tools, which create and migrate nothing.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass

from .archive_cache import ArchiveCache
from .artwork_repository import ArtworkRepository
from .dat_repository import DatRepository
from .data_paths import CoreDataPaths
from .database import DBMod, attach_source_databases
from .default_filter import DEFAULT_FILTER_NAME, reset_default_filter
from .emulator_repository import EmulatorRepository
from .game_repository import GameRepository
from .gamelist_filter import Gamelist
from .history_repository import HistoryRepository
from .mame_xml import open_index
from .settings import SharedSettings
from .software_details import SoftwareDetails
from .software_search import SoftwareSearch
from .sqlite import DatabasePath, connect_sqlite, connect_sqlite_readonly
from .status_migrations import CURRENT_VERSION
from .status_repository import StatusRepository


def open_library(paths: CoreDataPaths, settings: SharedSettings,
                 archive_cache: ArchiveCache | None = None) -> DBMod:
    """Open the databases of a profile and apply the settings.

    ``umsa.db`` must exist; the other databases are created when missing and
    ``status.db`` is migrated. No filter is active yet, see
    :func:`activate_last_filter`. The caller closes the result and the archive
    cache. An error propagates and leaves no database open.
    """

    db = DBMod(paths.data_dir)
    try:
        apply_settings(db, settings, archive_cache)
    except Exception:
        db.close()
        raise
    return db


def apply_settings(db: DBMod, settings: SharedSettings,
                   archive_cache: ArchiveCache | None) -> None:
    """Hand the folders, the regions and the archive cache to an open library.

    Call it again after a change of the settings. A replaced archive cache is
    not closed.
    """

    db.nonmame = settings.nonmame
    db.region_preferences = settings.region_preferences
    # rows of a moved folder cannot be resolved until the next artwork scan
    db.art_queries.set_source_roots(settings.artwork_roots())
    db.art_queries.set_archive_cache(archive_cache)


def activate_last_filter(db: DBMod) -> tuple[str, dict[str, list[str]]]:
    """Activate the filter used last, else the default filter.

    A missing default filter is created first.

    Returns:
        Name and selections of the filter
        (:meth:`~umsa_core.history_repository.HistoryRepository.load_filter_selections`).
    """

    db.ensure_default_filter()
    name = db.history.last_used_filter() or DEFAULT_FILTER_NAME
    selections = db.history.load_filter_selections(name)
    db.gamelist.define_filter(selections)
    return name, selections


class ProfileError(Exception):
    """A database of the profile cannot be used read-only.

    Attributes:
        reason: ``MISSING``, ``UMSA_UNUSABLE`` (no software or an older
            schema) or ``STATUS_VERSION`` (status.db is of another version).
        path: The database.
    """

    MISSING, UMSA_UNUSABLE, STATUS_VERSION = 'missing', 'umsa_unusable', 'status_version'

    def __init__(self, reason: str, path: DatabasePath) -> None:
        super().__init__(f"{reason}: {os.fspath(path)}")
        self.reason = reason
        self.path = path


def _open_games(umsa_db: DatabasePath) -> sqlite3.Connection:
    """Open ``umsa.db`` read-only.

    Raises:
        ProfileError: It is missing, empty or of an older schema.
    """

    if not os.path.isfile(umsa_db):
        raise ProfileError(ProfileError.MISSING, umsa_db)
    connection = connect_sqlite_readonly(umsa_db, row_factory=sqlite3.Row)
    try:
        if not GameRepository(connection).has_software():
            raise ProfileError(ProfileError.UMSA_UNUSABLE, umsa_db)
    except BaseException:
        connection.close()
        raise
    return connection


@dataclass(frozen=True)
class Catalog:
    """Read access to the games of a ``umsa.db``.

    Attributes:
        index: The machine index of ``dat.db``, ``None`` without one.
    """

    games: GameRepository
    search: SoftwareSearch
    index: DatRepository | None


@contextmanager
def open_catalog(umsa_db: DatabasePath,
                 dat_db: DatabasePath | None = None) -> Iterator[Catalog]:
    """Open ``umsa.db`` and the machine index read-only for the ``with`` block.

    No file is created, changed or migrated.

    Raises:
        ProfileError: ``umsa.db`` is missing, empty or of an older schema.
        sqlite3.Error: It cannot be read.
    """

    connection = _open_games(umsa_db)
    index = None
    try:
        index = open_index(dat_db) if dat_db is not None else None
        yield Catalog(GameRepository(connection), SoftwareSearch(lambda: connection), index)
    finally:
        if index is not None:
            index.connection.close()
        connection.close()


@dataclass(frozen=True)
class Profile:
    """Access to the games, the saved filters, the play data and the emulators of a profile.

    It can stand in for the ``DBMod`` of a ``launch.workflow.LaunchJob`` and of a
    ``filter_session.FilterSession``.

    Attributes:
        gamelist: No filter is active yet; ``define_filter`` takes the
            selections of ``history.load_filter_selections``.
        software: Favourites and play status.
        nonmame: Folders of the collections, see ``SharedSettings.nonmame``.
    """

    games: GameRepository
    gamelist: Gamelist
    history: HistoryRepository
    software: SoftwareDetails
    dats: DatRepository
    status: StatusRepository
    emulators: EmulatorRepository
    nonmame: dict | None = None

    def reset_default_filter(self) -> dict[str, list[str]]:
        """Rewrite the default filter and return its selections.

        Raises like :func:`umsa_core.default_filter.reset_default_filter`.
        """

        return reset_default_filter(self.history, self.games.connection, self.nonmame)


@contextmanager
def open_profile(paths: CoreDataPaths, region_preferences: tuple = (),
                 write_status: bool = False, nonmame: dict | None = None) -> Iterator[Profile]:
    """Open the databases of a profile read-only for the ``with`` block.

    No file is created or migrated. ``write_status`` allows writes to
    ``status.db``; ``region_preferences`` are the preferred regions in
    priority order; ``nonmame`` matters only for the default filter.

    Raises:
        ProfileError: A database is missing, ``umsa.db`` is empty or of an
            older schema, or ``status.db`` is of another version.
        sqlite3.Error: A database cannot be read.
    """

    for path in (paths.umsa_db, paths.artwork_db, paths.dat_db, paths.status_db):
        if not path.is_file():
            raise ProfileError(ProfileError.MISSING, path)
    connect_status = connect_sqlite if write_status else connect_sqlite_readonly
    with closing(_open_games(paths.umsa_db)) as connection, closing(
            connect_status(paths.status_db, row_factory=sqlite3.Row)) as status:
        if status.execute("PRAGMA user_version").fetchone()[0] != CURRENT_VERSION:
            raise ProfileError(ProfileError.STATUS_VERSION, paths.status_db)
        with closing(connection.cursor()) as cursor:
            attach_source_databases(cursor, paths)
        games, dats = GameRepository(connection), DatRepository(connection, "dat")
        play_status = StatusRepository(status)
        yield Profile(
            games, Gamelist(lambda: connection), HistoryRepository(status),
            SoftwareDetails(games, play_status, dats,
                            ArtworkRepository(connection, schema="art"), region_preferences),
            dats, play_status, EmulatorRepository(status), nonmame)
