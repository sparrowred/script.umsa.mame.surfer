"""The whole library in memory for the pages "Browse"."""

from __future__ import annotations

from umsa_core.library import open_profile

from ..library.folder_tree import folder_nodes, walk
from ..library.list_rows import SetRows, SoftwareRows
from ..library.personal import Personal, read_personal
from .page import saved_filter


class Catalogue:
    """All games, all sets and their folders, read in the background when they are first needed.

    Attributes:
        software: The ``SoftwareRows``, ``None`` until they are read.
        sets: The ``SetRows``, ``None`` until they are read.
        nodes: The first folders of the tree, those of the user first.
        filter_name: The saved filter that limits everything, ``None`` without one.
        passing: ``Gamelist.passing_sets`` of the filter, ``None`` without one.
        version: Another number after everything that changes what is shown.
    """

    def __init__(self, app, filter_name: str | None) -> None:
        self._app = app
        self.software: SoftwareRows | None = None
        self.sets: SetRows | None = None
        self.nodes: list = []
        self.filter_name = filter_name
        self.passing: dict | None = None
        self.version = 0
        self._kinds: list = []
        self._folders: dict = {}
        self._personal = Personal()
        self._asked = self._sets_asked = False
        # number of titles by the path of the folder, for the filter in use
        self._counts: dict = {}

    def folder(self, path: str):
        """Return the ``Node`` or ``SetFolder`` with this path, ``None`` for all games."""

        return self._folders.get(path)

    def paths(self):
        """Return the paths of all folders."""

        return self._folders.keys()

    def count(self, path: str) -> int:
        """Return how many titles of the folder the filter lets pass."""

        if path not in self._counts:
            folder = self._folders.get(path)
            ids = self.software.systems().keys() if folder is None else folder.software_ids()
            if self.passing is not None:
                ids = frozenset(ids) & frozenset(self.passing.values())
            self._counts[path] = len(ids)
        return self._counts[path]

    # -- reading ----------------------------------------------------------

    def read(self) -> None:
        """Read games and folders, once; also the filter, when one was left on."""

        if self._asked:
            return
        self._asked = True
        paths = self._app.host.paths

        def read() -> tuple:
            with open_profile(paths) as profile:
                software = profile.gamelist.all_software()
                return SoftwareRows(software), folder_nodes(profile.gamelist.folders(software))

        def done(result) -> None:
            self.software, self._kinds = result
            self.read_personal()

        def failed(error) -> None:
            self._asked = False
            self._app.message(f'the games cannot be read: {error}')

        if self.filter_name is not None:
            self.set_filter(*saved_filter(self._app.profile.history, self.filter_name))
        self._app.background.run(read, done, failed)

    def read_sets(self) -> None:
        """Read all sets, once; the games must be there."""

        if self._sets_asked or self.software is None:
            return
        self._sets_asked = True
        paths, systems = self._app.host.paths, self.software.systems()
        tunes = self._app.settings.vgm_show_machine_list

        def read() -> SetRows:
            with open_profile(paths) as profile:
                return SetRows(profile.gamelist.all_sets(tunes), systems)

        def done(rows) -> None:
            self.sets = rows
            rows.personal = self._personal
            self._change()

        def failed(error) -> None:
            self._sets_asked = False
            self._app.message(f'the sets cannot be read: {error}')

        self._app.background.run(read, done, failed)

    def read_personal(self) -> None:
        """Read favourites and play times again: a game may have been played."""

        if self.software is None:
            return
        personal = read_personal(self._app.profile)
        if self.nodes and personal == self._personal:
            return
        self._personal = personal
        for rows in (self.software, self.sets):
            if rows is not None:
                rows.personal = self._personal
        self.nodes = [*self._personal.folders(), *self._kinds]
        self._folders = dict(walk(self.nodes))
        self._change()

    def set_filter(self, name: str | None, selections: dict | None) -> None:
        """Limit everything to a saved filter, ``None``: to nothing."""

        self.filter_name = name
        if name is None:
            self._pass(None)
            return
        paths = self._app.host.paths

        def read() -> dict:
            with open_profile(paths) as profile:
                profile.gamelist.define_filter(selections)
                return profile.gamelist.passing_sets()

        def done(passing) -> None:
            # another one may be chosen by now
            if name == self.filter_name:
                self._pass(passing)

        def failed(error) -> None:
            self._app.message(f'the filter cannot be used: {error}')
            if name == self.filter_name:
                self.filter_name = None
                self._pass(None)

        self._app.background.run(read, done, failed)

    def _pass(self, passing: dict | None) -> None:
        self.passing = passing
        self._change()

    def _change(self) -> None:
        self._counts.clear()
        self.version += 1
