"""The folders of the tree. Without Qt."""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.complete_lists import FOLDER_KINDS, Folder


@dataclass(frozen=True)
class Node:
    """A folder of the tree with everything below it.

    Attributes:
        field: The field of ``SetRow`` that tells whether a set belongs to it.
        folders: What it holds, its own folder included.
        count: Number of titles.
    """

    name: str
    field: str
    folders: tuple[Folder, ...]
    count: int
    children: tuple[Node, ...] = ()

    def software_ids(self) -> frozenset[int]:
        return _software_ids(self.folders)

    def values(self) -> frozenset[str]:
        """Return what the sets of the folder hold in ``field``."""

        return frozenset(folder.value for folder in self.folders)


def folder_nodes(folders: dict[str, list[Folder]]) -> list[Node]:
    """Return the tree for the result of ``Gamelist.folders``, one node per kind."""

    return [_node(kind, FOLDER_KINDS[kind], found, 0) for kind, found in folders.items() if found]


def _node(name: str, field: str, folders: list[Folder], depth: int) -> Node:
    """Return the node of ``folders``, whose paths are the same in the first ``depth`` parts."""

    below: dict[str, list[Folder]] = {}
    for folder in folders:
        if len(folder.path) > depth:
            below.setdefault(folder.path[depth], []).append(folder)
    return Node(name, field, tuple(folders), len(_software_ids(folders)),
                tuple(_node(part, field, found, depth + 1) for part, found in below.items()))


def _software_ids(folders) -> frozenset[int]:
    if len(folders) == 1:
        return folders[0].software_ids
    return frozenset().union(*(folder.software_ids for folder in folders))
