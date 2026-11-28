"""Default filter that is created on the first start and can be reset.

``default_filter.json`` lists excluded names per category (names stay valid
across umsa.db versions). Softwarelists of collections without a configured
folder are left out too. ``default`` cannot be deleted by the user, so a
missing one is recreated; the marker ``default_filter_seeded`` in
``status_meta`` is still set on the first run.
"""

import json
from pathlib import Path

from .logging import log

DEFAULT_FILTER_NAME = "default"
DEFAULT_FILTER_SEEDED_KEY = "default_filter_seeded"
DEFAULT_FILTER_SPEC_PATH = Path(__file__).with_name("default_filter.json")

# Public filter category -> (umsa.db table, extra predicate).
_CATEGORY_TABLES = {
    "Softwarelists": ("swl", ""),
    "Game Categories": ("category", "WHERE flag = 0"),
    "Machine Categories": ("category", "WHERE flag = 1"),
    "Years": ("year", ""),
    "Players": ("nplayers", ""),
}


def nonmame_exclusions(nonmame):
    """Return a matcher for softwarelists of collections without a folder.

    ``nonmame`` maps the collection keys (``exodos``, ``gb64``, ``whdload``)
    to their root folders. A collection with an empty folder excludes the
    softwarelist named like the key and all named ``<key>_...``
    (``gb64_cart``, ``whdload_games``, ...).
    """

    missing = tuple(key for key, path in (nonmame or {}).items() if not path)

    def is_excluded(swl_name):
        """Return whether ``swl_name`` belongs to a collection without a folder."""
        return any(swl_name == key or swl_name.startswith(key + "_") for key in missing)

    return is_excluded


def load_default_filter_spec(path=DEFAULT_FILTER_SPEC_PATH):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def resolve_default_filter(connection, spec, nonmame=None):
    """Return ``{public category: [id strings]}`` for the umsa.db of ``connection``.

    Each category named in ``spec`` selects all rows of its table except the
    excluded names; the other categories stay empty (unfiltered). With
    ``nonmame``, softwarelists of collections without a folder are excluded.
    """

    swl_excluded = nonmame_exclusions(nonmame)

    filter_lists = {category: [] for category in _CATEGORY_TABLES}
    cursor = connection.cursor()
    try:
        for category, (table, predicate) in _CATEGORY_TABLES.items():
            entry = spec.get(category)
            if not isinstance(entry, dict):
                continue
            excluded = {str(name) for name in entry.get("exclude", [])}
            cursor.execute(f"SELECT id, name FROM {table} {predicate} ORDER BY id")
            rows = cursor.fetchall()
            filter_lists[category] = [
                str(row[0]) for row in rows
                if str(row[1]) not in excluded
                and not (category == "Softwarelists" and swl_excluded(str(row[1])))
            ]
            log(
                f"UMSA default filter: {category}: {len(filter_lists[category])} "
                f"of {len(rows)} selected",
                level="debug",
            )
    finally:
        cursor.close()
    return filter_lists


def ensure_default_filter(history, connection, nonmame, reset=False):
    """Create the default filter when it is missing; never raises.

    ``history`` is the history repository of ``status.db``, ``connection``
    the ``umsa.db`` connection and ``nonmame`` the configured folders of the
    other collections. With ``reset`` the filter is always rewritten from the
    spec. Returns ``True`` when the filter was written now; an existing
    ``default`` filter is otherwise kept.
    """

    try:
        repository = history
        created = False
        if reset or DEFAULT_FILTER_NAME not in repository.list_filter_names():
            # Collections without a folder in the settings start inactive.
            filter_lists = resolve_default_filter(
                connection, load_default_filter_spec(), nonmame)
            repository.save_filter_selections(DEFAULT_FILTER_NAME, filter_lists)
            created = True
            log("UMSA database: default filter created", level='info')
        if not repository.get_meta(DEFAULT_FILTER_SEEDED_KEY):
            repository.set_meta(DEFAULT_FILTER_SEEDED_KEY, "1")
    except Exception as error:  # noqa: BLE001 - the start must go on
        log(f"UMSA database: could not create default filter: {error}",
            level='error')
        return False
    return created
