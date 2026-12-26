"""The question before something is deleted."""

import sys

from ..errors import UsageError
from .output import say


def add_yes_option(parser) -> None:
    parser.add_argument('--yes', action='store_true', help='do not ask')


def confirm(question: str, yes: bool) -> bool:
    """Return whether the user agrees to ``question``; ``yes`` is the option ``--yes``.

    Raises:
        UsageError: Nobody can answer, there is no terminal.
    """

    if yes:
        return True
    if not (sys.stdin and sys.stdin.isatty()):
        raise UsageError(f'{question} There is no terminal to ask in, --yes agrees')
    print(f'{question} [y/N] ', end='', file=sys.stderr, flush=True)
    try:
        agreed = input().strip().lower() in ('y', 'yes')
    except EOFError:
        say('')
        agreed = False
    if not agreed:
        say('nothing was changed')
    return agreed
