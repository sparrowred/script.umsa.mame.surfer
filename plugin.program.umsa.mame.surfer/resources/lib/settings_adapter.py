"""Settings adapter for UMSA (GUI-side, Kodi-free).

The frontend has no settings of its own: this module derives the values the
GUI and the emulation need from the Core settings (``umsa_core.SharedSettings``)
and the derived emulator paths (``umsa_core.settings.EmulationPaths``).
It imports no ``xbmc*`` module.
"""

from dataclasses import dataclass, field

from umsa_core import SharedSettings
from umsa_core.launch.rom_cache import CacheLayout
from umsa_core.settings import VGM_BACKEND_MAME, EmulationPaths
from umsa_core.vgm_header import MAX_PLAYBACK_SECONDS


@dataclass
class FrontendSettings:
    """The settings the frontend works with.

    The window keeps one object and fills it again (``apply``) after the
    settings dialog, so the workflow contexts that hold it see the new values.

    Attributes:
        vgm_port: None means Core's default port.
        rom_cache: With ``cache_layout`` one layout for extracted sets and
            copies of all starts.
        settings_folder: Folder of the filter files (Core data paths).
    """

    mame_exe: str = ''
    mameini: str = ''
    mame_dir: str = ''
    chdman_exe: str = ''
    progettosnaps: str = ''
    own_artwork: str = ''
    aratio: str = ''
    datdir: str = ''
    vgmplay_exe: str = ''
    sidplay_exe: str = ''
    spcplay_exe: str = ''
    vgm_backend: int = VGM_BACKEND_MAME
    spcsets_dir: str = ''
    archiver_exe: str = ''
    musicinfo: bool = False
    vgm_show_machine_list: bool = False
    vgm_max_duration: int = MAX_PLAYBACK_SECONDS
    vgm_port: object = None
    vgm_intro_duration: int = 0
    region_preferences: tuple = ()
    temp_dir: str = ''
    pdfviewer: str = ''
    pdf_prefer_external: bool = False
    terminal: object = False
    emulation_start: int = 0
    playvideo: bool = False
    nonmame: dict = field(default_factory=dict)
    cab_path: str = ''
    artwork_roots: dict = field(default_factory=dict)
    batomame: dict = field(default_factory=dict)
    rom_cache: bool = False
    cache_layout: object = None
    settings_folder: object = None

    def apply(self, core: SharedSettings, emu: EmulationPaths) -> None:
        """Take over the UMSA settings and the values derived from them."""

        self.mame_exe = emu.mame_exe
        self.mameini = emu.mame_ini
        self.mame_dir = emu.mame_working_dir
        self.chdman_exe = emu.chdman_exe
        self.progettosnaps = core.progettosnaps_dir
        self.own_artwork = core.own_artwork_dir
        self.aratio = core.aspect_ratio
        self.datdir = core.support_files_dir
        self.vgmplay_exe = core.vgmplay_exe
        self.sidplay_exe = core.sidplay_exe
        self.spcplay_exe = core.spcplay_exe
        self.vgm_backend = core.vgm_backend
        self.spcsets_dir = core.spcsets_dir
        self.archiver_exe = core.archiver_exe
        self.musicinfo = core.show_music_info
        self.vgm_show_machine_list = core.vgm_show_machine_list
        self.vgm_max_duration = core.vgm_max_duration
        self.vgm_port = core.vgm_port
        self.vgm_intro_duration = core.vgm_intro_duration
        self.region_preferences = core.region_preferences
        self.temp_dir = core.rom_temp_dir
        self.pdfviewer = core.pdf_viewer
        self.pdf_prefer_external = core.pdf_prefer_external
        self.terminal = core.terminal
        self.emulation_start = core.emulation_start
        self.playvideo = bool(core.auto_play_videos)
        self.nonmame = emu.nonmame
        self.cab_path = emu.cab_path
        self.artwork_roots = core.artwork_roots()
        self.batomame = emu.batomame
        self.rom_cache = core.rom_cache
        self.cache_layout = CacheLayout(
            self.temp_dir, core.batocera_layout, self.batomame)

    def artwork_source_roots(self) -> dict:
        """Map artwork sources to their configured root directories."""

        return self.artwork_roots
