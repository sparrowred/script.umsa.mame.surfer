"""VGM playback through Kodi's ``audiodecoder.gme``: the set of tracks and the start.

With the Core setting ``vgm_backend`` on the add-on, a VGM track plays through
the generic session of ``music_session`` instead of MAME. It has no leveling,
silence detection or fade-out; a track plays for its header length, capped by
``vgm_max_duration``. :class:`VgmZipSet` is the tune collection of the session.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from zipfile import ZipFile

from umsa_core import ShutdownRequested, calculate_playback_plan, log, parse_vgm_header
from umsa_core.background_call import CallCancelled
from umsa_core.music_lists import VGMPLAY_LIST
from umsa_core.vgm_header import format_vgm_title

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


@dataclass(frozen=True)
class VgmZipSet:
    """The tracks of one vgmplay set with what Kodi opens for each.

    Implements the tune collection protocol of ``music_session``.

    Attributes:
        archive: The zip of the set.
        members: Zip members in zip order; the position is the track number.
        seconds: Play seconds per track from its header (capped), ``0`` when
            the header cannot be used.
        urls: Local cache paths of the extracted tracks Kodi opens; ``''`` for
            a track that was not extracted (a set loaded for one member).
    """

    set_id: int
    set_name: str
    gamename: str
    archive: str
    members: tuple
    seconds: tuple
    urls: tuple

    kind = 'vgm'

    @property
    def songs(self):
        """Return the number of tracks."""

        return len(self.members)

    @property
    def artist(self):
        """Return an empty artist: a VGM set has none."""

        return ''

    @property
    def log_name(self):
        """Return the set name used in log lines."""

        return self.set_name

    def length_of(self, tune):
        """Return the play length of the 1-based ``tune`` in seconds, ``0`` when unknown."""

        return self.seconds[tune - 1] if 0 < tune <= len(self.seconds) else 0

    def title_of(self, tune):
        """Return the music info title of the 1-based ``tune``."""

        return format_vgm_title(self.members[tune - 1], self.gamename)

    def label_of(self, tune):
        """Return the playlist label of the 1-based ``tune``: the member name without extension."""

        return os.path.splitext(self.members[tune - 1])[0]

    def kodi_url(self, tune):
        """Return what Kodi's player opens for the 1-based ``tune``.

        Raises:
            LookupError: The track was not extracted.
        """

        url = self.urls[tune - 1]
        if not url:
            raise LookupError(f"{self.set_name} track {tune} was not extracted")
        return url

    def process_file(self, tune):
        """Refuse to name a file for a command line player: MAME is the one for VGM.

        Raises:
            NotImplementedError: Always.
        """

        raise NotImplementedError("VGM has no process backend")

    def tune_of_url(self, url):
        """Return the tune of a playing ``url``, ``None`` for a file of another set.

        A decoder with track support may report a track path below the file;
        that counts as the file.
        """

        for tune, track_url in enumerate(self.urls, start=1):
            if track_url and (url == track_url or url.startswith(track_url + '/')):
                return tune
        return None


def vgm_url(archive, member, cache):
    """Return what Kodi opens for ``member`` of the zip ``archive``.

    The member is extracted into the media cache and published through Kodi's
    VFS; extracting waits, so call this from a worker thread.

    Raises:
        OSError, KeyError, zipfile.BadZipFile: The member cannot be extracted.
    """

    return cache.extract(archive, member)


def _play_seconds(archive, member, max_seconds):
    """Return the play seconds of a track from its header, ``0`` when the header is unusable."""

    plan = calculate_playback_plan(
        parse_vgm_header(archive, member, logger=log), max_seconds=max_seconds)
    return 0 if plan.fallback_used else plan.seconds_to_run


def load_vgm_zip_set(set_id, set_name, gamename, archive, cache, max_seconds, member=None):
    """Return the :class:`VgmZipSet` of the zip ``archive`` with its URLs and lengths.

    Reads every header and extracts every member: run it in a thread that may
    wait. With ``member`` only that member is read and extracted; the other
    tracks keep ``''`` as URL and ``0`` as length.

    Raises:
        BadZipFile, OSError: The zip cannot be read or a member cannot be extracted.
        KeyError: A member is missing while it is extracted.
        LookupError: The zip holds no track, or ``member`` is not in it.
    """

    with ZipFile(archive) as zipped:
        members = tuple(zipped.namelist())
    if not members:
        raise LookupError(f"no track in {archive!r}")
    if member is not None and member not in members:
        raise LookupError(f"{member!r} is not in {archive!r}")
    wanted = [name for name in members if member is None or name == member]
    seconds = {name: _play_seconds(archive, name, max_seconds) for name in wanted}
    urls = {name: vgm_url(archive, name, cache) for name in wanted}
    return VgmZipSet(
        set_id=set_id, set_name=set_name, gamename=gamename, archive=archive,
        members=members,
        seconds=tuple(seconds.get(name, 0) for name in members),
        urls=tuple(urls.get(name, '') for name in members))


def load_random_vgm(row, emulation, cache, max_seconds, member=None):
    """Return the :class:`VgmZipSet` of a row ``{'id', 'name', 'gamename'}`` of a random pick.

    With ``member`` only that member is extracted (see :func:`load_vgm_zip_set`).
    Runs in a thread that may wait.

    Raises:
        LookupError: The zip of the set is not in the ROM folders or holds no track.
        BadZipFile, OSError: The zip cannot be read.
    """

    archive = emulation.find_roms(VGMPLAY_LIST, row['name'])
    if archive is None:
        raise LookupError(f"{row['name']}.zip")
    return load_vgm_zip_set(
        row['id'], row['name'], row['gamename'], archive, cache, max_seconds, member)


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
    if ((emulation is not None and (emulation.playvgm or emulation.playrandomvgm))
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
