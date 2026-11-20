"""Playlist items of the video screensaver.

Metadata contract of a queued video: the software id travels in the ``Votes``
label (handoff to the frontend), the set id as ``umsa_set_id`` unique id
(history recording, Kodi 20 or newer).
"""

import xbmc
from umsa_core.history_repository import normalize_set_id

# InfoTagVideo.setUniqueID()/getUniqueID() exist only from Kodi 20; on Kodi 19
# the id never travels with the item and video history is not recorded, while
# the Votes-based handoff keeps working.
SET_ID_UNIQUE_TYPE = 'umsa_set_id'


def attach_set_id(video_item, set_id):
    """Attach the UMSA set id to a playlist item as ``umsa_set_id``.

    Returns:
        ``True`` when the value was written, ``False`` when Kodi lacks the
        unique-ID API (Kodi < 20), the id is invalid or the write failed;
        each case is logged and never raises.
    """

    try:
        normalized = normalize_set_id(set_id)
    except ValueError:
        xbmc.log(f"UMSA SSaver: not attaching invalid set id {set_id!r}", xbmc.LOGWARNING)
        return False
    try:
        video_tag = video_item.getVideoInfoTag()
    except (AttributeError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: no video info tag for set id: {error}", xbmc.LOGDEBUG)
        return False
    if video_tag is None or not hasattr(video_tag, 'setUniqueID'):
        xbmc.log(
            "UMSA SSaver: Kodi has no InfoTagVideo.setUniqueID (Kodi < 20); "
            "screensaver video history recording is unavailable",
            xbmc.LOGDEBUG)
        return False
    try:
        video_tag.setUniqueID(str(normalized), SET_ID_UNIQUE_TYPE)
    except (TypeError, ValueError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: could not attach umsa_set_id {normalized}: {error}", xbmc.LOGWARNING)
        return False
    return True


def read_set_id(video_tag):
    """Return the positive ``set_id`` carried by ``video_tag``, or ``None``.

    ``None`` means no recordable set id: Kodi < 20, no ``umsa_set_id`` value,
    or an invalid one (logged).
    """

    if video_tag is None or not hasattr(video_tag, 'getUniqueID'):
        return None
    try:
        raw = video_tag.getUniqueID(SET_ID_UNIQUE_TYPE)
    except (TypeError, ValueError, RuntimeError) as error:
        xbmc.log(f"UMSA SSaver: could not read umsa_set_id: {error}", xbmc.LOGWARNING)
        return None
    if raw is None or raw == '':
        return None
    try:
        return normalize_set_id(raw)
    except ValueError:
        xbmc.log(f"UMSA SSaver: ignoring invalid umsa_set_id {raw!r}", xbmc.LOGWARNING)
        return None


def read_software_id(video_tag):
    """Return the software id carried in the video ``Votes`` label, or ``None``.

    ``Votes`` holds the software id (``sets.softwarelink_id``) for the
    context-menu handoff and never the set id.
    """

    if video_tag is None or not hasattr(video_tag, 'getVotes'):
        return None
    try:
        return int(video_tag.getVotes())
    except (TypeError, ValueError):
        return None


def build_video_item(art, machine_pic, snapshot, attach, gui):
    """Return the playlist item of a video.

    Kodi has no free fields, so the machine picture travels as trailer and
    the left picture as director.
    """

    video_item = gui.ListItem(art['gamename'])
    video_item.setInfo('video', {
        'Title': art['gamename'],
        'Genre': "{}, {}".format(art['year'], art['maker']),
        'Trailer': machine_pic,
        'Director': snapshot,
        'Votes': art['s_id']})
    # The playback callback records history from the set id; a logged no-op on Kodi < 20.
    attach(video_item, art.get('id'))
    return video_item
