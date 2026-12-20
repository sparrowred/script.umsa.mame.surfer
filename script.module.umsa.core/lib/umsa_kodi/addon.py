"""Basics of the Core add-on in Kodi: its texts, JSON-RPC, NotifyAll and add-on checks."""

import json

import xbmc
import xbmcaddon
from umsa_core import log

CORE_ADDON_ID = "script.module.umsa.core"
# Sender of every NotifyAll of Core; the frontend accepts commands only from it.
VGM_SENDER = CORE_ADDON_ID


def tr(string_id: int, *args) -> str:
    """Return the Core text ``string_id`` with ``args`` filled in; a broken text stays unfilled."""

    text = xbmcaddon.Addon(id=CORE_ADDON_ID).getLocalizedString(string_id)
    try:
        return text.format(*args) if args else text
    except (IndexError, KeyError, ValueError):
        return text


def execute_jsonrpc(method: str, params: dict) -> dict:
    """Run one JSON-RPC request through Kodi; return the answer, ``{}`` when unreadable."""

    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    answer = xbmc.executeJSONRPC(json.dumps(request))
    try:
        result = json.loads(answer)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def notify_all(message: str, data: dict) -> bool:
    """Announce ``message`` with the JSON object ``data`` to every add-on; return whether Kodi took it.

    The builtin ``NotifyAll(sender,message,data)`` splits its arguments at
    every comma outside double quotes, so a JSON object would need Kodi's
    quoting rules. ``JSONRPC.NotifyAll`` carries ``data`` as JSON as it is
    (Kodi 21 schema: ``sender`` string, ``message`` string, ``data`` any).
    Python monitors receive it as ``onNotification(sender, "Other.<message>",
    <data as JSON>)``.
    """

    answer = execute_jsonrpc(
        "JSONRPC.NotifyAll", {"sender": VGM_SENDER, "message": message, "data": data})
    if answer.get("result") == "OK":
        return True
    log(f"UMSA kodi: NotifyAll {message} failed: {answer.get('error')}", level='warning')
    return False


def addon_enabled(addon_id: str) -> bool:
    """Return whether the add-on is installed and enabled; checked at call time."""

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({addon_id}) + System.AddonIsEnabled({addon_id})"))
