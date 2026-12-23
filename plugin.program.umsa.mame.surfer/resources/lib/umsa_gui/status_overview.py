"""Whole-library status overview shown from the frontend main menu."""

from __future__ import annotations

import sqlite3
import traceback
from dataclasses import dataclass
from datetime import datetime

import xbmc
from umsa_core.abort import ShutdownRequested
from umsa_core.background_call import CallCancelled
from umsa_core.scan.rom_kind import KIND_MERGED, KIND_NONMERGED, KIND_SPLIT, KIND_UNKNOWN

from . import default_emulator, error_notify, progress_call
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
    "rom": S.SCAN_TITLE_ROMS,
}

_ROM_KIND_LABELS = {
    KIND_MERGED: S.ROM_KIND_MERGED,
    KIND_SPLIT: S.ROM_KIND_SPLIT,
    KIND_NONMERGED: S.ROM_KIND_NONMERGED,
    KIND_UNKNOWN: S.ROM_KIND_UNKNOWN,
}

_INDENT = "    "
_COLUMN_GAP = "   "
# about the width of Estuary's text viewer in its monospace font
_MAX_RULE_WIDTH = 78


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
    ctx.services.dialog.textviewer(tr(S.STATUS_TITLE), text, usemono=True)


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
    _play_section(lines, overview)
    _ranking(lines, S.STATUS_TOP_GAME, S.STATUS_COL_GAME, overview["top_games"])
    _ranking(lines, S.STATUS_TOP_SYSTEM, S.STATUS_COL_SYSTEM, overview["top_systems"])
    _favorites_section(lines, overview["favorites"])
    _media_section(lines, overview)
    _rom_section(lines, db.dats.get_rom_sources())
    _support_section(lines, db.dats.get_sources(), _machine_source(db.dats))
    _database_section(lines, db.artwork, ctx.core_data_paths)
    _emulator_section(lines, db.emulators, db.emulators.get_emulators())
    return "\n".join(lines[1:])


def _play_section(lines, overview):
    """Append play totals and the oldest stored entry."""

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


def _ranking(lines, title_id, name_column_id, rows):
    """Append a ranked table of play time and sessions, or a not-recorded line."""

    _section(lines, title_id)
    if not rows:
        lines.append(tr(S.STATUS_NOT_RECORDED))
        return
    _table(
        lines,
        ("", tr(S.STATUS_COL_HOURS), tr(S.STATUS_COL_SESSIONS), tr(name_column_id)),
        [(f"{rank}.", _hours(row["time_played"]), row["play_count"], row["name"])
         for rank, row in enumerate(rows, start=1)],
        right_aligned=(0, 1, 2))


def _favorites_section(lines, favorites):
    """Append game and tune favourite totals."""

    _section(lines, S.STATUS_FAVORITES)
    lines.append(tr(S.STATUS_GAME_FAVORITES, favorites["games"]))
    music_favorites = favorites["vgm"] + favorites["sid"] + favorites["spc"]
    lines.append(tr(
        S.STATUS_MUSIC_FAVORITES, music_favorites, favorites["vgm"],
        favorites["sid"], favorites["spc"]))


def _media_section(lines, overview):
    """Append a table of file totals and current-set coverage per media category."""

    _section(lines, S.STATUS_MEDIA)
    total_sets = overview["set_count"]
    rows = []
    for category, label_id in _MEDIA_LABELS.items():
        counts = overview["media"][category]
        coverage = _percentage(counts["sets"], total_sets)
        rows.append((
            tr(label_id), counts["files"], f'{counts["sets"]}/{total_sets}',
            f"{coverage}%" if coverage is not None else tr(S.STATUS_NOT_AVAILABLE)))
    _table(
        lines,
        (tr(S.STATUS_COL_CATEGORY), tr(S.STATUS_COL_FILES), tr(S.STATUS_COL_SETS),
         tr(S.STATUS_COL_COVERAGE)),
        rows, right_aligned=(1, 2, 3))


def _rom_section(lines, sources):
    """Append kind and found sets of the ROM folders; nothing before the first ROM scan.

    One row per folder with MAME sets, one per kind of the software lists and
    one per collection outside the rompath.
    """

    if not sources:
        return
    rows = []
    lists: dict = {}
    others = []
    for source in sources:
        kind = _ROM_KIND_LABELS.get(source["kind"])
        found = source["found"]
        if source["swl"] == "mame":
            if found:
                rows.append((tr(kind), f'{found}/{source["total"]}',
                             tr(S.STATUS_ROM_MAME, source["folder"])))
        elif kind:
            totals, counts = lists.setdefault(kind, ({}, []))
            totals[source["swl"]] = source["total"]
            counts.append(found)
        else:
            others.append(("", f'{found}/{source["total"]}', source["swl"]))
    for kind, (totals, counts) in lists.items():
        rows.append((tr(kind), f"{sum(counts)}/{sum(totals.values())}",
                     tr(S.STATUS_ROM_LISTS, len(totals))))
    _section(lines, S.STATUS_ROMS)
    _table(
        lines,
        (tr(S.STATUS_COL_KIND), tr(S.STATUS_COL_FOUND), tr(S.STATUS_COL_COLLECTION)),
        rows + others, right_aligned=(1,))


def _machine_source(dats):
    """Return the ``mame_source`` row of the machine index, ``None`` without an index."""

    try:
        return dats.get_mame_source()
    except sqlite3.Error:
        return None


def _support_section(lines, sources, machine_source=None):
    """Append scanned support DAT versions, matched-entry coverage and the machine index.

    Each entry takes two lines, its file and an indented detail line, so long
    file names and versions do not wrap in the middle of the numbers.
    """

    _section(lines, S.STATUS_SUPPORT)
    if sources:
        for source in sources:
            entries = int(source.get("entries") or 0)
            unmatched = int(source.get("unmatched_entries") or 0)
            matched = min(entries, max(0, entries - unmatched))
            version = source.get("version") or tr(S.STATUS_UNKNOWN_VERSION)
            lines.append(f'{source.get("origin", "")}/{source.get("file", "")} ({version})')
            if entries:
                lines.append(_INDENT + tr(
                    S.STATUS_SUPPORT_ROW, matched, entries,
                    _percentage(matched, entries), source.get("scanned_at") or ""))
            else:
                lines.append(_INDENT + tr(S.STATUS_SUPPORT_NO_COVERAGE, entries))
    else:
        lines.append(tr(S.STATUS_NO_SUPPORT))
    if machine_source:
        lines.append(tr(S.STATUS_MACHINE_INDEX, machine_source["path_or_exe"]))
        lines.append(_INDENT + tr(
            S.STATUS_MACHINE_INDEX_DETAIL, machine_source["machines"],
            machine_source["version"] or "", machine_source["scanned_at"] or ""))


def _database_section(lines, artwork, paths):
    """Append database modification times, artwork scan state and scan logs."""

    _section(lines, S.STATUS_DATABASE)
    _database_status(lines, paths)
    scan = artwork.get_scan_overview()
    if scan["statuses"]:
        status_text = ", ".join(
            f"{status}: {count}" for status, count in sorted(scan["statuses"].items()))
        lines.append("")
        lines.append(tr(
            S.STATUS_ART_SCAN, scan["latest"] or tr(S.STATUS_NOT_AVAILABLE), status_text))
    lines.append("")
    _scan_logs(lines, paths)


def _database_status(lines, paths):
    """Append a table of database-file modification times, marking missing files."""

    databases = (
        (S.STATUS_DB_UMSA, paths.umsa_db),
        (S.STATUS_DB_STATUS, paths.status_db),
        (S.STATUS_DB_DAT, paths.dat_db),
        (S.STATUS_DB_ARTWORK, paths.artwork_db),
    )
    rows = []
    for label_id, path in databases:
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except FileNotFoundError:
            modified = tr(S.STATUS_DB_MISSING)
        rows.append((tr(label_id), modified))
    _table(lines, (tr(S.STATUS_COL_DATABASE), tr(S.STATUS_COL_UPDATED)), rows)


def _scan_logs(lines, paths):
    """Append a table with the first line of each available scan log."""

    rows = []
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
            rows.append((tr(label_id), first_line))
    if rows:
        _table(lines, (tr(S.STATUS_COL_SCAN), tr(S.STATUS_COL_LOG)), rows)
    else:
        lines.append(tr(S.STATUS_NO_SCAN))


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
            scope_label = default_emulator.scope_label(mapping)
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



def _section(lines, title_id):
    """Append a bold heading separated from the preceding section."""

    lines.extend(("", f"[B]{tr(title_id)}[/B]"))


def _table(lines, headers, rows, right_aligned=()):
    """Append ``rows`` as space-aligned columns under ``headers`` and a rule.

    The overview is shown in Kodi's monospace font, so padding with spaces
    lines the columns up. The last column is not padded unless it is
    right-aligned, so long names there wrap without widening the table.

    Args:
        right_aligned: Indexes of the columns to align right (numbers).
    """

    cells = [[str(value) for value in row] for row in (headers, *rows)]
    last = len(headers) - 1
    widths = [max(len(row[column]) for row in cells) for column in range(len(headers))]
    rendered = []
    for row in cells:
        parts = []
        for column, value in enumerate(row):
            if column in right_aligned:
                parts.append(value.rjust(widths[column]))
            elif column == last:
                parts.append(value)
            else:
                parts.append(value.ljust(widths[column]))
        rendered.append(_COLUMN_GAP.join(parts).rstrip())
    rule_width = min(max(len(line) for line in rendered), _MAX_RULE_WIDTH)
    lines.append(rendered[0])
    lines.append("-" * rule_width)
    lines.extend(rendered[1:])


def _percentage(part, total):
    """Return one-decimal coverage, or ``None`` without a denominator."""

    return f"{100.0 * part / total:.1f}" if total else None


def _hours(seconds):
    """Return a one-decimal hour value."""

    return f"{seconds / 3600.0:.1f}"
