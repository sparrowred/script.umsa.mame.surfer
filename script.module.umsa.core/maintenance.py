"""Maintenance actions of the settings: ``RunScript(script.module.umsa.core,<command>)``.

Deletes databases, cleans status.db up and retries the legacy import of history
and filters, each after a confirmation. A running frontend holds umsa.db and
status.db open, so it is asked to close first; with a running screensaver
nothing runs. Also stops the music of the music service and creates the Kodi
favourite of the music player.
"""

import os
import sqlite3
import sys

import xbmc
import xbmcaddon
import xbmcgui

ADDON = xbmcaddon.Addon(id="script.module.umsa.core")
sys.path.append(os.path.join(ADDON.getAddonInfo("path"), "lib"))

# Imported after the lib path is on sys.path.
from umsa_core.data_paths import (
    MAINTENANCE_COMMANDS,
    maintenance_targets,
)
from umsa_core.history_import import retry_import
from umsa_core.sqlite import connect_sqlite
from umsa_core.status_cleanup import AREAS, count_orphans, remove_orphans
from umsa_core.status_migrations import apply_migrations
from umsa_core.window_properties import MUSIC_COMMAND_STOP_ALL
from umsa_core_kodi import (
    STOP_MUSIC_COMMAND,
    add_music_player_favourite,
    get_core_data_paths,
    is_frontend_running,
    is_screensaver_running,
    request_frontend_close,
    send_music_command,
)

S_HEADING = 30400
S_DESC_UMSA_DB = 30401
S_DESC_STATUS_DB = 30402
S_DESC_MEDIA_DB = 30403
S_DELETE_QUESTION = 30404
S_FRONTEND_WILL_CLOSE = 30405
S_DELETE_ANYWAY = 30406
S_NOTHING_TO_CLEAN = 30407
S_STOP_SCREENSAVER = 30408
S_DELETE_FAILED = 30409
S_DELETED = 30410
S_NOTHING_TO_DELETE = 30411
S_RETRY_QUESTION = 30412
S_RETRY_ANYWAY = 30413
S_IMPORT_COMPLETED = 30414
S_IMPORT_COMPLETED_DISCARDS = 30415
S_IMPORT_NOTHING = 30416
S_IMPORT_NOT_COMPLETED = 30417
S_IMPORT_FAILED = 30418
S_DISCARDED = 30419
S_NOT_REMOVED = 30420
S_MUSIC_PLAYER_TITLE = 30421
S_FAVOURITE_CREATED = 30422
S_FAVOURITE_FAILED = 30423
S_CLEAN_QUESTION = 30451
S_CLEAN_PARTS = 30452
S_CLEAN_ANYWAY = 30453
S_CLEANED = 30454
S_CLEAN_FAILED = 30455
S_DELETE_STATUS_QUESTION = 30456

ADD_MUSIC_PLAYER_FAVOURITE_COMMAND = "add_music_player_favourite"
MUSIC_COMMANDS = (STOP_MUSIC_COMMAND, ADD_MUSIC_PLAYER_FAVOURITE_COMMAND)

DESCRIPTIONS = {
    "delete_umsa_db": S_DESC_UMSA_DB,
    "delete_status_db": S_DESC_STATUS_DB,
    "delete_media_db": S_DESC_MEDIA_DB,
}
IMPORT_OUTCOMES = {
    "completed": S_IMPORT_COMPLETED,
    "completed_discards": S_IMPORT_COMPLETED_DISCARDS,
    "completed_no_source": S_IMPORT_NOTHING,
}
CLOSE_TIMEOUT = 10.0
CLOSE_POLL = 0.5


def _tr(string_id, *args):
    """Return the localized text ``string_id`` with ``args`` filled in."""

    text = ADDON.getLocalizedString(string_id)
    if not args:
        return text
    try:
        return text.format(*args)
    except (IndexError, KeyError, ValueError) as error:
        # A broken translation must not stop the maintenance action.
        _log(f"text {string_id} has bad placeholders: {error}", xbmc.LOGWARNING)
        return text


def _log(message, level=xbmc.LOGINFO):
    """Write ``message`` to the Kodi log."""
    xbmc.log(f"UMSA maintenance: {message}", level)


def _confirm(dialog, monitor, question, anyway):
    """Ask ``question`` and close a running frontend; return whether the action may run.

    When the frontend does not close, the question ``anyway`` decides.
    """

    heading = _tr(S_HEADING)
    frontend = is_frontend_running()
    if frontend:
        question = _tr(S_FRONTEND_WILL_CLOSE, question)
    if not dialog.yesno(heading, question):
        return False
    return (not frontend or _wait_for_frontend_close(monitor)
            or dialog.yesno(heading, anyway))


def _wait_for_frontend_close(monitor):
    """Ask the frontend to close; return ``True`` once it is gone.

    Waits at most ``CLOSE_TIMEOUT`` seconds; a Kodi abort returns ``False``.
    """

    request_frontend_close()
    waited = 0.0
    while waited < CLOSE_TIMEOUT:
        if not is_frontend_running():
            return True
        if monitor.waitForAbort(CLOSE_POLL):
            return False
        waited += CLOSE_POLL
    return not is_frontend_running()


def _delete(paths):
    """Delete ``paths``; return ``(deleted names, failed names)``.

    The exception of a failed file goes to the log only.
    """

    deleted, failed = [], []
    for path in paths:
        try:
            os.remove(path)
            deleted.append(os.path.basename(path))
        except FileNotFoundError:
            pass
        except OSError as error:
            name = os.path.basename(path)
            _log(f"could not delete {name}: {error!r}", xbmc.LOGERROR)
            failed.append(name)
    return deleted, failed


def _clean_status(dialog, monitor):
    """Remove the entries of status.db that umsa.db no longer has, after a question with their number.

    Returns ``True`` when entries were removed.
    """

    paths = get_core_data_paths(create=False)
    try:
        counts = count_orphans(paths)
        if not any(counts.values()):
            dialog.notification(_tr(S_HEADING), _tr(S_NOTHING_TO_CLEAN),
                                xbmcgui.NOTIFICATION_INFO, 4000)
            return False
        question = "[CR]".join([
            _tr(S_CLEAN_QUESTION, sum(counts.values())),
            _tr(S_CLEAN_PARTS, *(counts[area] for area in AREAS))])
        if not _confirm(dialog, monitor, question, _tr(S_CLEAN_ANYWAY)):
            return False
        removed = remove_orphans(paths)
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        _log(f"clean_status failed: {exc!r}", xbmc.LOGERROR)
        dialog.notification(_tr(S_HEADING), _tr(S_CLEAN_FAILED),
                            xbmcgui.NOTIFICATION_ERROR, 6000)
        return False
    _log(f"clean_status: removed {removed}")
    dialog.notification(_tr(S_HEADING), _tr(S_CLEANED, sum(removed.values())),
                        xbmcgui.NOTIFICATION_INFO, 4000)
    return True


def _retry_import(dialog):
    """Retry the failed legacy import and notify the result.

    Returns ``True`` when the import completed. Exception texts, the status
    word and ``result.error`` go to the log only, never into a notification.
    """

    paths = get_core_data_paths(create=False)
    try:
        connection = connect_sqlite(paths.status_db)
        connection.row_factory = sqlite3.Row
        try:
            apply_migrations(connection)
            result = retry_import(connection, paths)
        finally:
            connection.close()
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        _log(f"retry_import failed: {exc!r}", xbmc.LOGERROR)
        dialog.notification(_tr(S_HEADING), _tr(S_IMPORT_FAILED),
                            xbmcgui.NOTIFICATION_ERROR, 6000)
        return False

    _log(f"retry_import -> {result}")
    outcome = IMPORT_OUTCOMES.get(result.status)
    message = _tr(outcome if outcome else S_IMPORT_NOT_COMPLETED)
    if result.discarded:
        message += " " + _tr(S_DISCARDED, ", ".join(result.discarded))
    if outcome:
        if result.pending_cleanup:
            remaining = ", ".join(os.path.basename(path) for path in result.pending_cleanup)
            message += " " + _tr(S_NOT_REMOVED, remaining)
        dialog.notification(_tr(S_HEADING), message, xbmcgui.NOTIFICATION_INFO, 5000)
        return True
    dialog.notification(_tr(S_HEADING), message, xbmcgui.NOTIFICATION_ERROR, 6000)
    return False


def _add_music_player_favourite(dialog):
    """Create the Kodi favourite of the music player and notify the result."""

    if add_music_player_favourite():
        dialog.notification(_tr(S_HEADING), _tr(S_FAVOURITE_CREATED, _tr(S_MUSIC_PLAYER_TITLE)),
                            xbmcgui.NOTIFICATION_INFO, 4000)
        return True
    dialog.notification(_tr(S_HEADING), _tr(S_FAVOURITE_FAILED),
                        xbmcgui.NOTIFICATION_ERROR, 6000)
    return False


def _run_music_command(command, dialog):
    """Stop the music of the music service, or create the favourite of the music player."""

    if command == STOP_MUSIC_COMMAND:
        # No dialog, no confirmation: whoever runs it wants the music off at once.
        return send_music_command(MUSIC_COMMAND_STOP_ALL)
    return _add_music_player_favourite(dialog or xbmcgui.Dialog())


def run(command, dialog=None, monitor=None):
    """Run one maintenance ``command``.

    Returns ``True`` if files were deleted, entries were removed, the legacy
    import completed, the stop command was sent or the favourite was created.
    """

    if command in MUSIC_COMMANDS:
        return _run_music_command(command, dialog)
    dialog = dialog or xbmcgui.Dialog()
    monitor = monitor or xbmc.Monitor()

    if command not in MAINTENANCE_COMMANDS:
        _log(f"unknown command {command!r}", xbmc.LOGWARNING)
        return False
    if is_screensaver_running():
        dialog.notification(_tr(S_HEADING), _tr(S_STOP_SCREENSAVER),
                            xbmcgui.NOTIFICATION_WARNING, 4000)
        return False

    if command == "clean_status":
        return _clean_status(dialog, monitor)
    if command == "retry_import":
        return (_confirm(dialog, monitor, _tr(S_RETRY_QUESTION), _tr(S_RETRY_ANYWAY))
                and _retry_import(dialog))

    what = _tr(DESCRIPTIONS[command])
    question = _tr(S_DELETE_STATUS_QUESTION if command == "delete_status_db"
                   else S_DELETE_QUESTION, what)
    if not _confirm(dialog, monitor, question, _tr(S_DELETE_ANYWAY, what)):
        return False

    heading = _tr(S_HEADING)
    targets = maintenance_targets(get_core_data_paths(create=False), command)
    deleted, failed = _delete(targets)
    _log(f"{command}: deleted {deleted}, failed {failed}")
    if failed:
        dialog.notification(heading, _tr(S_DELETE_FAILED, ", ".join(failed)),
                            xbmcgui.NOTIFICATION_ERROR, 6000)
    elif deleted:
        dialog.notification(heading, _tr(S_DELETED, ", ".join(deleted)),
                            xbmcgui.NOTIFICATION_INFO, 4000)
    else:
        dialog.notification(heading, _tr(S_NOTHING_TO_DELETE),
                            xbmcgui.NOTIFICATION_INFO, 4000)
    return bool(deleted)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "")
