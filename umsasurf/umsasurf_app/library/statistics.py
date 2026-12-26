"""The numbers of the whole library, as sections of lines."""

from __future__ import annotations

from datetime import datetime

from umsa_core.game_labels import make_time_nice

_MEDIA = ('images', 'videos', 'manuals', 'music', 'extras', 'patches')
_SCANS = ('dat', 'art', 'exodos', 'gb64', 'rom')


def statistics(profile, paths) -> list[tuple[str, list]]:
    """Return ``(heading, [(name, value)])`` of every part that has something to tell.

    Args:
        profile: The open ``Profile``.
        paths: Its ``CoreDataPaths``.
    """

    overview = profile.software.get_overview_statistics()
    sections = [
        ('Played', _played(overview)),
        ('Most played games', _ranking(overview['top_games'])),
        ('Most played systems', _ranking(overview['top_systems'])),
        ('Favourites', _favourites(overview['favorites'])),
        ('Files', _media(overview)),
        ('ROMs', _roms(profile.dats.get_rom_sources())),
        ('Support files', _support_files(profile.dats)),
        ('Databases', _databases(paths)),
        ('Last scans', _scans(paths)),
    ]
    return [(heading, lines) for heading, lines in sections if lines]


def _part(part: int, total: int, what: str) -> str:
    return f'{part} of {total} {what}' + (f' ({100 * part / total:.1f} %)' if total else '')


def _played(overview) -> list:
    if not overview['played_set_count']:
        return []
    lines = [
        ('games', _part(overview['played_software_count'], overview['software_count'], 'games')),
        ('sets', _part(overview['played_set_count'], overview['set_count'], 'sets')),
        ('time', f"{make_time_nice(overview['time_played'])} in {overview['play_sessions']} runs"),
    ]
    oldest = overview['oldest']
    if oldest:
        lines.append(('longest ago', f"{oldest['last_played']}  {oldest['name']}"))
    return lines


def _ranking(rows) -> list:
    return [(f'{rank}.', f"{make_time_nice(row['time_played'])}, {row['play_count']}x  {row['name']}")
            for rank, row in enumerate(rows, 1)]


def _favourites(counts) -> list:
    return [('games', str(counts['games'])),
            ('music', f"{counts['vgm']} VGM, {counts['sid']} SID, {counts['spc']} SPC")]


def _media(overview) -> list:
    return [(kind, f"{overview['media'][kind]['files']} files for "
                   f"{_part(overview['media'][kind]['sets'], overview['set_count'], 'sets')}")
            for kind in _MEDIA if overview['media'][kind]['files']]


def _roms(sources) -> list:
    """Return a line per folder of MAME and per other collection, one for all software lists."""

    lines, others = [], []
    totals: dict = {}
    found = 0
    for source in sources:
        count = _part(source['found'], source['total'], 'sets')
        if source['swl'] == 'mame':
            if source['found']:
                lines.append(('mame', f"{count}, {source['kind']}, {source['folder']}"))
        elif source['kind']:
            totals[source['swl']] = source['total']
            found += source['found']
        else:
            others.append((source['swl'], count))
    if totals:
        lines.append(('software lists',
                      f"{_part(found, sum(totals.values()), 'sets')}, {len(totals)} lists"))
    return lines + others


def _support_files(dats) -> list:
    lines = []
    for source in dats.get_sources():
        entries = source['entries'] or 0
        matched = max(0, entries - (source['unmatched_entries'] or 0))
        lines.append((source['file'], f"{source['version'] or 'unknown version'}, "
                                      f"{_part(matched, entries, 'entries')} belong to a set"))
    index = dats.get_mame_source()
    if index:
        lines.append(('machine index', f"MAME {index['version'] or ''}, {index['machines']} machines"))
    return lines


def _databases(paths) -> list:
    return [(path.name, datetime.fromtimestamp(path.stat().st_mtime).strftime('%Y-%m-%d %H:%M'))
            for path in (paths.umsa_db, paths.status_db, paths.dat_db, paths.artwork_db)
            if path.is_file()]


def _scans(paths) -> list:
    """Return the first line of the log of every scan that ran."""

    lines = []
    for name in _SCANS:
        try:
            with open(paths.scan_log(name), encoding='utf-8', errors='replace') as log:
                first = log.readline().strip()
        except OSError:
            continue
        if first:
            lines.append((name, first))
    return lines
