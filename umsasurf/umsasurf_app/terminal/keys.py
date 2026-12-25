"""Single keys of the terminal, without Enter."""

from __future__ import annotations

import os
import re
import sys
import time

if os.name == 'nt':
    import msvcrt
else:
    import select
    import signal
    import termios
    import tty

# msvcrt has no wait with a timeout
WINDOWS_POLL_SECONDS = 0.05
# what an arrow or a function key sends
_SEQUENCE = re.compile(r'\x1b(?:[\[O][0-9;]*.?)?')


class Keys:
    """The keys pressed during a ``with`` block; the terminal is as before after it.

    Ctrl+C stays a signal. Without a terminal there are no keys and ``active``
    is ``False``; in the background of a shell the terminal is left alone.
    """

    def __init__(self) -> None:
        self.active = bool(sys.stdin and sys.stdin.isatty())
        self._terminal = -1
        # the modes to restore, None while the terminal is not changed
        self._before = None
        self._old_suspend = None

    def __enter__(self) -> Keys:
        if os.name != 'nt' and self.active:
            self._terminal = sys.stdin.fileno()
            self._old_suspend = signal.signal(signal.SIGTSTP, self._suspend)
        return self

    def __exit__(self, *_error) -> None:
        if self._old_suspend is not None:
            signal.signal(signal.SIGTSTP, self._old_suspend)
        self._restore()

    def read(self, timeout: float) -> str:
        """Wait at most ``timeout`` seconds and return the keys pressed, ``''`` without one.

        Keys that send several characters (arrows, function keys) are left out.
        """

        if self.active and os.name == 'nt':
            return self._read_windows(timeout)
        if not self.active or not self._take():
            time.sleep(timeout)
            return ''
        if not select.select([self._terminal], [], [], timeout)[0]:
            return ''
        try:
            data = os.read(self._terminal, 64)
        except OSError:
            data = b''
        if not data:
            # the terminal is gone and would be ready for ever
            self.active = False
        return _SEQUENCE.sub('', data.decode('utf-8', 'ignore'))

    def _read_windows(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while not msvcrt.kbhit():
            if time.monotonic() >= deadline:
                return ''
            time.sleep(WINDOWS_POLL_SECONDS)
        key = msvcrt.getwch()
        if key in ('\x00', '\xe0'):
            msvcrt.getwch()
            return ''
        return key

    def _take(self) -> bool:
        """Switch the terminal to single keys; ``False`` in the background, where that would stop us."""

        try:
            if os.tcgetpgrp(self._terminal) != os.getpgrp():
                return False
            if self._before is None:
                before = termios.tcgetattr(self._terminal)
                tty.setcbreak(self._terminal)
                self._before = before
        except (OSError, termios.error):
            self.active = False
        return self.active

    def _restore(self) -> None:
        before, self._before = self._before, None
        if before is None:
            return
        try:
            termios.tcsetattr(self._terminal, termios.TCSADRAIN, before)
        except (OSError, termios.error):
            # the terminal is gone
            self.active = False

    def _suspend(self, *_signal) -> None:
        """Ctrl+Z: give the terminal back and stop; the next :meth:`read` takes it again."""

        self._restore()
        os.kill(os.getpid(), signal.SIGSTOP)
