"""Which music formats can play now: the one rule of the playlist, the menu and the dialog."""

from __future__ import annotations

from typing import Protocol

from umsa_core.music.db import random_sid_batch
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM


class MusicPlayers(Protocol):
    """What the formats ask of the players (``KodiMusicPlayers`` in the adapter)."""

    def vgm_addon(self) -> bool:
        """Return whether the GME add-on plays VGMs."""

    def sid_playable(self) -> bool:
        """Return whether a SID player exists."""

    def spc_playable(self) -> bool:
        """Return whether an SPC player exists."""


def _vgm_playable(settings, players):
    """Return whether MAME, a VGM player or the GME add-on can play VGMs."""

    return bool(settings.mame_exe or settings.vgmplay_exe or players.vgm_addon())


def any_kind_playable(settings, players):
    """Return whether a player for any format exists, without a database query."""

    return bool(_vgm_playable(settings, players)
                or players.sid_playable() or players.spc_playable())


def available_kinds(settings, players):
    """Return the playable music formats in VGM, SID, SPC order.

    A SID needs a player and one SID row in the database.
    """

    kinds = []
    if _vgm_playable(settings, players):
        kinds.append(KIND_VGM)
    if players.sid_playable() and random_sid_batch(settings.settings_folder, limit=1):
        kinds.append(KIND_SID)
    if players.spc_playable():
        kinds.append(KIND_SPC)
    return tuple(kinds)
