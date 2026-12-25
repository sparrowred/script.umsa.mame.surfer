"""Typed access to the UMSA settings, which all live in the Core add-on.

``SharedSettings.from_settings`` builds the settings from the typed getters of
the host, ``read_settings_file`` from the file Kodi stores them in; the resolve
helpers derive the effective MAME paths. Callers pass the getters and the file
checks, so this module needs no Kodi.
"""

import os
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, fields

from .archive_cache import (  # noqa: F401 - the MEDIA_CACHE_* constants are part of this module's API
    MEDIA_CACHE_ALWAYS,
    MEDIA_CACHE_ARCHIVES,
    MEDIA_CACHE_MODES,
    MEDIA_CACHE_NEEDED,
    MEDIA_CACHE_VIDEOS,
)
from .artwork import cabinet_dir
from .logging import log
from .paths import load_batocera_mapping, load_fbneo_sets

ASPECT_RATIOS = {
    "16:9": 1.7777,
    "16:10": 1.6,
    "5:4": 1.25,
    "4:3": 1.3333,
}
DEFAULT_ASPECT_RATIO = "16:9"

# emulation_start values (settings.xml integer list).
EMULATION_START_NORMAL = 0
EMULATION_START_WATCH = 1
EMULATION_START_FALLBACK = 2
EMULATION_START_MODES = (
    EMULATION_START_NORMAL, EMULATION_START_WATCH, EMULATION_START_FALLBACK)

# vgm_backend values (settings.xml integer list).
VGM_BACKEND_MAME = 0
VGM_BACKEND_ADDON = 1
VGM_BACKENDS = (VGM_BACKEND_MAME, VGM_BACKEND_ADDON)

DEFAULT_VGM_PORT = 22713
# The system-wide mame.ini of Debian-based MAME packages (last entry of their inipath).
SYSTEM_MAME_INI = "/etc/mame/mame.ini"
COUNTRIES = (
    "USA", "Europe", "Japan", "World", "UK", "Germany", "France", "Spain",
    "Italy", "Netherlands", "Sweden", "Australia", "Brazil", "Korea", "China",
)
# Value of the "None" entry of the second and third region: Kodi segfaults on an empty <option>.
NO_COUNTRY = "none"

# Filter category names shown in the UI; must match the status.db filter mappings.
FILTER_CATEGORIES = [
    "Softwarelists", "Game Categories", "Machine Categories", "Players",
    "Years", "----------"
]


@dataclass(frozen=True)
class SharedSettings:
    """Values of the settings of the Core add-on (``resources/settings.xml``).

    Field names are the setting ids. Paths stay unresolved here: an empty
    optional path means "derive it" (see ``resolve_mame_setup``,
    ``resolve_chdman``; the Kodi adapter fills an empty ``rom_temp_dir``).
    """

    # Paths
    mame_exe: str = ""
    progettosnaps_dir: str = ""
    support_files_dir: str = ""
    own_artwork_dir: str = ""
    rom_temp_dir: str = ""
    spcsets_dir: str = ""
    exodos_dir: str = ""
    gb64_dir: str = ""
    whdload_dir: str = ""
    # Emulation
    emulation_start: int = EMULATION_START_WATCH
    terminal: str = ""
    rom_cache: bool = False
    batocera_layout: bool = True
    mame_ini: str = ""
    mame_working_dir: str = ""
    chdman_exe: str = ""
    # Music
    show_music_info: bool = True
    vgm_max_duration: int = 180
    vgm_intro_duration: int = 0
    vgm_show_machine_list: bool = False
    vgm_backend: int = VGM_BACKEND_MAME
    vgmplay_exe: str = ""
    sidplay_exe: str = ""
    spcplay_exe: str = ""
    archiver_exe: str = ""
    vgm_port: int = DEFAULT_VGM_PORT
    # Frontend
    pref_country: str = "USA"
    pref_country2: str = NO_COUNTRY
    pref_country3: str = NO_COUNTRY
    auto_play_videos: bool = False
    aspect_ratio: str = DEFAULT_ASPECT_RATIO
    pdf_viewer: str = ""
    pdf_prefer_external: bool = False
    media_cache_mode: int = MEDIA_CACHE_NEEDED
    media_cache_mb: int = 1024

    @classmethod
    def from_settings(cls, get_bool, get_int, get_string):
        """Build the settings from typed getters ``get_<type>(setting_id) -> value``.

        The type of the field default picks the getter (``bool``, ``int``,
        else ``str``; ``path`` settings are strings). Never raises: a getter
        that raises or returns another type, an empty string and a value out
        of range or not in the choices give the field default. Strings are
        stripped.
        """

        defaults = cls()
        values = {}
        for field in fields(cls):
            default = getattr(defaults, field.name)
            if isinstance(default, bool):
                value = _read_setting(get_bool, field.name, bool, default)
            elif isinstance(default, int):
                value = _read_setting(get_int, field.name, int, default)
            else:
                value = _read_setting(get_string, field.name, str, default).strip()
            values[field.name] = value if value != "" else default

        if values["emulation_start"] not in EMULATION_START_MODES:
            values["emulation_start"] = defaults.emulation_start
        if not 1024 <= values["vgm_port"] <= 65535:
            values["vgm_port"] = defaults.vgm_port
        if not 20 <= values["vgm_max_duration"] <= 300:
            values["vgm_max_duration"] = defaults.vgm_max_duration
        if not 0 <= values["vgm_intro_duration"] <= 30:
            values["vgm_intro_duration"] = defaults.vgm_intro_duration
        if values["media_cache_mode"] not in MEDIA_CACHE_MODES:
            values["media_cache_mode"] = defaults.media_cache_mode
        if values["vgm_backend"] not in VGM_BACKENDS:
            values["vgm_backend"] = defaults.vgm_backend
        if not 100 <= values["media_cache_mb"] <= 20000:
            values["media_cache_mb"] = defaults.media_cache_mb
        if values["pref_country"] not in COUNTRIES:
            values["pref_country"] = defaults.pref_country
        for name in ("pref_country2", "pref_country3"):
            if values[name] not in COUNTRIES:
                values[name] = NO_COUNTRY
        if values["aspect_ratio"] not in ASPECT_RATIOS:
            values["aspect_ratio"] = defaults.aspect_ratio
        return cls(**values)

    @property
    def region_preferences(self) -> tuple:
        """Return the preferred regions in priority order, empty ones and duplicates removed."""

        regions = []
        for region in (self.pref_country, self.pref_country2, self.pref_country3):
            if region in COUNTRIES and region not in regions:
                regions.append(region)
        return tuple(regions)

    @property
    def nonmame(self) -> dict:
        """Return the roots of the non-MAME collections (``exodos``, ``gb64``, ``whdload``)."""

        return {
            "exodos": self.exodos_dir,
            "gb64": self.gb64_dir,
            "whdload": self.whdload_dir,
        }

    def artwork_roots(self) -> dict:
        """Return ``{artwork source: configured root folder}`` for all four sources.

        Keys are ``progettosnaps``, ``own_artwork``, ``exodos`` and ``gb64``;
        a source without a folder maps to ``''``.
        """

        nonmame = self.nonmame
        return {
            "progettosnaps": self.progettosnaps_dir,
            "own_artwork": self.own_artwork_dir,
            "exodos": nonmame.get("exodos", ""),
            "gb64": nonmame.get("gb64", ""),
        }

    @property
    def aspect_ratio_factor(self) -> float:
        return ASPECT_RATIOS.get(
            self.aspect_ratio, ASPECT_RATIOS[DEFAULT_ASPECT_RATIO]
        )


def _read_setting(getter, setting_id, kind, default):
    """Return ``getter(setting_id)``; ``default`` when it raises or is no ``kind``."""

    try:
        value = getter(setting_id)
    except Exception as error:  # noqa: BLE001 - a host getter may raise anything for a missing or mistyped setting
        log(f"UMSA settings: {setting_id} unreadable, default used: {error}", level="debug")
        return default
    # type(), not isinstance(): bool is an int subclass
    if type(value) is not kind:
        log(f"UMSA settings: {setting_id} is {type(value).__name__}, default used", level="debug")
        return default
    return value


def read_settings_file(path) -> SharedSettings:
    """Read the ``settings.xml`` Kodi keeps in the profile folder of the Core add-on.

    For programs without Kodi. A sample::

        <settings version="2">
            <setting id="mame_exe">/usr/games/mame</setting>
            <setting id="rom_cache" default="true">false</setting>
        </settings>

    Values are checked like in :meth:`SharedSettings.from_settings`. A setting
    marked as default gives the field default, a missing file (nothing was ever
    changed) all of them. Paths stay as stored, ``special://`` included.

    Raises:
        ValueError: The file is no XML.
        OSError: The file cannot be read.
    """

    try:
        root = ET.parse(path).getroot()
    except FileNotFoundError:
        return SharedSettings()
    except ET.ParseError as error:
        raise ValueError(f"{path} is no settings file: {error}") from error
    texts = {setting.get("id"): setting.text or "" for setting in root.iter("setting")
             if setting.get("default") != "true"}
    defaults = SharedSettings()

    def getter(convert):
        return lambda setting_id: (
            convert(texts[setting_id]) if setting_id in texts else getattr(defaults, setting_id))

    return SharedSettings.from_settings(
        getter({"true": True, "false": False}.__getitem__), getter(int), getter(str))


def _is_windows(platform):
    """Return whether ``platform`` names Windows."""
    return platform.lower().startswith(("win", "nt"))


def _is_macos(platform):
    """Return whether ``platform`` names macOS."""
    return platform.lower().startswith(("darwin", "macos"))


def resolve_mame_exe(mame_exe, *, platform, isfile=os.path.isfile,
                     which=shutil.which):
    """Return the MAME executable: configured and existing, else from the PATH, else ``''``."""

    if mame_exe:
        if isfile(mame_exe):
            return mame_exe
        log(f"UMSA settings: configured MAME {mame_exe} does not exist, searching the PATH",
            level="warning")
    return which("mame.exe" if _is_windows(platform) else "mame") or ""


def resolve_mame_setup(mame_exe, mame_ini="", working_dir="", *,
                       platform, home, isfile=os.path.isfile, isdir=os.path.isdir):
    """Return ``(mame_ini, working_dir)`` MAME is started with.

    A configured value always wins. Otherwise:
    1. ``mame.ini`` next to the executable (portable install, the usual case
       on Windows) -> the executable folder is the working directory;
    2. on macOS ``~/Library/Application Support/mame/mame.ini``, then on
       Linux/macOS ``~/.mame/mame.ini`` (distribution packages) -> that folder;
    3. on Linux ``/etc/mame/mame.ini`` (Debian's system-wide ini) -> ``~/.mame``
       when it exists, else the executable folder;
    4. no ini found -> no ini, the executable folder is the working directory.
    """

    exe_dir = os.path.dirname(mame_exe) if mame_exe else ""
    found_ini, found_dir = "", exe_dir
    candidate = os.path.join(exe_dir, "mame.ini") if exe_dir else ""
    if candidate and isfile(candidate):
        found_ini = candidate
    elif not _is_windows(platform) and home:
        folders = [os.path.join(home, ".mame")]
        if _is_macos(platform):
            # MAME's SDL INI_PATH on macOS checks this folder first.
            folders.insert(0, os.path.join(home, "Library", "Application Support", "mame"))
        for folder in folders:
            candidate = os.path.join(folder, "mame.ini")
            if isfile(candidate):
                found_ini, found_dir = candidate, folder
                break
        else:
            if not _is_macos(platform) and isfile(SYSTEM_MAME_INI):
                found_ini = SYSTEM_MAME_INI
                # /etc/mame is not writable; MAME's inipath lists ~/.mame first.
                if isdir(folders[-1]):
                    found_dir = folders[-1]

    ini = mame_ini or found_ini
    if working_dir:
        cwd = working_dir
    elif mame_ini:
        cwd = os.path.dirname(mame_ini)
    else:
        cwd = found_dir
    return ini, cwd


def resolve_chdman(chdman_exe, mame_exe, *, platform, isfile=os.path.isfile,
                   which=shutil.which):
    """Return the chdman executable: configured, else next to MAME, else from the PATH, else ``''``.

    A configured path is not checked, so a wrong setting is reported when
    chdman is needed instead of being replaced silently.
    """

    if chdman_exe:
        return chdman_exe
    name = "chdman.exe" if _is_windows(platform) else "chdman"
    if mame_exe:
        candidate = os.path.join(os.path.dirname(mame_exe), name)
        if isfile(candidate):
            return candidate
    return which(name) or ""


@dataclass
class EmulationPaths:
    """Effective emulator paths and the Batocera folder mapping.

    Attributes:
        mame_exe: Resolved MAME executable, ``''`` when there is none.
        batomame: Batocera system folders by driver source or software list.
        fbneo: Arcade sets FBNeo knows.
    """

    mame_exe: str
    mame_ini: str
    mame_working_dir: str
    chdman_exe: str
    nonmame: dict
    cab_path: str
    batomame: dict
    fbneo: frozenset

    @classmethod
    def from_core(cls, core: SharedSettings, platform: str, home: str = "",
                  isfile=os.path.isfile, which=shutil.which) -> "EmulationPaths":
        """Resolve the MAME and chdman paths and read the Batocera mapping."""

        mame_exe = resolve_mame_exe(
            core.mame_exe, platform=platform, isfile=isfile, which=which)
        mame_ini, working_dir = resolve_mame_setup(
            mame_exe, core.mame_ini, core.mame_working_dir,
            platform=platform, home=home, isfile=isfile)
        return cls(
            mame_exe=mame_exe,
            mame_ini=mame_ini,
            mame_working_dir=working_dir,
            chdman_exe=resolve_chdman(
                core.chdman_exe, mame_exe, platform=platform, isfile=isfile, which=which),
            nonmame=core.nonmame,
            cab_path=cabinet_dir(core.artwork_roots()),
            batomame=load_batocera_mapping(),
            fbneo=load_fbneo_sets(),
        )
