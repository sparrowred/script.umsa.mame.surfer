"""Software search: every word of the term in ``sets.gamename``, in any order.

``2`` … ``10`` also match their Roman numerals, ``pacman`` finds ``Pac-Man``,
and a term that finds nothing, also without the filter, is retried with
similar words (``fuzzy``). The term only goes into bind parameters with
escaped ``LIKE`` patterns; a scan reads all sets (about 25 ms).
"""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass, field

from .game_labels import searchable_name
from .logging import log

MAX_RESULTS = 100
FUZZY_CUTOFF = 0.75
FUZZY_MATCHES = 8

_WORD = re.compile(r"[^\W_]+")
_ROMAN = {
    "2": "ii", "3": "iii", "4": "iv", "5": "v", "6": "vi",
    "7": "vii", "8": "viii", "9": "ix", "10": "x",
}
_TWINS = {**_ROMAN, **{roman: arabic for arabic, roman in _ROMAN.items()}}
_SQUASHED_NAME = (
    "replace(replace(replace(replace(replace(lower(sets.gamename), "
    "' ', ''), '-', ''), ':', ''), '.', ''), '''', '')")
_CANDIDATE_COLUMNS = "sets.id, sets.gamename, sets.softwarelink_id, sets.cloneof_id"
_SWL_CONDITION = "sets.swllink_id IN (SELECT id FROM swl WHERE name = ?)"


@dataclass
class SearchResult:
    """Outcome of one software search.

    Attributes:
        rows: At most ``MAX_RESULTS`` dicts, best first; the best set of each
            software. ``rank`` is the :func:`_rank` value of that set.
        count: Number of all matching software.
        fuzzy: Nothing matched; similar words were used.
    """

    rows: list = field(default_factory=list)
    count: int = 0
    fuzzy: bool = False


def tokenize(term) -> list:
    """Return the words of ``term``: casefolded runs of letters and digits."""

    return _WORD.findall(term.casefold())


def _escape(text):
    """Return ``text`` escaped for a ``LIKE ... ESCAPE '\\'`` pattern."""

    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _base_variants(word):
    """Return the word and its Roman/Arabic twin."""

    twin = _TWINS.get(word)
    return (word, twin) if twin else (word,)


def _filter_sql(filter_join, filter_where):
    """Return the filter condition, or ``''`` without a where clause (``filter_join`` may be empty)."""

    if filter_where:
        return "sets.id IN (SELECT sets.id FROM sets {} WHERE {})".format(
            " ".join(filter_join), " AND ".join(filter_where))
    return ""


def _twin_only_substring(words_variants, gamename) -> bool:
    """Return whether a word of the term only matches through its twin as a substring.

    The original word may match anywhere (search as you type), its
    Roman/Arabic twin only as a whole word: for ``rocky 2``, ``Rocky II``
    stays and ``Rocky Hiiro`` goes (``ii`` inside ``Hiiro``).
    """

    folded = gamename.casefold()
    tokens = None
    for options in words_variants:
        twin = _TWINS.get(options[0])
        if twin is None or twin not in options[1:2]:
            continue
        if any(option in folded for option in options if option != twin):
            continue
        if tokens is None:
            tokens = tokenize(gamename)
        if twin not in tokens:
            return True
    return False


def _rank(words, variants, name):
    """Return ``(rank, word count)`` of a set name; rank 0 is best.

    0 exact name, 1 name prefix, 2 phrase, 3 whole words, 4 word prefixes,
    5 substring.
    """

    name_words = tokenize(searchable_name(name))
    joined = " ".join(name_words)
    phrase = " ".join(words)
    squashed_name = joined.replace(" ", "")
    squashed_phrase = phrase.replace(" ", "")
    if joined == phrase or squashed_name == squashed_phrase:
        rank = 0
    elif joined.startswith(phrase + " ") or squashed_name.startswith(squashed_phrase):
        rank = 1
    elif f" {phrase} " in f" {joined} ":
        rank = 2
    elif all(any(v in name_words for v in options) for options in variants):
        rank = 3
    elif all(any(n.startswith(v) for v in options for n in name_words)
             for options in variants):
        rank = 4
    else:
        rank = 5
    return rank, len(name_words)


class SoftwareSearch:
    """Search over ``sets.gamename`` on the connection ``get_connection()`` returns.

    Never opens, closes or commits that connection.
    """

    def __init__(self, get_connection):
        """Keep the connection getter; the word list is read on first use."""
        self._get_connection = get_connection
        self._vocabulary_cache = None
        self._vocabulary_connection = None

    def search(self, term, filter_join=(), filter_where=(),
               filter_where_params=(), fuzzy_in_filter=False,
               swl_name=None) -> SearchResult:
        """Search software whose set names contain every word of ``term``.

        ``filter_*`` are the trusted clauses of the active filter (empty: no
        filter), only for callers inside Core; ``swl_name`` limits the sets to
        one software list. Candidates are grouped by software and cut to
        ``MAX_RESULTS``. When every hit is outside the filter the result is
        empty, unless ``fuzzy_in_filter`` lets the fuzzy search run inside
        the filter.
        """

        words = tokenize(term)
        if not words:
            return SearchResult([], 0)
        start = time.time()
        connection = self._get_connection()
        if swl_name is not None:
            filter_where = (*filter_where, _SWL_CONDITION)
            filter_where_params = (*filter_where_params, swl_name)
        filter_sql = _filter_sql(filter_join, filter_where)
        filter_params = list(filter_where_params) if filter_sql else []
        variants = [_base_variants(word) for word in words]

        candidates = self._scan(
            connection, variants, words, filter_sql, filter_params)
        fuzzy = False
        if not candidates:
            if (filter_sql and not fuzzy_in_filter
                    and self._scan(connection, variants, words, "", [])):
                log("UMSA search: the filter hides every hit", level='debug')
                return SearchResult([], 0)
            fuzzy_variants = self._fuzzy_variants(connection, words, variants)
            if fuzzy_variants is None:
                return SearchResult([], 0)
            variants = fuzzy_variants
            candidates = self._word_candidates(
                connection, variants, filter_sql, filter_params)
            if not candidates:
                return SearchResult([], 0)
            fuzzy = True

        result = self._result(connection, words, variants, candidates, fuzzy)
        log(f"UMSA search: {term!r} {result.count} software, fuzzy={fuzzy}, "
            f"{(time.time() - start) * 1000:.0f}ms", level='debug')
        return result

    @staticmethod
    def _run_candidates(connection, where, params):
        """Return ``{set id: candidate row}`` of the sets matching ``where``."""
        cursor = connection.cursor()
        try:
            cursor.execute(
                f"SELECT {_CANDIDATE_COLUMNS} FROM sets WHERE {where}", params)
            return {row['id']: dict(row) for row in cursor.fetchall()}
        finally:
            cursor.close()

    def _scan(self, connection, variants, words, filter_sql, filter_params):
        """Return the candidates of the word scan and, below the limit, the squashed scan."""

        candidates = self._word_candidates(
            connection, variants, filter_sql, filter_params)
        squashed = "".join(words)
        if (len(squashed) >= 3
                and len(self._software_ids(candidates)) < MAX_RESULTS):
            candidates.update(self._squashed_scan(
                connection, squashed, filter_sql, filter_params))
        return candidates

    def _word_candidates(self, connection, variants, filter_sql, filter_params):
        """Return the word scan without the sets that match only a twin as a substring."""

        candidates = self._word_scan(connection, variants, filter_sql, filter_params)
        return {set_id: row for set_id, row in candidates.items()
                if not _twin_only_substring(variants, row['gamename'])}

    def _word_scan(self, connection, variants, filter_sql, filter_params):
        """Return the sets that contain every word (one of its variants)."""

        clauses, params = [], []
        for options in variants:
            clauses.append("(" + " OR ".join(
                "sets.gamename LIKE ? ESCAPE '\\'" for _ in options) + ")")
            params.extend(f"%{_escape(v)}%" for v in options)
        if filter_sql:
            clauses.append(filter_sql)
            params.extend(filter_params)
        return self._run_candidates(connection, " AND ".join(clauses), params)

    def _squashed_scan(self, connection, squashed, filter_sql, filter_params):
        """Return the sets whose name without separators contains ``squashed``."""

        where = f"{_SQUASHED_NAME} LIKE ? ESCAPE '\\'"
        params = [f"%{_escape(squashed)}%"]
        if filter_sql:
            where += f" AND {filter_sql}"
            params.extend(filter_params)
        return self._run_candidates(connection, where, params)

    @staticmethod
    def _software_ids(candidates):
        """Return the software ids of the candidates."""
        return {row['softwarelink_id'] for row in candidates.values()
                if row['softwarelink_id'] is not None}

    def _vocabulary(self, connection):
        """Return the sorted words of all set names, read once per connection object."""

        if self._vocabulary_connection is not connection:
            cursor = connection.cursor()
            try:
                cursor.execute("SELECT gamename FROM sets")
                vocabulary = set()
                for row in cursor.fetchall():
                    vocabulary.update(tokenize(row['gamename'] or ""))
            finally:
                cursor.close()
            self._vocabulary_cache = sorted(vocabulary)
            self._vocabulary_connection = connection
        return self._vocabulary_cache

    def _fuzzy_variants(self, connection, words, variants):
        """Return the variants widened by similar words; ``None`` when nothing new."""

        vocabulary = self._vocabulary(connection)
        known = set(vocabulary)
        widened, changed = [], False
        for word, options in zip(words, variants):
            if word in known:
                widened.append(options)
                continue
            similar = [match for match in difflib.get_close_matches(
                word, vocabulary, n=FUZZY_MATCHES, cutoff=FUZZY_CUTOFF)
                if match not in options]
            if similar:
                changed = True
            widened.append(tuple(options) + tuple(similar))
        return widened if changed else None

    def _result(self, connection, words, variants, candidates, fuzzy):
        """Rank the candidates, keep the best set per software and add the details."""
        best = {}
        for row in candidates.values():
            software_id = row['softwarelink_id']
            if software_id is None:
                continue
            rank, word_count = _rank(words, variants, row['gamename'])
            key = (rank, 0 if row['cloneof_id'] is None else 1, word_count,
                   row['gamename'].casefold(), row['id'])
            if software_id not in best or key < best[software_id][0]:
                best[software_id] = (key, row)
        ordered = sorted(best.items(), key=lambda item: item[1][0])[:MAX_RESULTS]
        details, series = self._details(connection, [sid for sid, _ in ordered])
        rows = []
        for software_id, (key, candidate) in ordered:
            detail = details.get(software_id)
            if detail is None:
                log(f"UMSA search: software {software_id} missing, dropped",
                    level='debug')
                continue
            series_id, series_name = series.get(software_id, (None, None))
            rows.append({
                'id': software_id,
                'name': detail['name'],
                'year': detail['year'] or '',
                'company': detail['company'] or '',
                'set_id': candidate['id'],
                'set_name': candidate['gamename'],
                'rank': key[0],
                'series_id': series_id,
                'series_name': series_name,
            })
        return SearchResult(rows, len(best), fuzzy)

    @staticmethod
    def _details(connection, software_ids):
        """Return ``(details, series)``: name/year/company and first series per software."""

        if not software_ids:
            return {}, {}
        marks = ",".join("?" * len(software_ids))
        cursor = connection.cursor()
        try:
            cursor.execute(
                "SELECT software.id, software.name, year.name AS year, "
                "company.name AS company FROM software "
                "LEFT JOIN year ON year.id = software.year_id "
                "LEFT JOIN company ON company.id = software.developer_id "
                f"WHERE software.id IN ({marks})", software_ids)
            details = {row['id']: dict(row) for row in cursor.fetchall()}
            cursor.execute(
                "SELECT series_seq.software_id, series.id AS series_id, "
                "series.name AS series_name "
                "FROM series_seq JOIN series ON series.id = series_seq.series_id "
                f"WHERE series_seq.software_id IN ({marks}) "
                "ORDER BY series_seq.id", software_ids)
            series = {}
            for row in cursor.fetchall():
                series.setdefault(
                    row['software_id'], (row['series_id'], row['series_name']))
        finally:
            cursor.close()
        return details, series
