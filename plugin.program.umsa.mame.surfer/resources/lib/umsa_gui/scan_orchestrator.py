"""Database update and support file scans of the UMSA frontend.

The heavy work is done by the Core helpers; this module drives the progress
dialogs and the database re-connect.
"""

import traceback
from dataclasses import dataclass

import xbmc
import xbmcgui
from umsa_core import ShutdownRequested
from umsa_core.cabinet_pack import update_cabinet_pack
from umsa_core.default_filter import new_filter_entries
from umsa_core.library import open_library
from umsa_core.scan.progress import run_scan_with_progress
from umsa_core.umsa_db_download import download_and_update_umsa_db
from umsa_core_kodi import refresh_zip_listing

from . import error_notify, filter_ui
from . import strings as S
from .strings import tr


class _DownloadCancelled(Exception):
    """The user pressed cancel in the download progress dialog."""


def _cancel_pressed(progress_dialog):
    """Return whether the cancel button of ``progress_dialog`` was pressed."""

    try:
        return bool(progress_dialog.iscanceled())
    except Exception:  # noqa: BLE001 - a closed dialog counts as not cancelled
        return False


def _close_dialog(dialog):
    """Close a progress dialog; a failure is only logged."""

    try:
        dialog.close()
    except Exception as error:  # noqa: BLE001 - the report comes first
        xbmc.log(f'UMSA gui: could not close the progress dialog: {error}',
                 xbmc.LOGWARNING)


def _db_open_failed(ctx, progress_dialog, error):
    """umsa.db could not be closed or (re)opened: log it, close the dialog, tell the user."""

    xbmc.log(f"UMSA gui: update: umsa.db could not be opened: {error}\n"
             f"{traceback.format_exc()}", xbmc.LOGERROR)
    _close_dialog(progress_dialog)
    error_notify.notify_error(ctx.services.dialog, S.DB_OPEN_FAILED, error=error)


@dataclass
class ScanCtx:
    """Database, scans and their dialogs.

    Attributes:
        start_scan: Window callback ``start_scan(what)``: runs ``update(what)``
            in the scan thread.
        refuse_while_scanning: Window callback: ``True`` (after telling the
            user) while a scan runs.
        core_data_paths: Data paths of the Core add-on (``CoreDataPaths``).
    """

    services: object = None
    settings: object = None
    start_scan: object = None
    refuse_while_scanning: object = None
    core_data_paths: object = None


# entries of the Update dialog after "UMSA database" -> scan of the scan thread
UPDATE_SCANS = {1: 'dat', 2: 'art', 3: 'exo', 4: 'gb64', 5: 'rom'}


def _filter_entries(ctx):
    """Return the filter entries of the open umsa.db, ``None`` without one or on an error."""

    if not ctx.services.ggdb:
        return None
    try:
        return ctx.services.ggdb.games.filter_entry_names()
    except Exception as error:  # noqa: BLE001 - only the report of new entries is lost
        xbmc.log(f"UMSA gui: update: could not read the filter entries: {error}",
                 xbmc.LOGWARNING)
        return None


def _show_new_filter_entries(ctx, before):
    """Show the filter entries the new umsa.db added; nothing without any or without ``before``."""

    after = _filter_entries(ctx) if before is not None else None
    new = new_filter_entries(before, after) if after is not None else {}
    if not new:
        return
    xbmc.log(f"UMSA gui: update: new filter entries {new}", xbmc.LOGINFO)
    lines = [tr(S.DB_NEW_FILTER_ENTRIES_HINT)]
    for category, labels in new.items():
        lines.append(f"[CR][B]{filter_ui.category_label(category)}[/B]")
        lines.extend(labels)
    ctx.services.dialog.textviewer(tr(S.DB_NEW_FILTER_ENTRIES_TITLE), "[CR]".join(lines))


def _report_database(ctx, installed, before):
    """Show the new filter entries of a new umsa.db, else tell that it is up to date."""

    if installed:
        _show_new_filter_entries(ctx, before)
    else:
        ctx.services.dialog.notification(
            tr(S.DB_TITLE), tr(S.DB_UP_TO_DATE), xbmcgui.NOTIFICATION_INFO, 5000)


def update_database(ctx):
    """Download umsa.db again; refused while a scan runs (it uses umsa.db)."""

    if ctx.refuse_while_scanning():
        return
    update(ctx, 'db', ctx.core_data_paths)


def choose_update(ctx):
    """Let the user pick the database update or a scan and start it."""

    if ctx.refuse_while_scanning():
        return
    ret = ctx.services.dialog.select(
        tr(S.UPDATE_WHAT), [
            tr(S.UPDATE_DATABASE),
            tr(S.UPDATE_SCAN_DATS),
            tr(S.UPDATE_SCAN_ARTWORK),
            tr(S.UPDATE_SCAN_EXODOS),
            tr(S.UPDATE_SCAN_GB64),
            tr(S.UPDATE_SCAN_ROMS),
        ])
    if ret == 0:
        update(ctx, 'db', ctx.core_data_paths)
    elif ret in UPDATE_SCANS:
        ctx.start_scan(UPDATE_SCANS[ret])


def _report_result(ctx, what, title, result):
    """Tell the user when the scan ``title`` failed or its result is incomplete.

    ``result`` is the summary of the scan, ``None`` when its worker failed. A
    scan that was stopped on request stays silent.
    """

    dialog = ctx.services.dialog
    if result is None:
        # the worker failed; Core logged it with its traceback
        error_notify.notify_error(
            dialog, S.SCAN_FAILED, title, reason_id=S.REASON_UNEXPECTED)
        return
    aborted = result.get('aborted')
    errors = result.get('errors')
    if result.get('cancelled') or not (aborted or errors):
        return
    xbmc.log(f"UMSA gui: update: {what} scan {'aborted' if aborted else 'incomplete'}, "
             f"errors {errors}; log: {result.get('log')}", xbmc.LOGWARNING)
    if aborted:
        error_notify.notify_error(
            dialog, S.SCAN_FAILED, title, reason_id=S.REASON_SCAN_ABORTED)
    else:
        error_notify.notify_error(
            dialog, S.SCAN_WITH_ERRORS, title, errors, reason_id=S.REASON_SCAN_INCOMPLETE)


def _update_cabinets(ctx, core_data_paths, progress_dialog, progress):
    """Fetch the cabinet pack if the server has another one.

    umsa.db is already open: a cancel or a failure here only keeps
    the installed pack and is reported.
    """

    progress_dialog.update(0, tr(S.CABINETS_DOWNLOADING))
    try:
        if update_cabinet_pack(core_data_paths.data_dir, progress):
            refresh_zip_listing(str(core_data_paths.cabinet_pack))
    except _DownloadCancelled:
        xbmc.log("UMSA gui: update: cabinet pack download cancelled", xbmc.LOGINFO)
        ctx.services.dialog.notification(
            tr(S.CABINETS_TITLE), tr(S.DB_DOWNLOAD_CANCELLED),
            xbmcgui.NOTIFICATION_INFO, 5000)
    except Exception as error:  # noqa: BLE001 - reported to the user, the old pack stays
        xbmc.log(f"UMSA gui: update: cabinet pack download failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        error_notify.notify_error(ctx.services.dialog, S.CABINETS_TITLE, error=error)


def update(ctx, what, core_data_paths, force=False):
    """Update the UMSA database, the artwork, the support files or the found ROM sets.

    For ``what == 'db'`` it returns True when the current umsa.db is open and
    False when the download failed or was cancelled. The download is skipped,
    and the user told so, when the server has no other umsa.db; ``force``
    downloads it anyway. After a failure or a cancel the previous
    umsa.db (left untouched by the Core download) is reopened if there was one;
    on a first start ``ctx.services.ggdb`` stays None. The cabinet pack follows
    umsa.db, new or not; its failure does not change the result.
    """

    settings_folder = core_data_paths.filters_dir

    if what == 'db':

        progress_dialog = xbmcgui.DialogProgress()
        progress_dialog.create(tr(S.DB_UPDATING), tr(S.DB_DOWNLOADING))
        before = _filter_entries(ctx)
        # close db before update (keep status.db open for the re-connect)
        try:
            if ctx.services.ggdb:
                ctx.services.ggdb.close_umsa_db()
        except Exception as error:  # noqa: BLE001 - reported to the user
            _db_open_failed(ctx, progress_dialog, error)
            return False

        def progress(percent, title, message):
            """Show the download progress; raise ``_DownloadCancelled`` on cancel."""

            if progress_dialog.iscanceled():
                raise _DownloadCancelled()
            if message is None:
                progress_dialog.update(percent)
            else:
                progress_dialog.update(percent, message)

        cancelled = False
        failure = None
        installed = False
        try:
            installed = download_and_update_umsa_db(
                core_data_paths.data_dir, progress, force=force)
        except _DownloadCancelled:
            xbmc.log("UMSA gui: update: umsa.db download cancelled", xbmc.LOGINFO)
            cancelled = True
        except Exception as exc:  # noqa: BLE001 - whatever failed, the old umsa.db must be reopened
            xbmc.log(f"UMSA gui: update: umsa.db download failed: {exc}\n"
                     f"{traceback.format_exc()}", xbmc.LOGERROR)
            failure = exc

        if cancelled or failure is not None:
            _close_dialog(progress_dialog)
            # The old umsa.db is still in place: reopen it.
            try:
                if ctx.services.ggdb:
                    ctx.services.ggdb.open_db(settings_folder)
            except Exception as error:  # noqa: BLE001 - reported to the user
                _db_open_failed(ctx, progress_dialog, error)
                return False
            if cancelled:
                ctx.services.dialog.notification(
                    tr(S.DB_TITLE), tr(S.DB_DOWNLOAD_CANCELLED),
                    xbmcgui.NOTIFICATION_INFO, 5000)
            else:
                # the reason only (network ...), the error is in the log
                error_notify.notify_error(ctx.services.dialog, S.DB_TITLE, error=failure)
            return False

        try:
            if ctx.services.ggdb:
                progress_dialog.update(100, tr(S.DB_REOPENING))
                ctx.services.ggdb.open_db(settings_folder)
            else:
                ctx.services.ggdb = open_library(
                    core_data_paths, ctx.settings.core, ctx.services.archive_cache)
        except Exception as error:  # noqa: BLE001 - reported to the user
            _db_open_failed(ctx, progress_dialog, error)
            return False

        _update_cabinets(ctx, core_data_paths, progress_dialog, progress)
        progress_dialog.close()
        _report_database(ctx, installed, before)
        return True

    elif what in ('dat', 'exo', 'gb64', 'art', 'rom'):
        titles = {
            'dat': S.SCAN_TITLE_DATS,
            'exo': S.SCAN_TITLE_EXODOS,
            'gb64': S.SCAN_TITLE_GB64,
            'art': S.SCAN_TITLE_ARTWORK,
            'rom': S.SCAN_TITLE_ROMS,
        }
        title = tr(titles[what])
        ctx.services.progress_dialog.create(title, tr(S.SCAN_WARM_UP))

        scans = ctx.services.scans
        runs = {
            'dat': ('dats', lambda: scans.dats(ctx.settings.core.support_files_dir)),
            'exo': ('exodos', scans.exodos),
            'gb64': ('gb64', scans.gb64),
            'rom': ('roms', scans.roms),
            'art': ('artwork', lambda: scans.artwork(
                [ctx.settings.core.progettosnaps_dir, ctx.settings.core.own_artwork_dir])),
        }
        scan_name, scan = runs[what]

        def progress(percent, title, message):
            ctx.services.progress_dialog.update(percent, title, message)

        try:
            scan_result = run_scan_with_progress(
                scans.state, scan_name, scan, progress, title, xbmc.sleep,
                wait=ctx.services.abort_wait,
                is_cancelled=lambda: _cancel_pressed(ctx.services.progress_dialog))
        except ShutdownRequested:
            # Kodi closes the window; the window thread releases the resources
            xbmc.log(f"UMSA gui: update: Kodi shuts down, {what} scan stopped", xbmc.LOGWARNING)
            _close_dialog(ctx.services.progress_dialog)
            return

        if isinstance(scan_result, dict) and scan_result.get('busy'):
            ctx.services.progress_dialog.close()
            ctx.services.dialog.notification(
                tr(S.SCAN_STATUS), tr(S.SCAN_OTHER_RUNNING),
                xbmcgui.NOTIFICATION_ERROR, 4000)
            return

        cancelled = _cancel_pressed(ctx.services.progress_dialog)
        _close_dialog(ctx.services.progress_dialog)
        if cancelled:
            xbmc.log(f"UMSA gui: update: {what} scan cancelled by the user", xbmc.LOGINFO)
            ctx.services.dialog.notification(
                tr(S.SCAN_STATUS), tr(S.SCAN_CANCELLED),
                xbmcgui.NOTIFICATION_INFO, 4000)
        else:
            _report_result(ctx, what, title, scan_result)
