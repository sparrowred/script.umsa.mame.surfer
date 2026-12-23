"""Clean-up of status.db: entries whose game, list or source is gone from umsa.db.

Set, software and filter entries are compared by row id, emulator links by
name. The configured emulators and the "Scraped" switch of a filter do not
refer to umsa.db and stay.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field

from .data_paths import CoreDataPaths
from .history_repository import HistoryRepository
from .launch.emulator_choice import SCOPE_SET, SCOPE_SOURCE, SCOPE_SWL
from .logging import log
from .sqlite import connect_sqlite, connect_sqlite_readonly, write_savepoint

# Areas of the result of count_orphans and remove_orphans.
PLAYED = 'played'
FAVOURITES = 'favourites'
HISTORY = 'history'
FILTERS = 'filters'
EMULATORS = 'emulators'
AREAS = (PLAYED, FAVOURITES, HISTORY, FILTERS, EMULATORS)

# status.db table -> (column with a sets.id of umsa.db, area).
_SET_TABLES = {
    'sets': ('id', PLAYED),
    'favorites': ('set_id', FAVOURITES),
    'vgm_favorites': ('set_id', FAVOURITES),
    'sid_favorites': ('set_id', FAVOURITES),
    'spc_favorites': ('set_id', FAVOURITES),
    'screensaver_history': ('set_id', HISTORY),
}
# Stored filter category -> umsa.db table of its ids.
_FILTER_TABLES = {
    'softwarelists': 'swl',
    'game_categories': 'category',
    'machine_categories': 'category',
    'years': 'year',
    'players': 'nplayers',
}
_ID_TABLES = ('sets', 'software', *sorted(set(_FILTER_TABLES.values())))


class UmsaDatabaseUnusable(RuntimeError):
    """umsa.db lacks the rows of a whole table, so nothing can be compared with it."""


@dataclass
class _Orphans:
    """The entries to remove.

    Attributes:
        rows: ``(table, area)`` to the rowids of its orphans.
        lastgames: Number of orphans in the last-games list.
        kept_lastgames: The other software ids, oldest first.
        lastgames_position: Index into ``kept_lastgames`` of the software shown last.
    """

    rows: dict = field(default_factory=dict)
    lastgames: int = 0
    kept_lastgames: list = field(default_factory=list)
    lastgames_position: int | None = None

    def counts(self) -> dict:
        counts = dict.fromkeys(AREAS, 0)
        for (_table, area), rowids in self.rows.items():
            counts[area] += len(rowids)
        counts[HISTORY] += self.lastgames
        return counts


def _read_umsa(umsa_db):
    """Return ``(ids by table, swl names, sources, (swl, set) names)`` of umsa.db.

    Raises:
        UmsaDatabaseUnusable: A compared table is empty.
        sqlite3.Error: umsa.db is missing or cannot be read.
    """

    with closing(connect_sqlite_readonly(umsa_db)) as umsa:
        ids = {table: {row[0] for row in umsa.execute(f"SELECT id FROM {table}")}
               for table in _ID_TABLES}
        empty = [table for table, values in ids.items() if not values]
        if empty:
            raise UmsaDatabaseUnusable(f"umsa.db has no rows in {', '.join(empty)}")
        lists = {row[0] for row in umsa.execute("SELECT name FROM swl")}
        sources = {row[0] for row in umsa.execute("SELECT DISTINCT source FROM sets")}
        names = set(umsa.execute(
            "SELECT swl.name, sets.name FROM sets JOIN swl ON swl.id = sets.swllink_id"))
    return ids, lists, sources, names


def _emulator_orphans(status, tables, lists, sources, names):
    """Return ``{(table, area): rowids}`` of the emulator links and defaults."""

    orphans = {}
    if 'emu_conn' in tables:
        orphans['emu_conn', EMULATORS] = [
            rowid for rowid, swl, source in status.execute("SELECT rowid, swl, source FROM emu_conn")
            if (swl and swl not in lists) or (source and source not in sources)]
    if 'emu_default' in tables:
        known = {
            SCOPE_SET: lambda swl, name, _source: (swl, name) in names,
            SCOPE_SWL: lambda swl, _name, _source: swl in lists,
            SCOPE_SOURCE: lambda _swl, _name, source: source in sources,
        }
        orphans['emu_default', EMULATORS] = [
            rowid for rowid, scope, *key in status.execute(
                "SELECT rowid, scope, swl, set_name, source FROM emu_default")
            if scope in known and not known[scope](*key)]
    return orphans


def _find(status, umsa) -> _Orphans:
    """Compare the open status.db with ``umsa``, the result of :func:`_read_umsa`.

    A table an older status.db does not have yet is skipped.
    """

    ids, lists, sources, names = umsa
    tables = {row[0] for row in status.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    orphans = _Orphans()
    for table, (column, area) in _SET_TABLES.items():
        if table in tables:
            orphans.rows[table, area] = [
                rowid for rowid, set_id in status.execute(f"SELECT rowid, {column} FROM {table}")
                if set_id not in ids['sets']]
    if 'filter_selections' in tables:
        known = {category: {str(value) for value in ids[table]}
                 for category, table in _FILTER_TABLES.items()}
        orphans.rows['filter_selections', FILTERS] = [
            rowid for rowid, category, value in status.execute(
                "SELECT rowid, category, value FROM filter_selections")
            if category in known and value not in known[category]]
    orphans.rows.update(_emulator_orphans(status, tables, lists, sources, names))
    if 'gui_lastgames' in tables:
        history = HistoryRepository(status)
        games = history.load_lastgames()
        position = history.load_lastgames_position()
        kept = [game in ids['software'] for game in games]
        orphans.kept_lastgames = [game for game, keep in zip(games, kept) if keep]
        orphans.lastgames = len(games) - len(orphans.kept_lastgames)
        if position is not None and orphans.kept_lastgames:
            # A removed entry hands its place to the next one that is kept.
            orphans.lastgames_position = min(
                sum(kept[:position]), len(orphans.kept_lastgames) - 1)
    return orphans


def count_orphans(paths: CoreDataPaths) -> dict:
    """Return how many entries :func:`remove_orphans` would remove, by area of ``AREAS``.

    Both databases are only read. Without a status.db every count is 0.

    Raises:
        UmsaDatabaseUnusable: umsa.db has an empty table.
        sqlite3.Error: A database is damaged or umsa.db is missing.
    """

    umsa = _read_umsa(paths.umsa_db)
    if not paths.status_db.is_file():
        return dict.fromkeys(AREAS, 0)
    with closing(connect_sqlite_readonly(paths.status_db, row_factory=sqlite3.Row)) as status:
        return _find(status, umsa).counts()


def remove_orphans(paths: CoreDataPaths) -> dict:
    """Remove the entries umsa.db no longer has and return their number by area of ``AREAS``.

    One transaction: an error removes nothing and propagates like in
    :func:`count_orphans`.
    """

    umsa = _read_umsa(paths.umsa_db)
    if not paths.status_db.is_file():
        return dict.fromkeys(AREAS, 0)
    with closing(connect_sqlite(paths.status_db, row_factory=sqlite3.Row)) as status, \
            write_savepoint(status, "umsa_status_cleanup") as cursor:
        orphans = _find(status, umsa)
        for (table, _area), rowids in orphans.rows.items():
            cursor.executemany(
                f"DELETE FROM {table} WHERE rowid = ?", [(rowid,) for rowid in rowids])
        if orphans.lastgames:
            HistoryRepository(status).save_lastgames(
                orphans.kept_lastgames, orphans.lastgames_position)
    counts = orphans.counts()
    log(f"UMSA status cleanup: removed {counts}", level='info')
    return counts
