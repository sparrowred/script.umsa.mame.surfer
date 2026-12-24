"""Shared state blocks of the frontend workflows.

The ``UMSA`` window creates one object of each class once and never replaces
it. The workflow contexts hold references to the blocks they need, so a changed
value (a new ``ggdb``, the history pointer) is seen by every module.
"""

from dataclasses import dataclass, field

from umsa_core.launch.rom_cache import CacheLayout
from umsa_core.music.controller import MusicSettings
from umsa_core.software_details import FAVORITE_DEFAULT

from .constants import KIND_SOFTWARE, SOFTWARE_BUTTON


class View:
    """Access to the skin controls of the window, and nothing else."""

    def __init__(self, window):
        self._window = window

    def getControl(self, control_id):
        return self._window.getControl(control_id)

    def setFocus(self, control):
        self._window.setFocus(control)


@dataclass
class Services:
    """Objects the window creates in ``onInit`` (and replaces: ``ggdb``).

    Attributes:
        scans: Scan entry points and the progress of the active scan.
        abort_wait: Abort-aware wait for long Core loops (``umsa_core.abort.Wait``).
        manual_viewer: ``ProcessRunner`` of the external PDF viewer.
        archive_cache: ``ArchiveCache`` for members of archives Kodi cannot read.
    """

    ggdb: object = None
    emulation: object = None
    player: object = None
    dialog: object = None
    emu_dialog: object = None
    progress_dialog: object = None
    scans: object = None
    abort_wait: object = None
    manual_viewer: object = None
    archive_cache: object = None


@dataclass
class Settings:
    """The Core settings and the values that follow from them.

    The window keeps this one object and fills it again (:meth:`apply`) after
    the settings dialog, so the workflow contexts see the new values.

    Attributes:
        core: ``SharedSettings``: the values as stored.
        paths: ``EmulationPaths``: the MAME and chdman paths that are used.
            The ones in ``core`` may be empty or wrong.
        music: What the music code of Core reads; refilled, never replaced.
        cache_layout: One layout for extracted sets and copies of all starts.
    """

    core: object = None
    paths: object = None
    music: MusicSettings = field(default_factory=MusicSettings)
    cache_layout: object = None

    def apply(self, core, paths, data_dir):
        """Take over new Core settings and the paths resolved from them."""

        self.core = core
        self.paths = paths
        self.music.apply(core, data_dir, paths.mame_exe)
        self.cache_layout = CacheLayout(
            core.rom_temp_dir, core.batocera_layout, paths.batomame, paths.fbneo)


@dataclass
class History:
    """Last selected software: only the ids, and the pointer into them."""

    last: list = field(default_factory=list)
    lastptr: int = 0


@dataclass
class SoftwareState:
    """The software the window shows.

    Attributes:
        info: All sets of the software, one list per machine.
        actset: The selected set.
        oldset: ``(swl, set)`` the text list was built for.
        has_media: The media list has at least one file entry.
        panel_snap: ``(software_id, url, set info)`` of the snap the artwork panel shows
            first (a set of the selected set preferred), ``None`` without one.
        vgms: The vgmplay sets of the software; ``vgm_titles`` holds their titles,
            ``vgm_ids`` their set ids.
        spcs: The ``snes_spcsets`` sets of the software (``None`` without one);
            ``spc_titles`` holds their titles, ``spc_ids`` their set ids.
        machine_cabinets: Scanned machine cabinets (machine wraplist).
        software_id: The software that was selected; the machines of software
            with the same name (other games) are marked against it.
        already_playing: A video that played before the add-on started still plays:
            never stop or replace it. Cleared when it ended or UMSA starts a video.
        video_generation: Counts the selections; a background video copy that
            started for an older one is dropped.
        intro_vgm_until: ``time.monotonic()`` until which the intro VGM that
            was started may still play (``0`` without one).
    """

    info: object = None
    actset: object = None
    oldset: tuple = ()
    all_art: object = None
    all_dat: object = None
    played: object = None
    has_media: bool = False
    panel_snap: object = None
    vgms: object = None
    vgm_titles: dict = field(default_factory=dict)
    vgm_ids: dict = field(default_factory=dict)
    spcs: object = None
    spc_titles: dict = field(default_factory=dict)
    spc_ids: dict = field(default_factory=dict)
    machine_cabinets: dict = field(default_factory=dict)
    software_id: object = None
    already_playing: object = None
    video_generation: int = 0
    intro_vgm_until: float = 0.0


@dataclass
class FilterState:
    """The filter that is edited and applied.

    Attributes:
        act_filter_category: Filter category shown in the filter content lists.
        saved_lists: The selection stored in status.db for ``act_filter``,
            after the last load or save; a difference means unsaved changes.
        scraped_shown: Whether the category list has the "Scraped" entry.
    """

    filter_lists: object = None
    act_filter: object = None
    act_filter_category: object = None
    saved_lists: object = None
    scraped_shown: bool = False


@dataclass
class ListState:
    """What the game list shows and where the focus returns to.

    Attributes:
        gamelist_kind: What the game list holds (``KIND_*``).
        gamelist_select: For a "Select ..." list the menu code it was opened for.
        paged_rows: All rows of a list the game list shows page by page, else None.
        page_start: Index in ``paged_rows`` of the first row of the shown page.
        listmode_shown: Submenu entry (``M_*``) whose list the game list shows, or None.
        searchold: The stored search term.
        year_span: ± span of the shown year list.
        favorites_order: Sort order of the favourites list (``FAVORITE_ORDERS``).
        vgm_set: vgmplay set whose tracks the game list shows (``KIND_VGM_TRACKS``).
        sid_tune: ``SidTune`` whose tunes the game list shows (``KIND_SID_TUNES``).
        sid_start: Start tune (1-based) of the SID file in ``sid_tune``.
        spc_set: ``SpcSet`` whose tracks the game list shows (``KIND_SPC_TRACKS``).
        all_tracks: ``LoadedSet`` list the all-tracks list shows (``KIND_ALL_TRACKS``).
        main_focus: Control to return to when the game list is left.
    """

    gamelist_kind: str = KIND_SOFTWARE
    gamelist_select: object = None
    paged_rows: object = None
    page_start: int = 0
    listmode_shown: object = None
    searchold: object = None
    year_span: int = 0
    favorites_order: str = FAVORITE_DEFAULT
    vgm_set: object = None
    sid_tune: object = None
    sid_start: int = 1
    spc_set: object = None
    all_tracks: object = None
    main_focus: int = SOFTWARE_BUTTON
