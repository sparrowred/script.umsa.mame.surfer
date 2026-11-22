"""Maintenance actions of the settings: ``RunScript(script.module.umsa.core,<command>)``.

Deletes databases and retries the legacy import of history and filters, each
after a confirmation. A running frontend holds umsa.db and status.db open, so
it is asked to close first; with a running screensaver nothing runs.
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
from umsa_core.status_migrations import apply_migrations
from umsa_core_kodi import (
    get_core_data_paths,
    is_frontend_running,
    is_screensaver_running,
    request_frontend_close,
)

HEADING = "UMSA maintenance"
DESCRIPTIONS = {
    "delete_umsa_db": "the UMSA database (umsa.db)",
    "delete_status_db": "the status database (status.db: history, filters, emulators)",
    "delete_media_db": "the artwork and support info (artwork.db, dat.db)",
}
CLOSE_TIMEOUT = 10.0
CLOSE_POLL = 0.5


def _log(message, level=xbmc.LOGINFO):
    """Write ``message`` to the Kodi log."""
    xbmc.log(f"UMSA maintenance: {message}", level)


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
    """Delete ``paths``; return ``(deleted names, error messages)``."""

    deleted, errors = [], []
    for path in paths:
        try:
            os.remove(path)
            deleted.append(os.path.basename(path))
        except FileNotFoundError:
            pass
        except OSError as error:
            errors.append(f"{os.path.basename(path)}: {error}")
    return deleted, errors


def _retry_import(dialog):
    """Retry the failed legacy import and notify the result.

    Returns ``True`` when the import completed. Exception texts and
    ``result.error`` go to the log only, never into a notification.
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
        dialog.notification(HEADING, "Import retry failed, see the Kodi log",
                            xbmcgui.NOTIFICATION_ERROR, 6000)
        return False

    _log(f"retry_import -> {result}")
    if result.status in ("completed", "completed_discards", "completed_no_source"):
        message = f"Import retried: {result.status}"
        if result.discarded:
            message += "; discarded: " + ", ".join(result.discarded)
        if result.pending_cleanup:
            remaining = ", ".join(os.path.basename(path) for path in result.pending_cleanup)
            message += f"; not removed: {remaining}"
        dialog.notification(HEADING, message, xbmcgui.NOTIFICATION_INFO, 5000)
        return True

    message = f"Import retry did not complete: {result.status}"
    if result.discarded:
        message += "; discarded: " + ", ".join(result.discarded)
    dialog.notification(HEADING, message, xbmcgui.NOTIFICATION_ERROR, 6000)
    return False


def run(command, dialog=None, monitor=None):
    """Run one maintenance ``command``.

    Returns ``True`` if files were deleted or the legacy import completed.
    """

    dialog = dialog or xbmcgui.Dialog()
    monitor = monitor or xbmc.Monitor()

    if command not in MAINTENANCE_COMMANDS:
        _log(f"unknown command {command!r}", xbmc.LOGWARNING)
        return False
    if command == "clean_status":
        dialog.notification(HEADING, "Clean up status: not implemented yet",
                            xbmcgui.NOTIFICATION_INFO, 4000)
        return False

    if is_screensaver_running():
        dialog.notification(HEADING, "Stop the screensaver first",
                            xbmcgui.NOTIFICATION_WARNING, 4000)
        return False

    frontend = is_frontend_running()
    if command == "retry_import":
        question = "Retry the import of history and filters from the old add-on?"
        if frontend:
            question = f"UMSA is running and will be closed.[CR]{question}"
        if not dialog.yesno(HEADING, question):
            return False
        if (frontend and not _wait_for_frontend_close(monitor)
                and not dialog.yesno(
                    HEADING, "UMSA did not close.[CR]Retry the import anyway?")):
            return False
        return _retry_import(dialog)

    what = DESCRIPTIONS[command]
    question = f"Delete {what}?"
    if frontend:
        question = f"UMSA is running and will be closed.[CR]{question}"
    if not dialog.yesno(HEADING, question):
        return False

    if (frontend and not _wait_for_frontend_close(monitor)
            and not dialog.yesno(HEADING, f"UMSA did not close.[CR]Delete {what} anyway?")):
        return False

    targets = maintenance_targets(get_core_data_paths(create=False), command)
    deleted, errors = _delete(targets)
    _log(f"{command}: deleted {deleted}, errors {errors}")
    if errors:
        dialog.notification(HEADING, "Could not delete " + "; ".join(errors),
                            xbmcgui.NOTIFICATION_ERROR, 6000)
    elif deleted:
        dialog.notification(HEADING, "Deleted " + ", ".join(deleted),
                            xbmcgui.NOTIFICATION_INFO, 4000)
    else:
        dialog.notification(HEADING, "Nothing to delete",
                            xbmcgui.NOTIFICATION_INFO, 4000)
    return bool(deleted)


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "")
