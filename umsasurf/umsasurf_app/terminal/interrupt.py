"""Ctrl+C as a flag for the loops of Core."""

import signal
import threading

from umsa_core.abort import ShutdownRequested


class Interrupt:
    """SIGINT as a flag: ``wait`` reports it to Core, ``check`` raises it between files."""

    def __init__(self) -> None:
        self._event = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: self._event.set())

    def wait(self, milliseconds: int) -> bool:
        """Wait and return ``True`` once Ctrl+C was pressed."""
        return self._event.wait(milliseconds / 1000.0)

    def pressed(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        """Raise :class:`ShutdownRequested` after Ctrl+C."""
        if self._event.is_set():
            raise ShutdownRequested('interrupted')
