"""Recording of the screensaver display history.

Writes the shown set into the shared Core history, once per completed
artwork render and once per started video. A missing or invalid set id is
ignored and a failing write is logged; neither breaks the screensaver.
"""

from umsa_core.history_repository import normalize_set_id

IMAGE_LOG_PREFIX = "UMSA SSaver"
VIDEO_LOG_PREFIX = "UMSA SSaver Player"


def record_display(ggdb, art, kodi, log_prefix=IMAGE_LOG_PREFIX):
    """Record the displayed set in the shared screensaver history.

    A missing or invalid ``set_id`` is ignored; database failures are
    logged and never break rendering. Returns ``True`` only when the
    history write succeeded.
    """

    set_id = art.get('id') if art else None
    software_id = art.get('s_id') if art else None
    try:
        normalized_set_id = normalize_set_id(set_id)
    except ValueError:
        kodi.log(
            f"{log_prefix}: no valid set id for history: {set_id!r}",
            kodi.LOGWARNING)
        return False
    try:
        ggdb.history.record_screensaver_display(
            normalized_set_id, software_id)
    except Exception as error:  # noqa: BLE001 - history must never break rendering
        kodi.log(
            f"{log_prefix}: history recording failed: {error}",
            kodi.LOGWARNING)
        return False
    kodi.log(
        f"{log_prefix}: recorded screensaver history for set {normalized_set_id}",
        kodi.LOGDEBUG)
    return True


def record_video_display(ggdb, video_tag, kodi, read_set_id, read_software_id,
                         log_prefix=VIDEO_LOG_PREFIX):
    """Record the video that is played in the video screensaver.

    The set id comes from the ``umsa_set_id`` unique id (Kodi 20 or newer),
    the software id from ``Votes``. Missing metadata or database handle are
    logged and return ``False``; the database write itself may raise, the
    caller keeps the screensaver running.
    """

    if video_tag is None or not hasattr(video_tag, 'getUniqueID'):
        kodi.log(
            f"{log_prefix}: video history recording unavailable "
            "(Kodi has no InfoTagVideo.getUniqueID)",
            kodi.LOGWARNING)
        return False
    set_id = read_set_id(video_tag)
    if set_id is None:
        kodi.log(
            f"{log_prefix}: no valid umsa_set_id in video "
            "metadata, history not recorded",
            kodi.LOGWARNING)
        return False
    software_id = read_software_id(video_tag)

    if ggdb is None:
        kodi.log(
            f"{log_prefix}: no database handle, history not recorded",
            kodi.LOGWARNING)
        return False
    ggdb.history.record_screensaver_display(set_id, software_id)
    kodi.log(
        f"{log_prefix}: recorded screensaver history for "
        f"set {set_id}",
        kodi.LOGDEBUG)
    return True


def playback_token(player, instance):
    """Return an identity for the current playback instance, or ``None``.

    Combines instance counter, playlist position and playing file, so
    duplicate ``onAVStarted`` callbacks collapse to one record while a
    later playback of the same set is recorded again.
    """

    try:
        position = player.parent.saver.playlist.getposition()
    except (AttributeError, TypeError, ValueError, RuntimeError):
        position = None
    try:
        playing_file = player.getPlayingFile()
    except RuntimeError:
        playing_file = None
    if position is None and playing_file is None:
        return None
    return (instance, position, playing_file)


class PlaybackHistoryGuard:
    """Remember the playback instance whose history was already written."""

    def __init__(self):
        self.recorded_token = None

    def claim(self, token):
        """Return ``True`` when the token was not handled yet.

        The token is remembered either way, so a second callback for the
        same playback is rejected.
        """

        if token is not None and token == self.recorded_token:
            return False
        self.recorded_token = token
        return True


def record_video_playback(player, guard, kodi, read_set_id, read_software_id,
                          log_prefix=VIDEO_LOG_PREFIX):
    """Record the video of the current playback instance.

    Only in the video mode and once per playback instance. A missing
    ``umsa_set_id`` (Kodi < 20 has no unique-ID API) or database handle is
    logged; the database write may raise and is caught by the caller.
    """

    saver = getattr(player.parent, 'saver', None)
    if saver is None or saver.running != 'videos':
        return False

    token = playback_token(player, player._playback_instance)
    if not guard.claim(token):
        kodi.log(
            f"{log_prefix}: onAVStarted duplicate for the current "
            "playback instance, not recording again",
            kodi.LOGDEBUG)
        return False
    # The instance counts as handled even when no record can be written.
    kodi.log(f"{log_prefix}: onAVStarted", kodi.LOGDEBUG)
    try:
        video_tag = player.getVideoInfoTag()
    except (AttributeError, RuntimeError) as error:
        kodi.log(
            f"{log_prefix}: no video info tag yet: {error}",
            kodi.LOGWARNING)
        return False
    ggdb = getattr(getattr(player.parent, 'umsa', None), 'ggdb', None)
    return record_video_display(
        ggdb, video_tag, kodi, read_set_id, read_software_id, log_prefix)
