"""Layout of the eXoDOS and GameBase64 texts in the text list, like a History entry.

The stored texts are ``Key: value`` blocks and free text (Core, plain); they
are rearranged at display time: head line, name line, free text, then
sections such as ``- TECHNICAL -``.
"""

from __future__ import annotations

import datetime
import re

from umsa_core.dat_parser import split_text_lines

from . import strings as S
from .strings import tr

_CR = '[CR]'
_KEY_LINE = re.compile(r'^([^:]{1,40}):(?: (.*))?$')
_YEAR = re.compile(r'^\d{4}$')

# keys GameBase64 leaves without a value
_NONE = '(None)'

_EXODOS_KEYS = frozenset((
    'Genre', 'Players', 'Released', 'Developer', 'Publisher', 'Source', 'Rating',
    'Community rating', 'Series', 'Playlists', 'Region', 'Alternate titles', 'Wikipedia',
))
_EXODOS_TECHNICAL = ('Genre', 'Players', 'Released', 'Developer', 'Source', 'Region')
_EXODOS_TRIVIA = ('Series', 'Playlists', 'Alternate titles', 'Rating', 'Community rating')
_EXODOS_LINKS = ('Wikipedia',)

_GB64_GAME_KEYS = frozenset((
    'Unique-ID', 'Name', 'Published', 'Developer', 'Coding', 'Graphics', 'Music',
    'Language', 'Genre', 'Players', 'Control', 'Comment',
))
_GB64_VERSION_KEYS = frozenset((
    'Cracked/Crunched', 'Game Length', 'Trainers', 'High Score Saver', 'Loading Screen',
    'Included Docs', 'True Drive Emul.', 'Pal/NTSC', 'Comment',
))
_GB64_CREDITS = ('Developer', 'Coding', 'Graphics', 'Music')
_GB64_TECHNICAL = (
    'Genre', 'Players', 'Control', 'Language', 'Game Length', 'Pal/NTSC',
    'True Drive Emul.', 'Loading Screen', 'High Score Saver', 'Included Docs',
    'Trainers', 'Cracked/Crunched',
)


def _parse(entry, block_keys):
    """Split a stored text into key blocks and free text.

    ``block_keys`` is a function of the key block number (0, 1, ...) that
    returns the keys known in that block. A line without a known key
    continues the value before it while the block lasts (multi-line values);
    any other line is free text.

    Returns:
        ``(blocks, free)``: a list of ``{key: value}`` per key block and the
        free-text lines, paragraphs separated by one ``''``.
    """

    blocks = []
    free = []
    current = None
    last_key = None
    for line in split_text_lines(entry):
        text = line.rstrip()
        if not text.strip():
            current = None
            if free and free[-1]:
                free.append('')
            continue
        found = _KEY_LINE.match(text)
        known = block_keys(len(blocks) - (0 if current is None else 1))
        if found and found.group(1) in known:
            if current is None:
                current = {}
                blocks.append(current)
            last_key = found.group(1)
            current[last_key] = (found.group(2) or '').strip()
        elif current is not None:
            current[last_key] = f"{current[last_key]}{_CR}{text}"
        else:
            free.append(text)
    while free and not free[-1]:
        free.pop()
    return blocks, free


def _merged(blocks):
    """Return all key blocks as one dict, the first value of a key wins."""

    merged = {}
    for block in blocks:
        for key, value in block.items():
            merged.setdefault(key, value)
    return merged


def _years_ago(year, this_year):
    """Return the years since ``year`` (text), ``None`` when it is no full year."""

    if not year or not _YEAR.match(year):
        return None
    return max((this_year or datetime.date.today().year) - int(year), 0)


def _head(system, year, this_year):
    """Return ``<system> game published <n> years ago:`` (``<system> game:`` without a year)."""

    years = _years_ago(year, this_year)
    if years is None:
        return tr(S.DAT_GAME, system)
    return tr(S.DAT_PUBLISHED_AGO, system, years)


def _name_line(name, year, publisher):
    """Return ``<name> (c) <year> <publisher>.`` with the parts that exist."""

    rest = ' '.join(part for part in (year, publisher) if part)
    line = tr(S.DAT_NAME_LINE, name, rest) if rest else name
    return line if line.endswith('.') else f"{line}."


def _section(heading, fields, keys, skip=()):
    """Return ``- HEADING -`` and the ``Key: value`` lines of ``keys``, ``[]`` when all are empty."""

    rows = [f"{key}: {fields[key]}" for key in keys
            if fields.get(key) and fields[key] not in skip]
    if not rows:
        return []
    return [f"- {heading.upper()} -", _CR.join(rows)]


def _join(parts):
    """Join the non-empty parts with one empty line between them."""

    return (_CR + _CR).join(part for part in parts if part)


def exodos_text(entry, actset, this_year=None):
    """Return the eXoDOS entry ``entry`` of ``actset`` laid out like a History entry.

    ``this_year`` replaces the current year (tests).
    """

    blocks, free = _parse(entry, lambda _block: _EXODOS_KEYS)
    fields = _merged(blocks)
    released = fields.get('Released', '')[:4]
    year = released if _YEAR.match(released) else (actset.get('year') or '')
    if not any(ch.isdigit() for ch in year):
        year = ''
    parts = [
        _head(actset.get('system_abbr') or actset.get('swl_name', ''), year, this_year),
        _name_line(actset.get('gamename') or actset.get('name', ''), year,
                   fields.get('Publisher') or actset.get('publisher') or ''),
        _CR.join(free),
    ]
    for heading, keys in ((tr(S.DAT_SECTION_TECHNICAL), _EXODOS_TECHNICAL),
                          (tr(S.DAT_SECTION_TRIVIA), _EXODOS_TRIVIA),
                          (tr(S.DAT_SECTION_LINKS), _EXODOS_LINKS)):
        parts.append(_CR.join(_section(heading, fields, keys)))
    return _join(parts)


def _gb64_published(published):
    """Split ``Published`` (``1988 Compupress``, ``???? (Not Published)``) into year and publisher.

    A year without a digit and a publisher in parentheses are left out.
    """

    year, _sep, publisher = (published or '').partition(' ')
    if not any(ch.isdigit() for ch in year):
        year = ''
    publisher = publisher.strip()
    if publisher.startswith('(') and publisher.endswith(')'):
        publisher = ''
    return year, publisher


def gb64_text(entry, actset, this_year=None):
    """Return the GameBase64 entry ``entry`` of ``actset`` laid out like a History entry.

    ``this_year`` replaces the current year (tests).
    """

    blocks, free = _parse(
        entry, lambda block: _GB64_GAME_KEYS if block == 0 else _GB64_VERSION_KEYS)
    game = blocks[0] if blocks else {}
    version = blocks[1] if len(blocks) > 1 else {}
    fields = _merged(blocks)
    year, publisher = _gb64_published(game.get('Published'))
    if not year:
        year = actset.get('year') or ''
        year = year if any(ch.isdigit() for ch in year) else ''
    gb64_id = tr(S.DAT_GB64_ID)
    technical = dict(fields)
    technical[gb64_id] = game.get('Unique-ID', '')
    parts = [
        _head(actset.get('system_abbr') or actset.get('swl_name', ''), year, this_year),
        _name_line(game.get('Name') or actset.get('gamename') or actset.get('name', ''),
                   year, publisher),
        game.get('Comment', ''),
        _CR.join(free),
        _CR.join(_section(tr(S.DAT_SECTION_CREDITS), fields, _GB64_CREDITS, skip=(_NONE,))),
        _CR.join(_section(tr(S.DAT_SECTION_TECHNICAL), technical,
                          (*_GB64_TECHNICAL, gb64_id), skip=(_NONE,))),
        _CR.join(_section(tr(S.DAT_SECTION_TRIVIA), version, ('Comment',))),
    ]
    return _join(parts)
