"""YouTube web search without an API key: the result page is parsed as JSON.

The page of ``youtube.com/results`` carries its data as ``ytInitialData``. The
parser degrades to "nothing found" when that data is missing or its layout is
not understood.
"""

from __future__ import annotations

import http.client
import json
import re
from dataclasses import dataclass
from urllib.parse import urlencode

from .http_fetch import open_url
from .logging import log

SEARCH_URL = "https://www.youtube.com/results"

# Anonymous requests from the EU get a consent page without these cookies.
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept-Language": "en",
    "Cookie": "CONSENT=YES+1; SOCS=CAI",
}

_DATA_MARKERS = ('var ytInitialData = ', 'window["ytInitialData"] = ')
_CONSENT_MARKERS = ("consent.youtube.com", 'action="https://consent')
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_LENGTH = re.compile(r"\d{1,2}(:\d{2}){1,2}")
_LIVE_BADGE = "BADGE_STYLE_TYPE_LIVE_NOW"
_VIDEO_LOCKUP = "LOCKUP_CONTENT_TYPE_VIDEO"

# Renderers of other content or of ads; their subtrees are not searched.
_SKIPPED = frozenset({
    "reelItemRenderer", "shortsLockupViewModel", "playlistRenderer",
    "radioRenderer", "promotedVideoRenderer", "adSlotRenderer",
})


@dataclass(frozen=True)
class YoutubeHit:
    """One video of a result page; ``length`` is ``"12:34"`` or empty when unknown."""

    video_id: str
    title: str
    length: str = ''
    channel: str = ''


def search(query: str, limit: int = 20, timeout: float = 30) -> list[YoutubeHit]:
    """Return the videos YouTube finds for ``query`` (at most ``limit``).

    Raises:
        OSError: The request failed (network, HTTP status, timeout, a page
            cut off while it was read).
    """

    url = f"{SEARCH_URL}?{urlencode({'search_query': query, 'hl': 'en', 'gl': 'US'})}"
    with open_url(url, timeout=timeout, headers=_HEADERS) as response:
        try:
            body = response.read()
        except http.client.HTTPException as error:
            # IncompleteRead: the connection ended inside the page.
            raise OSError(f"YouTube search page: {type(error).__name__}: {error}") from error
    page = body.decode('utf-8', errors='replace')
    return parse_results(page, limit)


def parse_results(html: str, limit: int = 20) -> list[YoutubeHit]:
    """Return the videos of a result page in page order, without duplicates.

    Shorts, live streams, playlists and ads are left out. A consent page or a
    page whose layout is not understood gives ``[]`` and one warning; this
    function never raises.

    The data parsed is the ``ytInitialData`` object::

        contents.twoColumnSearchResultsRenderer.primaryContents
          .sectionListRenderer.contents[].itemSectionRenderer.contents[]
          .videoRenderer {videoId, title.runs[].text, lengthText.simpleText,
                          ownerText.runs[0].text, badges[], navigationEndpoint}
    """

    try:
        data = _initial_data(html)
        if data is None:
            _log_missing_data(html)
            return []
        return _collect_videos(data, limit)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        log("UMSA youtube: result page layout not understood", level="warning")
        return []


def parse_stored(text: str | None) -> list[tuple[str, str]]:
    """Return the ``(video id, label)`` pairs of a stored list ``[["<id>", "<label>"], ...]``.

    Text that is no such list gives ``[]`` and an entry that is no pair of
    strings is left out, both with one warning.
    """

    if not text:
        return []
    try:
        rows = json.loads(text)
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        log("UMSA youtube: stored list is unreadable", level="warning")
        return []
    hits = [(row[0], row[1]) for row in rows
            if isinstance(row, list) and len(row) == 2 and all(isinstance(part, str) for part in row)]
    if len(hits) < len(rows):
        log(f"UMSA youtube: stored list has {len(rows) - len(hits)} unreadable entries",
            level="warning")
    return hits


def _log_missing_data(html: str) -> None:
    """Log why a page without ``ytInitialData`` gave no result."""

    if any(marker in html for marker in _CONSENT_MARKERS):
        log("UMSA youtube: consent page, no results", level="warning")
    else:
        log("UMSA youtube: result page layout not understood", level="warning")


def _initial_data(html: str):
    """Return the decoded ``ytInitialData`` object, ``None`` when the page has none.

    ``raw_decode`` stops at the end of the object, so ``;</script>`` inside a
    string cannot cut it short.
    """

    for marker in _DATA_MARKERS:
        start = html.find(marker)
        if start >= 0:
            data, _end = json.JSONDecoder().raw_decode(html, start + len(marker))
            if not isinstance(data, dict):
                raise ValueError("ytInitialData is not an object")
            return data
    return None


def _collect_videos(data, limit: int) -> list[YoutubeHit]:
    """Walk the tree in page order and return up to ``limit`` distinct videos."""

    hits: list[YoutubeHit] = []
    seen: set = set()
    stack = [data]
    while stack and len(hits) < limit:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        children = []
        for key, value in node.items():
            hit = None
            if key == "videoRenderer":
                hit = _video_renderer_hit(value)
            elif key == "lockupViewModel":
                hit = _lockup_hit(value)
            elif key not in _SKIPPED:
                children.append(value)
                continue
            if hit is not None and hit.video_id not in seen:
                seen.add(hit.video_id)
                hits.append(hit)
                if len(hits) >= limit:
                    break
        stack.extend(reversed(children))
    return hits


def _text(node) -> str:
    """Return the text of a ``{simpleText}`` or ``{runs: [{text}]}`` node."""

    if not isinstance(node, dict):
        return ''
    if "simpleText" in node:
        return str(node["simpleText"]).strip()
    runs = node.get("runs")
    if isinstance(runs, list):
        return "".join(str(run.get("text", "")) for run in runs if isinstance(run, dict)).strip()
    return ''


def _is_short(renderer: dict) -> bool:
    """Whether the renderer opens the shorts player instead of a video page."""

    endpoint = renderer.get("navigationEndpoint")
    if not isinstance(endpoint, dict):
        return False
    url = str(endpoint.get("commandMetadata", {}).get("webCommandMetadata", {}).get("url", ""))
    return "reelWatchEndpoint" in endpoint or "/shorts/" in url


def _video_renderer_hit(renderer) -> YoutubeHit | None:
    """Return the hit of a ``videoRenderer``, ``None`` for shorts, live streams and untitled ones."""

    if not isinstance(renderer, dict) or _is_short(renderer):
        return None
    video_id = renderer.get("videoId")
    if not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id):
        return None
    badges = renderer.get("badges")
    for badge in badges if isinstance(badges, list) else []:
        style = badge.get("metadataBadgeRenderer", {}).get("style") if isinstance(badge, dict) else None
        if style == _LIVE_BADGE:
            return None
    length = _text(renderer.get("lengthText"))
    title = _text(renderer.get("title"))
    if not length or not title:
        return None
    return YoutubeHit(video_id, title, length, _text(renderer.get("ownerText")))


def _lockup_hit(lockup) -> YoutubeHit | None:
    """Return the hit of a video ``lockupViewModel`` (newer layout), else ``None``."""

    if not isinstance(lockup, dict) or lockup.get("contentType") != _VIDEO_LOCKUP:
        return None
    video_id = lockup.get("contentId")
    if not isinstance(video_id, str) or not _VIDEO_ID.fullmatch(video_id):
        return None
    metadata = lockup.get("metadata", {}).get("lockupMetadataViewModel", {})
    title = str(metadata.get("title", {}).get("content", "")).strip()
    length = _lockup_length(lockup)
    if not title or not length:
        return None
    return YoutubeHit(video_id, title, length, _lockup_channel(metadata))


def _lockup_length(lockup: dict) -> str:
    """Return the ``12:34`` badge of a lockup thumbnail; ``''`` for live streams."""

    overlays = lockup.get("contentImage", {}).get("thumbnailViewModel", {}).get("overlays", [])
    for overlay in overlays:
        badges = overlay.get("thumbnailOverlayBadgeViewModel", {}).get("thumbnailBadges", [])
        for badge in badges:
            text = str(badge.get("thumbnailBadgeViewModel", {}).get("text", "")).strip()
            if _LENGTH.fullmatch(text):
                return text
    return ''


def _lockup_channel(metadata: dict) -> str:
    """Return the first metadata part of a lockup (the channel name), or ``''``."""

    rows = metadata.get("metadata", {}).get("contentMetadataViewModel", {}).get("metadataRows", [])
    for row in rows:
        for part in row.get("metadataParts", []):
            text = str(part.get("text", {}).get("content", "")).strip()
            if text:
                return text
    return ''
