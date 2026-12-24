"""Kodi RetroPlayer launch: find the ROM, prepare the file to play, start.

ZIPs are extracted except for MAME arcade and eXoDOS; ``rom_extractor`` then
builds the ROM from the software-list XML (clean name, ``.m3u`` for disk sets) or
extracts it plain with the extension of the list (``EXTENSIONS``, unless
``KEEP_EXTENSIONS`` accepts the file's own). When the folder holds more than one
startable file (for example a patched ROM next to the clean one) the user chooses,
like for the other emulators. Other files play from their original path, or from a
copy in the cache when ``rom_cache`` is on.
"""

import os
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable

import xbmc
import xbmcgui
from umsa_core import ShutdownRequested
from umsa_core.launch.emulator_choice import RETROPLAYER_EMULATOR
from umsa_core.launch.emurun import new_emurun
from umsa_core.launch.rom_cache import CacheCopyCancelled
from umsa_core.launch.rom_finder import NONMAME
from umsa_gui import error_notify
from umsa_gui import strings as S
from umsa_gui.strings import tr

EMULATOR_NAME = "Retroplayer"


class SelectionCancelled(Exception):
    """Raised when the user closes the file selection."""


class RomDownloadStarted(Exception):
    """Raised when no file of the set was found and its download runs instead."""


@dataclass
class RetroplayerCtx:
    """What a RetroPlayer start needs from the window.

    Attributes:
        rom_cache: The ``rom_cache`` setting; ``cache_layout`` holds the cache folders.
        wait: Abort-aware wait (``umsa_core.abort.Wait``); None means Core's default.
        suspend_music: Ends the music of the service right before the start and
            waits for it, also music in Kodi's player.
        resume_music: Goes on with the music when the start failed.
        exit: Closes the add-on when Kodi shuts down during the start.
        game_client: Kodi game add-on id (libretro core) to start with; empty
            lets Kodi ask.
        on_started: Called once with the emulator entry and the play file
            after RetroPlayer was started.
        offer_rom_download: Called with ``None`` when no file of the set was
            found; ``True`` when a download runs and the start ends here.
    """

    actset: dict = None
    emulation: Any = None
    ggdb: Any = None
    emu_dialog: Any = None
    dialog: Any = None
    player: Any = None
    rom_cache: bool = False
    cache_layout: Any = None

    wait: Any = None
    game_client: str = ''

    stop_screensaver: Callable[[], None] = lambda: None
    suspend_music: Callable[[], Any] = lambda: None
    resume_music: Callable[[], Any] = lambda: None
    exit: Callable[[], None] = lambda: None
    on_started: Callable[[dict, str], None] = lambda emu_infos, playfile: None
    offer_rom_download: Callable[[Any], bool] = lambda machine: False


class RetroplayerWatch(xbmc.Player):
    """Remember the start time and the game client of one RetroPlayer start.

    The window owns one instance: a ``xbmc.Player`` subclass only gets
    callbacks while the object lives.
    """

    def __init__(self):
        super().__init__()
        self._emu_infos = None
        self._playfile = ''
        self._started = 0.0
        self._game_client = ''

    @property
    def armed(self):
        """True between :meth:`arm` and :meth:`take`."""

        return self._emu_infos is not None

    def arm(self, emu_infos, playfile):
        """Watch the start of ``playfile`` that ``emu_infos`` stands for."""

        self._emu_infos = dict(emu_infos)
        self._playfile = playfile
        self._started = time.time()
        self._game_client = ''

    def take(self):
        """Return ``(emu_infos with game_client, seconds)`` and disarm.

        ``seconds`` is the time since :meth:`arm`; ``game_client`` is empty
        when Kodi did not report one.
        """

        emu_infos = dict(self._emu_infos)
        emu_infos['game_client'] = self._game_client
        seconds = int(time.time() - self._started)
        self._emu_infos = None
        self._playfile = ''
        self._game_client = ''
        return emu_infos, seconds

    def onAVStarted(self):
        """Store the libretro core Kodi uses for the armed play file.

        Kodi callback: neither waits nor loops. Kodi resets the item after the
        game, so the core has to be read here.
        """

        if not self.armed:
            return
        try:
            if self.getPlayingFile() != self._playfile:
                return
            self._game_client = (
                self.getPlayingItem().getGameInfoTag().getGameClient() or '')
        except Exception as error:  # noqa: BLE001 - Kodi callback, logged
            xbmc.log(f"UMSA gui: retroplayer: could not read the game client: {error}",
                     xbmc.LOGWARNING)


def game_client_usable(game_client):
    """Return True when the Kodi game add-on is installed and enabled."""

    return bool(xbmc.getCondVisibility(
        f"System.HasAddon({game_client}) + System.AddonIsEnabled({game_client})"))


def needs_extraction(swl_name):
    """Return whether ZIPs for this software list need extraction."""

    return swl_name not in ('mame', 'exodos')


def _close(ctx):
    ctx.stop_screensaver()
    ctx.emu_dialog.close()


def _fail(ctx, error=None, reason_id=None):
    """Close the start and tell the user."""

    _close(ctx)
    error_notify.notify_error(
        ctx.dialog, S.RUN_START_FAILED, EMULATOR_NAME, error=error, reason_id=reason_id)


def prepare_playfile(ctx):
    """Return the file RetroPlayer plays, or None when there is none.

    Fills ``ctx.emulation.emurun`` with the found ROMs.

    Raises:
        CacheCopyCancelled: The user cancelled the extraction or the copy
            into the cache.
        ShutdownRequested: Kodi shuts down during one of them.
        SelectionCancelled: The user closed the file selection.
        RomDownloadStarted: No file was found and a download runs instead.
        BadZipFile: The archive is damaged or empty.
        OSError: A file could not be read or written.
    """

    emurun = ctx.emulation.emurun
    swl_name = emurun.swl_name

    ctx.emu_dialog.update(10, tr(S.RUN_SEARCHING_ROMS))
    if swl_name in NONMAME:
        ctx.emulation.find_nonmame_roms()
    else:
        ctx.emulation.find_roms(dialog=ctx.emu_dialog, wait=ctx.wait)
    zips = emurun.zips or []
    chds = emurun.chds or []
    xbmc.log(f"UMSA gui: retroplayer: zips={zips!r} chds={chds!r}", xbmc.LOGDEBUG)
    if not zips and not chds:
        if ctx.offer_rom_download(None):
            raise RomDownloadStarted(emurun.set_name)
        return None

    if (zips and os.path.splitext(zips[0])[1].lower() == '.zip'
            and needs_extraction(swl_name)):
        emurun.folder = ctx.cache_layout.extract_dir(
            swl_name, emurun.set_name, emurun.source)
        ctx.emulation.extract_rom(ctx.emu_dialog, ctx.wait)
        files = emurun.extract_files
        if len(files) > 1:
            choice = ctx.dialog.select(tr(S.RUN_SELECT_FILE), files)
            if choice < 0:
                raise SelectionCancelled()
            files = [files[choice]]
        return os.path.join(emurun.folder, files[0])

    if ctx.rom_cache:
        # a MAME set also gets its parent and BIOS files
        ctx.emulation.cache_archives(ctx.emu_dialog, ctx.wait)
        zips = emurun.zips or []
        chds = emurun.chds or []
    return zips[0] if zips else chds[0]


def run_retroplayer(ctx):
    """Find the ROM, prepare the file to play and start RetroPlayer."""

    try:
        ctx.emu_dialog.create(tr(S.RUN_TITLE, EMULATOR_NAME), tr(S.RUN_WARM_UP))
    except Exception as error:  # noqa: BLE001 - the dialog only shows progress
        xbmc.log(f"UMSA gui: could not create emulator progress dialog: {error}",
                 xbmc.LOGWARNING)

    ctx.emulation.emurun = new_emurun(
        ctx.actset, ctx.ggdb.games if ctx.ggdb else None, 0, '',
        dats=ctx.ggdb.dats if ctx.ggdb else None,
        hash_paths=ctx.emulation.mame_ini.get('hashpath', []))
    try:
        playfile = prepare_playfile(ctx)
    except ShutdownRequested:
        xbmc.log("UMSA gui: retroplayer: Kodi shuts down, start stopped",
                 xbmc.LOGWARNING)
        _close(ctx)
        ctx.exit()
        return
    except CacheCopyCancelled:
        xbmc.log("UMSA gui: retroplayer: extraction or copy into the ROM cache cancelled",
                 xbmc.LOGDEBUG)
        _close(ctx)
        return
    except SelectionCancelled:
        xbmc.log("UMSA gui: retroplayer: file selection cancelled", xbmc.LOGDEBUG)
        _close(ctx)
        return
    except RomDownloadStarted:
        xbmc.log("UMSA gui: retroplayer: no ROM found, download started", xbmc.LOGINFO)
        _close(ctx)
        return
    except OSError as error:
        xbmc.log(f"UMSA gui: retroplayer: could not prepare the ROM: {error}",
                 xbmc.LOGERROR)
        _fail(ctx, error=error)
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: retroplayer: preparing the ROM failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        _fail(ctx, error=error)
        return
    finally:
        # a cleanup failure must not hide the report of the start
        try:
            ctx.emulation.after_run()
        except Exception as error:  # noqa: BLE001 - only logged
            xbmc.log(f"UMSA gui: retroplayer: cleanup failed: {error}\n"
                     f"{traceback.format_exc()}", xbmc.LOGWARNING)

    if not playfile:
        _fail(ctx, reason_id=S.RUN_CANNOT_FIND_ROM)
        return
    xbmc.log(f"UMSA gui: retroplayer: playfile = {playfile}", xbmc.LOGDEBUG)

    try:
        game_item = xbmcgui.ListItem(playfile)
        game_tag = game_item.getGameInfoTag()
        game_tag.setTitle(ctx.actset['name'])
        game_tag.setPlatform(ctx.actset['machine_label'])
        game_tag.setGenres([ctx.actset['category']])
        game_tag.setPublisher(ctx.actset['publisher'])
        game_tag.setDeveloper(ctx.actset['publisher'])  # get dev from game entry
        game_tag.setOverview('set info from history')
        year = ctx.actset['year']
        game_tag.setYear(int(year) if str(year).isdigit() else 0)
        if ctx.game_client:
            # A core that is gone would start Kodi's add-on installer.
            if game_client_usable(ctx.game_client):
                game_tag.setGameClient(ctx.game_client)
            else:
                xbmc.log(f"UMSA gui: retroplayer: game client {ctx.game_client!r} is "
                         f"not installed or disabled, Kodi asks for a core",
                         xbmc.LOGWARNING)
        ctx.suspend_music()
        if ctx.player.isPlaying():
            ctx.player.stop()
            xbmc.sleep(500)
        ctx.player.play(playfile, game_item)
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA gui: retroplayer: could not start {playfile!r}: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        _fail(ctx, error=error)
        ctx.resume_music()
        return
    # The window stays open: Kodi opens the game window over it and returns to
    # it when the game ends.
    _close(ctx)
    ctx.on_started(dict(RETROPLAYER_EMULATOR), playfile)
