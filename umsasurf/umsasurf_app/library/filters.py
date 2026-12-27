"""The saved filters with their entries by name."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.filter_session import FilterExistsError, FilterSession, ProtectedFilterError
from umsa_core.gamelist_filter import apply_filter_option
from umsa_core.history_repository import (
    FILTER_COVERS,
    FILTER_MUSIC,
    FILTER_SCRAPED,
    FILTER_SNAPS,
)

from ..errors import UsageError
from .find import filter_selections

LISTS = 'lists'
# the names of the commands and the categories of Core
CATEGORIES = {LISTS: 'Softwarelists', 'games': 'Game Categories', 'machines': 'Machine Categories',
              'years': 'Years', 'players': 'Players'}
CATEGORY_TEXTS = {
    LISTS: 'Software lists', 'games': 'Game categories', 'machines': 'Machine categories',
    'years': 'Years', 'players': 'Players'}
# what is on or off in a filter: the options of the commands and the switches of Core
SWITCHES = {'found': FILTER_SCRAPED, 'covers': FILTER_COVERS, 'snaps': FILTER_SNAPS,
            'music': FILTER_MUSIC}
SWITCH_TEXTS = {
    'found': 'only games whose ROMs were found',
    'covers': 'only games whose cover or flyer was found',
    'snaps': 'only games whose snapshot or title picture was found',
    'music': 'only games with music'}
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


def matching_entries(entries, text: str) -> list[Entry]:
    """Return the ``entries`` with every word of ``text`` in their title or name; case does not count."""

    words = text.casefold().split()
    return [entry for entry in entries
            if all(word in f'{entry.title}\n{entry.name}'.casefold() for word in words)]


def choose_entries(session: FilterSession, category: str, option: str, entries, shown) -> None:
    """Select ``'all'``, ``'none'`` or the others (``'invert'``) of the ``shown`` ones of ``entries``.

    Entries that are not shown stay as they are.
    """

    key = CATEGORIES[category]
    hidden = {entry.entry_id for entry in entries} - {entry.entry_id for entry in shown}
    before = session.selections[key]
    session.selections[key] = [entry_id for entry_id in before if entry_id in hidden] + (
        apply_filter_option(option, before, [{'id': entry.entry_id} for entry in shown]))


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


def save_filter(profile, name: str, selections: dict) -> None:
    """Save ``selections`` as the filter ``name``; the frontend in Kodi keeps the one it starts with.

    Raises:
        UsageError: There is no such filter any more.
    """

    session = open_filter(profile, name)
    session.selections = selections
    session.save(used=False)


def create_filter(profile, name: str, source: str, selections: dict | None = None) -> FilterSession:
    """Save a copy of the filter ``source`` as ``name`` and return its session.

    Args:
        selections: What the copy gets instead of the saved ones.

    Raises:
        UsageError: There is no ``source``, or the name is empty or taken.
    """

    if not name.strip():
        raise UsageError('a filter needs a name')
    session = open_filter(profile, source)
    if selections is not None:
        session.selections = selections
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


def reset_filter(profile) -> None:
    """Restore the filter ``default``; ``profile`` needs the ``nonmame`` of the settings.

    Raises:
        UsageError: Its definition cannot be read.
    """

    try:
        profile.reset_default_filter()
    except (OSError, ValueError) as error:
        raise UsageError(f'the filter {DEFAULT_FILTER_NAME!r} cannot be restored: {error}') from error
