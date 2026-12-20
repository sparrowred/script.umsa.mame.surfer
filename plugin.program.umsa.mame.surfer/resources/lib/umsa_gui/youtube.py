"""YouTube search for the frontend.

The YouTube plugin is asked through JSON-RPC (``Files.GetDirectory`` on its
search URL), youtube.com is scraped through Core's ``youtube_scrape``; the
caller runs the two steps one after the other. Playing goes through the add-on
or, without it, the web browser.
"""

import json
import traceback
from urllib.parse import parse_qs, quote, urlparse

import xbmc
from umsa_core import browser, log, youtube_scrape

from . import optional_plugins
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


def _label(hit):
    """Return the list label of a scraped hit: its title, plus the length when known."""

    return f"{hit.title} ({hit.length})" if hit.length else hit.title


def web_search(query):
    """Return ``[(video_id, label), ...]`` scraped from youtube.com.

    Blocking network call for a worker thread.

    Raises:
        OSError: Network errors.
    """

    return [(hit.video_id, _label(hit)) for hit in youtube_scrape.search(query)]


def play_or_open(services, video_id):
    """Show a YouTube video: through the add-on in Kodi, else in the web browser.

    Runs in the GUI thread. The add-on wins when both are there.

    Returns:
        ``False`` when the browser could not be started or neither is
        available, else ``True``.
    """

    mode = optional_plugins.youtube_mode()
    if mode == optional_plugins.YOUTUBE_PLUGIN:
        services.player.play(optional_plugins.YOUTUBE_PLAY_URL.format(video_id), windowed=True)
        return True
    if mode == optional_plugins.YOUTUBE_BROWSER:
        return open_in_browser(video_id)
    return False


def open_in_browser(video_id):
    """Open the watch page of a YouTube video in the default browser of the desktop.

    Returns:
        ``False`` when the browser could not be started, else ``True``.
    """

    return browser.open_in_browser(optional_plugins.YOUTUBE_WATCH_URL.format(video_id))
