"""Sound of the screensaver videos: mute and relative volume.

Kodi's Python API cannot change a single player, so the global state is used
(JSON-RPC ``Application.SetMute`` / ``SetVolume``). :class:`VideoMute` mutes
only a Kodi that was not muted and unmutes only what the screensaver muted
itself; :class:`VideoVolume` lowers the volume relative to the current one
and restores it only when the user did not change it meanwhile. The JSON-RPC
call and the log function are passed in, no Kodi import.

Kodi keeps mute and volume in ``guisettings.xml``: a Kodi that crashes during
a muted or quiet video starts that way again.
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


def get_volume(execute):
    """Return the Kodi volume (0-100), ``None`` when it is unknown."""

    result = _call(execute, "Application.GetProperties", {"properties": ["volume"]})
    if not isinstance(result, dict) or not isinstance(result.get("volume"), (int, float)):
        return None
    return int(result["volume"])


def set_volume(execute, volume):
    """Set the Kodi volume; return ``True`` when Kodi confirmed it."""

    result = _call(execute, "Application.SetVolume", {"volume": int(volume)})
    return isinstance(result, (int, float)) and int(result) == int(volume)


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


class VideoVolume:
    """Lower the Kodi volume for the screensaver videos and restore it."""

    def __init__(self, execute, log):
        self._execute = execute
        self._log = log
        self._original = None
        self._applied = None

    @property
    def active(self):
        return self._applied is not None

    def apply(self, percent):
        """Set the volume to ``percent`` of the current one (below 100 only).

        Repeated calls are safe: the volume is lowered once per session.
        """

        if self._applied is not None or percent >= 100:
            return
        current = get_volume(self._execute)
        if current is None:
            self._log("UMSA SSaver: volume unknown, videos keep their volume", "warning")
            return
        target = round(current * max(0, percent) / 100)
        if target == current:
            return
        if set_volume(self._execute, target):
            self._original = current
            self._applied = target
            self._log(f"UMSA SSaver: video volume {current} -> {target}", "info")
        else:
            self._log("UMSA SSaver: could not set the volume, videos keep their volume", "warning")

    def restore(self):
        """Restore the volume unless the user changed it; repeated calls are safe."""

        if self._applied is None:
            return
        original, applied = self._original, self._applied
        self._original = None
        self._applied = None
        current = get_volume(self._execute)
        if current != applied:
            self._log("UMSA SSaver: volume changed meanwhile, left alone", "debug")
            return
        if set_volume(self._execute, original):
            self._log("UMSA SSaver: restored the Kodi volume", "info")
        else:
            self._log("UMSA SSaver: could not restore the Kodi volume", "error")
