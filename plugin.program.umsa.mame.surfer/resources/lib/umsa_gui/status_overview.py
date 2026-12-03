"""Whole-library status overview shown from the frontend main menu."""

from __future__ import annotations

import sqlite3
import traceback
from dataclasses import dataclass
from datetime import datetime

import xbmc
from umsa_core.abort import ShutdownRequested
from umsa_core.background_call import CallCancelled

from . import error_notify, progress_call
from . import strings as S
from .strings import tr


@dataclass
class StatusOverviewCtx:
    """Dependencies used to read and display the frontend status overview.

    Attributes:
        open_db: Factory returning a fresh ``DBMod`` for the worker thread; the
            window's connections belong to the window thread and cannot be used
            there. The caller closes the result.
    """

    services: object = None
    core_data_paths: object = None
    open_db: object = None


_MEDIA_LABELS = {
    "images": S.STATUS_MEDIA_IMAGES,
    "videos": S.STATUS_MEDIA_VIDEOS,
    "manuals": S.STATUS_MEDIA_MANUALS,
    "music": S.STATUS_MEDIA_MUSIC,
    "extras": S.STATUS_MEDIA_EXTRAS,
    "patches": S.STATUS_MEDIA_PATCHES,
}

_SCAN_LABELS = {
    "dat": S.SCAN_TITLE_DATS,
    "art": S.SCAN_TITLE_ARTWORK,
    "exodos": S.SCAN_TITLE_EXODOS,
    "gb64": S.SCAN_TITLE_GB64,
}


def show(ctx):
    """Build and display the dashboard, reporting failures to the user."""

    try:
        text = progress_call.call_with_progress(
            ctx.services, S.STATUS_TITLE, S.LOADING, lambda: _build_text(ctx))
    except CallCancelled:
        xbmc.log("UMSA gui: status overview cancelled", xbmc.LOGDEBUG)
        return
    except ShutdownRequested:
        xbmc.log("UMSA gui: status overview stopped by Kodi shutdown", xbmc.LOGINFO)
        return
    except Exception as error:  # noqa: BLE001 - overview is one user action
        xbmc.log(
            f"UMSA gui: status overview failed: {error}\n{traceback.format_exc()}",
            xbmc.LOGERROR,
        )
        error_notify.notify_error(ctx.services.dialog, S.STATUS_FAILED, error=error)
        return
    ctx.services.dialog.textviewer(tr(S.STATUS_TITLE), text)


def _build_text(ctx):
    """Return the localized dashboard text, read through a worker-owned database.

    Runs in the worker thread of ``call_with_progress``: SQLite connections
    cannot cross threads, so it opens and closes its own ``DBMod``.
    """

    db = ctx.open_db()
    try:
        return _dashboard_text(ctx, db)
    finally:
        db.close()


def _dashboard_text(ctx, db):
    """Return the dashboard text built from the repositories of ``db``."""

    overview = db.software.get_overview_statistics()
    lines = []
    _media_section(lines, overview)
    _support_section(lines, db.dats.get_sources(), _machine_source(db.dats))
    emulators = db.emulators.get_emulators()
    _play_section(lines, overview, emulators)
    _favorites_section(lines, overview["favorites"])
    _emulator_section(lines, db.emulators, emulators)
    _database_section(lines, db.artwork, ctx.core_data_paths)
    return "\n".join(lines)


def _media_section(lines, overview):
    """Append file totals and current-set coverage for each media category."""

    _section(lines, S.STATUS_MEDIA)
    total_sets = overview["set_count"]
    for category, label_id in _MEDIA_LABELS.items():
        counts = overview["media"][category]
        coverage = _percentage(counts["sets"], total_sets)
        if coverage is None:
            lines.append(tr(S.STATUS_MEDIA_NO_TOTAL, tr(label_id), counts["files"]))
        else:
            lines.append(tr(
                S.STATUS_MEDIA_ROW, tr(label_id), counts["files"], counts["sets"],
                total_sets, coverage))


def _machine_source(dats):
    """Return the ``mame_source`` row of the machine index, ``None`` without an index."""

    try:
        return dats.get_mame_source()
    except sqlite3.Error:
        return None


def _support_section(lines, sources, machine_source=None):
    """Append scanned support DAT versions, matched-entry coverage and the machine index."""

    _section(lines, S.STATUS_SUPPORT)
    if sources:
        for source in sources:
            entries = int(source.get("entries") or 0)
            unmatched = int(source.get("unmatched_entries") or 0)
            matched = min(entries, max(0, entries - unmatched))
            filename = f'{source.get("origin", "")}/{source.get("file", "")}'
            version = source.get("version") or tr(S.STATUS_UNKNOWN_VERSION)
            if entries:
                lines.append(tr(
                    S.STATUS_SUPPORT_ROW, filename, version, matched, entries,
                    _percentage(matched, entries), source.get("scanned_at") or ""))
            else:
                lines.append(tr(
                    S.STATUS_SUPPORT_NO_COVERAGE, filename, version, entries))
    else:
        lines.append(tr(S.STATUS_NO_SUPPORT))
    if machine_source:
        lines.append(tr(
            S.STATUS_MACHINE_INDEX, machine_source["path_or_exe"],
            machine_source["machines"], machine_source["version"] or "",
            machine_source["scanned_at"] or ""))


def _play_section(lines, overview, emulators):
    """Append play totals, oldest stored entry and status rankings."""

    _section(lines, S.STATUS_PLAY)
    played_percent = _percentage(
        overview["played_software_count"], overview["software_count"])
    if played_percent is None:
        lines.append(tr(S.STATUS_NO_PLAY_STATUS))
    else:
        lines.append(tr(
            S.STATUS_PLAYED_SOFTWARE, overview["played_software_count"],
            overview["software_count"], played_percent))
    lines.append(tr(
        S.STATUS_PLAYED_SETS, overview["played_set_count"], overview["set_count"]))
    lines.append(tr(
        S.STATUS_TOTAL_PLAY, overview["play_sessions"],
        _hours(overview["time_played"])))
    oldest = overview["oldest"]
    lines.append(tr(
        S.STATUS_OLDEST, oldest["name"], oldest["last_played"])
        if oldest else tr(S.STATUS_OLDEST_NONE))

    emulator_names = {emu["id"]: emu["name"] for emu in emulators}
    _ranking(lines, S.STATUS_TOP_EMULATOR, overview["top_emulators"],
             emulator_names, emulators=True)
    _ranking(lines, S.STATUS_TOP_SYSTEM, overview["top_systems"])
    _ranking(lines, S.STATUS_TOP_GAME, overview["top_games"])


def _favorites_section(lines, favorites):
    """Append game and tune favourite totals."""

    _section(lines, S.STATUS_FAVORITES)
    lines.append(tr(S.STATUS_GAME_FAVORITES, favorites["games"]))
    music_favorites = favorites["vgm"] + favorites["sid"] + favorites["spc"]
    lines.append(tr(
        S.STATUS_MUSIC_FAVORITES, music_favorites, favorites["vgm"],
        favorites["sid"], favorites["spc"]))


def _emulator_section(lines, repository, emulators):
    """Append installed emulators and their direct/default start mappings."""

    _section(lines, S.STATUS_EMULATORS)
    lines.append(tr(S.STATUS_EMULATOR_COUNT, len(emulators)))
    emulator_names = {emu["id"]: emu["name"] for emu in emulators}
    _emulator_connections(lines, repository.get_connections())
    _default_mappings(lines, repository.get_default_mappings(), emulator_names)


def _emulator_connections(lines, connections):
    """Append each configured emulator-to-source/software-list link."""

    if connections:
        for connection in connections:
            target_kind = (
                tr(S.STATUS_SOFTWARE_LIST_LINK) if connection["swl"]
                else tr(S.STATUS_SOURCE_LINK)
            )
            target = connection["swl"] or connection["source"]
            lines.append(tr(
                S.STATUS_EMULATOR_CONNECTION, connection["emulator_name"],
                target_kind, target))
    else:
        lines.append(tr(S.STATUS_NO_EMULATOR_CONNECTIONS))


def _default_mappings(lines, defaults, emulator_names):
    """Append configured default emulators, resolving registered names."""

    if defaults:
        for mapping in defaults:
            scope = mapping["scope"]
            target = mapping["set_name"] or mapping["swl"] or mapping["source"]
            if scope == "set":
                scope_label = f'{tr(S.DEFAULT_EMU_SCOPE_SET)} ({target})'
            elif scope == "swl":
                scope_label = tr(S.DEFAULT_EMU_SCOPE_SWL, target)
            elif scope == "source":
                scope_label = tr(S.DEFAULT_EMU_SCOPE_SOURCE, target)
            else:
                scope_label = scope
            if mapping["builtin"]:
                emu_name = mapping["builtin"]
            elif mapping["emu_id"] is not None:
                emu_name = emulator_names.get(
                    mapping["emu_id"],
                    tr(S.STATUS_UNKNOWN_EMULATOR, mapping["emu_id"]))
            else:
                emu_name = mapping["game_client"] or tr(S.STATUS_UNKNOWN_VERSION)
            lines.append(tr(S.STATUS_DEFAULT_MAPPING, scope_label, emu_name))
    else:
        lines.append(tr(S.STATUS_NO_DEFAULT_MAPPINGS))


def _database_section(lines, artwork, paths):
    """Append database modification times, artwork scan state and scan logs."""

    _section(lines, S.STATUS_DATABASE)
    _database_status(lines, paths)
    scan = artwork.get_scan_overview()
    if scan["statuses"]:
        status_text = ", ".join(
            f"{status}: {count}" for status, count in sorted(scan["statuses"].items()))
        lines.append(tr(
            S.STATUS_ART_SCAN, scan["latest"] or tr(S.STATUS_NOT_AVAILABLE), status_text))
    _scan_logs(lines, paths)


def _section(lines, title_id):
    """Append a heading separated from the preceding section."""

    lines.extend(("", tr(title_id)))


def _percentage(part, total):
    """Return one-decimal coverage, or ``None`` without a denominator."""

    return f"{100.0 * part / total:.1f}" if total else None


def _hours(seconds):
    """Return a one-decimal hour value."""

    return f"{seconds / 3600.0:.1f}"


def _ranking(lines, title_id, rows, names=None, emulators=False):
    """Append a ranked list, identifying unavailable history explicitly."""

    _section(lines, title_id)
    if not rows:
        lines.append(tr(
            S.STATUS_NO_EMULATOR_HISTORY if emulators else S.STATUS_NOT_RECORDED))
        return
    for rank, row in enumerate(rows, start=1):
        name = (
            names.get(row["id"], tr(S.STATUS_UNKNOWN_EMULATOR, row["id"]))
            if emulators else row["name"]
        )
        lines.append(tr(
            S.STATUS_RANK_ROW, rank, name, _hours(row["time_played"]),
            row["play_count"]))


def _database_status(lines, paths):
    """Append database-file modification times, distinguishing missing files."""

    databases = (
        (S.STATUS_DB_UMSA, paths.umsa_db),
        (S.STATUS_DB_STATUS, paths.status_db),
        (S.STATUS_DB_DAT, paths.dat_db),
        (S.STATUS_DB_ARTWORK, paths.artwork_db),
    )
    for label_id, path in databases:
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except FileNotFoundError:
            lines.append(tr(S.STATUS_DB_MISSING, tr(label_id)))
        else:
            lines.append(tr(S.STATUS_DB_ROW, tr(label_id), modified))


def _scan_logs(lines, paths):
    """Append the first line of each available scan log."""

    found = False
    for scan_name, label_id in _SCAN_LABELS.items():
        path = paths.scan_log(scan_name)
        try:
            with path.open("r", encoding="utf-8") as scan_file:
                first_line = scan_file.readline().strip()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as error:
            xbmc.log(f"UMSA gui: scan log {path} skipped: {error}", xbmc.LOGDEBUG)
            continue
        if first_line:
            found = True
            lines.append(tr(S.STATUS_SCAN_LOG, tr(label_id), first_line))
    if not found:
        lines.append(tr(S.STATUS_NO_SCAN))
