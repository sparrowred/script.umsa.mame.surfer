"""Default filter that is created on the first start and can be reset.

``default_filter.json`` lists excluded names per category (names stay valid
across umsa.db versions) or excludes a whole category (``exclude_all``: the
machine categories). Softwarelists of collections without a configured
folder are left out too. ``default`` cannot be deleted by the user, so a
missing one is recreated; the marker ``default_filter_seeded`` in
``status_meta`` is still set on the first run. Entries a new umsa.db adds are
inactive in every filter; :func:`new_filter_entries` names them.
"""

import json
from pathlib import Path

from .logging import log

DEFAULT_FILTER_NAME = "default"
DEFAULT_FILTER_SEEDED_KEY = "default_filter_seeded"
# Set once the stored filters mean "active entries pass" in every category.
FILTER_ACTIVE_ONLY_KEY = "filter_active_only"
DEFAULT_FILTER_SPEC_PATH = Path(__file__).with_name("default_filter.json")

# Public filter category -> (umsa.db table, extra predicate).
_CATEGORY_TABLES = {
    "Softwarelists": ("swl", ""),
    "Game Categories": ("category", "WHERE flag = 0"),
    "Machine Categories": ("category", "WHERE flag = 1"),
    "Years": ("year", ""),
    "Players": ("nplayers", ""),
}


# Column the filter dialog shows per category (default ``name``).
_LABEL_COLUMNS = {"Softwarelists": "description"}


def filter_entry_names(connection):
    """Return ``{public category: {name: label}}`` of every filter entry of a umsa.db.

    ``label`` is what the filter dialog shows (the description of a
    softwarelist). Names stay valid across umsa.db versions, ids may not.
    """

    entries = {}
    cursor = connection.cursor()
    try:
        for category, (table, predicate) in _CATEGORY_TABLES.items():
            label = _LABEL_COLUMNS.get(category, "name")
            cursor.execute(f"SELECT name, {label} FROM {table} {predicate}")
            entries[category] = {str(row[0]): str(row[1] or row[0])
                                 for row in cursor.fetchall()}
    finally:
        cursor.close()
    return entries


def new_filter_entries(before, after):
    """Return ``{public category: [label, ...]}`` of the entries of ``after`` missing in ``before``.

    Both are :func:`filter_entry_names` results; categories without a new
    entry are left out, labels are sorted case-insensitively.
    """

    new = {}
    for category, entries in after.items():
        known = before.get(category, {})
        labels = [label for name, label in entries.items() if name not in known]
        if labels:
            new[category] = sorted(labels, key=str.casefold)
    return new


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
    """Return ``{public category: [active id strings]}`` for the umsa.db of ``connection``.

    Every category selects all rows of its table except the names its
    ``spec`` entry excludes; ``"exclude_all": true`` selects none. A category
    missing from ``spec`` is all active. With ``nonmame``, softwarelists of
    collections without a folder are excluded.
    """

    swl_excluded = nonmame_exclusions(nonmame)

    filter_lists = {category: [] for category in _CATEGORY_TABLES}
    cursor = connection.cursor()
    try:
        for category, (table, predicate) in _CATEGORY_TABLES.items():
            entry = spec.get(category)
            entry = entry if isinstance(entry, dict) else {}
            excluded = {str(name) for name in entry.get("exclude", [])}
            cursor.execute(f"SELECT id, name FROM {table} {predicate} ORDER BY id")
            rows = cursor.fetchall()
            filter_lists[category] = [] if entry.get("exclude_all") else [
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


def _all_ids(cursor, category):
    table, predicate = _CATEGORY_TABLES[category]
    cursor.execute(f"SELECT id FROM {table} {predicate} ORDER BY id")
    return [str(row[0]) for row in cursor.fetchall()]


def migrate_filter_semantics(history, connection):
    """Convert the stored filters once to "only active entries pass"; return whether it ran now.

    Before, an empty Softwarelists, Years or Players list and two empty
    category lists meant "unfiltered"; they get every id of the umsa.db of
    ``connection``. An empty Machine Categories list beside selected game
    categories already hid the machines and stays. Marked by
    :data:`FILTER_ACTIVE_ONLY_KEY` in ``status_meta``; a run cut short is
    repeated safely.
    """

    if history.get_meta(FILTER_ACTIVE_ONLY_KEY):
        return False
    cursor = connection.cursor()
    try:
        for name in history.list_filter_names():
            lists = history.load_filter_selections(name)
            empty = [category for category in ("Softwarelists", "Years", "Players")
                     if not lists.get(category)]
            if not lists.get("Game Categories") and not lists.get("Machine Categories"):
                empty += ["Game Categories", "Machine Categories"]
            if not empty:
                continue
            for category in empty:
                lists[category] = _all_ids(cursor, category)
            history.save_filter_selections(name, lists)
            log(f"UMSA default filter: filter {name!r}: {', '.join(empty)} set to all",
                level="info")
    finally:
        cursor.close()
    history.set_meta(FILTER_ACTIVE_ONLY_KEY, "1")
    return True


def _write_default(history, connection, nonmame):
    """Rewrite the default filter from the spec and return its selections."""

    # Collections without a folder in the settings start inactive.
    filter_lists = resolve_default_filter(
        connection, load_default_filter_spec(), nonmame)
    history.save_filter_selections(DEFAULT_FILTER_NAME, filter_lists)
    log("UMSA database: default filter created", level='info')
    return filter_lists


def ensure_default_filter(history, connection, nonmame):
    """Create the default filter when it is missing; never raises.

    ``history`` is the history repository of ``status.db``, ``connection``
    the ``umsa.db`` connection and ``nonmame`` the configured folders of the
    other collections. Returns ``True`` when the filter was written now; an
    existing ``default`` filter is otherwise kept. The first call converts
    the stored filters (:func:`migrate_filter_semantics`) and rewrites
    ``default``.
    """

    try:
        created = False
        migrated = migrate_filter_semantics(history, connection)
        if migrated or DEFAULT_FILTER_NAME not in history.list_filter_names():
            _write_default(history, connection, nonmame)
            created = True
        if not history.get_meta(DEFAULT_FILTER_SEEDED_KEY):
            history.set_meta(DEFAULT_FILTER_SEEDED_KEY, "1")
    except Exception as error:  # noqa: BLE001 - the start must go on
        log(f"UMSA database: could not create default filter: {error}",
            level='error')
        return False
    return created


def reset_default_filter(history, connection, nonmame):
    """Rewrite the default filter from the spec and return its selections.

    The parameters are those of :func:`ensure_default_filter`. Stored filters
    that are not converted yet are converted first.

    Raises:
        sqlite3.Error: A read or write failed; ``default`` is not rewritten.
        OSError, ValueError: The spec cannot be read.
    """

    migrate_filter_semantics(history, connection)
    return _write_default(history, connection, nonmame)
