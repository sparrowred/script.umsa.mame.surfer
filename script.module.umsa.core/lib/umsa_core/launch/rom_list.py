"""Turn a text list of game names into a review list of arcade software.

Step one of the ROM export: every line is resolved (set name in brackets,
series, search) and the result is written as a tab-separated review list the
user edits; :func:`read_review` reads it back for :mod:`umsa_core.launch.rom_export`.
Only the software list ``mame`` (arcade) is used; the key of an entry is the
name of the parent set, never a database id.
"""

from __future__ import annotations

import datetime
import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Iterable, TextIO

SWL_NAME = 'mame'
MARK_COPY = '+'
MARK_DECIDE = '?'
MARK_SKIP = '-'
MARK_DUPLICATE = '#'
MARKS = (MARK_COPY, MARK_DECIDE, MARK_SKIP)
SERIES_CUTOFF = 0.8
_DASH = '–'  # noqa: RUF001 - separator of the review list

_SET_IN_BRACKETS = re.compile(r'^(.*?)\s*\[([^\[\]]+)\]\s*$')
_SERIES_SUFFIX = re.compile(r'^(.*?)\s*\bseries\s*$', re.IGNORECASE)
_AND_WORD = re.compile(r'\band\b', re.IGNORECASE)


@dataclass
class ReviewEntry:
    """One software of the review list.

    Attributes:
        mark: ``+`` copy, ``?`` decide, ``-`` skip, ``#`` duplicate of an
            earlier line (written as a comment).
        set_name: Name of the parent set of the software; the key.
        label: Informational text, not read by the export.
    """

    mark: str
    set_name: str
    label: str = ''


@dataclass
class ReviewBlock:
    """The entries found for one line of the source list.

    Attributes:
        term: The line as written in the source list.
        note: Short remark of the header (``no hit``, ``28 hits`` ...).
    """

    term: str
    note: str = ''
    entries: list[ReviewEntry] = field(default_factory=list)


def ascii_fold(text: str) -> str:
    """Return ``text`` without accents (NFKD, combining marks dropped)."""

    decomposed = unicodedata.normalize('NFKD', text)
    return ''.join(char for char in decomposed if not unicodedata.combining(char))


def _squash(text: str) -> str:
    """Return ``text`` folded, lower case and without separators."""

    return re.sub(r'[\W_]+', '', ascii_fold(text).casefold())


def _term_variants(term: str) -> list[str]:
    """Return the retry spellings of a term that found nothing, without the term itself."""

    folded = ascii_fold(term)
    candidates = [
        folded,
        folded.replace('&', ' and '),
        _AND_WORD.sub('&', folded),
    ]
    variants: list[str] = []
    for candidate in candidates:
        candidate = ' '.join(candidate.split())
        if candidate and candidate != term and candidate not in variants:
            variants.append(candidate)
    return variants


class _Resolver:
    """State of one :func:`resolve_list` run."""

    def __init__(self, games, search, max_candidates, available) -> None:
        self.games = games
        self.search = search
        self.max_candidates = max_candidates
        self.available = available
        self.first_line: dict[str, int] = {}
        self._series: list | None = None

    def entry(self, mark, software_id, name, year, maker, line) -> ReviewEntry | None:
        """Return the entry of a software, ``None`` when it has no arcade set.

        A software listed under an earlier line becomes a duplicate entry.
        """

        sets = self.games.get_swl_sets_for_software(software_id, SWL_NAME)
        if not sets:
            return None
        key = sets[0]['name']
        if key in self.first_line:
            return ReviewEntry(MARK_DUPLICATE, key, f'(line {self.first_line[key]})')
        self.first_line[key] = line
        present = sum(1 for row in sets if self.available(row['name']))
        credit = ', '.join(part for part in (maker, year) if part)
        label = f'{name} ({credit})' if credit else name
        return ReviewEntry(
            mark, key, f'{label} {_DASH} {len(sets)} sets, {present} in collection')

    def by_set(self, name, line) -> ReviewBlock | None:
        """Resolve ``<text> [setname]``; ``None`` when the set is unknown."""

        match = _SET_IN_BRACKETS.match(name)
        if not match:
            return None
        try:
            info = self.games.get_info_by_set_and_swl(match.group(2).strip(), SWL_NAME)
        except TypeError:
            return None
        entry = self.entry(MARK_COPY, info['software_id'], info['name'],
                           info['year'], info['maker'], line)
        if entry is None:
            return None
        return ReviewBlock(name, f"set {match.group(2).strip()}", [entry])

    def find_series(self, base) -> list:
        """Return the series named like ``base``: exact, without separators, similar."""

        if self._series is None:
            self._series = self.games.find_series()
        wanted = ascii_fold(base).casefold()
        found = [row for row in self._series if ascii_fold(row['name']).casefold() == wanted]
        if found:
            return found
        squashed = _squash(base)
        if not squashed:
            return []
        by_squashed: dict[str, list] = {}
        for row in self._series:
            by_squashed.setdefault(_squash(row['name']), []).append(row)
        if squashed in by_squashed:
            return by_squashed[squashed]
        close = difflib.get_close_matches(
            squashed, list(by_squashed), n=1, cutoff=SERIES_CUTOFF)
        return by_squashed[close[0]] if close else []

    def by_series(self, name, line) -> ReviewBlock | None:
        """Resolve ``<name> Series``; ``None`` when no series has arcade software."""

        match = _SERIES_SUFFIX.match(name)
        if not match or not match.group(1).strip():
            return None
        for series in self.find_series(match.group(1).strip()):
            entries = []
            for row in self.games.get_series_entries(series['id']):
                if row is None:
                    continue
                entry = self.entry(MARK_COPY, row['id'], row['name'],
                                   row['year'], row['maker'], line)
                if entry is not None:
                    entries.append(entry)
            if entries:
                return ReviewBlock(
                    name, f"series {series['name']}, {len(entries)} software", entries)
        return None

    def by_search(self, term, line) -> ReviewBlock | None:
        """Resolve a name through the arcade search; ``None`` without a hit."""

        result = self.search(term)
        rows = list(result.rows)
        if not rows:
            return None
        exact = [row for row in rows if row.get('rank') == 0]
        if not result.fuzzy and len(exact) == 1:
            chosen, mark = exact, MARK_COPY
            note = f'{result.count} hits, exact name' if result.count > 1 else ''
        elif not result.fuzzy and len(rows) == 1:
            chosen, mark, note = rows, MARK_COPY, ''
        else:
            chosen, mark = rows[:self.max_candidates], MARK_DECIDE
            note = f'{result.count} hits'
            if result.fuzzy:
                note += ', similar words'
        entries = []
        for row in chosen:
            entry = self.entry(mark, row['id'], row['name'], row['year'],
                               row['maker'], line)
            if entry is not None:
                entries.append(entry)
        return ReviewBlock(term, note, entries) if entries else None

    def resolve(self, name, line) -> ReviewBlock:
        """Return the block of one source line, rules in order of first match."""

        block = self.by_set(name, line) or self.by_series(name, line)
        if block is not None:
            return block
        term = _SET_IN_BRACKETS.sub(r'\1', name).strip() or name
        series = _SERIES_SUFFIX.match(term)
        if series and series.group(1).strip():
            term = series.group(1).strip()
        for spelling in [term, *_term_variants(term)]:
            block = self.by_search(spelling, line)
            if block is not None:
                block.term = name
                return block
        return ReviewBlock(name, 'no hit')


def resolve_list(lines: Iterable[str], games, search: Callable,
                 max_candidates: int = 15,
                 available: Callable[[str], bool] = lambda _set: True,
                 progress: Callable[[int, int, str], None] | None = None,
                 ) -> list[ReviewBlock]:
    """Resolve the lines of a game list into review blocks.

    Rules, the first that matches wins: a set name in brackets, a series
    (``... Series``), the arcade ``search`` (one exact or only hit is ``+``,
    otherwise up to ``max_candidates`` hits are ``?``), a retry of the search
    with the accent-folded term and ``&``/``and`` swapped, else no hit.
    ``games`` is a :class:`umsa_core.game_repository.GameRepository`;
    ``search(term)`` returns a :class:`umsa_core.software_search.SearchResult`
    already limited to the arcade list; ``available(set_name)`` tells whether
    a set is in the collection (label only). ``progress(done, total, term)``
    is called before each line. Blank lines and ``#`` lines are skipped.
    """

    numbered = [(number, line.strip()) for number, line in enumerate(lines, 1)]
    numbered = [(number, line) for number, line in numbered
                if line and not line.startswith('#')]
    resolver = _Resolver(games, search, max_candidates, available)
    blocks = []
    for position, (number, line) in enumerate(numbered, 1):
        if progress is not None:
            progress(position, len(numbered), line)
        blocks.append(resolver.resolve(line, number))
    return blocks


def write_review(blocks: Iterable[ReviewBlock], stream: TextIO, source_name: str) -> None:
    """Write the review list: a header per source line, one entry per software."""

    stream.write(f'# umsasurf review list {_DASH} source {source_name} {_DASH} '
                 f'{datetime.date.today().isoformat()}\n')
    stream.write('# mark: + copy, ? decide (change to + or -), - skip; '
                 'key = parent set of the software\n')
    for block in blocks:
        header = f'## {block.term}'
        if block.note:
            header += f'    [{block.note}]'
        stream.write(header + '\n')
        for entry in block.entries:
            if entry.mark == MARK_DUPLICATE:
                stream.write(f'# duplicate: {entry.set_name} {entry.label}\n')
            else:
                stream.write(f'{entry.mark}\t{entry.set_name}\t{entry.label}\n')


def read_review(stream: Iterable[str]) -> list[ReviewEntry]:
    """Return the entries of a review list; comments and blank lines are skipped.

    Raises:
        ValueError: A line has no key or a mark other than ``+``, ``?``, ``-``
            (the message names the line number).
    """

    entries = []
    for number, raw in enumerate(stream, 1):
        line = raw.rstrip('\r\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = line.split('\t') if '\t' in line else line.split(None, 2)
        mark = parts[0].strip()
        if mark not in MARKS:
            raise ValueError(f'line {number}: bad mark {mark!r}, use + ? or -')
        if len(parts) < 2 or not parts[1].strip():
            raise ValueError(f'line {number}: set name missing')
        entries.append(ReviewEntry(
            mark, parts[1].strip(), parts[2].strip() if len(parts) > 2 else ''))
    return entries
