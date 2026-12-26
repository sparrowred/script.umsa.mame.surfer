"""Progress and questions of a game start in the terminal."""

from __future__ import annotations

import signal
import sys

from umsa_core.abort import ShutdownRequested
from umsa_core.launch import workflow

from ..library.launch import AskingUi
from .output import ProgressLine, say

_STEPS = {
    workflow.STEP_SEARCH_SCRIPT: 'searching the start script of eXoDOS',
}


class TerminalUi(AskingUi):
    """Progress and questions of a launch in the terminal; Ctrl+C is the cancel button.

    Without a terminal nothing is asked, the first entry is taken.
    """

    def __init__(self, interrupt) -> None:
        self.progress = self
        self._interrupt = interrupt
        self._line = ProgressLine()

    def update(self, percent, text) -> None:
        """Show ``text`` in the progress line."""
        self._line.show(text)

    def iscanceled(self) -> bool:
        """Return whether Ctrl+C was pressed."""
        return self._interrupt.pressed()

    def end_progress(self) -> None:
        """End the progress line, so that the next output starts on its own."""
        self._line.end()

    def step(self, name):
        self.end_progress()
        say(_STEPS.get(name, name))

    def load(self, plan):
        """Load the archives of ``plan`` and tell every one.

        Raises:
            KeyboardInterrupt: Ctrl+C was pressed; what is complete stays.
        """

        try:
            return super().load(plan)
        except ShutdownRequested as error:
            raise KeyboardInterrupt from error
        finally:
            self.end_progress()

    def wait_download(self, milliseconds):
        return self._interrupt.wait(milliseconds)

    def loading(self, number, count, name, done, total):
        self._line.show(f'loading {number} of {count}: {name}')

    def loaded(self, name, arrived):
        self.end_progress()
        say(f"{'loaded' if arrived else 'not loaded'}: {name}")

    def before_run(self):
        self.end_progress()
        # Ctrl+C during a step that does not look for it
        if self._interrupt.pressed():
            raise KeyboardInterrupt

    def _ask(self, title, entries) -> int | None:
        """Return the index of the chosen entry, ``None`` when the user cancelled."""

        self.end_progress()
        if not (sys.stdin and sys.stdin.isatty()):
            say(f'{title}: {entries[0]} (no terminal to ask in)')
            return 0
        say(f'{title}:')
        for number, entry in enumerate(entries, 1):
            say(f'{number:4}  {entry}')
        while True:
            answer = self._read_answer(f'1-{len(entries)}, Enter = 1, q = cancel: ')
            if answer is None or answer.lower() == 'q':
                return None
            if not answer:
                return 0
            if answer.isdecimal() and 1 <= int(answer) <= len(entries):
                return int(answer) - 1

    def _read_answer(self, prompt) -> str | None:
        """Return the line typed, ``None`` after Ctrl+C or at the end of the input."""

        print(prompt, end='', file=sys.stderr, flush=True)
        # a handler that only sets a flag does not end input()
        handler = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            return None if self._interrupt.pressed() else input().strip()
        except (EOFError, KeyboardInterrupt):
            say('')
            return None
        finally:
            signal.signal(signal.SIGINT, handler)
