"""YouTube search for the frontend.

The YouTube plugin is asked first through JSON-RPC (``Files.GetDirectory`` on
its search URL); when that gives no video, Core scrapes youtube.com. Neither
path raises out of :func:`search`.
"""

import json
import traceback
from urllib.parse import parse_qs, quote, urlparse

import xbmc
from umsa_core import log
from umsa_core.support import youtube_search

from .optional_plugins import YOUTUBE_ADDON_ID


def _parse_directory(json_text):
    """Return ``[(video_id, title), ...]`` from a ``Files.GetDirectory`` reply.

    Folders and entries without a ``video_id`` in their URL are skipped;
    invalid JSON, an error reply or a missing result give ``[]``.
    """

    try:
        reply = json.loads(json_text)
        files = reply["result"]["files"]
    except (TypeError, ValueError, KeyError):
        return []
    hits = []
    for entry in files if isinstance(files, list) else []:
        if not isinstance(entry, dict) or entry.get("filetype") == "directory":
            continue
        url = str(entry.get("file") or "")
        if not url.startswith(f"plugin://{YOUTUBE_ADDON_ID}/play"):
            continue
        video_ids = parse_qs(urlparse(url).query).get("video_id")
        if not video_ids:
            continue
        hits.append((video_ids[0], entry.get("label") or entry.get("title") or video_ids[0]))
    return hits


def plugin_search(query):
    """Return ``[(video_id, title), ...]`` found through the YouTube plugin.

    Any failure is logged and gives ``[]``. The plugin needs the user's own
    API keys for searching.
    """

    url = (f"plugin://{YOUTUBE_ADDON_ID}/kodion/search/query/"
           f"?q={quote(query)}&type=video&incognito=true")
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "Files.GetDirectory",
        "params": {"directory": url, "media": "video", "properties": ["title"]},
    }
    try:
        return _parse_directory(xbmc.executeJSONRPC(json.dumps(request)))
    except Exception as error:  # noqa: BLE001 - the scraping fallback follows
        log(f"UMSA gui: youtube plugin search failed: {error}\n{traceback.format_exc()}",
            level="warning")
        return []


def search(gamename, machine):
    """Return ``[(video_id, title), ...]`` for a game on a machine.

    Plugin first, scraping only when the plugin finds nothing. Never raises.
    """

    hits = plugin_search(f"{gamename} {machine}")
    if hits:
        return hits
    try:
        return youtube_search(gamename, machine)
    except Exception as error:  # noqa: BLE001 - reported as "nothing found"
        log(f"UMSA gui: youtube scraping failed: {error}\n{traceback.format_exc()}",
            level="error")
        return []
