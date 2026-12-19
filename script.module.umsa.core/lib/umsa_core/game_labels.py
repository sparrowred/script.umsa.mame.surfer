"""Game name splitting and elapsed-time formatting for the lists."""

from __future__ import annotations

import re
import time

# MAME and software-list descriptions are "Title (region, release) [dump info]":
# the title may continue after a group ("AST (Atari Super Turbo) for XC12"),
# and the version of the program stands in the title or in a group.
_OPENERS = {'(': ')', '[': ']'}
# Stand-in for the token ][ while the name is cleaned.
_APPLE = '\x00'

# A version is a standalone token: v1.01, V2.0, v6.1D, v4.39rc, v1, Ver 3.30,
# Version 1.0. A capital V without a dot is a title ("Twin Turbo V8") and stays.
_VERSION = re.compile(
    r'(?<![\w.])(?:'
    r'[vV]\d+\.\d+(?:\.\d+)*[A-Za-z]{0,3}'
    r'|v\d+[a-z]?'
    r'|(?:[Vv]er\.?|[Vv]ersion)\s?\d+(?:\.\d+)*[A-Za-z]{0,3}'
    r')(?![\w.])')


def _groups(text: str) -> tuple[str, list[str]]:
    """Return ``(text outside the groups, group contents)``.

    Groups are ``( ... )`` and ``[ ... ]``. A group inside a group, of either
    kind, is part of the outer group's text; an opener that is never closed
    runs to the end of the text; a closer without an open group is plain
    text. Each outer group is replaced by a space in the outside text. The
    token ``][`` outside a group is kept as one character (the Apple ][
    names).
    """

    outside: list[str] = []
    parts: list[str] = []
    opener = closer = ''
    depth = start = 0
    index = 0
    while index < len(text):
        char = text[index]
        if closer:
            if char == opener:
                depth += 1
            elif char == closer:
                depth -= 1
                if depth == 0:
                    parts.append(text[start:index])
                    outside.append(' ')
                    closer = ''
        elif char in _OPENERS:
            opener, closer = char, _OPENERS[char]
            depth, start = 1, index + 1
        elif text.startswith('][', index):
            outside.append(_APPLE)
            index += 1
        else:
            outside.append(char)
        index += 1
    if closer:
        parts.append(text[start:])
        outside.append(' ')
    return ''.join(outside), parts


def _clean(text: str) -> str:
    """Return ``text`` with white space collapsed and stray separators cut off the ends."""

    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r' ([,;:])', r'\1', text)
    return text.strip(' -,').rstrip(' -,)]').strip(' -,')


def _parse(complete_name: str) -> tuple[str, list[str], list[str]]:
    """Return ``(name, versions, parts)`` of a description.

    The name is never empty for a non-empty description: if the versions
    would leave nothing, they stay in the name; if even that is empty, the
    stripped description is the name and has no parts.
    """

    outside, parts = _groups(complete_name)
    versions = [match.group() for match in _VERSION.finditer(outside)]
    name = _clean(_VERSION.sub(' ', outside))
    if not name:
        versions = []
        name = _clean(outside)
    if not name:
        return complete_name.strip() or complete_name, [], []
    return (name.replace(_APPLE, ']['), versions,
            [part.strip() for part in parts if part.strip()])


def split_gamename(complete_name: str) -> tuple[str, str]:
    """Return ``(name, detail)`` of a MAME description; never raises.

    ``name`` is the text outside the ``(...)``/``[...]`` groups with the
    versions removed, never empty for a non-empty description. ``detail``
    joins the versions (name order) and then the group contents with
    ``", "``.
    """

    name, versions, parts = _parse(complete_name)
    detail = ', '.join(parts)
    if versions:
        detail = ' '.join(versions) + (' ' + detail if detail else '')
    return name, detail


def searchable_name(complete_name: str) -> str:
    """Return the name of a description with its versions appended, for search ranking."""

    name, versions, _parts = _parse(complete_name)
    return ' '.join([name, *versions])


def make_time_nice(timestamp, now=None):
    """Return a short elapsed time like ``05s``, ``3:07M``, ``2:05H``, ``4:12d``.

    With ``now=True`` ``timestamp`` is a ``%Y-%m-%d %H:%M`` time and the
    time since then is shown; otherwise it is a number of seconds. Months
    have 30 days, years 360. Invalid input gives ``''``.
    """

    if timestamp is None or timestamp == '':
        return ''

    if now is True:
        try:
            timestamp_seconds = time.mktime(time.strptime(str(timestamp), "%Y-%m-%d %H:%M"))
            elapsed = int(time.time() - timestamp_seconds)
        except (ValueError, OverflowError, OSError):
            return ''
    else:
        try:
            elapsed = int(timestamp)
        except (TypeError, ValueError, OverflowError):
            return ''

    elapsed = max(elapsed, 0)

    if elapsed < 60:
        return f'{elapsed:02d}s'

    if elapsed < 3600:
        total_minutes = elapsed // 60
        seconds = elapsed % 60
        return f'{total_minutes}:{seconds:02d}M'

    if elapsed < 86400:
        hours = elapsed // 3600
        minutes = (elapsed % 3600) // 60
        return f'{hours}:{minutes:02d}H'

    if elapsed < 30 * 86400:
        days = elapsed // 86400
        hours = (elapsed % 86400) // 3600
        return f'{days}:{hours:02d}d'

    if elapsed < 360 * 86400:
        months = elapsed // (30 * 86400)
        days = (elapsed % (30 * 86400)) // 86400
        return f'{months}:{days:02d}m'

    years = elapsed // (360 * 86400)
    months = (elapsed % (360 * 86400)) // (30 * 86400)
    return f'{years}:{months:02d}y'
