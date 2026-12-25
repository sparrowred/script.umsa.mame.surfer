"""Ctrl+C as a flag for the loops of Core."""

import signal
import threading

from umsa_core.abort import ShutdownRequested

# also the end by ``kill`` or a closed terminal; Windows has no SIGHUP
END_SIGNALS = tuple(getattr(signal, name) for name in ('SIGINT', 'SIGTERM', 'SIGHUP')
                    if hasattr(signal, name))


class Interrupt:
    """Signals as a flag: ``wait`` reports it to Core, ``check`` raises it between files."""

    def __init__(self, signals=(signal.SIGINT,)) -> None:
        self._event = threading.Event()
        for number in signals:
            signal.signal(number, lambda *_: self._event.set())

    def wait(self, milliseconds: int) -> bool:
        """Wait and return ``True`` once Ctrl+C was pressed."""
        return self._event.wait(milliseconds / 1000.0)

    def pressed(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        """Raise :class:`ShutdownRequested` after Ctrl+C."""
        if self._event.is_set():
            raise ShutdownRequested('interrupted')
