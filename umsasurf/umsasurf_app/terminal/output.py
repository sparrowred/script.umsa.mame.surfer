"""Messages on stderr: single lines and one progress line."""

import os
import sys

EXIT_USAGE = 2


class UsageError(Exception):
    """Raised when the arguments or the profile do not allow the command; nothing was done."""


def say(text: str) -> None:
    print(text, file=sys.stderr)


def usage_error(text: str) -> int:
    """Print why the command cannot run and return its exit code."""

    say(f'umsasurf: {text}')
    return EXIT_USAGE


class ProgressLine:
    """One line that is written again and again; without a terminal nothing is shown."""

    def __init__(self) -> None:
        self._width = 0

    @property
    def active(self) -> bool:
        return sys.stderr is not None and sys.stderr.isatty()

    def show(self, text: str) -> None:
        """Replace the line by ``text``, cut to the width of the terminal."""

        if not self.active:
            return
        columns = _columns()
        text = text[:columns]
        print('\r' + text.ljust(min(self._width, columns)), end='', file=sys.stderr, flush=True)
        self._width = len(text)

    def end(self) -> None:
        """End the line, so that the next output starts on its own."""

        if self._width:
            say('')
            self._width = 0


def _columns() -> int:
    """Return how long a line may be: a line that wraps could not be written again."""

    try:
        columns = os.get_terminal_size(sys.stderr.fileno()).columns
    except (OSError, ValueError):
        columns = 0
    # some terminals tell no size
    return (columns or 80) - 1
