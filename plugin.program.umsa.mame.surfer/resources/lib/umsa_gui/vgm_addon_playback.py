"""VGM playback through Kodi's ``audiodecoder.gme``: the start of a track from the track list.

With the Core setting ``vgm_backend`` on the add-on, the music service plays a
VGM track through its music session instead of MAME (``music_client``).
"""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core.music.playlist import KIND_VGM

from . import music_client


@dataclass
class VgmAddonCtx:
    """State the VGM add-on workflow uses.

    Attributes:
        software: State block with the shown software (its set title).
    """

    software: object = None


def play_vgm_track_addon(ctx, set_name, track, album=False):
    """Ask the music service to play the 1-based ``track`` of the vgmplay set ``set_name``.

    The service reads the zip; only that track plays, with ``album`` all
    tracks from it on. The start replaces whatever music plays.
    """

    music_client.play_tunes(
        KIND_VGM, ctx.software.vgm_ids.get(set_name) or 0, track, name=set_name,
        gamename=ctx.software.actset['gamename'], album=album)
