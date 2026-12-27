"""The folders of the tree of all games."""

from __future__ import annotations

from collections.abc import Collection, Iterator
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
    children = ()
    field = 'id'

    def software_ids(self) -> Collection[int]:
        return dict.fromkeys(self.sets.values()).keys()

    def values(self) -> Collection:
        return self.sets.keys()


def folder_nodes(folders: dict[str, list[Folder]]) -> list[Node]:
    """Return the tree for the result of ``Gamelist.folders``, one node per kind."""

    return [_node(kind, FOLDER_KINDS[kind], found, 0) for kind, found in folders.items() if found]


def find_folder(nodes, text: str) -> Node | SetFolder | None:
    """Return the folder with the path ``text`` (``systems/computer/c64``) in any case, else ``None``.

    The names of folders may hold slashes themselves.
    """

    text = text.casefold()
    for node in nodes:
        name = node.name.casefold()
        if text == name:
            return node
        if text.startswith(f'{name}/'):
            found = find_folder(node.children, text[len(name) + 1:])
            if found is not None:
                return found
    return None


def walk(nodes, path: str = '') -> Iterator[tuple[str, Node | SetFolder]]:
    """Yield ``(path, folder)`` of ``nodes`` and of everything below them."""

    for node in nodes:
        yield path + node.name, node
        yield from walk(node.children, f'{path}{node.name}/')


def folders_on_level(nodes, typed: str, path: str = '') -> Iterator[tuple[str, Node | SetFolder]]:
    """Yield ``(path, folder)`` of the folders whose path can continue ``typed`` by one more name."""

    for node in nodes:
        full = path + node.name
        if full.casefold().startswith(typed.casefold()):
            yield full, node
        elif typed.casefold().startswith(f'{full}/'.casefold()):
            yield from folders_on_level(node.children, typed, f'{full}/')


def _node(name: str, field: str, folders: list[Folder], depth: int) -> Node:
    """Return the node of ``folders``, whose paths are the same in the first ``depth`` parts."""

    below: dict[str, list[Folder]] = {}
    for folder in folders:
        if len(folder.path) > depth:
            below.setdefault(folder.path[depth], []).append(folder)
    return Node(name, field, tuple(folders),
                tuple(_node(part, field, found, depth + 1) for part, found in below.items()))
