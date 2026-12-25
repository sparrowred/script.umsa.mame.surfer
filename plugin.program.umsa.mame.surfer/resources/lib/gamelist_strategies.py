"""Gamelist strategies of ``umsa_gui.gamelist.update_gamelist``, keyed by menu code.

`GAMELIST_STRATEGIES` maps the menu codes `M_*` of `umsa_gui.constants` to a
strategy. A strategy returns `(results, pos, gl_label, gl_options)`, or
`EARLY_RETURN` when it handled the request itself.
"""

import xbmc
from umsa_core.dat_parser import DAT_HISTORY
from umsa_core.gamelist_filter import year_span_names
from umsa_gui import strings as S
from umsa_gui.constants import (
    ACTION_CHOOSE_EMULATOR,
    ACTION_START_EXODOS,
    ACTION_START_EXODOS_ALT,
    ACTION_START_KODI,
    ACTION_START_MAME,
    ENTRY_ACTION,
    ENTRY_SERIES,
    M_ALL,
    M_CAT,
    M_COMPANY,
    M_FAVORITES,
    M_LSSAVER,
    M_MACHINE,
    M_PLAYERS,
    M_PLAYSTAT,
    M_REC,
    M_SEARCH,
    M_SERIES,
    M_SOURCE,
    M_SWL,
    M_YEAR,
    OPTION_NEW_SEARCH,
    OPTIONS_FAVORITES,
    OPTIONS_ORDER,
    OPTIONS_PLAY_STATUS,
    OPTIONS_YEAR_SPAN,
)
from umsa_gui.strings import tr
from umsa_gui.swl_labels import swl_label

EARLY_RETURN = object()


def _action_row(action, name):
    """Return a list row that starts ``action`` when clicked."""

    return {'id': f"{ENTRY_ACTION}::{action}", 'name': name,
            'year': ">>>", 'company': "<<<"}


def all_games(ctx):
    """Return all sets of the selected software."""

    xbmc.log("UMSA gui: update_gamelist: get_by_software")
    results, pos, count = ctx.db.gamelist.get_by_software(ctx.actset['id'])
    gl_label = tr(S.LIST_COMPLETE, count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def software_list(ctx):
    """Return the sets of the software list of the selected software."""

    xbmc.log("UMSA gui: update_gamelist: get_by_swl")
    results, pos, count = ctx.db.gamelist.get_by_swl(
        ctx.actset['swl_name'],
        ctx.actset['id'],
    )
    gl_label = tr(S.LIST_SWL, swl_label(ctx.actset, with_system=True), count)
    gl_options = ("all swls", "get connected swls")

    return results, pos, gl_label, gl_options


def category(ctx):
    """Return the sets of the category of the selected software."""

    results, pos, count = ctx.db.gamelist.get_by_cat(
        ctx.actset['category'], ctx.actset['id']
    )
    gl_label = tr(S.LIST_CATEGORY, ctx.actset['category'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def year(ctx):
    """Return the sets of the year of the selected software, widened by ``ctx.year_span``."""

    base = ctx.actset['year']
    names = year_span_names(base, ctx.year_span)
    if names is None:
        results, pos, count = ctx.db.gamelist.get_by_year(base, ctx.actset['id'])
        return results, pos, tr(S.LIST_YEAR, base, count), ()

    results, pos, count = ctx.db.gamelist.get_by_years(names, ctx.actset['id'])
    if ctx.year_span:  # noqa: SIM108 - readability
        gl_label = tr(S.LIST_YEAR_RANGE, names[0], names[-2], count)
    else:
        gl_label = tr(S.LIST_YEAR, names[0], count)
    return results, pos, gl_label, tuple(OPTIONS_YEAR_SPAN)


def players(ctx):
    """Return the sets with the same number of players."""

    results, pos, count = ctx.db.gamelist.get_by_players(
        ctx.actset['nplayers'],
        ctx.actset['id']
    )
    gl_label = tr(S.LIST_PLAYERS, ctx.actset['nplayers'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def company(ctx):
    """Return the sets of the publisher of the selected software."""

    results, pos, count = ctx.db.gamelist.get_by_company(
        ctx.actset['publisher'],
        ctx.actset['id']
    )
    gl_label = tr(S.LIST_PUBLISHER, ctx.actset['publisher'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def play_status(ctx):
    """Return the recently played software."""

    results, pos = ctx.db.software.get_last_played("time_played")
    gl_label = tr(S.LIST_PLAY_STATUS)
    gl_options = OPTIONS_PLAY_STATUS

    return results, pos, gl_label, gl_options


def _history_line(text):
    """Return the second non-empty line of a history entry, else the first, else ``''``.

    The first line of a history entry is only "Console published N years ago:".
    """

    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    return lines[1] if len(lines) > 1 else ''.join(lines)


def _machine_text(row, history):
    """Return the text of the status area for the machine ``row``.

    Lines: full name (set name), driver; status, filter; category, screen
    type; an empty line; a line of the history entry.
    """

    def joined(*parts):
        return ', '.join(str(part) for part in parts if part)

    return '[CR]'.join((
        joined(f"{row['fullname']} ({row['setname']})", row['source']),
        joined(row['status'] and tr(S.MACHINE_STATUS, row['status']),
               row['filter'] and tr(S.MACHINE_FILTER, row['filter'])),
        joined(row['category'], row['display_type']),
        '',
        _history_line(history),
    ))


def machine(ctx):
    """Return the machines and emulators that run the selected software, plus launch rows.

    The machine rows carry the text of the status area (``text``); the list
    has no options: its order is fixed.
    """

    results, pos = [], 0
    if ctx.actset['swl_name'] == "mame":
        emus = ctx.db.emulators.get_emulators(source=ctx.actset['source'])
        gl_label = tr(
            S.LIST_EMULATORS_FOR_SOURCE, ctx.actset['source'][:-4], len(emus))
    else:
        emus = ctx.db.emulators.get_emulators(swl_name=ctx.actset['swl_name'])
        temp_results, pos = ctx.db.games.get_machines(
            ctx.actset['swl_name'], ctx.actset['machine_name']
        )
        dats = ctx.db.dats.get_dat_for_sets(row['id'] for row in temp_results)
        for row in temp_results:
            row['text'] = _machine_text(row, dats.get(row['id'], {}).get(DAT_HISTORY))
        results.extend(temp_results)
        results.append({'id': 0, 'name': "----------", 'year': '', 'company': ''})
        gl_label = tr(S.LIST_MACHINES_FOR, swl_label(ctx.actset, with_system=True),
                      len(temp_results))
    for i in emus:
        results.append({'id': f"emu_conn::{i['emu_conn_id']}",
                        'name': i['name'], 'year': '', 'company': ''})
    if ctx.actset['swl_name'] == 'exodos':
        results.append(_action_row(ACTION_START_EXODOS, tr(S.START_EXODOS)))
        results.append(_action_row(
            ACTION_START_EXODOS_ALT, tr(S.START_EXODOS_ALT)))
    results.append(_action_row(ACTION_START_MAME, tr(S.START_MAME)))
    results.append(_action_row(ACTION_START_KODI, tr(S.START_KODI)))
    results.append(_action_row(ACTION_CHOOSE_EMULATOR, tr(S.CHOOSE_EMULATOR)))

    return results, pos, gl_label, ()


def source(ctx):
    """Return the software of the MAME driver source of the selected set."""

    results, pos, result_count = ctx.db.gamelist.get_software_for_source(
        ctx.actset['id'], ctx.actset['source']
    )
    gl_label = tr(S.LIST_SOURCE, ctx.actset['source'], result_count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def last_saver(ctx):
    """Return the software the screensaver showed last, newest first."""

    results = []
    history = ctx.db.history.list_screensaver_history()
    for entry in history:
        set_id = entry['set_id']
        software_id = entry['software_id']
        set_info = ctx.db.games.get_set_info_by_id(set_id)
        if set_info is None:
            # The set no longer exists in umsa.db; the history record stays.
            xbmc.log(
                f"UMSA gui: last_saver: skipping stale history entry for set_id={set_id}",
                xbmc.LOGWARNING
            )
            continue
        results.append(
            {'name': set_info['name'],
             'id': str(software_id),
             'year': set_info['year'],
             'company': set_info['company'],
            }
        )
    return results, 0, tr(S.LIST_SAVER_SESSION), ()


def favorite_rows(rows, order):
    """Return the favourite ``rows``; ordered by ``swl``, each software list gets a heading row.

    A heading row has the id ``'0'``, which click and move handlers ignore.
    """

    if order != 'swl':
        return rows
    result = []
    heading = None
    for row in rows:
        swl_title = row.get('swl_description') or row.get('swl') or ''
        if swl_title != heading:
            heading = swl_title
            result.append({'id': '0', 'name': f"[B]{swl_title}[/B]",
                           'year': '', 'company': ''})
        result.append(row)
    return result


def favorites(ctx):
    """Return the favourite sets; a click selects the favourite set."""

    results = favorite_rows(ctx.db.software.get_favorites(ctx.favorites_order),
                            ctx.favorites_order)
    return results, 0, tr(S.LIST_FAVORITES), tuple(OPTIONS_FAVORITES)


def series(ctx):
    """Show the series of the selected software in a popup list."""

    results = ctx.db.games.get_series(ctx.last[ctx.lastptr])
    if results and ctx.popup_gamelist:
        ctx.popup_gamelist(results, tr(S.LIST_SERIES))
    return EARLY_RETURN


def recommended(ctx):
    if ctx.show_rec:
        ctx.show_rec()
    return EARLY_RETURN


def _search_rows(found_rows):
    """List rows of a search: one row per series with several hits, then the sets."""

    members = {}
    for row in found_rows:
        if row['series_id'] is not None:
            members.setdefault(row['series_id'], []).append(row)
    grouped = {series_id for series_id, rows in members.items() if len(rows) > 1}

    series_rows, set_rows = [], []
    for row in found_rows:
        if row['series_id'] in grouped:
            if row is members[row['series_id']][0]:
                series_rows.append({
                    'id': f"{ENTRY_SERIES}::{row['series_id']}",
                    'name': tr(S.LIST_SERIES_ROW, row['series_name'],
                               len(members[row['series_id']])),
                    'year': '', 'company': ''})
            continue
        set_rows.append({'id': row['id'], 'name': row['set_name'],
                         'year': row['year'], 'company': row['company'],
                         'set_id': row['set_id']})
    return series_rows + set_rows


def search(ctx):
    """Return the hits of the last search, grouped by series."""

    found = ctx.db.gamelist.search(ctx.searchold)
    if found.fuzzy:
        gl_label = tr(S.LIST_SEARCH_SIMILAR, found.count, ctx.searchold)
    else:
        gl_label = tr(S.LIST_SEARCH_RESULTS, found.count, ctx.searchold)
    gl_options = (OPTION_NEW_SEARCH,)

    return _search_rows(found.rows), 0, gl_label, gl_options


GAMELIST_STRATEGIES = {
    M_ALL: all_games,
    M_SWL: software_list,
    M_CAT: category,
    M_YEAR: year,
    M_PLAYERS: players,
    M_COMPANY: company,
    M_PLAYSTAT: play_status,
    M_MACHINE: machine,
    M_SOURCE: source,
    M_LSSAVER: last_saver,
    M_FAVORITES: favorites,
    M_SERIES: series,
    M_REC: recommended,
    M_SEARCH: search,
}
