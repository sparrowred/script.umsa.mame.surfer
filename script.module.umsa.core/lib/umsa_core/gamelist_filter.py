"""Game list queries: filter, selector, order and the Prev/Next windowing.

The engine functions take the connection and an explicit
:class:`GamelistFilter`; :class:`Gamelist` keeps that state between calls.
Every outside value is a bind parameter; only fixed column/join/order
fragments are interpolated. The connection is never closed or committed.
"""

from __future__ import annotations

import random
import re
import sqlite3
import time
from array import array
from dataclasses import dataclass, field

from . import complete_lists
from .artwork import COVER_FLYER_ART_TYPES, SCREEN_ART_TYPES
from .dat_repository import DatRepository, found_condition
from .history_repository import (
    FILTER_COVERS,
    FILTER_MUSIC,
    FILTER_SCRAPED,
    FILTER_SNAPS,
    FILTER_SWITCHES,
)
from .logging import log
from .music_lists import MUSIC_LISTS
from .software_search import SoftwareSearch

# Candidate lists kept by Gamelist.get_random_id (filtered + unfiltered,
# a few filter variants).
_RANDOM_ID_CACHE_SIZE = 4

# Every order ends with software.id: names are not unique, and the unique last
# key keeps the position and the Prev/Next pages exact.
_ORDER_SQL = {
    "name": "software.name, software.id",
    "year": "year.name, software.name, software.id",
    "publisher": "company.name, software.name, software.id",
}
_ORDER_FALLBACK = "software.name"
_FALLBACK_KEYS = ("software.name", "software.id")
# Sort key columns per order; Prev/Next pages along exactly these columns.
_ORDER_KEYS = {
    "name": ("software.name", "software.id"),
    "year": ("year.name", "software.name", "software.id"),
    "publisher": ("company.name", "software.name", "software.id"),
}
# Rows per Prev/Next page.
PAGE_SIZE = 100


def _page_condition(keys, values, direction, inclusive=True):
    """Return ``(sql, params)`` for rows at or after/before ``values``.

    Keyset condition over the sort ``keys``: for ``next`` the rows whose key
    tuple is ``>=`` the boundary, for ``prev`` the rows ``<=`` it. Written out
    without row values so old SQLite builds work too. The boundary row itself
    is included, so the page starts (next) or ends (prev) with it;
    ``inclusive=False`` leaves it out (``>`` / ``<``).
    """

    strict = '>' if direction == 'next' else '<'
    inclusive = strict + '=' if inclusive else strict
    clauses, params = [], []
    for index, key in enumerate(keys):
        last = index == len(keys) - 1
        parts = [f"{k} = ?" for k in keys[:index]]
        parts.append(f"{key} {inclusive if last else strict} ?")
        params.extend(values[:index + 1])
        clauses.append("(" + " AND ".join(parts) + ")")
    return "(" + " OR ".join(clauses) + ")", params


_CONCRETE_YEAR = re.compile(r'\d{4}')


def _placeholders(values) -> str:
    """Return ``?,?,…`` for ``values``."""
    return ",".join("?" * len(values))


@dataclass
class GamelistFilter:
    """Snapshot of the :class:`Gamelist` state for one list query.

    Attributes:
        join: Selector join set by the ``get_by_*`` family (empty for the
            complete list).
        where: Selector condition; ``where_params`` binds its values.
        order: ``name``, ``year`` or ``publisher``.
        use_filter: Whether the ``filter_*`` clauses are applied.
        filter_join: Joins built by :func:`define_filter`.
        filter_where: Conditions built by :func:`define_filter`;
            ``filter_where_params`` binds them.
        only_found: Whether ``filter_where`` lets only sets with found ROMs pass.
    """

    join: str = ""
    where: str = ""
    order: str = "name"
    use_filter: bool = True
    filter_join: tuple = field(default_factory=tuple)
    filter_where: tuple = field(default_factory=tuple)
    where_params: tuple = field(default_factory=tuple)
    filter_where_params: tuple = field(default_factory=tuple)
    only_found: bool = False


def _fetch_scalar(cursor: sqlite3.Cursor) -> int:
    """Return the first column of the next row."""
    return cursor.fetchone()[0]


# Filter categories: (public category names, column of sets, umsa.db table).
# Game and Machine Categories share one column: every category id has one flag,
# so their union is one exact condition.
_FILTER_COLUMNS = (
    (('Softwarelists',), 'sets.swllink_id', 'swl'),
    (('Game Categories', 'Machine Categories'), 'sets.classification_id', 'category'),
    (('Players',), 'sets.nplayers_id', 'nplayers'),
    (('Years',), 'sets.year_id', 'year'),
)
# Condition of a category with no active entry: no set passes.
NOTHING_PASSES = '0'

# The attached databases whose scans a switch asks.
_SWITCH_SCHEMAS = {
    FILTER_SCRAPED: ('dat',),
    FILTER_COVERS: ('art',),
    FILTER_SNAPS: ('art',),
    FILTER_MUSIC: ('dat', 'art'),
}


def _category_condition(cursor, column, table, active_ids):
    """Return ``(sql, params)`` of one category, ``None`` when every entry is active.

    Binds the smaller side: ``IN`` the active ids or ``NOT IN`` the inactive
    ones; :data:`NOTHING_PASSES` without an active id. Ids unknown to
    ``table`` are ignored.
    """

    cursor.execute(f"SELECT id FROM {table} ORDER BY id")
    all_ids = [str(row[0]) for row in cursor.fetchall()]
    wanted = set(active_ids)
    active = [entry_id for entry_id in all_ids if entry_id in wanted]
    inactive = [entry_id for entry_id in all_ids if entry_id not in wanted]
    if not inactive:
        return None
    if not active:
        return NOTHING_PASSES, []
    if len(active) <= len(inactive):
        return f"{column} IN ({_placeholders(active)})", active
    return f"{column} NOT IN ({_placeholders(inactive)})", inactive


def filter_conditions(connection: sqlite3.Connection, filter_lists: dict | None):
    """Return ``(conditions, params)`` on the columns of ``sets`` for ``filter_lists``.

    ``filter_lists`` maps a public category name to its active ids: only
    sets whose entry is active pass, an empty list lets nothing of that
    category pass. A category missing from the dict (or ``None`` for the
    whole filter) is not filtered. No value of ``filter_lists`` becomes
    statement text. The ``FILTER_SWITCHES`` are left to :func:`define_filter`:
    the music lists use these conditions without dat.db and artwork.db.
    """

    filter_lists = filter_lists or {}
    conditions: list = []
    params: list = []
    cursor = connection.cursor()
    try:
        for categories, column, table in _FILTER_COLUMNS:
            if not any(category in filter_lists for category in categories):
                continue
            active = [entry_id for category in categories
                      for entry_id in (filter_lists.get(category) or [])]
            condition = _category_condition(cursor, column, table, active)
            if condition is None:
                log(f"UMSA database: filter_conditions: all of {table} active, no condition",
                    level='debug')
                continue
            conditions.append(condition[0])
            params.extend(condition[1])
    finally:
        cursor.close()
    return conditions, params


def usable_switches(connection: sqlite3.Connection) -> tuple[str, ...]:
    """Return the ``FILTER_SWITCHES`` that count now.

    Without a stored ROM scan or without any artwork the switches that ask for
    them would hide everything; they are ignored until there is a scan.
    """

    scanned = {
        'dat': DatRepository(connection, 'dat').has_rom_scan(),
        'art': connection.execute("SELECT 1 FROM art.art_set LIMIT 1").fetchone() is not None,
    }
    return tuple(switch for switch in FILTER_SWITCHES
                 if switch == FILTER_MUSIC or all(scanned[name] for name in _SWITCH_SCHEMAS[switch]))


def _quoted(names) -> str:
    return ', '.join(f"'{name}'" for name in names)


def _software_with_art(types) -> str:
    """Return the query for the software with artwork of ``types`` in any of its sets."""

    # the join order is fixed: from the few rows of these types to their sets
    return ("SELECT owner.softwarelink_id FROM art.art_set AS found "
            "CROSS JOIN sets AS owner ON owner.id = found.id "
            f"WHERE found.type IN ({_quoted(types)})")


def _switch_condition(switch: str, rom_scan: bool) -> str:
    """Return the condition of a switch on the columns of ``sets``.

    Pictures and music count for the whole software: a program shows those of
    another version when the own set has none. Music is a set of the
    ``MUSIC_LISTS``, one whose file was found after a ``rom_scan``, or a
    soundtrack in the artwork.
    """

    if switch == FILTER_SCRAPED:
        return found_condition("sets.id", "dat")
    if switch == FILTER_MUSIC:
        there = f" AND {found_condition('tune.id', 'dat')}" if rom_scan else ''
        software = ("SELECT tune.softwarelink_id FROM sets AS tune WHERE tune.swllink_id IN "
                    f"(SELECT id FROM swl WHERE name IN ({_quoted(MUSIC_LISTS)})){there} "
                    f"UNION ALL {_software_with_art(('soundtrack',))}")
    else:
        software = _software_with_art(
            COVER_FLYER_ART_TYPES if switch == FILTER_COVERS else SCREEN_ART_TYPES)
    return f"sets.softwarelink_id IN ({software})"


def define_filter(connection: sqlite3.Connection, filter_lists: dict | None):
    """Build the filter clauses for ``filter_lists`` and count what passes.

    Returns ``(state, display_string)``: ``state`` carries the clauses of
    :func:`filter_conditions` as ``filter_where``/``filter_where_params``
    (``filter_join`` stays empty), ``display_string`` the
    ``"count (percent%)"`` label. Every one of the ``FILTER_SWITCHES`` that is
    on and usable (:func:`usable_switches`) adds its condition.
    """

    filter_where, filter_where_params = filter_conditions(connection, filter_lists)
    switches = [switch for switch in FILTER_SWITCHES if (filter_lists or {}).get(switch)]
    only_found = False
    if switches:
        usable = usable_switches(connection)
        only_found = FILTER_SCRAPED in switches and FILTER_SCRAPED in usable
        filter_where.extend(_switch_condition(switch, FILTER_SCRAPED in usable)
                            for switch in switches if switch in usable)
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT COUNT (software.id) FROM software")
        all_count = _fetch_scalar(cursor)
        if NOTHING_PASSES in filter_where:
            count = 0
        elif filter_where:
            cursor.execute(
                "SELECT COUNT (DISTINCT sets.softwarelink_id) FROM sets "
                f"WHERE {' AND '.join(filter_where)}", filter_where_params)
            count = _fetch_scalar(cursor)
        else:
            cursor.execute(
                "SELECT COUNT (DISTINCT software.id) FROM sets "
                "JOIN software ON software.id = sets.softwarelink_id")
            count = _fetch_scalar(cursor)
        percent = round(count / float(all_count) * 100) if all_count > 0 else 0
    finally:
        cursor.close()

    log(f"UMSA database: define_filter: {len(filter_where)} conditions, "
        f"{len(filter_where_params)} parameters", level='debug')
    state = GamelistFilter(
        filter_where=tuple(filter_where),
        filter_where_params=tuple(filter_where_params),
        only_found=only_found,
    )
    return state, f"{count} ({percent}%)"


# Sort keys of the boundary row (software of the current set).
_BOUNDARY_SELECT = (
    "SELECT software.name, year.name, company.name, software.id FROM software "
    "JOIN year ON year.id = software.year_id "
    "JOIN company ON company.id = software.developer_id")
# The complete list reads software directly (one row per software, the name
# order follows ix_software_name) instead of DISTINCT over all sets.
_COMPLETE_FROM = (
    "FROM software JOIN year ON year.id = software.year_id "
    "JOIN company ON company.id = software.developer_id")
_COMPLETE_SELECT = (
    "SELECT software.id, software.name, year.name as year, company.name as company "
    + _COMPLETE_FROM)


def _prev_row():
    """Return the Prev sentinel row."""
    return {'id': "prev", 'name': "", 'year': "<<<", 'company': '<<<'}


def _next_row():
    """Return the Next sentinel row."""
    return {'id': "next", 'name': "", 'year': ">>>", 'company': '>>>'}


def _fetch_boundary(cursor, set_id, software_id):
    """Return ``(name, year, company, software id)`` of the current software."""

    if set_id:
        cursor.execute(
            f"{_BOUNDARY_SELECT} JOIN sets ON software.id = sets.softwarelink_id "
            "WHERE sets.id = ?", (set_id,))
        return cursor.fetchone()
    if software_id:
        cursor.execute(f"{_BOUNDARY_SELECT} WHERE software.id = ?", (software_id,))
        return cursor.fetchone()
    log("UMSA database: execute_statement: no set or software id error",
        level='debug')
    return None


def _order_of(state):
    """Return ``(ORDER BY columns, sort keys)``; resets an unknown order."""

    order = _ORDER_SQL.get(state.order)
    if order is None:
        state.order = _ORDER_FALLBACK
        order = _ORDER_FALLBACK + ", software.id"
    return order, _ORDER_KEYS.get(state.order, _FALLBACK_KEYS)


def _key_values(keys, boundary):
    """Return the values of the sort ``keys`` of a boundary row."""

    values = {"software.name": boundary[0], "year.name": boundary[1],
              "company.name": boundary[2], "software.id": boundary[3]}
    return [values[k] for k in keys]


def _window_rows(window, start, total, index):
    """Add the Prev/Next sentinels to a window of the list.

    ``window`` holds the rows ``start`` … ``start + PAGE_SIZE`` of a list of
    ``total`` rows, ``index`` is the row of the current software. Returns
    ``(slist, pos)``.
    """

    pos = index - start
    if start > 0:
        window.insert(0, _prev_row())
        pos += 1
    if start + PAGE_SIZE < total:
        window.append(_next_row())
    return window, pos


def _window_start(index, total):
    """Return the first row of the window around row ``index``.

    The current software is row 50 (1-based), clamped to the list; a short
    list is shown completely.
    """

    return max(0, min(index - (PAGE_SIZE // 2 - 1), total - PAGE_SIZE))


def list_page(rows, start):
    """Return ``(slist, pos)``: the page of the list ``rows`` from row ``start``.

    Adds the ``prev``/``next`` sentinel rows; ``pos`` is the row ``start``.
    """

    return _window_rows(rows[start:start + PAGE_SIZE], start, len(rows), start)


def _page_rows(slist, prevnext):
    """Turn a fetched Prev/Next page into ``(slist, pos)``.

    A page holds PAGE_SIZE rows including the boundary row; the extra fetched
    row only signals that the list goes on.
    """

    more = len(slist) > PAGE_SIZE
    slist = slist[:PAGE_SIZE]
    if prevnext == 'next':
        # Boundary row first; the way back is always possible.
        slist.insert(0, _prev_row())
        if more:
            slist.append(_next_row())
        return slist, 1
    # Prev: fetched in descending order, boundary row last after reverse.
    slist.reverse()
    slist.append(_next_row())
    if more:
        slist.insert(0, _prev_row())
    return slist, len(slist) - 2  # the boundary row, before the next entry


def _complete_list_clause(state, filtered):
    """Return ``(sql, params)``: software of the complete list.

    A software belongs to the list when one of its sets passes the active
    filter (``filtered``) or, without filter, when it has a set at all.
    """

    # umsa.db has no index on sets.softwarelink_id: a correlated EXISTS scans
    # all sets once per software (hangs for minutes); IN runs the subquery once
    if filtered:
        return ("software.id IN (SELECT sets.softwarelink_id FROM sets {} WHERE {})".format(
                    " ".join(state.filter_join), " AND ".join(state.filter_where)),
                list(state.filter_where_params))
    return "software.id IN (SELECT sets.softwarelink_id FROM sets)", []


def _fetch_dict_rows(cursor, sql, params):
    """Run ``sql`` and return its rows as dicts."""
    cursor.execute(sql, params)
    return [dict(row) for row in cursor.fetchall()]


def _complete_window(cursor, cond, params, order, keys, boundary):
    """Return ``(slist, pos, total)``: the window around the current software.

    One pass counts the list, the rows before the current software and
    whether it is part of the list; two keyset queries then read only the
    rows of the window. A software that is not in the list (or no current
    software) starts the window at the top, like the full-list path.
    """

    index = 0
    member = False
    if boundary is None:
        cursor.execute(f"SELECT COUNT(*) {_COMPLETE_FROM} WHERE {cond}", params)
        total = cursor.fetchone()[0]
    else:
        values = _key_values(keys, boundary)
        before_sql, before_params = _page_condition(keys, values, 'prev', inclusive=False)
        cursor.execute(
            f"SELECT COUNT(*), TOTAL({before_sql}), TOTAL(software.id = ?) "
            f"{_COMPLETE_FROM} WHERE {cond}",
            [*before_params, boundary[3], *params])
        total, before, found = cursor.fetchone()
        member = bool(found)
        if member:
            index = int(before)
    if not total:
        return [], 0, 0

    start = _window_start(index, total)
    if not member:
        window = _fetch_dict_rows(
            cursor, f"{_COMPLETE_SELECT} WHERE {cond} ORDER BY {order} "
            f"LIMIT {PAGE_SIZE}", params)
    else:
        n_before = index - start
        window = []
        if n_before:
            desc = ", ".join(f"{k} DESC" for k in keys)
            window = _fetch_dict_rows(
                cursor, f"{_COMPLETE_SELECT} WHERE {before_sql} AND {cond} "
                f"ORDER BY {desc} LIMIT {n_before}", before_params + params)
            window.reverse()
        after_sql, after_params = _page_condition(keys, values, 'next')
        asc = ", ".join(f"{k} ASC" for k in keys)
        window += _fetch_dict_rows(
            cursor, f"{_COMPLETE_SELECT} WHERE {after_sql} AND {cond} "
            f"ORDER BY {asc} LIMIT {PAGE_SIZE - n_before}", after_params + params)
    slist, pos = _window_rows(window, start, total, index)
    return slist, pos, total


def _execute_complete(connection, state, set_id, software_id, prevnext):
    """:func:`execute_statement` for the complete list (no selector).

    Reads only the shown window or page instead of every software; the
    result has the same shape as the full-list path.
    """

    time_start = time.time()
    order, keys = _order_of(state)
    filtered = bool(state.use_filter and state.filter_where)
    cursor = connection.cursor()
    try:
        boundary = _fetch_boundary(cursor, set_id, software_id)
        if prevnext and boundary is None:
            log("UMSA database: execute_statement: no software name for "
                f"{prevnext}, empty result", level='debug')
            return [], 0, 0
        slist, pos, result_count = [], 0, 0
        # With an active filter that leaves nothing, retry once without it.
        for apply_filter in ((True, False) if filtered else (False,)):
            cond, params = _complete_list_clause(state, apply_filter)
            if prevnext:
                page_where, page_params = _page_condition(
                    keys, _key_values(keys, boundary), prevnext)
                direction = "ASC" if prevnext == 'next' else "DESC"
                page_order = ", ".join(f"{k} {direction}" for k in keys)
                rows = _fetch_dict_rows(
                    cursor, f"{_COMPLETE_SELECT} WHERE {page_where} AND {cond} "
                    f"ORDER BY {page_order} LIMIT {PAGE_SIZE + 1}",
                    page_params + params)
                if rows:
                    slist, pos = _page_rows(rows, prevnext)
            else:
                slist, pos, result_count = _complete_window(
                    cursor, cond, params, order, keys, boundary)
            if slist:
                break
            if apply_filter:
                log("UMSA database: fetch list: no result, retry without filters",
                    level='debug')
    finally:
        cursor.close()
    log(f'UMSA database: execute_statement (complete list) '
        f'{(time.time() - time_start) * 1000:.0f}ms', level='debug')
    return slist, pos, result_count


def execute_statement(connection: sqlite3.Connection, state: GamelistFilter,  # noqa: PLR0912, PLR0915 - selector, filter and retry paths in one query
                      set_id=None, software_id=None, prevnext=None):
    """Run one game list query for ``state``; return ``(slist, pos, result_count)``.

    Rows are dicts with ``id``/``name``/``year``/``company``, plus the
    ``prev``/``next`` sentinel rows. An unknown ``state.order`` is reset in
    place to the fallback, so :class:`Gamelist` can take it over. An active
    filter that leaves nothing is retried once without it. The complete list
    reads only the shown window; lists with a selector are read completely.
    An invalid ``prevnext`` gives an empty result.
    """

    if prevnext not in (None, '', 'prev', 'next'):
        log(f"UMSA database: execute_statement: invalid prevnext {prevnext!r}",
            level='debug')
        return [], 0, 0

    if not state.where and not state.join:
        return _execute_complete(connection, state, set_id, software_id, prevnext)

    time_start = time.time()
    result_count = 0
    where = ""
    where_params = []
    filter_join_list = list(state.filter_join)
    filter_join = " ".join(filter_join_list)
    filter_where = " AND ".join(state.filter_where)
    filter_where_params = list(state.filter_where_params)
    state_where_params = list(state.where_params)
    filter_on = bool(state.use_filter and filter_where)
    filters_applied = False
    if filter_on and state.where:
        s_join = filter_join if state.join in filter_join_list else f"{state.join} {filter_join}"
        where = (f"sets.id IN (SELECT sets.id FROM sets {s_join} "
                 f"WHERE {state.where} AND {filter_where})")
        where_params = state_where_params + filter_where_params
        filters_applied = True
    elif filter_on:
        where = f"sets.id IN (SELECT sets.id FROM sets {filter_join} WHERE {filter_where})"
        where_params = filter_where_params
        filters_applied = True
    elif state.where and state.use_filter and not state.join:
        # a selector on the columns of sets (source) needs no subquery
        where = state.where
        where_params = state_where_params
    elif state.where:
        where = f"sets.id IN (SELECT sets.id FROM sets {state.join} WHERE {state.where})"
        where_params = state_where_params
    else:
        log("UMSA database: execute_statement: no join and where clause", level='debug')

    # Selector-only retry: keeps the selector and the Prev/Next boundary,
    # drops the filter.
    if state.where:
        retry_where = f"sets.id IN (SELECT sets.id FROM sets {state.join} WHERE {state.where})"
        retry_params = list(state.where_params)
    else:
        retry_where = ""
        retry_params = []

    cursor = connection.cursor()
    try:
        boundary = _fetch_boundary(cursor, set_id, software_id)
        if prevnext and boundary is None:
            log("UMSA database: execute_statement: no software name for "
                f"{prevnext}, empty result", level='debug')
            return [], 0, 0
        order, keys = _order_of(state)
        if prevnext:
            page_where, page_params = _page_condition(
                keys, _key_values(keys, boundary), prevnext)
            direction = "ASC" if prevnext == 'next' else "DESC"
            # One row more than a page tells whether another page follows.
            page_order = ", ".join(f"{k} {direction}" for k in keys)
            page_limit = f"LIMIT {PAGE_SIZE + 1}"
        time_rampup = time.time()

        # At most two attempts: the second is the selector-only retry and only
        # runs when a filter was applied to the first.
        slist = []
        attempt = 0
        while attempt < 2:
            attempt += 1
            if not prevnext:
                i_where = "WHERE " + where if where else ""
                i_params = list(where_params)
                limit = ""
                i_order = order
            else:
                if where:
                    i_where = f'WHERE {page_where} AND {where}'
                    i_params = page_params + list(where_params)
                else:
                    i_where = f'WHERE {page_where}'
                    i_params = list(page_params)
                i_order = page_order
                limit = page_limit
            select_statement = f"SELECT DISTINCT \
                    software.id, software.name, year.name as year, company.name as company \
                FROM sets \
                    JOIN software ON software.id = sets.softwarelink_id \
                    JOIN year ON year.id = software.year_id \
                    JOIN company ON company.id = software.developer_id \
                {i_where} ORDER BY {i_order} {limit}"
            cursor.execute(select_statement, i_params)
            slist = [dict(row) for row in cursor.fetchall()]
            if slist:
                break
            if attempt == 1 and filters_applied:
                log("UMSA database: fetch list: no result, retry without filters",
                    level='debug')
                where = retry_where
                where_params = retry_params
                filters_applied = False
            else:
                break
        time_fetch = time.time()

        if not slist:
            return [], 0, 0

        if not prevnext:
            result_count = len(slist)
            # A current software outside the (filtered) list starts the
            # window at the top.
            index = 0
            if boundary is not None:
                index = next(
                    (i for i, row in enumerate(slist) if row['id'] == boundary[3]), 0)
            start = _window_start(index, len(slist))
            slist, pos = _window_rows(
                slist[start:start + PAGE_SIZE], start, len(slist), index)
        else:
            slist, pos = _page_rows(slist, prevnext)
        time_rest = time.time()
    finally:
        cursor.close()
    log(f'UMSA database: execute_statement: begin {(time_rampup - time_start) * 1000:.0f}ms', level='debug')
    log(f'UMSA database:                   fetch {(time_fetch - time_rampup) * 1000:.0f}ms', level='debug')
    log(f'UMSA database:                   pos   {(time_rest - time_fetch) * 1000:.0f}ms', level='debug')
    log(f'UMSA database:                   all   {(time_rest - time_start) * 1000:.0f}ms', level='debug')
    return slist, pos, result_count


def software_query():
    """Return the selector ``(join, where, params)`` of the complete list."""

    return '', '', []


def source_query(source):
    return '', 'sets.source = ?', [source]


def category_query(cat):
    return ("JOIN category ON category.id = sets.classification_id",
            'category.name = ?', [cat])


def year_query(year):
    return 'JOIN year ON year.id = sets.year_id', 'year.name = ?', [year]


def year_span_names(year, span):
    """Return the ``year.name`` values of ``year`` ± ``span``, or ``None``.

    Every year of the range comes with its uncertain form (``1989?``).
    ``None`` when ``year`` is no concrete year (``198?``, ``????``, ``0000``,
    empty or ``None``); a trailing ``?`` of a concrete year is ignored.

    Raises:
        ValueError: ``span`` is negative.
    """
    if span < 0:
        raise ValueError(f"span must not be negative: {span}")
    if not year:
        return None
    base = year[:-1] if year.endswith('?') else year
    if not _CONCRETE_YEAR.fullmatch(base) or base == '0000':
        return None
    names = []
    for value in range(int(base) - span, int(base) + span + 1):
        names.extend((f"{value:04d}", f"{value:04d}?"))
    return names


def years_query(names):
    return ('JOIN year ON year.id = sets.year_id',
            f'year.name IN ({_placeholders(names)})', list(names))


def players_query(players):
    return ('JOIN nplayers ON nplayers.id = sets.nplayers_id',
            'nplayers.name = ?', [players])


def swl_query(swl_name):
    return 'JOIN swl ON swl.id = sets.swllink_id', 'swl.name = ?', [swl_name]


def company_query(connection: sqlite3.Connection, company):
    """Return the selector of a company name, including its clone family.

    The family is the parent company and its direct ``cloneof_id`` children;
    deeper descendants are not included.
    """

    cursor = connection.cursor()
    try:
        # An unknown company has no row: no ids, the name match finds nothing.
        cursor.execute("SELECT id, cloneof_id FROM company WHERE company.name = ?", (company,))
        row = cursor.fetchone()
        cloneof_id = None
        if row is not None:
            cloneof_id = row['cloneof_id'] or row['id']
        all_company_ids = []
        if cloneof_id:
            cursor.execute("SELECT id FROM company \
                WHERE cloneof_id = ? OR id = ?", (cloneof_id, cloneof_id))
            for i in cursor.fetchall():
                all_company_ids.append(str(i['id']))
    finally:
        cursor.close()
    join = 'JOIN company ON company.id = sets.publisher_id'
    if all_company_ids:
        where = 'company.id IN ({})'.format(
            ",".join("?" * len(all_company_ids)))
        params = all_company_ids
    else:
        where = 'company.name = ?'
        params = [company]
    return join, where, params


class Gamelist:
    """Filter, order and selector state of the game lists.

    ``get_connection`` is asked on every call, because ``DBMod.open_db``
    replaces the connection after a database update.

    Attributes:
        use_filter: Whether the active filter is applied.
        order: ``name``, ``year`` or ``publisher``.
        filter_lists: Selections of the active filter, see :meth:`define_filter`.
        filter_join: Its clauses (with ``filter_where`` and
            ``filter_where_params``), for queries inside Core only.
        filter_version: Changes with every :meth:`define_filter`; part of the
            key of what is remembered per filter, as another ROM scan leaves
            the clauses unchanged.
        join: Selector of the last list (with ``where`` and
            ``where_params``), set by the ``get_by_*`` family and reused for
            its Prev/Next pages.
    """

    def __init__(self, get_connection):
        """Start with the name order, the filter on and no selector."""
        self._get_connection = get_connection
        self.use_filter = True
        self.order = 'name'
        self.join = ''
        self.where = ''
        self.where_params = []
        self.filter_lists = {}
        self.filter_join = []
        self.filter_where = []
        self.filter_where_params = []
        self.filter_version = 0
        self._only_found = False
        self._scan_versions = {}
        self._search = SoftwareSearch(get_connection)
        self._random_ids_token = None
        self._random_ids_cache = {}

    def search(self, term):
        """Search software by name; return a ``software_search.SearchResult``.

        The active filter applies while ``use_filter`` is on. The selector of
        the last list (``join``/``where``) is left alone.
        """

        self.follow_scans()
        if self.use_filter:
            return self._search.search(
                term, tuple(self.filter_join), tuple(self.filter_where),
                tuple(self.filter_where_params))
        return self._search.search(term)

    def set_filter_enabled(self, flag):
        self.use_filter = flag

    @property
    def only_found(self):
        """Whether the lists show only sets with found ROMs (the filter is on and says so)."""
        self.follow_scans()
        return bool(self.use_filter and self._only_found)

    def follow_scans(self):
        """Define the filter again when a switch asks for a scan and its database changed since.

        Every query of this class does so; a caller that reads the
        ``filter_*`` clauses itself calls it first.
        """

        if self._read_scan_versions(self.filter_lists) != self._scan_versions:
            self.define_filter(self.filter_lists)

    def _read_scan_versions(self, filter_lists):
        """Return ``{schema: number}`` of the databases the switches in ``filter_lists`` ask.

        A number changes when another connection commits to its database.
        """

        schemas = {schema for switch, names in _SWITCH_SCHEMAS.items()
                   if filter_lists.get(switch) for schema in names}
        return {schema: self._get_connection().execute(
            f"PRAGMA {schema}.data_version").fetchone()[0] for schema in schemas}

    def usable_switches(self):
        """Return the ``FILTER_SWITCHES`` that count now, see :func:`usable_switches`."""
        return usable_switches(self._get_connection())

    def set_order(self, order):
        """Set the list ordering for subsequent queries.

        Accepts ``name``, ``year`` and ``publisher``;
        :meth:`execute_statement` falls back to the name ordering for any
        other value.
        """

        self.order = order

    def define_filter(self, filter_lists):
        """Make ``filter_lists`` the active filter and return its count label.

        Keeps a copy, so a later change of the lists does not count before
        the next call. After an error the previous filter stays active.
        """

        scan_versions = self._read_scan_versions(filter_lists or {})
        state, display = define_filter(self._get_connection(), filter_lists)
        self.filter_lists = {
            category: list(ids or ()) for category, ids in (filter_lists or {}).items()}
        self.filter_join = list(state.filter_join)
        self.filter_where = list(state.filter_where)
        self.filter_where_params = list(state.filter_where_params)
        self.filter_version += 1
        self._only_found = state.only_found
        self._scan_versions = scan_versions
        self._random_ids_cache = {}
        return display

    def execute_statement(self, set_id=None, software_id=None, prevnext=None, use_filter=None):
        """Run the list query of the current selector, filter and order.

        ``use_filter`` overrides :attr:`use_filter` for this call only.
        """

        self.follow_scans()
        state = GamelistFilter(
            join=self.join,
            where=self.where,
            order=self.order,
            use_filter=self.use_filter if use_filter is None else use_filter,
            filter_join=tuple(self.filter_join),
            filter_where=tuple(self.filter_where),
            where_params=tuple(self.where_params),
            filter_where_params=tuple(self.filter_where_params),
        )
        slist, pos, result_count = execute_statement(
            self._get_connection(), state, set_id, software_id, prevnext)
        self.order = state.order
        return slist, pos, result_count

    def all_software(self) -> list[dict]:
        """Return the whole list of software by name, for a program that keeps it in memory.

        Rows have ``id``, ``name``, ``year``, ``company`` and ``systems``, the
        sorted labels of all systems the software exists on, whatever the
        filter hides. The active filter applies while ``use_filter`` is on;
        one that leaves nothing gives an empty list. The selector of the last
        list is left alone.
        """

        return complete_lists.all_software(self._get_connection(), *_complete_list_clause(
            self._active_filter(), bool(self.use_filter and self.filter_where)))

    def folders(self, software: list[dict]) -> dict[str, list[complete_lists.Folder]]:
        """Return the folders of the rows ``software`` of :meth:`all_software`.

        The keys are those of ``complete_lists.FOLDER_KINDS``. A software is
        in the folders of all its sets, whatever the filter hides; the music
        lists count only for software that has no other set.
        """

        return complete_lists.folders(self._get_connection(), software)

    def all_sets(self, tunes: bool = False) -> list[complete_lists.SetRow]:
        """Return all sets by title, for a program that keeps them in memory.

        The active filter applies while ``use_filter`` is on; one that leaves
        nothing gives an empty list. The selector of the last list is left alone.

        Args:
            tunes: Whether the sets of the music lists are there although
                their software has other sets.
        """

        conditions, params = self._active_conditions()
        connection = self._get_connection()
        found = (found_condition('sets.id', 'dat')
                 if DatRepository(connection, 'dat').has_rom_scan() else '1')
        return complete_lists.all_sets(connection, conditions, params, found, tunes)

    def passing_sets(self) -> dict[int, int]:
        """Return the software id by set id for the sets that pass the active filter.

        For a program that filters the lists it keeps in memory. All sets
        while ``use_filter`` is off.
        """

        return complete_lists.passing_sets(self._get_connection(), *self._active_conditions())

    def _active_conditions(self) -> tuple[list, list]:
        """Return ``(conditions, params)`` of the active filter on ``sets``."""

        self.follow_scans()
        if not self.use_filter:
            return [], []
        return list(self.filter_where), list(self.filter_where_params)

    def _active_filter(self) -> GamelistFilter:
        """Return the filter without a selector, defined again after a ROM scan."""

        self.follow_scans()
        return GamelistFilter(
            use_filter=self.use_filter,
            filter_join=tuple(self.filter_join),
            filter_where=tuple(self.filter_where),
            filter_where_params=tuple(self.filter_where_params))

    def get_by_software(self, set_id):
        self.join, self.where, self.where_params = software_query()
        return self.execute_statement(set_id)

    def get_software_for_source(self, set_id, source):
        """Return all software of the MAME driver ``source``; the active filter never applies."""
        self.join, self.where, self.where_params = source_query(source)
        return self.execute_statement(set_id, use_filter=False)

    def get_by_cat(self, cat, set_id):
        self.join, self.where, self.where_params = category_query(cat)
        return self.execute_statement(set_id)

    def get_by_year(self, year, set_id):
        self.join, self.where, self.where_params = year_query(year)
        return self.execute_statement(set_id)

    def get_by_years(self, names, set_id):
        self.join, self.where, self.where_params = years_query(names)
        return self.execute_statement(set_id)

    def get_by_players(self, players, set_id):
        self.join, self.where, self.where_params = players_query(players)
        return self.execute_statement(set_id)

    def get_by_company(self, company, set_id):
        self.join, self.where, self.where_params = company_query(
            self._get_connection(), company)
        return self.execute_statement(set_id)

    def get_by_swl(self, swl_name, set_id):
        self.join, self.where, self.where_params = swl_query(swl_name)
        return self.execute_statement(set_id)

    def get_random_id(self):
        """Return the id of a random software, or ``None`` for an empty DB.

        The filter is applied only while ``use_filter`` is on. When it leaves
        nothing, the pick falls back to the whole database (like the
        selector-only retry of :meth:`execute_statement` and the random
        artwork). Every software has the same chance, whatever its number of
        sets.
        """

        self.follow_scans()
        if self.use_filter and self.filter_where:
            ids = self._random_candidates(True)
            if ids:
                return random.choice(ids)
            log("UMSA database: get_random_id: filter leaves nothing, "
                "picking unfiltered", level='debug')
        ids = self._random_candidates(False)
        return random.choice(ids) if ids else None

    def _random_candidates(self, filtered):
        """Return the software ids :meth:`get_random_id` picks from.

        The ids of one filter (or of the whole database) are read once and
        kept, so a pick does not sort all software by ``RANDOM()``. umsa.db is
        read-only, so the lists are dropped only when the connection or the
        filter changes.
        """

        connection = self._get_connection()
        if connection is not self._random_ids_token:
            self._random_ids_cache = {}
            self._random_ids_token = connection
        cache = self._random_ids_cache

        key = None
        where, params = '', []
        if filtered:
            key = (tuple(self.filter_join), tuple(self.filter_where),
                   tuple(self.filter_where_params))
            where = "WHERE sets.id IN (SELECT sets.id FROM sets {} WHERE {})".format(
                " ".join(self.filter_join), " AND ".join(self.filter_where))
            params = list(self.filter_where_params)
        if key in cache:
            return cache[key]

        cursor = connection.cursor()
        try:
            cursor.execute(
                "SELECT DISTINCT sets.softwarelink_id FROM sets "
                "JOIN software ON software.id = sets.softwarelink_id "
                f"{where}", params)
            ids = array('q', (row[0] for row in cursor.fetchall()))
        finally:
            cursor.close()

        if len(cache) >= _RANDOM_ID_CACHE_SIZE:
            cache.clear()
        cache[key] = ids
        return ids


def build_filter_lists(filter_lists, category, games):
    """Return ``{'active': […], 'inactive': […]}`` entries of a filter category.

    ``games`` is the game repository. ``active`` holds the entries whose id
    is in ``filter_lists[category]``, in database order. Each entry is
    ``{'id': str, 'name', 'count'}``; an unknown category gives empty lists.
    """

    active_ids = set(filter_lists.get(category, []))
    active = []
    inactive = []
    for entry in (games.get_all_dbentries(category) or []):
        item = {'id': str(entry['id']), 'name': entry['name'], 'count': entry['count']}
        (active if item['id'] in active_ids else inactive).append(item)
    return {'active': active, 'inactive': inactive}


FILTER_OPTIONS = ('all', 'none', 'invert')


def apply_filter_option(option, current_ids, entries):
    """Return the selected ids of a filter category after a filter option.

    ``option`` is ``'all'``, ``'none'`` or ``'invert'``; ``entries`` are the
    rows of ``games.get_all_dbentries(category)``. Ids are strings in
    database order.

    Raises:
        ValueError: ``option`` is none of ``FILTER_OPTIONS``.
    """

    if option == 'none':
        return []
    ids = [str(entry['id']) for entry in (entries or [])]
    if option == 'all':
        return ids
    if option == 'invert':
        current = set(current_ids)
        return [entry_id for entry_id in ids if entry_id not in current]
    raise ValueError(f"unknown filter option {option!r}")
