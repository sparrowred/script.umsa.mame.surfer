"""Playlist items of the video screensaver.

Metadata contract of a queued video: set id and software id travel as the
unique ids ``umsa_set_id`` and ``umsa_software_id``; the machine picture as
trailer, the left picture as first director and ``"<year>, <company>"`` (plus
`` · <system>`` when known) as first genre (Kodi has no free fields).
"""

import xbmc
from umsa_core.history_repository import normalize_set_id

SET_ID_UNIQUE_TYPE = 'umsa_set_id'
SOFTWARE_ID_UNIQUE_TYPE = 'umsa_software_id'


def _attach_unique_id(video_tag, value, unique_type):
    """Write ``value`` as the unique id ``unique_type`` of ``video_tag``.

    Returns:
        ``True`` when the value was written, ``False`` when it is invalid or
        the write failed; each case is logged and never raises.
    """

    try:
        # Set ids and software ids follow the same rule: positive integers.
        normalized = normalize_set_id(value)
    except ValueError:
        xbmc.log(f"UMSA SSaver: not attaching invalid {unique_type} {value!r}", xbmc.LOGWARNING)
        return False
    try:
        video_tag.setUniqueID(str(normalized), unique_type)
    except (TypeError, ValueError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: could not attach {unique_type} {normalized}: {error}", xbmc.LOGWARNING)
        return False
    return True


def _attach_to_item(video_item, value, unique_type):
    """Attach ``value`` as the unique id ``unique_type`` of ``video_item``.

    Returns:
        ``False`` (logged, never raises) when the item has no video tag, the
        value is invalid or the write failed.
    """

    try:
        video_tag = video_item.getVideoInfoTag()
    except (AttributeError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: no video info tag for {unique_type}: {error}", xbmc.LOGDEBUG)
        return False
    return _attach_unique_id(video_tag, value, unique_type)


def attach_set_id(video_item, set_id):
    """Attach the UMSA set id to a playlist item as ``umsa_set_id``.

    Returns:
        ``True`` when the value was written, ``False`` when the item has no
        video tag, the id is invalid or the write failed; each case is logged
        and never raises.
    """

    return _attach_to_item(video_item, set_id, SET_ID_UNIQUE_TYPE)


def attach_software_id(video_item, software_id):
    """Attach the software id (``sets.softwarelink_id``) as ``umsa_software_id``.

    Returns:
        The same as :func:`attach_set_id`.
    """

    return _attach_to_item(video_item, software_id, SOFTWARE_ID_UNIQUE_TYPE)


def _read_unique_id(video_tag, unique_type):
    """Return the positive id stored as ``unique_type`` in ``video_tag``, or ``None``.

    ``None`` for no tag, no value, or an unreadable or invalid one (logged).
    """

    if video_tag is None:
        return None
    try:
        raw = video_tag.getUniqueID(unique_type)
    except (TypeError, ValueError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: could not read {unique_type}: {error}", xbmc.LOGWARNING)
        return None
    if raw is None or raw == '':
        return None
    try:
        return normalize_set_id(raw)
    except ValueError:
        xbmc.log(f"UMSA SSaver: ignoring invalid {unique_type} {raw!r}", xbmc.LOGWARNING)
        return None


def read_set_id(video_tag):
    """Return the positive ``umsa_set_id`` of ``video_tag``; ``None`` when missing or invalid."""

    return _read_unique_id(video_tag, SET_ID_UNIQUE_TYPE)


def read_software_id(video_tag):
    """Return the positive ``umsa_software_id`` of ``video_tag``; ``None`` when missing or invalid."""

    return _read_unique_id(video_tag, SOFTWARE_ID_UNIQUE_TYPE)


def build_video_item(art, machine_pic, snapshot, gui):
    """Return the playlist item of a video with the metadata of the module contract.

    The playback callback records the history from the set id, the context
    menu hands the software id to the frontend.
    """

    video_item = gui.ListItem(art['gamename'])
    video_tag = video_item.getVideoInfoTag()
    video_tag.setTitle(art['gamename'])
    genre = f"{art['year']}, {art['company']}"
    if art.get('system_abbr'):
        genre = f"{genre} \u00b7 {art['system_abbr']}"
    video_tag.setGenres([genre])
    video_tag.setTrailer(machine_pic or '')
    video_tag.setDirectors([snapshot] if snapshot else [])
    attach_set_id(video_item, art.get('id'))
    attach_software_id(video_item, art.get('s_id'))
    return video_item
