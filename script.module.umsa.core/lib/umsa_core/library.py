"""Start of the UMSA library, shared by the programs that show it.

``open_library`` serves the programs that also write (frontend, screensaver),
``open_catalog`` the read-only tools.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .archive_cache import ArchiveCache
from .dat_repository import DatRepository
from .data_paths import CoreDataPaths
from .database import DBMod
from .default_filter import DEFAULT_FILTER_NAME
from .game_repository import GameRepository
from .mame_xml import open_index
from .settings import SharedSettings
from .software_search import SoftwareSearch
from .sqlite import DatabasePath, connect_sqlite_readonly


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
        sqlite3.Error: ``umsa.db`` is missing or cannot be opened.
    """

    connection = connect_sqlite_readonly(umsa_db, row_factory=sqlite3.Row)
    index = None
    try:
        index = open_index(dat_db) if dat_db is not None else None
        yield Catalog(GameRepository(connection), SoftwareSearch(lambda: connection), index)
    finally:
        if index is not None:
            index.connection.close()
        connection.close()
