"""The saved filters with their entries by name."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from umsa_core.filter_session import FilterExistsError, FilterSession, ProtectedFilterError

from ..terminal.output import UsageError
from .find import filter_selections

LISTS = 'lists'
# the names of the commands and the categories of Core
CATEGORIES = {LISTS: 'Softwarelists', 'games': 'Game Categories', 'machines': 'Machine Categories',
              'years': 'Years', 'players': 'Players'}
_MAX_SIMILAR = 10


@dataclass(frozen=True)
class Entry:
    """An entry of a category.

    Attributes:
        name: What the commands take; the short name of a software list.
        title: Description of a software list, else the name.
        count: Number of its games.
    """

    entry_id: str
    name: str
    title: str
    count: int


def filter_entries(games, category: str) -> list[Entry]:
    """Return the entries of ``category``, a key of ``CATEGORIES``; ``games`` is the ``GameRepository``."""

    rows = games.get_all_dbentries(CATEGORIES[category])
    names = {}
    if category == LISTS:
        names = {title: name for name, title in
                 games.filter_entry_names()[CATEGORIES[LISTS]].items()}
    return [Entry(str(row['id']), names.get(row['name'], row['name']), row['name'], row['count'])
            for row in rows]


def split_entries(session: FilterSession, category: str, entries) -> tuple:
    """Return ``(selected, other)`` of the ``entries`` of ``category``.

    A saved filter may also hold ids that are no entry: lists without a game.
    """

    active = set(session.selections[CATEGORIES[category]])
    return ([entry for entry in entries if entry.entry_id in active],
            [entry for entry in entries if entry.entry_id not in active])


def open_filter(profile, name: str) -> FilterSession:
    """Return the session to edit the saved filter ``name``.

    ``profile`` needs ``write_status`` for the methods that save.

    Raises:
        UsageError: There is no such filter.
    """

    return FilterSession(profile, name, filter_selections(profile, name))


def passing_games(session: FilterSession) -> str:
    """Return how many games pass the selections of ``session``, as text."""

    count, _space, percent = session.apply().partition(' ')
    return f'{count} games {percent}'


def find_entries(games, category: str, text: str) -> list[Entry]:
    """Return the entry called ``text``, or all that match it with a ``*``; case does not count.

    Raises:
        UsageError: There is none; the message names similar ones.
    """

    entries = filter_entries(games, category)
    wanted = text.casefold()
    found = [entry for entry in entries if wanted in (entry.name.casefold(), entry.title.casefold())]
    if not found and '*' in text:
        # the brackets of a name are no pattern
        pattern = wanted.replace('[', '[[]')
        found = [entry for entry in entries if fnmatchcase(entry.name.casefold(), pattern)
                 or fnmatchcase(entry.title.casefold(), pattern)]
    if found:
        return found
    similar = [entry.name for entry in entries if wanted.strip('*') in entry.title.casefold()]
    hint = f", similar: {', '.join(similar[:_MAX_SIMILAR])}" if similar else ''
    raise UsageError(f'{category} has no entry {text!r}{hint}')


def create_filter(profile, name: str, source: str) -> FilterSession:
    """Save a copy of the filter ``source`` as ``name`` and return its session.

    Raises:
        UsageError: There is no ``source``, or the name is empty or taken.
    """

    if not name.strip():
        raise UsageError('a filter needs a name')
    session = open_filter(profile, source)
    try:
        session.create(name, used=False)
    except FilterExistsError as error:
        raise UsageError(f'there is a filter {name!r} already') from error
    return session


def rename_filter(profile, old: str, new: str) -> None:
    """Rename a saved filter.

    Raises:
        UsageError: There is no ``old``, it is ``default``, or ``new`` is empty or taken.
    """

    if not new.strip():
        raise UsageError('a filter needs a name')
    session = open_filter(profile, old)
    try:
        session.rename(old, new)
    except ProtectedFilterError as error:
        raise UsageError(f'{old!r} cannot be renamed') from error
    except FilterExistsError as error:
        raise UsageError(f'there is a filter {new!r} already') from error


def delete_filter(profile, name: str) -> None:
    """Delete a saved filter; a frontend that would start with it takes the one used before.

    Raises:
        UsageError: There is no such filter, or it is ``default``.
    """

    session = open_filter(profile, name)
    try:
        session.delete(name)
    except ProtectedFilterError as error:
        raise UsageError(f'{name!r} cannot be deleted, "umsasurf filters reset" restores it'
                         ) from error
