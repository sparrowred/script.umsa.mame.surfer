"""Client side of the music service in Kodi: commands, published state, players, favourite."""

from __future__ import annotations

import os
from typing import Any, Callable

import xbmcaddon
import xbmcgui
import xbmcvfs
from umsa_core import log
from umsa_core.settings import VGM_BACKEND_ADDON
from umsa_core.window_properties import (
    MUSIC_ACTIVE_PROPERTY,
    MUSIC_COMMAND_METHOD,
    MUSIC_COMMAND_PLAY_PLAYLIST,
    MUSIC_KIND_PROPERTY,
    SHARED_WINDOW_ID,
    VGM_PLAYING_PROPERTY,
)

from umsa_kodi.addon import CORE_ADDON_ID, addon_enabled, execute_jsonrpc, notify_all, tr

SIDPLAY_ADDON_ID = "audiodecoder.sidplay"
GME_ADDON_ID = "audiodecoder.gme"
SNESAPU_ADDON_ID = "audiodecoder.snesapu"

MUSIC_PLAYER_SCRIPT = "music_player.py"
S_MUSIC_PLAYER_TITLE = 30421


def send_music_command(name: str, data: dict | None = None) -> bool:
    """Send the command ``name`` with the JSON object ``data`` to the music service.

    Sent through ``JSONRPC.NotifyAll`` (see :func:`umsa_kodi.addon.notify_all`),
    so commas, quotes and any unicode in ``data`` arrive unchanged; parsed back
    by ``umsa_core_kodi.parse_music_command``. There is no reply.
    """

    return notify_all(f"{MUSIC_COMMAND_METHOD}.{name}", dict(data or {}))


def play_playlist(kinds, jingles: bool = False, favorites: bool = False,
                  music_filter: dict | None = None) -> bool:
    """Ask the music service for the shuffled playlist of ``kinds``.

    ``music_filter`` (selections of the game list filter, category name ->
    active ids) limits the SIDs and SPC sets; ``None`` plays all.
    """

    data = {'kinds': list(kinds), 'jingles': bool(jingles), 'favorites': bool(favorites)}
    if music_filter is not None:
        data['filter'] = music_filter
    return send_music_command(MUSIC_COMMAND_PLAY_PLAYLIST, data)


def vgm_active() -> bool:
    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(VGM_PLAYING_PROPERTY) == "true"


def music_active() -> bool:
    """Return whether the music service publishes music (``UMSA.Music.Active``)."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(MUSIC_ACTIVE_PROPERTY) == "true"


def music_busy() -> bool:
    """Return whether the service still publishes music or a VGM."""

    return music_active() or vgm_active()


def music_kind() -> str:
    """Return the kind of the music that plays (``vgm``, ``sid``, ``spc``), ``''`` for none."""

    return xbmcgui.Window(SHARED_WINDOW_ID).getProperty(MUSIC_KIND_PROPERTY)


class KodiMusicPlayers:
    """The music players the service can use, checked at call time.

    ``settings()`` returns the current ``MusicSettings`` of the controller. A
    set command line player has priority over the decoder add-ons; GME plays
    the VGMs when it is chosen, or when neither a VGM player nor MAME is set.
    """

    def __init__(self, settings: Callable[[], Any]):
        self._settings = settings
        self._missing_gme_logged = False

    def sid_playable(self) -> bool:
        return bool(self._settings().sidplay_exe) or addon_enabled(SIDPLAY_ADDON_ID)

    def spc_playable(self) -> bool:
        return (bool(self._settings().spcplay_exe) or addon_enabled(SNESAPU_ADDON_ID)
                or addon_enabled(GME_ADDON_ID))

    def spc_direct_rsn(self) -> bool:
        return not self._settings().spcplay_exe and addon_enabled(SNESAPU_ADDON_ID)

    def vgm_addon(self) -> bool:
        """Return whether the GME add-on plays the VGMs instead of MAME.

        A chosen but missing add-on is logged once per instance and leaves
        MAME selected.
        """

        settings = self._settings()
        if settings.vgm_backend == VGM_BACKEND_ADDON:
            if addon_enabled(GME_ADDON_ID):
                return True
            if not self._missing_gme_logged:
                self._missing_gme_logged = True
                log(f"UMSA kodi: VGM backend is {GME_ADDON_ID}, but it is not installed: MAME plays",
                    level='info')
            return False
        if settings.vgmplay_exe or settings.mame_exe:
            return False
        return addon_enabled(GME_ADDON_ID)


def music_player_script_path() -> str:
    return os.path.join(xbmcvfs.translatePath(xbmcaddon.Addon(id=CORE_ADDON_ID).getAddonInfo("path")),
                        MUSIC_PLAYER_SCRIPT)


def _has_favourite(title: str, script: str) -> bool:
    """Return whether Kodi has a favourite named ``title`` that runs ``script``.

    Kodi reports the path of a script favourite as the parameter of its
    ``RunScript``, possibly with a ``script://`` prefix.
    """

    answer = execute_jsonrpc("Favourites.GetFavourites", {"properties": ["path"]})
    favourites = (answer.get("result") or {}).get("favourites") or []
    return any(entry.get("title") == title and str(entry.get("path") or "").endswith(script)
               for entry in favourites)


def add_music_player_favourite() -> bool:
    """Add the Kodi favourite "UMSA Music Player" that runs the Core script ``music_player.py``.

    Kodi turns a ``"script"`` favourite into ``RunScript("<path>")`` with the
    whole path as one quoted parameter, so a script argument would not
    survive; the script file needs none. ``Favourites.AddFavourite`` adds or
    *removes* (Kodi toggles a favourite that exists), so an existing
    favourite of that title and script is kept and counts as success::

        {"title": "UMSA Music Player", "type": "script",
         "path": "/storage/.kodi/addons/script.module.umsa.core/music_player.py"}

    Returns:
        Whether the favourite exists afterwards.
    """

    title = tr(S_MUSIC_PLAYER_TITLE)
    script = music_player_script_path()
    if _has_favourite(title, script):
        return True
    answer = execute_jsonrpc("Favourites.AddFavourite",
                             {"title": title, "type": "script", "path": script})
    if answer.get("result") == "OK":
        return True
    log(f"UMSA kodi: favourite not added: {answer.get('error')}", level='warning')
    return False
