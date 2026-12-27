"""What the UI does in the normal terminal while its pages are closed: scans and another game database."""

from __future__ import annotations

import signal

from ..commands.scan import run_and_tell
from ..commands.update import load_database
from ..library.scans import SCANS
from ..terminal.interrupt import Interrupt
from ..terminal.output import say

DATABASE = 'database'
WORK = {DATABASE: 'Game database', **SCANS}


def do_work(host, kinds, ended) -> tuple[int, str]:
    """Do the :data:`WORK` ``kinds`` one after the other; everything is told in the terminal.

    Nothing of the program may have a database open. Ctrl+C ends the running
    work and drops the others.

    Args:
        ended: Tells whether a signal wants the end of the program.

    Returns:
        ``(exit code, what the pages say about it)``; the code is ``1`` after a failure.
    """

    code, told = 0, []
    for kind in kinds:
        say(f'== {WORK[kind]} ==')
        if kind == DATABASE:
            # the loop of the UI only takes a flag, a download has to be interrupted
            signal.signal(signal.SIGINT, signal.default_int_handler)
            result, text = load_database(host)
            cancelled = text == 'cancelled'
        else:
            interrupt = Interrupt()

            def is_cancelled(pressed=interrupt.pressed) -> bool:
                return pressed() or ended()

            result, text = run_and_tell(host, kind, is_cancelled)
            cancelled = is_cancelled()
            if cancelled:
                # the machine index stops for itself, the scan of the support files is done then
                text = 'cancelled'
        told.append(f'{WORK[kind]}: {text}')
        if cancelled:
            break
        code = max(code, result)
    return 0 if ended() else code, '; '.join(told)
