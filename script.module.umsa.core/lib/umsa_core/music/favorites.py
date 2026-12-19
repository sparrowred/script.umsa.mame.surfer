"""Save or remove a favourite VGM track, SID tune or SPC track of the music playback.

Every call opens its own status.db connection (``umsa_core.music.vgm_favorites``), so
it may run on any thread.
"""

from ..music.vgm_favorites import (
    add_vgm_favorite,
    remove_vgm_favorite,
    toggle_sid_favorite,
    toggle_spc_favorite,
)

NOTICE_FAVORITE_ADDED = 'favorite_added'
NOTICE_FAVORITE_REMOVED = 'favorite_removed'
NOTICE_FAVORITE_EXISTS = 'favorite_exists'


def toggle_favorite(db_path, kind, set_id, member, tune=None, remove=False):
    """Change the favourite of one title and return the ``NOTICE_FAVORITE_*`` event.

    A VGM track (``kind`` ``'vgm'``) is saved, or removed when ``remove`` is
    true (a favourites-only playlist); saving one that is a favourite already
    gives ``NOTICE_FAVORITE_EXISTS``. A SID tune (``'sid'``) or SPC track
    (``'spc'``) is toggled.

    Args:
        db_path: The Core data directory.
        kind: ``'vgm'``, ``'sid'`` or ``'spc'``.
        set_id: The set id of the title in umsa.db.
        member: The file in the zip or RSN; for a SID the SID path.
        tune: The 1-based tune of a SID; unused otherwise.
        remove: Remove a VGM track instead of saving it.

    Raises:
        sqlite3.Error: status.db could not be written.
        ValueError: ``kind`` is none of the three.
    """

    if kind == 'vgm':
        if remove:
            remove_vgm_favorite(db_path, set_id, member)
            return NOTICE_FAVORITE_REMOVED
        if add_vgm_favorite(db_path, set_id, member):
            return NOTICE_FAVORITE_ADDED
        return NOTICE_FAVORITE_EXISTS
    if kind == 'sid':
        added = toggle_sid_favorite(db_path, set_id, member, tune)
    elif kind == 'spc':
        added = toggle_spc_favorite(db_path, set_id, member)
    else:
        raise ValueError(f"no favourites of kind {kind!r}")
    return NOTICE_FAVORITE_ADDED if added else NOTICE_FAVORITE_REMOVED
