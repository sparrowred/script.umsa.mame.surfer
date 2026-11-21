"""Favourite VGM tracks of the random playback (status.db ``vgm_favorites``).

The VGM worker and the Kodi monitor thread may not use the ``DBMod``
connections (they belong to the GUI thread), so every call opens its own
short-lived connection to the databases of the Core data directory.
"""

import os
import sqlite3

from .data_paths import CoreDataPaths
from .game_repository import vgm_sets_by_ids
from .logging import log
from .sqlite import connect_sqlite
from .status_repository import StatusRepository


def resolve_favorite_track(tracklist, track, member):
    """Return the 1-based track of a saved favourite in ``tracklist``, or ``None``.

    The saved member name wins (the zip order may change); without it the
    saved track number counts while the zip has that many tracks.
    """

    if member in tracklist:
        return tracklist.index(member) + 1
    return track if 1 <= track <= len(tracklist) else None


def favorite_tracks(tracklist, rows):
    """Return the set of 1-based tracks of ``tracklist`` that are favourites.

    ``rows`` carry ``track`` and ``member``
    (``StatusRepository.get_vgm_favorites_for_set``).
    """

    tracks = {resolve_favorite_track(tracklist, row['track'], row['member']) for row in rows}
    tracks.discard(None)
    return tracks


def _status_repository(db_path):
    """Return a ``StatusRepository`` on a new status.db connection (caller closes it)."""

    paths = CoreDataPaths(os.path.abspath(db_path))
    return StatusRepository(connect_sqlite(paths.status_db, row_factory=sqlite3.Row))


def load_vgm_favorites(db_path):
    """Return the favourite VGM tracks as ``{'id', 'name', 'gamename', 'track', 'member'}``.

    ``id`` is the set id, ``track`` the saved track number. Favourites whose
    set is missing from umsa.db are left out; a database error gives ``[]``.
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
        favorites.append(dict(vgm_set, track=row['track'], member=row['member']))
    return favorites


def add_vgm_favorite(db_path, set_id, track, member):
    """Save a favourite VGM track; ``False`` if it is a favourite already.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        return repository.add_vgm_favorite(set_id, track, member)
    finally:
        repository.connection.close()


def remove_vgm_favorite(db_path, set_id, track):
    """Remove a favourite VGM track (no error when it is none).

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    repository = _status_repository(db_path)
    try:
        repository.delete_vgm_favorite(set_id, track)
    finally:
        repository.connection.close()
