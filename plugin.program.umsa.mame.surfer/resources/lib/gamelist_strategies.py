"""Gamelist dispatch strategies used by umsa_gui.gamelist.update_gamelist.

`GAMELIST_STRATEGIES` is keyed by the menu codes `M_*` of
`umsa_gui.constants`. Strategies receive a minimal context object with only
the data and callbacks they need. They return either the 4-tuple
`(results, pos, gl_label, gl_options)` or `EARLY_RETURN` when they have fully
handled the request themselves.
"""

import xbmc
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
    M_ALLEMUS,
    M_CAT,
    M_LSSAVER,
    M_MACHINE,
    M_MAKER,
    M_PLAYERS,
    M_PLAYSTAT,
    M_REC,
    M_SEARCH,
    M_SERIES,
    M_SOURCE,
    M_SWL,
    M_YEAR,
    OPTION_NEW_SEARCH,
    OPTIONS_ORDER,
    OPTIONS_PLAY_STATUS,
    OPTIONS_YEAR_SPAN,
)
from umsa_gui.strings import tr

EARLY_RETURN = object()


def _action_row(action, name):
    """Return a list row that starts ``action`` when clicked."""

    return {'id': f"{ENTRY_ACTION}::{action}", 'name': name,
            'year': ">>>", 'maker': "<<<"}


def all_games(ctx):
    xbmc.log("UMSA gui: update_gamelist: get_by_software")
    results, pos, count = ctx.db.gamelist.get_by_software(ctx.actset['id'])
    gl_label = tr(S.LIST_COMPLETE, count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def software_list(ctx):
    xbmc.log("UMSA gui: update_gamelist: get_by_swl")
    results, pos, count = ctx.db.gamelist.get_by_swl(
        ctx.actset['swl_name'],
        ctx.actset['id'],
    )
    gl_label = tr(S.LIST_SWL, ctx.actset['swl_name'], count)
    gl_options = ("all swls", "get connected swls")

    return results, pos, gl_label, gl_options


def category(ctx):
    results, pos, count = ctx.db.gamelist.get_by_cat(
        ctx.actset['category'], ctx.actset['id']
    )
    gl_label = tr(S.LIST_CATEGORY, ctx.actset['category'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def year(ctx):
    base = ctx.actset['year']
    names = year_span_names(base, ctx.year_span)
    if names is None:
        results, pos, count = ctx.db.gamelist.get_by_year(base, ctx.actset['id'])
        return results, pos, tr(S.LIST_YEAR, base, count), ()

    results, pos, count = ctx.db.gamelist.get_by_years(names, ctx.actset['id'])
    if ctx.year_span:
        gl_label = tr(S.LIST_YEAR_RANGE, names[0], names[-2], count)
    else:
        gl_label = tr(S.LIST_YEAR, names[0], count)
    return results, pos, gl_label, tuple(OPTIONS_YEAR_SPAN)


def players(ctx):
    results, pos, count = ctx.db.gamelist.get_by_players(
        ctx.actset['nplayers'],
        ctx.actset['id']
    )
    gl_label = tr(S.LIST_PLAYERS, ctx.actset['nplayers'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def maker(ctx):
    results, pos, count = ctx.db.gamelist.get_by_maker(
        ctx.actset['publisher'],
        ctx.actset['id']
    )
    gl_label = tr(S.LIST_PUBLISHER, ctx.actset['publisher'], count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def play_status(ctx):
    results, pos = ctx.db.software.get_last_played("time_played")
    gl_label = tr(S.LIST_PLAY_STATUS)
    gl_options = OPTIONS_PLAY_STATUS

    return results, pos, gl_label, gl_options


def machine(ctx):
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
        results.extend(temp_results)
        results.append({'id': 0, 'name': "----------", 'year': '', 'maker': ''})
        gl_label = tr(S.LIST_MACHINES_FOR, ctx.actset['swl_name'], len(results))
    for i in emus:
        results.append({'id': "emu_conn::{}".format(i['emu_conn_id']),
                        'name': i['name'], 'year': '', 'maker': ''})
    if ctx.actset['swl_name'] == 'exodos':
        results.append(_action_row(ACTION_START_EXODOS, tr(S.START_EXODOS)))
        results.append(_action_row(
            ACTION_START_EXODOS_ALT, tr(S.START_EXODOS_ALT)))
    results.append(_action_row(ACTION_START_MAME, tr(S.START_MAME)))
    results.append(_action_row(ACTION_START_KODI, tr(S.START_KODI)))
    results.append(_action_row(ACTION_CHOOSE_EMULATOR, tr(S.CHOOSE_EMULATOR)))
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def all_emulators(ctx):
    results, pos = [], 0
    for i in ctx.db.emulators.get_emulators():
        results.append(
            {'id': "emu::{}".format(i['id']),
             'name': i['name'],
             'year': '', 'maker': "{} / {}".format(i['mode'], i['zip'])})
    gl_label = tr(S.EMULATORS)
    gl_options = ""

    return results, pos, gl_label, gl_options


def source(ctx):
    results, pos, result_count = ctx.db.gamelist.get_software_for_source(
        ctx.actset['id'], ctx.actset['source']
    )
    gl_label = tr(S.LIST_SOURCE, ctx.actset['source'], result_count)
    gl_options = OPTIONS_ORDER

    return results, pos, gl_label, gl_options


def last_saver(ctx):
    results = []
    # Use database-backed screensaver history instead of legacy file
    history = ctx.db.history.list_screensaver_history()
    for entry in history:
        set_id = entry['set_id']
        software_id = entry['software_id']
        set_info = ctx.db.games.get_set_info_by_id(set_id)
        if set_info is None:
            # Stale history record: set no longer exists in umsa.db
            # Skip but do not delete the history record
            xbmc.log(
                f"UMSA gui: last_saver: skipping stale history entry for set_id={set_id}",
                xbmc.LOGWARNING
            )
            continue
        results.append(
            {'name': set_info['name'],
             'id': str(software_id),
             'year': set_info['year'],
             'maker': set_info['maker'],
            }
        )
    gl_label = tr(S.LIST_SAVER_SESSION)
    gl_options = OPTIONS_ORDER

    return results, 0, gl_label, gl_options


def series(ctx):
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
                    'year': '', 'maker': ''})
            continue
        set_rows.append({'id': row['id'], 'name': row['set_name'],
                         'year': row['year'], 'maker': row['maker'],
                         'set_id': row['set_id']})
    return series_rows + set_rows


def search(ctx):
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
    M_MAKER: maker,
    M_PLAYSTAT: play_status,
    M_MACHINE: machine,
    M_ALLEMUS: all_emulators,
    M_SOURCE: source,
    M_LSSAVER: last_saver,
    M_SERIES: series,
    M_REC: recommended,
    M_SEARCH: search,
}
