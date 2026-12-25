"""Python adapter of Core: what a program without Kodi needs to run on it.

The counterpart of the Kodi adapter for ``umsasurf`` and other programs of
their own. It uses only Core and the standard library. Texts for the user,
questions and progress stay with the program.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from umsa_core.archive_cache import ArchiveCache
from umsa_core.data_paths import CoreDataPaths
from umsa_core.library import activate_last_filter, open_library
from umsa_core.logging import set_log
from umsa_core.mame_ini import load_mame_options
from umsa_core.music import MusicSession, ProcessMusicBackend
from umsa_core.music.controller import (
    MusicController,
    MusicSettings,
    MusicState,
    vgm_playback_settings,
)
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.process_player import MusicProcessPlayer, sidplay_command, spcplay_command
from umsa_core.music.track_list import (
    LoadedSet,
    MusicSet,
    load_music_set,
    read_music_files,
    track_command,
)
from umsa_core.music.vgm.lua_socket import FREE_PORT
from umsa_core.music.vgm.playback import VgmPlayback
from umsa_core.scan.scans import Scans
from umsa_core.settings import (
    EmulationPaths,
    SharedSettings,
    read_settings_file,
    write_setting,
)
from umsa_core.window_properties import MUSIC_COMMAND_TOGGLE_FAVORITE, VGM_ACTION_FAVORITE

# The programs compare this number with the one they were made for: it changes
# whenever they need something new of Core or something they use changes.
INTERFACE = 2

# below the temp folder; never Kodi's own media cache, whose files Kodi lists only once
MEDIA_CACHE_DIR = "umsasurf_media"
VGMPLAY_SCRIPT = Path(__file__).absolute().parent.parent / "resources" / "vgmplay.lua"
# looked up in the PATH when the setting is empty
SID_PLAYERS = ("sidplayfp",)
SPC_PLAYERS = ("ffplay", "mpv")
# seconds the music gets to end when the program ends
CLOSE_TIMEOUT = 3.0


class PythonHost:
    """The profile a program without Kodi works on: folders, settings and databases."""

    def __init__(self, data_dir: Path, temp_dir: Path, settings_writable: bool = False) -> None:
        """Name the folders; nothing is read or created.

        Args:
            data_dir: Absolute folder of the databases and the ``settings.xml``.
            temp_dir: Folder of the caches.
            settings_writable: ``False`` when the settings belong to a Kodi.
        """

        self.paths = CoreDataPaths(data_dir)
        self.temp_dir = temp_dir
        self.settings_writable = settings_writable

    @property
    def settings_file(self) -> Path:
        return self.paths.data_dir / "settings.xml"

    def settings(self) -> SharedSettings:
        """Read the settings; an empty ``rom_temp_dir`` becomes ``umsa`` below ``temp_dir``.

        Raises:
            ValueError: The file is no XML.
            OSError: The file cannot be read.
        """

        settings = read_settings_file(self.settings_file)
        if settings.rom_temp_dir:
            return settings
        return replace(settings, rom_temp_dir=str(self.temp_dir / "umsa"))

    def change_setting(self, name: str, text: str) -> None:
        """Store a setting like :func:`umsa_core.settings.write_setting`.

        Raises:
            PermissionError: The settings belong to a Kodi.
            KeyError: There is no such setting.
            ValueError: The value is not allowed, or the file is no XML.
            OSError: The file cannot be written.
        """

        if not self.settings_writable:
            raise PermissionError(f"{self.settings_file} belongs to Kodi")
        os.makedirs(self.paths.data_dir, exist_ok=True)
        write_setting(self.settings_file, name, text)

    def create_databases(self) -> None:
        """Create what is missing beside ``umsa.db`` and update an older ``status.db``.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
            sqlite3.Error: A database cannot be opened or written.
        """

        with closing(open_library(self.paths, self.settings())) as library:
            activate_last_filter(library)

    def scans(self) -> Scans:
        """Return the scans with the folders of the settings; they write the databases of the profile.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
        """

        settings = self.settings()
        paths = EmulationPaths.from_core(settings, sys.platform, str(Path.home()))
        options = load_mame_options(paths.mame_ini, paths.mame_working_dir)
        return Scans(
            self.paths, lambda: settings.nonmame,
            lambda: (options.get("hashpath", []), paths.mame_exe, paths.mame_working_dir),
            lambda: (options.get("rompath", []), settings.spcsets_dir))


def _program(setting: str, names: tuple) -> str:
    """Return the ``setting``, when it is empty the first of ``names`` in the PATH, else ``''``."""

    return setting or next(filter(None, map(shutil.which, names)), "")


class MusicPlayer:
    """The music of Core without Kodi: SID and SPC with command line players, VGM with MAME.

    The commands are those of ``umsa_core.music.controller.MusicController``.
    Nothing is read or started before the first one. A ``with`` block ends the
    music and every player at its end.
    """

    def __init__(self, host: PythonHost,
                 publish: Callable[[MusicState], None] = lambda state: None,
                 notice: Callable[..., None] = lambda event, **data: None) -> None:
        """Build the player from the settings of ``host``.

        Args:
            publish: Gets every change of the playback, from worker threads too.
            notice: ``notice(event, **data)`` gets the ``NOTICE_*`` events, from
                worker threads too.

        Raises:
            ValueError: The settings are no XML.
            OSError: The settings cannot be read.
        """

        settings = host.settings()
        settings = replace(
            settings, sidplay_exe=_program(settings.sidplay_exe, SID_PLAYERS),
            spcplay_exe=_program(settings.spcplay_exe, SPC_PLAYERS))
        self._closing = threading.Event()
        self._workers: list[threading.Thread] = []
        self._workers_lock = threading.Lock()
        self._played_kind = ""
        self._cache = ArchiveCache(
            str(host.temp_dir / MEDIA_CACHE_DIR), settings.media_cache_mb * 2**20,
            mode=settings.media_cache_mode)
        # a Kodi on the same settings may use the port of the setting
        self._vgm = VgmPlayback(
            vgmlua_script=str(VGMPLAY_SCRIPT), use_terminal=False,
            **{**vgm_playback_settings(settings), "vgm_port": FREE_PORT})
        self._players = {
            KIND_SID: ProcessMusicBackend(
                MusicProcessPlayer(sidplay_command), lambda: settings.sidplay_exe),
            KIND_SPC: ProcessMusicBackend(
                MusicProcessPlayer(spcplay_command), lambda: settings.spcplay_exe)}
        self._session = MusicSession(
            None, self._wait, process_backends=self._players, use_process=lambda kind: True)
        self._controller = MusicController(
            settings, host.paths, self._vgm, self._session, lambda: self._cache, None, self._wait,
            publish, notice, lambda: False, process_backends=self._players, spawn=self._spawn)

    def __enter__(self) -> MusicPlayer:
        return self

    def __exit__(self, *_error) -> None:
        self.close()

    @property
    def settings(self) -> MusicSettings:
        """The music settings with the players that were found."""

        return self._controller.settings

    @property
    def title_failed(self) -> bool:
        """Whether the last title of :meth:`play` could not play or its player ended with an error."""

        if self._played_kind == KIND_VGM:
            return self._vgm.last_failed
        player = self._players.get(self._played_kind)
        return self._session.start_failed or (player is not None and bool(player.exit_note()))

    def available_kinds(self) -> tuple:
        """Return the formats that can play (``umsa_core.music.kinds``)."""

        return self._controller.playlist.available_kinds()

    def handle(self, name: str, **data: Any) -> bool:
        """Run a command of the controller; return whether it was carried out. Never waits."""

        return self._controller.handle(name, data)

    def load(self, music_set: MusicSet, lengths_of: Callable) -> LoadedSet:
        """Read the tracks of a music set (``track_list.read_music_files``, ``load_music_set``).

        Raises:
            Exception: The set cannot be read.
        """

        files = read_music_files(
            music_set, self.settings, self._controller.find_vgm_archive, self._cache, self._wait)
        return load_music_set(music_set, files, lengths_of)

    def play(self, loaded: LoadedSet, number: int, gamename: str, album: bool = False) -> bool:
        """Play the 1-based track ``number`` of ``loaded``, with ``album`` on to the last one.

        ``gamename`` is the game in the title of a VGM.

        Raises:
            Exception: The VGM track cannot be read (``track_list.track_command``).
        """

        command, data = track_command(
            loaded, number, gamename, self._controller.find_vgm_archive,
            self.settings.vgm_max_duration, album)
        self._played_kind = loaded.kind
        return self._controller.handle(command, data)

    def toggle_favorite(self) -> bool:
        """Make the title that plays a favourite, or no longer; ``False`` when none plays."""

        if self._controller.playlist.active:
            return self.handle(VGM_ACTION_FAVORITE)
        title = self._controller.playing_title()
        if title is None:
            return False
        kind, set_id, key, tune = title
        name = "path" if kind == KIND_SID else "member"
        return self.handle(
            MUSIC_COMMAND_TOGGLE_FAVORITE, kind=kind, set_id=set_id, tune=tune, **{name: key})

    def close(self) -> None:
        """End the music, the players and the workers; waits at most a few seconds."""

        deadline = time.monotonic() + CLOSE_TIMEOUT
        self._closing.set()
        self._controller.shutdown(timeout=CLOSE_TIMEOUT)
        # a favourite may still be on its way into status.db
        with self._workers_lock:
            workers = list(self._workers)
        for thread in workers:
            thread.join(max(0.0, deadline - time.monotonic()))
        self._cache.close()

    def _wait(self, milliseconds: int) -> bool:
        return self._closing.wait(milliseconds / 1000.0)

    def _spawn(self, target: Callable, *args: Any) -> None:
        """Run a worker of the controller and remember it for :meth:`close`."""

        worker = threading.Thread(target=target, args=args, name="umsa-music", daemon=True)
        with self._workers_lock:
            worker.start()
            self._workers = [thread for thread in self._workers if thread.is_alive()] + [worker]


class CoreLog:
    """The log of Core during a ``with`` block: hands lines on or keeps the warnings.

    With ``echo`` every line goes to it at once as ``<level>: <text>``,
    without it the first line of every warning and error is kept.
    """

    def __init__(self, echo: Callable[[str], None] | None = None) -> None:
        self._echo = echo
        self._warnings: list[str] = []

    def __enter__(self) -> CoreLog:
        set_log(self)
        return self

    def __exit__(self, *_error) -> None:
        set_log(None)

    def __call__(self, *args, level: str = "debug") -> None:
        text = " ".join(str(arg) for arg in args)
        if self._echo is not None:
            self._echo(f"{level}: {text}")
        elif level in ("warning", "error"):
            self._warnings.append(text.partition("\n")[0])

    def warnings(self, reason: str = "") -> list[str]:
        """Return the kept lines except the ones that only repeat ``reason``."""

        shown = reason.partition("\n")[0]
        return [line for line in self._warnings if not shown or shown not in line]
