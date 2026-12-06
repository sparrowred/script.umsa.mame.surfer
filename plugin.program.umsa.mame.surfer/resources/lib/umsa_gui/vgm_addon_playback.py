"""VGM playback through Kodi's ``audiodecoder.gme``: the start of a track from the track list.

With the Core setting ``vgm_backend`` on the add-on, a VGM track plays through
the music session (``umsa_core.music``) instead of MAME; the set is a
``umsa_core.music.vgm_zip.VgmZipSet``.
"""

from __future__ import annotations

from dataclasses import dataclass

from umsa_core import ShutdownRequested, log
from umsa_core.background_call import CallCancelled
from umsa_core.music.vgm_zip import load_vgm_zip_set

from . import error_notify, media_list, progress_call, screensaver_vgm
from . import strings as S


@dataclass
class VgmAddonCtx:
    """Services, settings and state the VGM add-on workflow uses.

    Attributes:
        software: State block with the shown software (its set title).
        music: Context of the music info (``screensaver_vgm``).
    """

    services: object = None
    settings: object = None
    software: object = None
    music: object = None


def play_vgm_track_addon(ctx, set_name, track):
    """Play the 1-based ``track`` of the vgmplay set ``set_name`` through the session.

    A MAME VGM or a random music playback that plays refuses the start
    silently; a SID, SPC or VGM of the session is replaced, as for SID and
    SPC. The zip is read behind the progress dialog; a cancel and a Kodi
    shutdown stay silent, every other failure is reported with one
    notification.
    """

    services = ctx.services
    emulation = services.emulation
    music = services.random_music
    if ((emulation is not None and emulation.playvgm)
            or (music is not None and music.active)):
        log("UMSA gui: VGM start refused, music plays", level='debug')
        return
    gamename = ctx.software.actset['gamename']
    set_id = ctx.software.vgm_ids.get(set_name)
    max_seconds = ctx.settings.vgm_max_duration
    try:
        archive = media_list.vgm_archive(emulation, set_name)
        vgm = progress_call.call_with_progress(
            services, S.CHOOSE_MEDIA, S.LOADING,
            lambda: load_vgm_zip_set(
                set_id, set_name, gamename, archive, services.archive_cache, max_seconds))
        services.music_session.start(
            vgm, track, max_seconds,
            on_info=lambda text: screensaver_vgm.show_vgm_info(ctx.music, text),
            on_end=lambda: screensaver_vgm.hide_vgm_info(ctx.music))
    except CallCancelled:
        log('UMSA gui: VGM loading cancelled', level='debug')
    except ShutdownRequested:
        log('UMSA gui: VGM loading stopped by Kodi shutdown')
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: VGM {set_name} track {track} failed: {error}", level='error')
        error_notify.notify_error(services.dialog, S.VGM_FAILED, error=error)
