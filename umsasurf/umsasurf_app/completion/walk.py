"""What can follow in a command line, read from the parser.

An argument tells its values by its ``choices``, by a file or folder type or by
an attribute ``completer``: a function that takes a :class:`Request`, or a constant,
with what :func:`suggestions` returns.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

# instead of a list: the shell completes the names of files or folders itself
FILES, FOLDERS = ':files', ':folders'


@dataclass(frozen=True)
class Request:
    """A value that is being typed.

    Attributes:
        typed: What stands before the cursor.
        given: Text of the arguments before it by their ``dest``.
        home: The ``Home`` of the command line, without its ``--profile``.
        taken: The values before it of an option with several.
    """

    typed: str
    given: dict
    home: object
    taken: tuple = ()


@dataclass
class _Level:
    """The arguments of one parser: the program, a command or a command of a command."""

    options: dict
    places: list
    commands: dict
    repeatable: list


def _level(parser) -> _Level:
    """Read ``parser``; the only place that uses the private parts of argparse."""

    actions = parser._actions
    commands = {}
    places = []
    for action in actions:
        if isinstance(action, argparse._SubParsersAction):
            texts = {entry.dest: entry.help for entry in action._choices_actions}
            commands = {name: (sub, texts.get(name)) for name, sub in action.choices.items()}
        elif not action.option_strings:
            places.append(action)
    return _Level(
        {name: action for action in actions for name in action.option_strings}, places, commands,
        [action for action in actions if isinstance(action, argparse._AppendAction)])


def suggestions(parser, before, current: str, home) -> list[tuple[str, str]] | str:
    """Return ``(word, help text)`` of every word that can stand at the cursor.

    Args:
        before: The words before the one at the cursor, without the program,
            ``--portable`` and ``--kodi``.
        current: The word at the cursor as far as it is typed.

    Returns:
        The words, or ``FILES`` or ``FOLDERS``.
    """

    level = _level(parser)
    given: dict = {}
    option = None
    taken: tuple = ()
    options_end = False
    for word in before:
        if option is not None:
            given[option.dest] = word
            taken = (*taken, word)
            if len(taken) >= (option.nargs or 1):
                option, taken = None, ()
        elif word == '--' and not options_end:
            options_end = True
        elif word.startswith('-') and word != '-' and not options_end:
            name, equals, value = word.partition('=')
            action = level.options.get(name)
            if action is None:
                continue
            given[action.dest] = value
            if not equals and action.nargs != 0:
                option = action
        elif word in level.commands:
            level = _level(level.commands[word][0])
        elif level.places:
            given[level.places.pop(0).dest] = word
        else:
            return []
    if option is not None:
        return _values(option, Request(current, given, home, taken))
    if current.startswith('-') and not options_end:
        return _options(level, current, given, home)
    if level.commands:
        return [(name, _one_line(text)) for name, (_parser, text) in level.commands.items()
                if name.startswith(current)]
    if level.places:
        return _values(level.places[0], Request(current, given, home))
    return [] if current or options_end else _options(level, '--', given, home)


def _options(level, current, given, home):
    """Return the options that start with ``current``, or the values of ``--option=``."""

    name, equals, typed = current.partition('=')
    if equals:
        action = level.options.get(name)
        if action is None or action.nargs == 0:
            return []
        found = _values(action, Request(typed, given, home))
        return found if isinstance(found, str) else [
            (f'{name}={value}', text) for value, text in found]
    return [(option, _one_line(action.help)) for option, action in level.options.items()
            if option.startswith(current)
            and (action.dest not in given or action in level.repeatable)]


def _values(action, request):
    """Return the values of ``action`` that start with ``request.typed``, or a file marker."""

    found = getattr(action, 'completer', None)
    if found is None:
        if action.metavar == 'DIR':
            found = FOLDERS
        elif action.type is Path:
            found = FILES
        else:
            found = [(str(choice), '') for choice in action.choices or ()]
    elif callable(found):
        found = found(request)
    if isinstance(found, str):
        return found
    return [(value, _one_line(text)) for value, text in found if value.startswith(request.typed)]


def _one_line(text) -> str:
    return ' '.join((text or '').split())
