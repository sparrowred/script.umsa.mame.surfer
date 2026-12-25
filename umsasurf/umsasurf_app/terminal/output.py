"""Messages on stderr: single lines and one progress line."""

import sys

EXIT_USAGE = 2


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

    def show(self, text: str) -> None:
        if sys.stderr is not None and sys.stderr.isatty():
            print('\r' + text.ljust(self._width), end='', file=sys.stderr, flush=True)
            self._width = len(text)

    def end(self) -> None:
        """End the line, so that the next output starts on its own."""

        if self._width:
            say('')
            self._width = 0
