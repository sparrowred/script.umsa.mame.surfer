"""Slow calls behind a cancellable progress dialog.

No workflow module and no context: it gets ``services``, never the window.
"""

import xbmc
import xbmcgui
from umsa_core.background_call import run_in_background

from .strings import tr


def call_with_progress(services, title_id, message_id, func):
    """Run ``func()`` in a worker thread behind a cancellable ``DialogProgress``.

    Returns the result of ``func``. ``CallCancelled`` (cancel button),
    ``ShutdownRequested`` (Kodi shutdown) and the exception of ``func`` pass
    through; the dialog is closed on every path.
    """

    dialog = xbmcgui.DialogProgress()
    dialog.create(tr(title_id), tr(message_id))
    try:
        return run_in_background(
            func, wait=services.abort_wait, is_cancelled=dialog.iscanceled)
    finally:
        try:
            dialog.close()
        except Exception as error:  # noqa: BLE001 - a dialog that cannot close is only logged
            xbmc.log(f"UMSA gui: progress dialog could not be closed: {error}", xbmc.LOGWARNING)
