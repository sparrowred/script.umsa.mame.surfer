"""Favourite VGM tracks, SID tunes and SPC tracks of the random playback (status.db).

The VGM worker, the SID ticker and the Kodi monitor thread may not use the ``DBMod``
connections (they belong to the GUI thread), so every call opens its own
short-lived connection to the databases of the Core data directory.
"""

import os
import sqlite3

from ..data_paths import CoreDataPaths
from ..logging import log
from ..sqlite import connect_sqlite
from ..status_repository import StatusRepository
from .db import vgm_sets_by_ids


def favorite_tracks(tracklist, members):
    """Return the set of 1-based tracks of ``tracklist`` whose member is a favourite.

    A favourite whose member is no longer in the zip marks nothing.
    """

    wanted = set(members)
    return {number for number, member in enumerate(tracklist, start=1) if member in wanted}


def _status_repository(db_path):
    """Return a ``StatusRepository`` on a new status.db connection (caller closes it)."""

    paths = CoreDataPaths(os.path.abspath(db_path))
    return StatusRepository(connect_sqlite(paths.status_db, row_factory=sqlite3.Row))


def load_vgm_favorites(db_path):
    """Return the favourite VGM tracks as ``{'id', 'name', 'gamename', 'member'}``.

    ``id`` is the set id, ``member`` the track's file in the zip. Favourites
    whose set is missing from umsa.db are left out; a database error gives
    ``[]``.
    """

    try:
        repository = _status_repository(db_path)
        try:
            rows = repository.get_vgm_favorites()
        finally:
            repository.connection.close()
    except sqlite3.Error as error:
        log(f"UMSA vgm favourites: read failed: {error}", level='warning')
        return []
    sets = vgm_sets_by_ids(db_path, {row['set_id'] for row in rows})
    favorites = []
    for row in rows:
        vgm_set = sets.get(row['set_id'])
        if vgm_set is None:
            log(f"UMSA vgm favourites: skipping stale favourite set_id={row['set_id']}",
                level='debug')
            continue
        favorites.append(dict(vgm_set, member=row['member']))
    return favorites


def is_favorite(db_path, kind, set_id, member, tune=None):
    """Return whether a title is a favourite; ``False`` on a database error.

    Args:
        kind: ``'vgm'``, ``'sid'`` or ``'spc'``.
        member: The file in the zip or RSN; for a SID the SID path.
        tune: The 1-based tune of a SID; unused otherwise.
    """

    try:
        repository = _status_repository(db_path)
        try:
            if kind == 'sid':
                return tune in repository.get_sid_favorite_tunes(set_id, member)
            if kind == 'spc':
                return member in repository.get_spc_favorite_members(set_id)
            return member in repository.get_vgm_favorite_members(set_id)
        finally:
            repository.connection.close()
    except sqlite3.Error as error:
        log(f"UMSA {kind} favourites: read failed: {error}", level='warning')
        return False


def add_vgm_favorite(db_path, set_id, member):
    """Save a favourite VGM track; ``False`` if it is a favourite already.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        return repository.add_vgm_favorite(set_id, member)
    finally:
        repository.connection.close()


def remove_vgm_favorite(db_path, set_id, member):
    """Remove a favourite VGM track (no error when it is none).

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        repository.delete_vgm_favorite(set_id, member)
    finally:
        repository.connection.close()


def load_sid_favorites(db_path):
    """Return the favourite SID tunes as ``{'set_id', 'sid_path', 'tune'}``; ``[]`` on a database error."""

    try:
        repository = _status_repository(db_path)
        try:
            rows = repository.get_sid_favorites()
        finally:
            repository.connection.close()
    except sqlite3.Error as error:
        log(f"UMSA sid favourites: read failed: {error}", level='warning')
        return []
    return [{'set_id': row['set_id'], 'sid_path': row['sid_path'], 'tune': row['tune']}
            for row in rows]


def toggle_sid_favorite(db_path, set_id, sid_path, tune):
    """Remove a favourite SID tune, or save it when it is none.

    Returns:
        ``True`` if the tune is a favourite afterwards.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        return repository.toggle_sid_favorite(set_id, sid_path, tune)
    finally:
        repository.connection.close()


def load_spc_favorites(db_path):
    """Return the favourite SPC tracks as ``{'set_id', 'member'}``; ``[]`` on a database error."""

    try:
        repository = _status_repository(db_path)
        try:
            return repository.list_spc_favorites()
        finally:
            repository.connection.close()
    except sqlite3.Error as error:
        log(f"UMSA spc favourites: read failed: {error}", level='warning')
        return []


def toggle_spc_favorite(db_path, set_id, member):
    """Remove a favourite SPC track, or save it when it is none.

    Returns:
        ``True`` if the track is a favourite afterwards.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        return repository.toggle_spc_favorite(set_id, member)
    finally:
        repository.connection.close()
