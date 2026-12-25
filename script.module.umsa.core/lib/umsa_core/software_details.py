"""Software details composed from umsa.db, status.db, dat.db and artwork.db.

The single-database reads live in the repositories; this module combines them
(sets grouped by machine, the play status list, the machine of a
software-list set) and holds no connection.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from .dat_parser import DRIVER_WIP, driver_lookup_keys
from .game_labels import make_time_nice, split_gamename
from .logging import log
from .machine_type import machine_type_fields
from .music_lists import MUSIC_LISTS
from .set_ranking import (
    REGIONS,
    UNKNOWN_YEAR,
    default_position,
    detail_tokens,
    machine_order_key,
    preference_order,
    release_year,
    set_rank,
)
from .status_repository import PLAY_STATUS_DEFAULT, PLAY_STATUS_ORDERS
from .swl_medium import medium_of, variant_of

# Sort orders of the favourites list.
FAVORITE_ORDERS = ('name', 'year', 'publisher', 'swl', 'last_played')
FAVORITE_DEFAULT = 'name'

COUNTRIES = {
    '1NTSC' : ('ntsc',),
    '2PAL'  : ('pal',),
    '3US'   : ('usa', 'america', 'nintendo entertainment system /', 'world'),
    '4JP'   : ('jpn', 'japan', 'famicom'),
    '5EU'   : ('euro',),
    '6EU'   : ('euro', 'pal'),
    '7KR'   : ('kor',),
    '8BR'   : ('bra',),
}

# Regions whose machines run a European set when no machine is named Europe/PAL.
_EUROPEAN_REGIONS = tuple(name for name, (_tokens, fallback) in REGIONS.items()
                          if fallback == "Europe")


def status_dict(i):
    """Return the play status dict of a status row.

    ``None`` stays ``None``; a row without a play (only MARP or YouTube
    data) is no play and gives ``None`` too.
    """

    if not i or not i[3]:
        return None

    time_played = make_time_nice(i[2])

    status = {
        'last_played': i[1],
        'time_played': time_played,
        'time_played2': i[2],
        'play_count': i[3],
        'options': i[4],
        'last_nice': make_time_nice(i[1], now=True),
    }
    return status


def _regions_of(text):
    """Return the European regions whose words appear in ``text``."""

    tokens = detail_tokens(text)
    return [name for name in _EUROPEAN_REGIONS if tokens & set(REGIONS[name][0])]


def _european_machine(machines, regions):
    """Return the machine of a European country, or ``None``.

    The first European region of ``regions`` (preference names, best first)
    that names a machine wins, else the first European machine in list order.
    """

    european = [(machine, names) for machine in machines
                if (names := _regions_of(machine['fullname']))]
    for region in regions:
        for machine, names in european:
            if region in names:
                return machine
    return european[0][0] if european else None


def best_machine_for_set(machines, swl_name, detail, swl_machine_id, regions=()):
    """Return the machine MAME starts a software-list set on, or ``None``.

    ``machines`` is the machine list of the software list
    (``GameRepository.get_machines(swl_name)[0]``), ``detail`` the detail
    text of the set (its country decides between several machines) and
    ``swl_machine_id`` the default system of the software list. A European
    set (Europe, PAL or a European country) without a machine of its own
    country or a Europe/PAL machine runs on the machine of a European
    country: its own country first, then the first of the preferred
    ``regions`` that has a machine, else the first in list order.
    """

    if len(machines) == 0:
        return None
    if len(machines) == 1:
        return machines[0]
    if (machines[0]['status'] == "original" and
            machines[1]['status'] == "compatible"
       ):
        return machines[0]

    best_machine = None
    for machine in machines:
        if machine['id'] == swl_machine_id:
            best_machine = machine

    if not best_machine:
        best_machine = machines[0]
    # MAME still connects the famicom to famicom_flop; the disks need the second machine.
    if swl_name == "famicom_flop":
        best_machine = machines[1]

    detail_text = (detail or '').lower()
    for country_sorted in sorted(COUNTRIES.keys()):
        for country in COUNTRIES[country_sorted]:
            if country in detail_text:
                # The current best machine wins if its name has the country.
                for country2 in COUNTRIES[country_sorted]:
                    if country2 in (best_machine['fullname'] or '').lower():
                        return best_machine
                for machine in machines:
                    for country2 in COUNTRIES[country_sorted]:
                        if country2 in (machine['fullname'] or '').lower():
                            best_machine = machine
                            return best_machine
    detail_regions = _regions_of(detail)
    if detail_regions or any(term in detail_text for term in ('euro', 'pal')):
        return _european_machine(machines, (*detail_regions, *regions)) or best_machine
    return best_machine


def machine_alternatives(machines, machine_name, detail, swl_machine_id):
    """Return the set names of machines whose cabinet may stand in for ``machine_name``.

    ``machines``, ``detail`` and ``swl_machine_id`` as for
    :func:`best_machine_for_set`. Order: the default system of the software
    list, the machines whose name has a country of ``detail``, the others;
    each group in list order, ``machine_name`` left out.
    """

    detail_text = (detail or '').lower()
    countries = [country for _key, terms in sorted(COUNTRIES.items())
                 if any(term in detail_text for term in terms) for country in terms]

    def rank(machine):
        if machine['id'] == swl_machine_id:
            return 0
        fullname = (machine['fullname'] or '').lower()
        return 1 if any(country in fullname for country in countries) else 2

    others = [machine for machine in machines if machine['setname'] != machine_name]
    # sorted() is stable: list order within each group
    return tuple(machine['setname'] for machine in sorted(others, key=rank))


def _cached_alternatives(cache, machines, machine_name, set_row, detail):
    """Return :func:`machine_alternatives` for ``set_row`` and its ``detail``, remembered in ``cache``."""

    key = (set_row['swl'], machine_name, detail, set_row['system_id'])
    if key not in cache:
        cache[key] = machine_alternatives(
            machines, machine_name, detail, set_row['system_id'])
    return cache[key]


def add_driver_wip(dats, all_dat, set_drivers):
    """Add the ``WIP Driver`` text of each set's driver to ``all_dat``.

    ``dats`` is the DAT repository. ``set_drivers`` maps a set id to its
    driver source (``sets.source``, e.g. ``snk/lasso.cpp``); the DATs name a
    driver by its file name and only use the path for ambiguous names, so
    both are tried.
    """

    keys = {set_id: driver_lookup_keys(src)
            for set_id, src in set_drivers.items()}
    wanted = {key for set_keys in keys.values() for key in set_keys}
    if not wanted:
        return
    try:
        wip = dats.get_driver_wip(wanted)
    except sqlite3.OperationalError as exc:
        # A dat.db without the driver column: no driver WIP until a rescan.
        log(f"UMSA database: driver WIP unavailable: {exc}", level='debug')
        return
    for set_id, set_keys in keys.items():
        for key in set_keys:
            if key in wip:
                all_dat.setdefault(set_id, {})[DRIVER_WIP] = wip[key]
                break


class SoftwareDetails:
    """Details of a software, composed from the repositories.

    ``games``, ``status``, ``dats`` and ``artwork`` are the repositories of
    ``umsa.db``, ``status.db`` and the attached ``dat``/``art`` schemas
    (``DBMod.games`` ...). ``region_preferences`` are the preferred regions
    (:data:`umsa_core.set_ranking.REGIONS` names, best first) that rank the
    sets of a software.
    """

    def __init__(self, games, status, dats, artwork, region_preferences=()):
        """Keep the repositories; no connection is opened."""
        self._region_preferences = tuple(region_preferences)
        self._games = games
        self._status = status
        self._dats = dats
        self._artwork = artwork

    def get_overview_statistics(self) -> dict:
        """Return whole-library play, favourite, and coverage statistics."""

        counts = self._games.get_overview_counts()
        status_rows = self._status.get_overview_rows()
        infos = self._games.get_set_infos_by_ids(row["id"] for row in status_rows)
        media = self._artwork.get_overview_counts()
        media_set_ids = {
            set_id for category in media.values() for set_id in category["set_ids"]
        }
        existing_media_set_ids = self._games.get_existing_set_ids(media_set_ids)
        for category in media.values():
            category["sets"] = 0
            category["files"] = 0
            for set_id in category.pop("set_ids"):
                files = category["files_by_set"].pop(set_id)
                if set_id in existing_media_set_ids:
                    category["sets"] += 1
                    category["files"] += files
            category.pop("files_by_set")
        played = []
        systems: dict[Any, dict[str, Any]] = {}
        games: dict[int, dict[str, Any]] = {}
        oldest = None

        for row in status_rows:
            info = infos.get(row["id"])
            if info is None:
                continue
            seconds = int(row["time_played"] or 0)
            sessions = int(row["play_count"] or 0)
            played.append((row, info, seconds, sessions))

            system_id = info["swl"] or info["swl_description"] or ""
            system = systems.setdefault(system_id, {
                "name": info["swl_description"] or system_id or "Unknown",
                "time_played": 0,
                "play_count": 0,
            })
            system["time_played"] += seconds
            system["play_count"] += sessions

            game = games.setdefault(row["id"], {
                "name": info["label"],
                "time_played": 0,
                "play_count": 0,
            })
            game["time_played"] += seconds
            game["play_count"] += sessions

            last_played = row["last_played"]
            if last_played and (oldest is None or last_played < oldest["last_played"]):
                oldest = {"name": info["label"], "last_played": last_played}

        def ranking(groups):
            return sorted(
                groups.values(),
                key=lambda item: (
                    item["time_played"], item["play_count"],
                    str(item["name"] or "").casefold()
                ),
                reverse=True,
            )[:3]

        return {
            "software_count": counts["software"],
            "set_count": counts["sets"],
            "played_software_count": len({info["software_id"] for _, info, _, _ in played}),
            "played_set_count": len(played),
            "play_sessions": sum(sessions for _, _, _, sessions in played),
            "time_played": sum(seconds for _, _, seconds, _ in played),
            "oldest": oldest,
            "top_systems": ranking(systems),
            "top_games": ranking(games),
            "media": media,
            "favorites": {
                "games": self._status.count_game_favorites(),
                "vgm": self._status.count_vgm_favorites(),
                "sid": self._status.count_sid_favorites(),
                "spc": self._status.count_spc_favorites(),
            },
        }

    def get_status_for_set(self, set_id):
        return status_dict(self._status.get_status_for_set(set_id))

    def get_latest_by_software(self, software_id):
        sets = self._games.get_set_ids_for_software(software_id)
        return self._status.get_latest_by_set_ids(sets)

    def _software_set_ids(self, set_id):
        """Return all set ids of the software of ``set_id`` (empty: unknown set)."""

        info = self._games.get_set_info_by_id(set_id)
        if info is None:
            return []
        return self._games.get_set_ids_for_software(info['software_id'])

    def get_favorite_for_set(self, set_id):
        """Return the set info of the favourite of the software of ``set_id``.

        Returns:
            The ``GameRepository.get_set_info_by_id`` dict of the favourite
            set, or ``None`` if the software has no favourite.
        """

        favorite = self._status.get_favorite(self._software_set_ids(set_id))
        if favorite is None:
            return None
        return self._games.get_set_info_by_id(favorite)

    def save_favorite(self, set_id):
        """Make ``set_id`` the favourite of its software, replacing an older one.

        Raises:
            ValueError: If ``set_id`` is not a set of umsa.db.
        """

        set_ids = self._software_set_ids(set_id)
        if not set_ids:
            raise ValueError(f"unknown set id: {set_id!r}")
        self._status.replace_favorite(set_id, set_ids)

    def get_favorites(self, order=FAVORITE_DEFAULT):
        """Return the favourite sets as game list rows.

        Rows are ``{'id': software id, 'set_id', 'name', 'year', 'company',
        'swl', 'swl_description'}``. ``order`` is one of
        :data:`FAVORITE_ORDERS`: ``name``, ``year`` and ``publisher``
        ascending, ``swl`` by software list description (short name when it
        has none), then name, ``last_played`` newest first with never
        played sets last; any other value falls back to ``name``. Favourites
        whose set no longer exists in umsa.db are skipped; their rows stay.
        """

        if order not in FAVORITE_ORDERS:
            log(f"UMSA database get_favorites: unknown order {order!r}, "
                f"using {FAVORITE_DEFAULT}", level='warning')
            order = FAVORITE_DEFAULT

        rows = []
        set_ids = self._status.get_favorite_set_ids()
        infos = self._games.get_set_infos_by_ids(set_ids)
        for set_id in set_ids:
            info = infos.get(set_id)
            if info is None:
                log(f"UMSA database get_favorites: skipping stale favourite "
                    f"set_id={set_id}", level='warning')
                continue
            rows.append({'id': info['software_id'], 'set_id': set_id,
                         'name': info['name'], 'year': info['year'],
                         'company': info['company'], 'swl': info['swl'],
                         'swl_description': info['swl_description']})

        def by_name(row):
            return (row['name'] or '').casefold()

        rows.sort(key=by_name)
        if order == 'year':
            rows.sort(key=lambda row: str(row['year'] or ''))
        elif order == 'swl':
            rows.sort(key=lambda row: (row['swl_description'] or row['swl'] or '').casefold())
        elif order == 'publisher':
            rows.sort(key=lambda row: (row['company'] or '').casefold())
        elif order == 'last_played':
            status = self._status.get_status_for_sets(row['set_id'] for row in rows)

            def last_played(row):
                status_row = status.get(row['set_id'])
                return (status_row['last_played'] or '') if status_row else ''

            rows.sort(key=last_played, reverse=True)
        return rows

    def get_last_played(self, order):
        """Return the play status list ``(results, pos)``, best first.

        ``order`` is one of ``PLAY_STATUS_ORDERS`` (``time_played``,
        ``last_played``, ``play_count``); any other value falls back to
        ``time_played``. The played sets (at most 250) are summed up per
        software.
        """

        results = []
        software_dict = {}

        if order not in PLAY_STATUS_ORDERS:
            log(f"UMSA database get_last_played: unknown order {order!r}, "
                f"using {PLAY_STATUS_DEFAULT}", level='warning')
            order = PLAY_STATUS_DEFAULT

        status_rows = self._status.get_played_sets(order)
        software_by_set = self._games.get_software_for_sets(
            i['id'] for i in status_rows)
        for i in status_rows:
            software = software_by_set.get(i['id'])
            if software and software['id'] in software_dict:
                software_dict[software['id']]["play_count"] += i['play_count']
                software_dict[software['id']]["time_played"] += i['time_played']
                software_dict[software['id']]["last_played"] = max(
                    software_dict[software['id']]["last_played"], i['last_played'])
            elif software:
                software_dict[software['id']] = {
                    "time_played": i['time_played'],
                    "last_played": i['last_played'],
                    "play_count": i['play_count'],
                    "name": software['name'],
                    "year": software['year'],
                    "company": software['company'],
                }
        ordered = sorted(software_dict.items(), key=lambda t: t[1][order])
        for software_id, status in ordered[::-1]:

            time_played = make_time_nice(status["time_played"])

            last_nice = make_time_nice(status['last_played'], now=True)

            if order == "time_played":
                last = f"{status['play_count']}x, {last_nice}"
                first = time_played
            elif order == "play_count":
                last = f'{time_played}, {last_nice}'
                first = f"{status['play_count']}x"
            else:
                last = f"{time_played}, {status['play_count']}x"
                first = last_nice

            name = f"{status['name']} ({status['year']}, {status['company']})"
            results.append({'id': software_id, 'name': name, 'year': first, 'company': last,})

        return results, 0

    def _ordered_setlists(self, diff_machines, system_refs, order) -> list:
        """Sort the sets of every machine, then return the setlists in machine order.

        ``system_refs`` maps a machine key to the set whose year is the year
        of the system (the system set of a software list, the parent of an
        arcade group).
        """

        for entry in diff_machines.values():
            entry['setlist'].sort(key=lambda item: set_rank(item, order))
        software_years = {}
        for rank in {entry['rank'] for entry in diff_machines.values()}:
            software_years[rank] = release_year([
                item for entry in diff_machines.values() if entry['rank'] == rank
                for item in entry['setlist']])
        # A system's own year breaks ties between machines released in one year.
        system_infos = self._games.get_set_infos_by_ids(system_refs.values())

        def machine_order(key):
            entry = diff_machines[key]
            system_info = system_infos.get(system_refs[key])
            return machine_order_key(
                entry['rank'], software_years[entry['rank']], entry['setlist'],
                (system_info['year'] if system_info else None) or UNKNOWN_YEAR,
                entry['id'])

        return [diff_machines[key]['setlist']
                for key in sorted(diff_machines, key=machine_order)]

    def _drop_missing(self, all_sets, set_id) -> set:
        """Remove the sets without found ROMs from ``all_sets``; return the ids of all missing ones.

        ``set_id`` stays, and all sets of the first software when it would
        have none left (it was opened from a list without the filter).
        """

        rows = [row for _software_id, sets in all_sets for row in sets]
        ids = {row['id'] for row in rows}
        missing = ids - self._dats.get_found_sets(ids)
        for index, (software_id, sets) in enumerate(all_sets):
            kept = [row for row in sets if row['id'] not in missing or row['id'] == set_id]
            all_sets[index] = (software_id, kept or (sets if index == 0 else []))
        return missing

    def get_all_for_software(self, software_id, set_id=None, regions=None, only_found=False):
        """Return all sets of a software and of software with the same name.

        Software with the same name is another game. Returns
        ``(machines, pos_machine, pos_set, all_dat, all_art)``: ``machines``
        is a list per machine and software (the machines of ``software_id``
        first, then the other software by its first release; each machine
        ordered by the first release of its clean sets, older system first on
        a tie; the sets of a machine ranked by :func:`umsa_core.set_ranking.set_rank`)
        of set dicts with play status, favourite flag, software id, the
        machine to start on, ``machine_type`` (label of
        :mod:`umsa_core.machine_type`, for MAME sets also ``machine_label``
        and ``system_abbr``; ``None`` for the other lists), ``is_machine``
        (a MAME set shown with its own cabinet), ``machine_picture`` (file name of the
        generic picture), ``emulation_status`` (the set's own status) and
        ``system_emulation_status`` (the status of its software list's system,
        ``None`` for MAME sets; see :mod:`umsa_core.emulation_status`) and ``found``; ``all_dat``
        and ``all_art`` map set ids to DAT texts and artwork. With ``only_found``
        (``Gamelist.only_found``) sets without found ROMs are left out, except
        ``set_id`` and the sets of a software that has none found: these have a
        false ``found``. ``pos_machine``/``pos_set``
        point to ``set_id`` when it is one of the sets (search result), else
        to the latest played set, else to the best set of the first machine
        with a set in one of the preferred ``regions`` (default: the
        preferences of this object), else of the first machine. A software
        id without sets (unknown, e.g. after a umsa.db update) gives
        ``([], 0, 0, {}, {})``.
        """

        own_sets = self._games.get_sets_for_software(software_id)
        if not own_sets:
            log(f"UMSA database: get_all_for_software: software {software_id} has no sets",
                level='debug')
            return [], 0, 0, {}, {}
        return self._collect_all(software_id, own_sets, set_id, regions, only_found)

    def _collect_all(self, software_id, own_sets, set_id, regions, only_found):  # noqa: PLR0912 - one branch per grouping case
        """Return the result of :meth:`get_all_for_software` for a software with sets."""

        region_names = self._region_preferences if regions is None else regions
        order = preference_order(region_names)

        time1 = time.time()

        repo = self._games

        # One entry per software, the requested one first: (software id, sets).
        all_sets = [(software_id, own_sets)]

        software_name = repo.get_software_name(software_id)
        for other_id in repo.get_software_ids_for_name(software_name):
            if software_id == other_id:
                continue
            all_sets.append((other_id, repo.get_sets_for_software(other_id)))
        missing = self._drop_missing(all_sets, set_id) if only_found else set()

        status_rows = self._status.get_status_for_sets(
            machine['id'] for _sw_id, diff_software in all_sets
            for machine in diff_software)
        favorites = self._status.get_favorites_among(
            machine['id'] for _sw_id, diff_software in all_sets
            for machine in diff_software)
        # Machine list per software list and name per system, read once each.
        swl_machines = {}
        machine_names = {}
        swl_alternatives = {}

        diff_machines = {}
        set_ids = []
        # Set id -> driver source whose WIP is shown as "WIP Driver".
        set_drivers = {}
        system_sources = {}
        count = 1
        system_refs = {}
        for software_rank, (set_software_id, diff_software) in enumerate(all_sets):
            for machine in diff_software:

                set_ids.append(str(machine['id']))
                detail = split_gamename(machine['gamename'])[1]
                resulting_machine = ''
                last_played = status_dict(status_rows.get(machine['id']))
                type_fields = machine_type_fields(
                    machine, machine['swl'], machine['system_abbr'] or machine['swl'])

                if machine['swl'] == 'mame':
                    # Arcade sets are grouped by their parent.
                    resulting_machine = machine['cloneof_id'] or machine['id']
                    system_ref = resulting_machine
                    best_machine = None
                    machine_name = 'mame'
                    alternatives = ()
                    machine_label = type_fields['machine_type']
                    set_drivers[machine['id']] = machine['source']
                else: # swl
                    resulting_machine = str(machine['system_id'])
                    system_ref = machine['system_id']
                    if machine['swl'] not in swl_machines:
                        swl_machines[machine['swl']] = (
                            repo.get_machines(machine['swl'])[0])
                    best_machine = best_machine_for_set(
                        swl_machines[machine['swl']], machine['swl'],
                        detail, machine['system_id'], region_names)
                    if best_machine:
                        machine_name = best_machine['setname']
                        machine_label = best_machine['label2']
                    else:
                        if machine['system_id'] not in machine_names:
                            # A list without a system gives an empty machine.
                            machine_names[machine['system_id']] = (
                                repo.get_machine_name(machine['system_id']) or ('', ''))
                        machine_name, machine_label = (
                            machine_names[machine['system_id']])
                    alternatives = _cached_alternatives(
                        swl_alternatives, swl_machines[machine['swl']], machine_name, machine, detail)
                    # Driver of the machine the set runs on, else of the
                    # default system of the software list.
                    driver = best_machine.get('source') if best_machine else None
                    if not driver and machine['system_id']:
                        if machine['system_id'] not in system_sources:
                            system_sources[machine['system_id']] = (
                                repo.get_set_source(machine['system_id']))
                        driver = system_sources[machine['system_id']]
                    set_drivers[machine['id']] = driver

                # Another game on the same machine gets its own entry.
                machine_key = (software_rank, resulting_machine)
                if machine_key not in diff_machines:
                    diff_machines[machine_key] = {
                        'id'      : count,
                        'rank'    : software_rank,
                        'setlist' : []
                    }
                    system_refs[machine_key] = system_ref
                    count += 1

                diff_machines[machine_key]['setlist'].append({
                    'id': machine['id'],
                    'software_id': set_software_id,
                    'favorite': machine['id'] in favorites,
                    'found': machine['id'] not in missing,
                    'name': machine['name'],
                    'gamename': machine['gamename'],
                    'detail': detail,
                    'source': machine['source'],
                    'driver': set_drivers[machine['id']],
                    'year': machine['year'],
                    'publisher': machine['company'],
                    'swl_name': machine['swl'],
                    **type_fields,
                    'swl_description': machine['swl_description'],
                    'swl_medium': medium_of(machine['swl'], machine['swl_description']),
                    'swl_variant': variant_of(machine['swl']),
                    'swl_machine_id': machine['system_id'],
                    'machine_name': machine_name,
                    'machine_label': machine_label,
                    'machine_alternatives': alternatives,
                    'display_type': machine['display_type'],
                    'display_rotation': machine['display_rotation'],
                    'display_aspect': machine['display_aspect'],
                    'category': machine['category'],
                    'nplayers': machine['nplayers'],
                    'clone': machine['cloneof_id'],
                    'last_played': last_played,
                    'emulation_status': machine['emulation_status'],
                    'system_emulation_status': (
                        None if machine['swl'] == 'mame' else machine['system_emulation_status']),
                })

        return_list = self._ordered_setlists(diff_machines, system_refs, order)
        pos_machine, pos_set = default_position(return_list, order, MUSIC_LISTS)
        latest_set_id = self.get_latest_by_software(software_id)
        if latest_set_id:
            for count1, i in enumerate(return_list):
                for count2, j in enumerate(i):
                    if j['id'] == latest_set_id:
                        pos_machine = count1
                        pos_set = count2
                        break
        # A requested set (search result) wins over the latest played one.
        if set_id is not None:
            for count1, i in enumerate(return_list):
                for count2, j in enumerate(i):
                    if j['id'] == set_id:
                        pos_machine = count1
                        pos_set = count2
        all_dat = self._dats.get_dat_for_sets(set_ids)
        add_driver_wip(self._dats, all_dat, set_drivers)
        all_art = self._artwork.get_artwork_for_sets(set_ids)
        time2 = time.time()
        log(f"UMSA database: get_all_for_software: time = {(time2-time1)*1000.0:.0f}ms", level='debug')

        return return_list, pos_machine, pos_set, all_dat, all_art
