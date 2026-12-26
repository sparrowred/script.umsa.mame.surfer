"""Progress and questions of a game start in the terminal."""

from __future__ import annotations

import signal
import sys
import time

from umsa_core.launch import workflow
from umsa_core.launch.rom_cache import CacheCopyCancelled

from .output import ProgressLine, say

_STEPS = {
    workflow.STEP_SEARCH_SCRIPT: 'searching the start script of eXoDOS',
}


class TerminalUi(workflow.LaunchUi):
    """Progress and questions of a launch in the terminal; Ctrl+C is the cancel button.

    Without a terminal nothing is asked, the first entry is taken.
    """

    def __init__(self, interrupt) -> None:
        self.progress = self
        # a ``rom_files.Downloads`` to offer missing archives
        self.downloads = None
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

    def choose_disc(self, names):
        return self._ask('Disc to start', names)

    def choose_file(self, names):
        return self._ask('File to start', names)

    def choose_savestate(self, states):
        return self._ask('Save state', ['start without a save state'] + [
            f'{state.slot}  {time.strftime("%Y-%m-%d %H:%M", time.localtime(state.mtime))}'
            for state in states])

    def choose_system(self, systems) -> str:
        """Choose the Batocera system folder a set gets in the ROM cache.

        Raises:
            CacheCopyCancelled: The question was cancelled.
        """

        index = self._ask('Folder of the ROM cache', systems)
        if index is None:
            raise CacheCopyCancelled('selection of the ROM cache folder cancelled')
        return systems[index]

    def offer_download(self, machine, set_found):
        plan = self.downloads.plan(machine) if self.downloads is not None else []
        if not plan:
            return False
        index = self._ask(f"Missing: {', '.join(entry.name for entry in plan)}",
                          ['download', 'start without a download'])
        # q ends the start, a failed download does not
        return index is None or (index == 0 and self.downloads.run(plan))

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
