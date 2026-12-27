"""Rows of text with styles; what fits is decided here, how a style looks in ``screen``."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

NORMAL, TITLE, DIM, ACCENT, HEAD, WARNING, HEART = (
    'normal', 'title', 'dim', 'accent', 'head', 'warning', 'heart')
SELECTED = 'selected'
# one style per step, from the start of a bar to its end
GRADIENT = tuple(f'bar{step}' for step in range(8))
# the styles of the music formats
KIND_STYLES = {'vgm': 'vgm', 'sid': 'sid', 'spc': 'spc'}

HEART_MARK, NOTE_MARK = '\u2665', '\u266a'
_FULL, _HALF, _EMPTY = '\u2501', '\u2578', '\u2500'
_CUT = '\u2026'
# a light with a tail, for :func:`scanner`
_TAIL = 5


@dataclass(frozen=True)
class Row:
    """One line of the screen.

    Attributes:
        parts: ``(text, style)`` from the left.
        right: The same at the right border; the left side gives way to it.
        style: Replaces the style of every part and fills the line.
    """

    parts: tuple = ()
    right: tuple = ()
    style: str = ''


def text_row(text: str, style: str = NORMAL, right: str = '') -> Row:
    """Return a row of one style with an optional dim text at the right border."""

    return Row(((text, style),), ((right, DIM),) if right else ())


def char_width(char: str) -> int:
    """Return how many columns ``char`` takes."""

    if unicodedata.category(char) in ('Mn', 'Me', 'Cf'):
        return 0
    return 2 if unicodedata.east_asian_width(char) in 'WF' else 1


def text_width(text: str) -> int:
    return sum(map(char_width, text))


def clean(text: str) -> str:
    """Return ``text`` without characters that would move the cursor."""

    return ''.join(char if char.isprintable() or char_width(char) == 0 else ' ' for char in text)


def fit(text: str, columns: int) -> str:
    """Return ``text`` cut to ``columns``, a cut one ends with an ellipsis."""

    if text_width(text) <= columns:
        return text
    kept, used = '', 0
    for char in text:
        width = char_width(char)
        if used + width > columns - 1:
            break
        kept, used = kept + char, used + width
    return kept + _CUT if columns > 0 else ''


def tail(text: str, columns: int) -> str:
    """Return the end of ``text`` that fits into ``columns``: of a typed line the end matters."""

    columns = max(columns, 8)
    if text_width(text) <= columns:
        return text
    while text_width(text) > columns - 1:
        text = text[1:]
    return f'…{text}'


def column(text: str, columns: int) -> str:
    """Return ``text`` cut or filled to exactly ``columns``."""

    text = fit(clean(text), columns)
    return text + ' ' * (columns - text_width(text))


def wrap(text: str, columns: int) -> list[str]:
    """Return the lines of ``text``, longer ones broken at a space; indents and tables stay."""

    lines = []
    for line in text.splitlines():
        line = clean(line.expandtabs()).rstrip()
        broken = False
        while text_width(line) > columns:
            broken = True
            end = used = 0
            while used + char_width(line[end]) <= columns:
                used += char_width(line[end])
                end += 1
            space = line.rfind(' ', 0, end + 1)
            cut = space if line[:max(space, 0)].strip() else max(end, 1)
            lines.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
        if line or not broken:
            lines.append(line)
    return lines


def layout(row: Row, columns: int) -> list[tuple[str, str]]:
    """Return the pieces ``(text, style)`` of ``row`` for a line of ``columns``."""

    right = _cut_parts(row.right, columns)
    room = columns - sum(text_width(text) for text, _style in right)
    left = _cut_parts(row.parts, room - 1 if right else room)
    gap = room - sum(text_width(text) for text, _style in left)
    pieces = [*left, (' ' * gap, NORMAL), *right] if right or row.style else left
    if row.style:
        return [(text, row.style) for text, _style in pieces if text]
    return [piece for piece in pieces if piece[0]]


def _cut_parts(parts, columns: int) -> list:
    pieces = []
    for text, style in parts:
        text = fit(clean(text), columns)
        columns -= text_width(text)
        pieces.append((text, style))
    return pieces


def progress_bar(columns: int, part: float) -> tuple:
    """Return the parts of a bar that is filled up to ``part`` (0 to 1)."""

    halves = round(max(0.0, min(part, 1.0)) * columns * 2)
    full = halves // 2
    cells = [(_FULL, _shade(index, columns)) for index in range(full)]
    if halves % 2:
        cells.append((_HALF, _shade(full, columns)))
    cells += [(_EMPTY, DIM)] * (columns - len(cells))
    return _joined(cells)


def scanner(columns: int, step: int) -> tuple:
    """Return the parts of a light that runs to and fro, for a wait without a known end."""

    way = max(columns - 1, 1)
    place = step % (2 * way)
    forward = place < way
    head = place if forward else 2 * way - place
    cells = []
    for index in range(columns):
        behind = head - index if forward else index - head
        if 0 <= behind < _TAIL:
            cells.append((_FULL, GRADIENT[-1 - behind * len(GRADIENT) // _TAIL]))
        else:
            cells.append((_EMPTY, DIM))
    return _joined(cells)


def _shade(index: int, columns: int) -> str:
    return GRADIENT[min(index * len(GRADIENT) // max(columns, 1), len(GRADIENT) - 1)]


def _joined(cells) -> tuple:
    """Join neighbours of the same style."""

    parts: list = []
    for text, style in cells:
        if parts and parts[-1][1] == style:
            parts[-1] = (parts[-1][0] + text, style)
        else:
            parts.append((text, style))
    return tuple(parts)
