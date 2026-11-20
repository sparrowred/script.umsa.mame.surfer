"""Silent start of the screensaver videos (``ssaver_video_mute``).

Kodi's Python API cannot mute a single player, so the global mute is used
(JSON-RPC ``Application.SetMute``): only a Kodi that was not muted is muted,
and only what the screensaver muted itself is unmuted. The JSON-RPC call
and the log function are passed in, no Kodi import.

Kodi keeps the mute state in ``guisettings.xml``: a Kodi that crashes during
a muted video starts muted again.
"""

import json


def _call(execute, method, params):
    """Run one JSON-RPC request; return its ``result``, ``None`` on failure."""

    request = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    try:
        response = json.loads(execute(request))
    except (TypeError, ValueError, RuntimeError):
        return None
    if not isinstance(response, dict) or "result" not in response:
        return None
    return response["result"]


def is_muted(execute):
    """Return whether Kodi is muted, ``None`` when the state is unknown."""

    result = _call(execute, "Application.GetProperties", {"properties": ["muted"]})
    if not isinstance(result, dict) or "muted" not in result:
        return None
    return bool(result["muted"])


def set_muted(execute, muted):
    """Set the Kodi mute; return ``True`` when Kodi confirmed the new state."""

    result = _call(execute, "Application.SetMute", {"mute": bool(muted)})
    return result is not None and bool(result) == bool(muted)


class VideoMute:
    """Mute Kodi for the screensaver videos and restore the previous state."""

    def __init__(self, execute, log):
        self._execute = execute
        self._log = log
        self._muted_by_saver = False

    @property
    def active(self):
        return self._muted_by_saver

    def mute(self):
        """Mute Kodi unless it is muted already; repeated calls are safe."""

        if self._muted_by_saver:
            return
        state = is_muted(self._execute)
        if state is None:
            self._log("UMSA SSaver: mute state unknown, videos keep their sound", "warning")
            return
        if state:
            # Muted by the user: leave it alone, also when the videos end.
            self._log("UMSA SSaver: Kodi is muted already", "debug")
            return
        if set_muted(self._execute, True):
            self._muted_by_saver = True
            self._log("UMSA SSaver: muted Kodi for the screensaver videos", "info")
        else:
            self._log("UMSA SSaver: could not mute Kodi, videos keep their sound", "warning")

    def restore(self):
        """Unmute Kodi when the screensaver muted it; repeated calls are safe."""

        if not self._muted_by_saver:
            return
        self._muted_by_saver = False
        if set_muted(self._execute, False):
            self._log("UMSA SSaver: restored the Kodi sound", "info")
        else:
            self._log("UMSA SSaver: could not unmute Kodi after the videos", "error")
