"""The folders of the tree. Without Qt."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from umsa_core.complete_lists import FOLDER_KINDS, Folder


@dataclass(frozen=True)
class Node:
    """A folder of the tree with everything below it.

    Attributes:
        field: The field of ``SetRow`` that tells whether a set belongs to it.
        folders: What it holds, its own folder included.
    """

    name: str
    field: str
    folders: tuple[Folder, ...]
    children: tuple[Node, ...] = ()
    ordered = False

    def software_ids(self) -> Collection[int]:
        if len(self.folders) == 1:
            return self.folders[0].software_ids
        return frozenset().union(*(folder.software_ids for folder in self.folders))

    def values(self) -> Collection:
        """Return what the sets of the folder hold in ``field``."""

        return frozenset(folder.value for folder in self.folders)


@dataclass(frozen=True)
class SetFolder:
    """A folder of single sets, used like a :class:`Node`.

    Attributes:
        sets: Software id by set id.
        ordered: Whether the lists follow the order of ``sets``.
    """

    name: str
    sets: dict[int, int]
    ordered: bool = False
    field = 'id'

    def software_ids(self) -> Collection[int]:
        return dict.fromkeys(self.sets.values()).keys()

    def values(self) -> Collection:
        return self.sets.keys()


def folder_nodes(folders: dict[str, list[Folder]]) -> list[Node]:
    """Return the tree for the result of ``Gamelist.folders``, one node per kind."""

    return [_node(kind, FOLDER_KINDS[kind], found, 0) for kind, found in folders.items() if found]


def _node(name: str, field: str, folders: list[Folder], depth: int) -> Node:
    """Return the node of ``folders``, whose paths are the same in the first ``depth`` parts."""

    below: dict[str, list[Folder]] = {}
    for folder in folders:
        if len(folder.path) > depth:
            below.setdefault(folder.path[depth], []).append(folder)
    return Node(name, field, tuple(folders),
                tuple(_node(part, field, found, depth + 1) for part, found in below.items()))
