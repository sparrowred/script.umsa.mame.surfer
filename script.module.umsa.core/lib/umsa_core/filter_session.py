"""The active game list filter while a program edits it.

:class:`FilterSession` holds the name and the selections of the active filter
and the rules of the saved ones: what counts as a change, when a filter is
saved and what follows a deletion.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .default_filter import DEFAULT_FILTER_NAME
from .gamelist_filter import apply_filter_option, build_filter_lists
from .history_repository import SWITCH_ON

if TYPE_CHECKING:
    from .database import DBMod
    from .library import Profile


class FilterExistsError(ValueError):
    """The new name belongs to another saved filter."""


class ProtectedFilterError(ValueError):
    """``default`` can be reset, but neither renamed nor deleted."""


class FilterSession:
    """Name and selections of the active filter, and the saved filters.

    A change of the selections counts for the game lists after :meth:`apply`
    and for ``status.db`` after :meth:`save`, :meth:`load` or :meth:`create`.
    A method that raises leaves the active filter and its selections
    unchanged; ``sqlite3.Error`` always propagates.

    Attributes:
        name: Name of the active filter.
        selections: Its edited selections, ``{public category: [ids]}``.
    """

    def __init__(self, db: DBMod | Profile, name: str,
                 selections: dict[str, list[str]]) -> None:
        """Take over the active filter, e.g. from ``library.activate_last_filter``.

        ``selections`` count as saved. A ``Profile`` needs ``write_status``.
        """

        # the object, never its connections: DBMod.open_db replaces them
        self._db = db
        self._show(name, selections)

    def _show(self, name: str, selections: dict[str, list[str]]) -> None:
        self.name = name
        self.selections = selections
        self._remember()

    def _remember(self) -> None:
        self._saved = {key: list(ids) for key, ids in self.selections.items()}

    @property
    def dirty(self) -> bool:
        """Whether the selections differ from the saved ones; the order of the ids does not count."""

        return any(
            set(self.selections.get(key, ())) != set(self._saved.get(key, ()))
            for key in {*self.selections, *self._saved})

    def is_on(self, switch: str) -> bool:
        """Return whether a switch of ``history_repository.FILTER_SWITCHES`` is on."""
        return bool(self.selections.get(switch))

    def names(self) -> list[str]:
        """Return the names of the saved filters, most recently used first."""
        return self._db.history.list_filter_names()

    def apply(self) -> str:
        """Use the selections for the game lists; return ``"count (percent%)"`` of what passes."""
        return self._db.gamelist.define_filter(self.selections)

    # --- saved filters ----------------------------------------------------------

    def save(self, used: bool = True) -> bool:
        """Save changed selections under the active name; return whether they were written.

        Without ``used`` the frontend keeps the filter it starts with.
        """

        if not self.dirty:
            return False
        self._db.history.save_filter_selections(self.name, self.selections, used=used)
        self._remember()
        return True

    def load(self, name: str) -> None:
        """Make the saved filter ``name`` the active one; changes of the old one are saved first.

        Raises:
            LookupError: There is no such filter.
        """

        history = self._db.history
        if name not in history.list_filter_names():
            raise LookupError(f"no filter {name!r}")
        self.save()
        selections = history.load_filter_selections(name)
        history.mark_filter_used(name)
        self._show(name, selections)

    def create(self, name: str, used: bool = True) -> None:
        """Save the selections as the new filter ``name`` and make it the active one.

        The filter that was active stays as it was saved. ``used`` as in :meth:`save`.

        Raises:
            FilterExistsError: The name is taken.
        """

        if name in self.names():
            raise FilterExistsError(name)
        self._db.history.save_filter_selections(name, self.selections, used=used)
        self.name = name
        self._remember()

    def rename(self, old: str, new: str) -> None:
        """Rename a saved filter; the active one keeps its unsaved changes.

        Raises:
            ProtectedFilterError: ``old`` is ``default``.
            FilterExistsError: The new name is taken.
            LookupError: There is no filter ``old``.
        """

        if old == DEFAULT_FILTER_NAME:
            raise ProtectedFilterError(old)
        names = self.names()
        if old not in names:
            raise LookupError(f"no filter {old!r}")
        if new in names:
            raise FilterExistsError(new)
        self._db.history.rename_filter(old, new)
        if self.name == old:
            self.name = new

    def delete(self, name: str) -> None:
        """Delete a saved filter.

        After the active one, whose unsaved changes go with it, the filter
        used before it is active, else ``default``. When that filter cannot
        be loaded, nothing is deleted.

        Raises:
            ProtectedFilterError: ``name`` is ``default``.
        """

        if name == DEFAULT_FILTER_NAME:
            raise ProtectedFilterError(name)
        history = self._db.history
        if name != self.name:
            history.delete_filter(name)
            return
        successor = history.last_used_filter(excluding=name) or DEFAULT_FILTER_NAME
        selections = history.load_filter_selections(successor)
        history.delete_filter(name, successor=successor)
        self._show(successor, selections)

    def reset_default(self) -> None:
        """Rewrite ``default`` from its original definition; as the active filter it is shown at once.

        Raises:
            OSError, ValueError: The definition cannot be read.
        """

        selections = self._db.reset_default_filter()
        if self.name == DEFAULT_FILTER_NAME:
            self._show(DEFAULT_FILTER_NAME, selections)

    # --- editing ----------------------------------------------------------------

    def entries(self, category: str) -> dict:
        """Return the active and inactive entries of a category, see ``build_filter_lists``."""
        return build_filter_lists(self.selections, category, self._db.games)

    def toggle(self, category: str, entry_id: str) -> bool:
        """Switch one entry of a category; return whether it is active now."""

        active = self.selections.setdefault(category, [])
        if entry_id in active:
            active.remove(entry_id)
            return False
        active.append(entry_id)
        return True

    def apply_option(self, category: str, option: str) -> None:
        """Select ``'all'``, ``'none'`` or the inverse (``'invert'``) of the entries of a category."""

        self.selections[category] = apply_filter_option(
            option, self.selections.get(category, []),
            self._db.games.get_all_dbentries(category))

    def usable_switches(self) -> tuple[str, ...]:
        """Return the switches that count now, see ``gamelist_filter.usable_switches``."""
        return self._db.gamelist.usable_switches()

    def toggle_switch(self, switch: str) -> None:
        """Turn a switch of ``history_repository.FILTER_SWITCHES`` on or off."""
        self.selections[switch] = [] if self.is_on(switch) else list(SWITCH_ON)
