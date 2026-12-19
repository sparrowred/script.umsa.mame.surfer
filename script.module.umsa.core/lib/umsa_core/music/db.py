"""Read-only music queries of umsa.db and dat.db for the playlist and the music service.

Every function opens its own short-lived read-only connection (music threads)
and returns an empty result on a database error.
"""

from __future__ import annotations

import os
import sqlite3
from urllib.request import pathname2url

from ..dat_repository import DatRepository
from ..data_paths import CoreDataPaths
from ..logging import log
from ..music_lists import SPCSETS_LIST, VGMPLAY_LIST
from ..sqlite import connect_sqlite_readonly


def random_vgm_batch(db_path, limit=100):
    """Return up to ``limit`` random ``{'id', 'name', 'gamename'}`` sets of the vgmplay list.

    ``db_path`` is the Core data directory. Uses its own short-lived
    read-only connection; returns ``[]`` on a database error. Callers check
    which entries are playable.
    """

    db_paths = CoreDataPaths(os.path.abspath(db_path))
    try:
        db_conn = connect_sqlite_readonly(db_paths.umsa_db)
    except sqlite3.Error as error:
        log(f"UMSA database random_vgm_batch: open failed: {error}", level='warning')
        return []

    dbc = None
    try:
        dbc = db_conn.cursor()
        vgmplay_row = dbc.execute(
            "SELECT id FROM swl WHERE name = ?", (VGMPLAY_LIST,)).fetchone()
        if vgmplay_row is None:
            log("UMSA database random_vgm_batch: no vgmplay software list",
                level='warning')
            return []
        rows = dbc.execute(
            "SELECT id, name, gamename FROM sets \
             WHERE swllink_id = ? ORDER BY RANDOM() LIMIT ?",
            (vgmplay_row[0], limit)).fetchall()
    except sqlite3.Error as error:
        log(f"UMSA database random_vgm_batch: read failed: {error}",
            level='warning')
        return []
    finally:
        if dbc is not None:
            dbc.close()
        db_conn.close()

    return [{'id': row[0], 'name': row[1], 'gamename': row[2]} for row in rows]


def vgm_sets_by_ids(db_path, set_ids):
    """Return ``{set id: {'id', 'name', 'gamename'}}`` for the given set ids.

    ``db_path`` is the Core data directory. Uses its own short-lived
    read-only connection (VGM worker thread); ids missing from umsa.db are
    left out, a database error gives ``{}``.
    """

    ids = list(set_ids)
    if not ids:
        return {}
    db_paths = CoreDataPaths(os.path.abspath(db_path))
    try:
        db_conn = connect_sqlite_readonly(db_paths.umsa_db)
    except sqlite3.Error as error:
        log(f"UMSA database vgm_sets_by_ids: open failed: {error}", level='warning')
        return {}
    result = {}
    try:
        for start in range(0, len(ids), 500):
            block = ids[start:start + 500]
            placeholders = ",".join(["?"] * len(block))
            for row in db_conn.execute(
                    f"SELECT id, name, gamename FROM sets WHERE id IN ({placeholders})",
                    block):
                result[row[0]] = {'id': row[0], 'name': row[1], 'gamename': row[2]}
    except sqlite3.Error as error:
        log(f"UMSA database vgm_sets_by_ids: read failed: {error}", level='warning')
        return {}
    finally:
        db_conn.close()
    return result


_SID_ROW_COLUMNS = (
    "art.art_id, art.id, art.source, art.root_key, art.scan_unit, art.type, "
    "art.extension, art.relative_path, art.archive_member, sets.name, sets.gamename")
_SID_ROW_FROM = (
    "FROM art.art_set art JOIN sets ON sets.id = art.id "
    "WHERE art.source = 'gb64' AND art.type = 'soundtrack' AND art.extension = 'sid'")


def _open_sid_connection(db_path, caller):
    """Return a read-only umsa.db connection with artwork.db attached as ``art``, else ``None``.

    The caller closes the connection; a failure is logged with ``caller``.
    """

    db_paths = CoreDataPaths(os.path.abspath(db_path))
    connection = None
    try:
        connection = connect_sqlite_readonly(db_paths.umsa_db)
        uri = f"file:{pathname2url(os.fspath(db_paths.artwork_db))}?mode=ro"
        connection.execute("ATTACH DATABASE ? AS art", (uri,))
    except sqlite3.Error as error:
        log(f"UMSA database {caller}: open failed: {error}", level='warning')
        if connection is not None:
            connection.close()
        return None
    return connection


def random_sid_batch(db_path, limit=100, set_ids=None):
    """Return up to ``limit`` random GameBase64 SID rows, optionally of the sets ``set_ids``.

    ``db_path`` is the Core data directory. A row is the artwork row
    (``art_id``, ``id`` = ``set_id`` = set id, ``source``, ``root_key``, ``scan_unit``,
    ``type``, ``extension``, ``relative_path``, ``archive_member``) plus the
    set's ``name`` and ``gamename``, so it resolves like any artwork row.
    ``set_ids`` (any container of set ids; ``None`` = every set) is applied
    in Python, so its size has no SQLite variable limit. Uses its own
    short-lived read-only connection and returns ``[]`` on a database error.
    """

    connection = _open_sid_connection(db_path, "random_sid_batch")
    if connection is None:
        return []
    rows = []
    try:
        cursor = connection.execute(
            f"SELECT {_SID_ROW_COLUMNS} {_SID_ROW_FROM} ORDER BY RANDOM()")
        names = [column[0].split(".")[-1] for column in cursor.description]
        for values in cursor:
            row = dict(zip(names, values))
            if set_ids is not None and row['id'] not in set_ids:
                continue
            row['set_id'] = row['id']
            rows.append(row)
            if len(rows) >= limit:
                break
    except sqlite3.Error as error:
        log(f"UMSA database random_sid_batch: read failed: {error}", level='warning')
        return []
    finally:
        connection.close()
    return rows


def sid_set_ids(db_path, filter_join=(), filter_where=(), filter_params=()):
    """Return the ids of the sets with a GameBase64 SID that the filter clauses let through.

    ``filter_join``, ``filter_where`` and ``filter_params`` are the clauses of
    the game list filter (``Gamelist.filter_join`` ...); without conditions
    every set with a SID is returned. A database error gives an empty set.
    """

    connection = _open_sid_connection(db_path, "sid_set_ids")
    if connection is None:
        return set()
    join = " ".join(filter_join) if filter_where else ""
    where = f" AND {' AND '.join(filter_where)}" if filter_where else ""
    params = list(filter_params) if filter_where else []
    try:
        statement = (f"SELECT DISTINCT art.id FROM art.art_set art "
                     f"JOIN sets ON sets.id = art.id {join} "
                     f"WHERE art.source = 'gb64' AND art.type = 'soundtrack' "
                     f"AND art.extension = 'sid'{where}")
        return {row[0] for row in connection.execute(statement, params)}
    except sqlite3.Error as error:
        log(f"UMSA database sid_set_ids: read failed: {error}", level='warning')
        return set()
    finally:
        connection.close()


def random_spc_batch(db_path, limit=100, set_ids=None):
    """Return up to ``limit`` random ``{'id', 'name', 'gamename'}`` sets of the SPC list.

    ``db_path`` is the Core data directory. ``set_ids`` (any container of set
    ids; ``None`` = every set) is applied in Python, so its size has no SQLite
    variable limit. Uses its own short-lived read-only connection and returns
    ``[]`` on a database error. Callers check which sets have an archive.
    """

    db_paths = CoreDataPaths(os.path.abspath(db_path))
    try:
        connection = connect_sqlite_readonly(db_paths.umsa_db)
    except sqlite3.Error as error:
        log(f"UMSA database random_spc_batch: open failed: {error}", level='warning')
        return []
    rows = []
    try:
        cursor = connection.execute(
            "SELECT sets.id, sets.name, sets.gamename FROM sets "
            "WHERE sets.swllink_id IN (SELECT id FROM swl WHERE name = ?) "
            "ORDER BY RANDOM()", (SPCSETS_LIST,))
        for row in cursor:
            if set_ids is not None and row[0] not in set_ids:
                continue
            rows.append({'id': row[0], 'name': row[1], 'gamename': row[2]})
            if len(rows) >= limit:
                break
    except sqlite3.Error as error:
        log(f"UMSA database random_spc_batch: read failed: {error}", level='warning')
        return []
    finally:
        connection.close()
    return rows


def spc_set_ids(db_path, filter_join=(), filter_where=(), filter_params=()):
    """Return the ids of the SPC sets that the filter clauses let through.

    ``filter_join``, ``filter_where`` and ``filter_params`` are the clauses of
    the game list filter (``Gamelist.filter_join`` ...); without conditions
    every SPC set is returned. The list is selected by a subquery, because
    the filter may join ``swl`` itself. A database error gives an empty set.
    """

    db_paths = CoreDataPaths(os.path.abspath(db_path))
    try:
        connection = connect_sqlite_readonly(db_paths.umsa_db)
    except sqlite3.Error as error:
        log(f"UMSA database spc_set_ids: open failed: {error}", level='warning')
        return set()
    join = " ".join(filter_join) if filter_where else ""
    where = f" AND {' AND '.join(filter_where)}" if filter_where else ""
    params = [SPCSETS_LIST] + (list(filter_params) if filter_where else [])
    try:
        statement = (f"SELECT DISTINCT sets.id FROM sets {join} "
                     f"WHERE sets.swllink_id IN (SELECT id FROM swl WHERE name = ?){where}")
        return {row[0] for row in connection.execute(statement, params)}
    except sqlite3.Error as error:
        log(f"UMSA database spc_set_ids: read failed: {error}", level='warning')
        return set()
    finally:
        connection.close()


def read_sid_lengths(db_path, sid_path) -> tuple:
    """Return the song lengths of ``sid_path`` from dat.db, ``()`` when unknown.

    ``db_path`` is the Core data directory. Uses its own short-lived
    read-only connection (SID ticker and monitor threads); a database error
    gives ``()``.
    """

    paths = CoreDataPaths(os.path.abspath(db_path))
    try:
        connection = connect_sqlite_readonly(paths.dat_db, row_factory=sqlite3.Row)
    except sqlite3.Error as error:
        log(f"UMSA dat read_sid_lengths: open failed: {error}", level='warning')
        return ()
    try:
        return DatRepository(connection).get_sid_tune(sid_path) or ()
    except sqlite3.Error as error:
        log(f"UMSA dat read_sid_lengths: read failed: {error}", level='warning')
        return ()
    finally:
        connection.close()
