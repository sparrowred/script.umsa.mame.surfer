#!/usr/bin/env python3
"""Kodi adapter of the frontend: the ``UMSA`` window and the Kodi event dispatch.

The workflows live in the ``umsa_gui`` package; they get contexts
(``umsa_gui.wiring``) built from the shared state (``umsa_gui.state``). The
window stays the only owner of the skin controls.
"""

import functools
import os
import sys
from threading import Lock, Thread

import xbmc
import xbmcgui
from emulator_launcher import PLAYTIME_MIN_SECONDS, LaunchCtx, launch_emulator
from retroplayer_cache import RetroplayerCtx, RetroplayerWatch, run_retroplayer
from settings_adapter import FrontendSettings
from umsa_core import ShutdownRequested, set_log
from umsa_core.database import DBMod
from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.emulation import Emulation
from umsa_core.music import MusicSession, ProcessMusicBackend
from umsa_core.music_process import MusicProcessPlayer, sidplay_command, spcplay_command
from umsa_core.scans import Scans
from umsa_core.settings import EmulationPaths
from umsa_core.window_properties import (
    SCREENSAVER_IMAGE_MODES,
    SCREENSAVER_MODE_NONE,
    VGM_ACTIONS,
)
from umsa_core_kodi import (
    VGM_SENDER,
    KodiMusicBackend,
    clear_stale_screensaver_state,
    clear_vgm_info,
    get_archive_cache,
    get_core_data_paths,
    get_core_settings,
    get_core_vgmplay_script,
    get_frontend_window,
    is_frontend_close_method,
    is_frontend_running,
    make_abort_wait,
    open_core_settings,
    parse_software_open_method,
    parse_vgm_action_method,
    send_software_open,
    set_emulator_running,
    set_frontend_running,
    set_frontend_window,
)
from umsa_gui import (
    artwork_presenter,
    default_emulator,
    emulator_setup,
    error_notify,
    filter_ui,
    gamelist_actions,
    menu,
    scan_orchestrator,
    screensaver_vgm,
    software_selector,
    startup_import,
    xml_info,
)
from umsa_gui import (
    gamelist as gamelist_workflows,
)
from umsa_gui import strings as S
from umsa_gui.action_backlog import ActionBacklog
from umsa_gui.constants import (
    ACTION_CANCEL_DIALOG,
    ACTION_NOOP,
    COMPILATION_LABEL,
    FILTER_CATEGORY_LIST,
    FILTER_CONTENT_LIST_ACTIVE,
    FILTER_CONTENT_LIST_INACTIVE,
    FILTER_LABEL2,
    FILTER_OPTION_ALL,
    FILTER_OPTION_INVERT,
    FILTER_OPTION_NONE,
    FILTER_OPTIONS,
    GAME_LIST,
    GAME_LIST_LABEL_ID,
    GAME_LIST_OPTIONS,
    GAME_LIST_SORT,
    LEFT_IMAGE_HORI,
    LEFT_IMAGE_VERT,
    LIST_CONTROLS,
    LISTMODE_MENU,
    M_SEARCH_NEW,
    M_YEAR,
    MACHINE_PLUS,
    MACHINE_SEP1,
    MACHINE_SEP2,
    MACHINE_SEP3,
    MAIN_MENU,
    MEDIA_LABEL,
    OPTION_NEW_SEARCH,
    OPTIONS_FAVORITES,
    OPTIONS_ORDER,
    OPTIONS_PLAY_STATUS,
    OPTIONS_YEAR_SPAN,
    SERIES_LABEL,
    SET_LIST,
    SHADOW_DAT,
    SOFTWARE_BUTTON,
    SYSTEM_WRAPLIST,
    TEXTLIST,
    TEXTLIST_KEY_NO_INFO,
    TEXTLIST_KEY_PROPERTY,
    TEXTLIST_KEY_STATUS,
    TEXTLIST_KEY_XML_INFO,
)
from umsa_gui.filter_ui import empty_filter_lists
from umsa_gui.gamelist import GamelistSettle
from umsa_gui.optional_plugins import (
    sid_playable,
    spc_playable,
    vgm_addon_selected,
    youtube_available,
)
from umsa_gui.paths import ADDON_PATH
from umsa_gui.random_music import RandomMusic
from umsa_gui.request_queue import (
    REQUEST_CLOSE,
    REQUEST_OPEN_SOFTWARE,
    REQUEST_PLAY_VIDEO,
    RequestQueue,
)
from umsa_gui.state import (
    FilterState,
    History,
    ListState,
    Services,
    SoftwareState,
    View,
)
from umsa_gui.strings import tr
from umsa_gui.wiring import build_contexts

PLATFORM = sys.platform

CORE_DATA_PATHS = get_core_data_paths(create=False)
SETTINGS_FOLDER = CORE_DATA_PATHS.filters_dir


class VgmCommandMonitor(xbmc.Monitor):
    """Receive control commands sent by the screensaver add-on.

    The VGM process and the software selection belong to this script, so
    the screensaver (a separate add-on) asks for volume/next/stop and for
    opening a displayed software over Kodi notifications.

    Kodi delivers the callback also in the middle of a running window
    handler. Closing the window and opening a software are therefore only
    queued (``UMSA.requests``) and run once no handler is active; the VGM
    actions only write to the VGM socket and run at once. After
    ``release_resources()`` the monitor ignores everything.
    """

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def onNotification(self, sender, method, data):
        """Handle a notification of the screensaver add-on (see the class)."""

        if sender != VGM_SENDER:
            return
        if self.owner._resources_released:
            return
        if is_frontend_close_method(method):
            # the maintenance script deletes databases: release them first
            xbmc.log("UMSA gui: close requested by maintenance")
            self.owner.requests.post(REQUEST_CLOSE)
            return
        software_id = parse_software_open_method(method)
        if software_id is not None:
            self.owner.requests.post(REQUEST_OPEN_SOFTWARE, software_id)
            return
        action = parse_vgm_action_method(method)
        if action in VGM_ACTIONS:
            try:
                screensaver_vgm.handle_vgm_action(
                    self.owner.ctx.screensaver_vgm, action)
            except Exception as error:  # noqa: BLE001 - safety net of a Kodi callback
                error_notify.report_unexpected(
                    self.owner.services.dialog, 'VGM action', error,
                    notify=not self.owner._resources_released)


# guards the hand-over of the database close to a still running scan thread
_SCAN_LOCK = Lock()

# screen aspect -> divisor for the width of the left images (skin is 16:9)
_LEFT_IMAGE_ASPECTS = {"16:10": 1.6, "5:4": 1.25, "4:3": 1.33}


def _window_handler(method):
    """Mark a Kodi window callback as running for ``UMSA.requests``.

    Requests of the monitor that arrive meanwhile run after the outermost
    handler returned.

    It is also the safety net of the callbacks: an exception the
    workflows did not report is logged with its traceback and shown as
    ``ERR_UNEXPECTED_TITLE`` (only logged after ``release_resources()``)
    instead of ending in Kodi. A Kodi shutdown (``ShutdownRequested``) is
    only logged.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        """Run ``method`` as a window handler; report what it raises."""

        with self.requests.busy():
            try:
                return method(self, *args, **kwargs)
            except ShutdownRequested as error:
                xbmc.log(f"UMSA gui: {method.__name__}: Kodi shuts down: {error}",
                         xbmc.LOGINFO)
            except Exception as error:  # noqa: BLE001 - safety net of a Kodi callback
                error_notify.report_unexpected(
                    self.services.dialog, method.__name__, error,
                    notify=not self._resources_released)
            return None

    return wrapper


def _close_database(window):
    """Close the databases, then tell the maintenance script they are free."""

    try:
        window.services.ggdb.close()
    except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
        xbmc.log(f"UMSA gui: exit: could not close database: {exc}", xbmc.LOGERROR)
    set_frontend_running(False)


def _close_archive_cache(window):
    """Close the archives the media cache holds open.

    Python runs inside the Kodi process: an archive left open would stay
    locked (Windows) or keep a replaced file on disk until Kodi exits.
    """

    cache = window.services.archive_cache
    if cache is None:
        return
    try:
        cache.close()
    except OSError as exc:
        xbmc.log(f"UMSA gui: exit: could not close the media cache: {exc}", xbmc.LOGERROR)


# A window, not a dialog: Kodi refuses to open fullscreengame/fullscreenvideo
# over a modal dialog, so RetroPlayer games never showed.
class UMSA(xbmcgui.WindowXML):
    """Main window of the add-on: owns the state blocks and dispatches the Kodi callbacks to the workflow modules."""

    # one-time part of onInit done (Kodi runs onInit on every window init)
    _initialized = False
    # skin widths of the left images, read on the first onInit
    _left_image_widths = None
    # the running scan thread closes the databases when it ends
    _close_db_after_scan = False
    # the scan thread left update() (set under _SCAN_LOCK)
    _scan_ended = False
    # set once release_resources() ran (exit() or Kodi shutdown)
    _resources_released = False

    def __init__(self, strXMLname, strFallbackPath, strDefaultName, forceFallback):

        self._init_state()
        self.initial_software_id = None

        # Clear stale emulator running state from any previous crashed instance
        set_emulator_running(False)
        # The maintenance script must not delete the databases while this is set.
        set_frontend_running(True)

        # no settings yet = open the UMSA (Core) settings first
        if not os.path.exists(SETTINGS_FOLDER):
            open_core_settings()
        self.read_settings()

        xbmc.log("UMSA gui: __init__ done")

    def _init_state(self):
        """Create the state of the window and the contexts of the workflows.

        The shared blocks (``umsa_gui.state``) are created once and never
        replaced: the workflow contexts (``self.ctx``) keep references to them.
        """

        # close / open-software requests of the monitor, run while idle
        self.requests = RequestQueue(self._handle_request)
        self._resources_released = False
        self.selected_control_id = SOFTWARE_BUTTON # holds the old control id from skin
        # deferred reload of the gamelist entry once scrolling stopped
        self.gamelist_settle = GamelistSettle()
        # drops software moves queued while a held left/right key is processed
        self.software_backlog = ActionBacklog()
        # drops the Back callbacks queued behind the one that closed a popup
        self._back_backlog = ActionBacklog()
        # to assure only one thread is running
        self.scan_thread = None

        # Shared state blocks the workflow contexts refer to; the services
        # (player, dialogs, emulation, database, scans) are created in onInit.
        self.view = View(self)
        self.services = Services()
        self.history = History()
        self.software = SoftwareState()
        self.filters = FilterState()
        self.listing = ListState()
        self.settings = FrontendSettings(settings_folder=SETTINGS_FOLDER)

        self.ctx = build_contexts(
            view=self.view, services=self.services, history=self.history,
            software=self.software, filters=self.filters, listing=self.listing,
            settings=self.settings, settle=self.gamelist_settle,
            backlog=self.software_backlog,
            run_emulator=self.run_emulator, exit=self.exit,
            start_scan=self._start_scan,
            refuse_while_scanning=self._refuse_while_scanning,
            read_settings=self.read_settings, core_data_paths=CORE_DATA_PATHS,
            post_request=self.requests.post)

    @_window_handler
    def onInit(self):
        """Kodi onInit.

        Kodi runs it again whenever the window is initialised anew (after a
        fullscreen video, the video screensaver or a RetroPlayer game), so
        only the controls are set up every time; objects, databases and the
        history are created once (``_init_once``). A later run restores the
        shown software without reloading it.
        """

        self._init_controls()
        self.gamelist_settle.window_id = xbmcgui.getCurrentWindowId()
        first_run = not self._initialized
        if first_run:
            if not self._init_once():
                return
            self._initialized = True
        played = self._after_retroplayer_game()
        screensaver_vgm.apply_music_info_setting(self.ctx.screensaver_vgm)
        self.getControl(FILTER_LABEL2).setLabel(tr(S.FILTER_NAME, self.filters.act_filter))

        if first_run and self.initial_software_id is not None:
            software_selector.remember_and_select(
                self.ctx.software_selector, self.initial_software_id)
        elif first_run:
            software_selector.select_software(
                self.ctx.software_selector,
                self.history.last[self.history.lastptr])
        else:
            # no history entry, no new video or intro: the shown set stays
            software_selector.restore_software(
                self.ctx.software_selector, refresh_text=played)

        xbmc.log("UMSA gui: onInit: done")
        xbmc.log(f"UMSA gui: YouTube add-on available: {youtube_available()}")

    def _after_retroplayer_game(self):
        """Record the play time and ask for the default emulator once a RetroPlayer game has ended.

        Kodi opens the game window over this one and runs ``onInit`` again
        when the game ends; while the player still plays nothing happens.
        ``actset`` is still the set that ran: the text list is built after.

        Returns:
            Whether a play time was recorded, so the text list needs its new
            statistics.
        """

        watch = self.retroplayer_watch
        if not watch.armed or self.services.player.isPlaying():
            return False
        emu_infos, seconds = watch.take()
        recorded = False
        if seconds > PLAYTIME_MIN_SECONDS:
            try:
                self.services.ggdb.status.write_status_after_play(
                    self.software.actset.get('id'), seconds)
                recorded = True
            except Exception as error:  # noqa: BLE001 - play time is optional; logged
                xbmc.log(f"UMSA gui: could not record RetroPlayer play time: {error}",
                         xbmc.LOGWARNING)
        try:
            default_emulator.offer_default(
                self.ctx.default_emulator, emu_infos, seconds, True)
        except Exception as error:  # noqa: BLE001 - optional question after the game; logged
            xbmc.log(f"UMSA gui: could not offer the default emulator: {error}",
                     xbmc.LOGWARNING)
        if recorded:
            # After the question, which may redraw the text list with the old
            # statistics: the caller then builds it with the new ones.
            self.software.oldset = ()
        return recorded

    def _init_controls(self):
        """Set the skin controls up; safe to repeat on every onInit."""

        self.getControl(MACHINE_PLUS).setVisible(False)
        self.getControl(SHADOW_DAT).setVisible(False)
        self.getControl(MACHINE_SEP1).setVisible(False)
        self.getControl(MACHINE_SEP2).setVisible(False)
        self.getControl(MACHINE_SEP3).setVisible(False)
        self.getControl(SERIES_LABEL).setVisible(False)
        self.getControl(COMPILATION_LABEL).setVisible(False)
        self.getControl(MEDIA_LABEL).setVisible(False)

        # Scale from the widths of the skin, so a repeated run does not scale twice.
        if self._left_image_widths is None:
            self._left_image_widths = (
                self.getControl(LEFT_IMAGE_HORI).getWidth(),
                self.getControl(LEFT_IMAGE_VERT).getWidth())
        aspect = _LEFT_IMAGE_ASPECTS.get(self.settings.aratio)
        if aspect is not None:
            _4to3, _3to4 = self._left_image_widths
            self.getControl(LEFT_IMAGE_HORI).setWidth(int(_4to3 / aspect * 1.77)) # 4:3
            self.getControl(LEFT_IMAGE_VERT).setWidth(int(_3to4 * 1.77 / aspect)) # 3:4

        # the saved filters come from status.db: the first onInit fills the
        # list in _init_once, a later one here
        if self.services.ggdb is not None:
            filter_ui.refresh_category_list(self.ctx.filter_ui)
        self.getControl(FILTER_OPTIONS).reset()
        self.getControl(FILTER_OPTIONS).addItems([
            xbmcgui.ListItem(tr(string_id), key, offscreen=True)
            for key, string_id in (
                (FILTER_OPTION_ALL, S.FILTER_OPTION_ALL),
                (FILTER_OPTION_NONE, S.FILTER_OPTION_NONE),
                (FILTER_OPTION_INVERT, S.FILTER_OPTION_INVERT))])

    def _use_process_player(self, kind):
        """Return whether music of ``kind`` plays through its command line player."""

        if kind == 'sid':
            return bool(self.settings.sidplay_exe)
        if kind == 'spc':
            return bool(self.settings.spcplay_exe)
        return False

    def _init_once(self):
        """Create player, dialogs, emulation, monitor, database and history.

        Returns False when the window was closed (first start without a
        database download).
        """

        # a second start finds the window through this id; the id of a
        # WindowXML is dynamic, so it can only be read once the window is up
        set_frontend_window(xbmcgui.getCurrentWindowId())
        self.services.player = xbmc.Player()
        self.retroplayer_watch = RetroplayerWatch()

        self.services.dialog = xbmcgui.Dialog()
        self.services.emu_dialog = xbmcgui.DialogProgress()

        self.services.progress_dialog = xbmcgui.DialogProgressBG()

        # no videos when something is already running
        if self.services.player.isPlayingVideo():
            self.software.already_playing = True

        self.services.emulation = Emulation(
            self.settings.temp_dir, self.settings.mameini, self.settings.mame_dir,
            self.settings.mame_exe, self.settings.chdman_exe,
            get_core_vgmplay_script(),
            functools.partial(screensaver_vgm.show_vgm_info, self.ctx.screensaver_vgm),
            self.settings.nonmame, terminal=self.settings.terminal,
            vgmplay_exe=self.settings.vgmplay_exe,
            vgm_stopped_callback=functools.partial(
                screensaver_vgm.hide_vgm_info, self.ctx.screensaver_vgm),
            vgm_max_duration=self.settings.vgm_max_duration, rom_cache=self.settings.rom_cache,
            cache_layout=self.settings.cache_layout, vgm_port=self.settings.vgm_port,
            dat_db=str(CORE_DATA_PATHS.dat_db))
        self.services.random_music = RandomMusic(
            self.services, self.settings,
            functools.partial(screensaver_vgm.show_vgm_info, self.ctx.screensaver_vgm),
            functools.partial(screensaver_vgm.hide_vgm_info, self.ctx.screensaver_vgm),
            lambda: sid_playable(self.settings),
            vgm_addon=lambda: vgm_addon_selected(self.settings),
            spc_playable=lambda: spc_playable(self.settings))
        # the end of a VGM track is the cue of a mix; the coordinator clears the info itself
        self.services.emulation.vgm_player.vgm_stopped_callback = (
            self.services.random_music.on_vgm_stopped)
        # a failing VGM worker (thread) tells the user; the worker logged it
        self.services.emulation.on_vgm_error = lambda error: error_notify.notify_error(
            self.services.dialog, S.VGM_FAILED, error=error)

        # receive VGM control commands from the screensaver add-on
        self.vgm_monitor = VgmCommandMonitor(self)
        # abort-aware wait for long Core loops (emulator run, CHD, scans)
        self.services.abort_wait = make_abort_wait(self.vgm_monitor)
        self.services.music_session = MusicSession(
            KodiMusicBackend(self.services.player, xbmc.PlayList), self.services.abort_wait,
            process_backends={
                'sid': ProcessMusicBackend(
                    MusicProcessPlayer(sidplay_command), lambda: self.settings.sidplay_exe),
                'spc': ProcessMusicBackend(
                    MusicProcessPlayer(spcplay_command), lambda: self.settings.spcplay_exe)},
            use_process=self._use_process_player)

        # filters are loaded from status.db after the database is open and the
        # one-time legacy import has run (the migration runs at DBMod open)
        self.filters.filter_lists = empty_filter_lists()
        self.filters.act_filter = DEFAULT_FILTER_NAME

        # scans write through their own connections; created before the
        # first start's DAT scan and kept when update('db') replaces ggdb
        self.services.scans = Scans(
            CORE_DATA_PATHS, lambda: self.settings.nonmame,
            lambda: (self.services.emulation.mame_ini.get('hashpath', []),
                     self.settings.mame_exe, self.settings.mame_dir))

        if CORE_DATA_PATHS.umsa_db.is_file():
            self.services.ggdb = DBMod(
                SETTINGS_FOLDER, self.settings.nonmame,
                self.filters.filter_lists, self.settings.region_preferences)
            self.services.ggdb.art_queries.set_archive_cache(self.services.archive_cache)
            # a umsa.db without software (broken download) is fetched again,
            # once, before the default filter is created from it
            if not self.services.ggdb.games.has_software():
                xbmc.log("UMSA gui: onInit: umsa.db holds no software, "
                         "downloading it again", xbmc.LOGWARNING)
                if not scan_orchestrator.update(self.ctx.scan_orchestrator, 'db', CORE_DATA_PATHS):
                    xbmc.log("UMSA gui: onInit: download failed, closing",
                             xbmc.LOGERROR)
                    self.close()
                    return False
                if not self.services.ggdb.games.has_software():
                    xbmc.log("UMSA gui: onInit: umsa.db still holds no software, "
                             "closing", xbmc.LOGERROR)
                    self.services.dialog.notification(
                        tr(S.DB_TITLE), tr(S.DB_EMPTY),
                        xbmcgui.NOTIFICATION_ERROR, 5000)
                    self.close()
                    return False
        else:
            # DB download in foreground, DAT scan in background, only on a
            # profile without dat.db
            # dat.db is created by DBMod right after the download: look before
            had_dat_db = CORE_DATA_PATHS.dat_db.is_file()
            if not scan_orchestrator.update(self.ctx.scan_orchestrator, 'db', CORE_DATA_PATHS):
                xbmc.log("UMSA gui: onInit: no umsa.db after download, closing",
                         xbmc.LOGERROR)
                self.close()
                return False
            if had_dat_db:
                xbmc.log("UMSA gui: onInit: dat.db exists, no automatic DAT scan")
            else:
                self._start_scan('dat')

        startup_import.run_startup_import(self.ctx.startup_import)
        # status.db has no default filter on the first start
        self.services.ggdb.ensure_default_filter()
        # the start filter is the one used last
        self.filters.act_filter = (
            self.services.ggdb.history.last_used_filter() or DEFAULT_FILTER_NAME)
        self.filters.filter_lists = self.services.ggdb.history.load_filter_selections(
            self.filters.act_filter)
        filter_ui.remember_saved(self.ctx.filter_ui)
        self.services.ggdb.gamelist.define_filter(self.filters.filter_lists)
        filter_ui.refresh_category_list(self.ctx.filter_ui)

        self.history.last = self.services.ggdb.history.load_lastgames()
        # fill with random software if not 10
        while len(self.history.last) < 10:
            software_id = self.services.ggdb.gamelist.get_random_id()
            if software_id is None:
                # empty database: nothing to fill in
                break
            self.history.last.append(software_id)
        # the software shown when the frontend closed, else the newest one
        position = self.services.ggdb.history.load_lastgames_position()
        if position is not None and 0 <= position < len(self.history.last):
            self.history.lastptr = position
        else:
            self.history.lastptr = len(self.history.last) - 1
        return True

    @_window_handler
    def onFocus(self, control_id):
        """Remember the focused control and apply the filter when the focus left the filter dialog."""

        xbmc.log(f"UMSA gui: onFocus: old: {self.selected_control_id}")
        xbmc.log(f"UMSA gui: onFocus: new: {control_id}")

        if (control_id in (SOFTWARE_BUTTON, SYSTEM_WRAPLIST, SET_LIST, TEXTLIST)
                and self.selected_control_id in (
                    FILTER_CATEGORY_LIST,
                    FILTER_CONTENT_LIST_ACTIVE,
                    FILTER_CONTENT_LIST_INACTIVE,
                )):
            filter_ui.close_filterlist(self.ctx.filter_ui)

        self.selected_control_id = control_id

    @_window_handler
    def onClick(self, control_id):
        """Dispatch a click to the workflow of the clicked control."""
        xbmc.log("UMSA gui: onClick")

        screensaver_mode = screensaver_vgm.get_screensaver_mode()
        if screensaver_mode != SCREENSAVER_MODE_NONE:
            xbmc.log("UMSA gui: onClick: Monitor runs, return")
            if screensaver_mode in SCREENSAVER_IMAGE_MODES:
                screensaver_vgm.stop_screensaver()
                xbmc.log("UMSA gui: onClick: Monitor in picture mode, turned off")
            return

        if control_id in (SOFTWARE_BUTTON, SET_LIST, SYSTEM_WRAPLIST):
            emulator, scope = default_emulator.current_default(self.ctx.default_emulator)
            if scope is None and emulator['exe'] == 'kodi':
                xbmc.log("UMSA gui: no MAME executable found, starting Kodi RetroPlayer",
                         xbmc.LOGINFO)
            self.run_emulator(emulator)
            return

        selected = self.getControl(control_id).getSelectedItem()
        # option lists carry their key in label2
        item = selected.getLabel2()
        if control_id == TEXTLIST:
            key = selected.getProperty(TEXTLIST_KEY_PROPERTY)
            if key == TEXTLIST_KEY_NO_INFO:
                return
            if key == TEXTLIST_KEY_STATUS:
                artwork_presenter.save_favorite(self.ctx.artwork_presenter, selected)
                return
            if key == TEXTLIST_KEY_XML_INFO and xml_info.fill(self.ctx.xml_info, selected):
                return
            # text viewer: show the text of the entry itself, entries like
            # 'Emulator output' exist only in the list, not in all_dat
            self.services.dialog.textviewer(
                selected.getLabel(), selected.getProperty('text'))

        elif control_id == GAME_LIST_OPTIONS:
            if item == OPTION_NEW_SEARCH:
                gamelist_workflows.update_gamelist(self.ctx.gamelist, M_SEARCH_NEW)

            elif item in OPTIONS_PLAY_STATUS:
                gamelist_workflows.show_play_status(self.ctx.gamelist, item)

            elif item in OPTIONS_FAVORITES:
                gamelist_workflows.show_favorites(self.ctx.gamelist, OPTIONS_FAVORITES[item])

            elif item in OPTIONS_ORDER:
                self.services.ggdb.gamelist.set_order(item)
                content = int(self.getControl(GAME_LIST_LABEL_ID).getLabel())
                gamelist_workflows.update_gamelist(self.ctx.gamelist, content)

            elif item in OPTIONS_YEAR_SPAN:
                gamelist_workflows.update_gamelist(
                    self.ctx.gamelist, M_YEAR, year_span=OPTIONS_YEAR_SPAN[item])

        elif control_id == GAME_LIST_SORT:
            gamelist_workflows.gamelist_switch_filter(self.ctx.gamelist)

        elif control_id == FILTER_OPTIONS:
            filter_ui.apply_filter_option(self.ctx.filter_ui, item)

    @_window_handler
    def onAction(self, action):
        """Dispatch a Kodi action: screensaver stop, VGM keys, back and exit, then the focused control."""

        action_id = action.getId()
        xbmc.log(f"UMSA gui: onAction: id = {action_id}")

        if action_id == 0:
            return

        # deferred gamelist reload (GamelistSettle): touch nothing else, so
        # the screensaver does not react on it
        if action_id in ACTION_NOOP:
            if self.selected_control_id == GAME_LIST:
                gamelist_workflows.gamelist_move(self.ctx.gamelist, force=True)
            return

        screensaver_mode = screensaver_vgm.get_screensaver_mode()
        if screensaver_mode in SCREENSAVER_IMAGE_MODES:
            screensaver_vgm.stop_screensaver()
            return
        if screensaver_mode != SCREENSAVER_MODE_NONE:
            xbmc.log("UMSA gui: onAction: Monitor running ? doing nothing")

        screensaver_vgm.on_vgm_key(
            self.ctx.screensaver_vgm, action_id,
            list_focused=self.selected_control_id in LIST_CONTROLS)

        # exit only in main screen, otherwise close popup or stop video
        if action_id in ACTION_CANCEL_DIALOG:
            backlog = self._back_backlog
            if backlog.is_backlog():
                # a held Back piles up callbacks; the first one closed the popup already
                backlog.done()
                return
            control = self.selected_control_id
            if control in (GAME_LIST, GAME_LIST_OPTIONS, GAME_LIST_SORT, LISTMODE_MENU, MAIN_MENU):
                self.setFocus(self.getControl(self.listing.main_focus))
            elif control in (FILTER_CATEGORY_LIST, FILTER_CONTENT_LIST_ACTIVE,
                             FILTER_CONTENT_LIST_INACTIVE, FILTER_OPTIONS):
                filter_ui.close_filterlist(self.ctx.filter_ui)
            elif (software_selector.forget_ended_video(self.software, self.services.player)
                  and not self.software.already_playing):
                self.services.player.stop()
            else:
                self.exit()
            backlog.done()
            return

        ctx = self.ctx
        handler = {
            SOFTWARE_BUTTON: lambda: software_selector.on_software_button_action(
                ctx.software_selector, action_id),
            SYSTEM_WRAPLIST: lambda: software_selector.on_machine_action(
                ctx.software_selector, action_id),
            SET_LIST: lambda: software_selector.on_set_action(ctx.software_selector, action_id),
            TEXTLIST: lambda: artwork_presenter.on_textlist_action(
                ctx.artwork_presenter, action_id),
            MAIN_MENU: lambda: menu.on_main_menu_action(ctx.menu, action_id),
            LISTMODE_MENU: lambda: gamelist_workflows.on_listmode_action(ctx.gamelist, action_id),
            GAME_LIST: lambda: gamelist_actions.on_gamelist_action(
                ctx.gamelist_actions, action_id),
            FILTER_CATEGORY_LIST: lambda: filter_ui.on_filter_category_action(
                ctx.filter_ui, action_id),
            FILTER_CONTENT_LIST_ACTIVE: lambda: filter_ui.on_filter_content_action(
                ctx.filter_ui, action_id, 'active'),
            FILTER_CONTENT_LIST_INACTIVE: lambda: filter_ui.on_filter_content_action(
                ctx.filter_ui, action_id, 'inactive'),
            FILTER_OPTIONS: lambda: filter_ui.on_filter_options_action(ctx.filter_ui, action_id),
            GAME_LIST_OPTIONS: lambda: gamelist_actions.on_list_options_action(
                ctx.gamelist_actions, action_id),
        }.get(self.selected_control_id)
        if handler is not None:
            handler()

    # --- settings -------------------------------------------------------

    def read_settings(self):
        """Read settings for UMSA from Kodi and initialize."""

        core_settings = get_core_settings()
        # effective MAME paths (optional settings resolved) and computed values
        emu_settings = EmulationPaths.from_core(
            core_settings, PLATFORM, home=os.path.expanduser('~')
        )

        self.settings.apply(core_settings, emu_settings)
        self._apply_settings_to_services(core_settings)

    def _apply_settings_to_services(self, core_settings):
        """Hand re-read settings to the objects that copied them in onInit.

        On the first call (from onInit) neither object exists yet; after the
        settings dialog the changes take effect without a restart. The
        aspect ratio is the exception: onInit scales the left image controls
        once, so it still needs a restart. The archive cache is replaced, so
        a changed size applies as well.
        """

        settings = self.settings
        old_cache = self.services.archive_cache
        self.services.archive_cache = get_archive_cache(core_settings)
        if old_cache is not None:
            old_cache.close()
        emulation = self.services.emulation
        if emulation is not None:
            emulation.apply_settings(
                settings.temp_dir, settings.mameini, settings.mame_dir, settings.mame_exe,
                settings.chdman_exe, settings.nonmame, settings.terminal, settings.vgmplay_exe,
                settings.vgm_max_duration, rom_cache=settings.rom_cache,
                cache_layout=settings.cache_layout, vgm_port=settings.vgm_port)
            screensaver_vgm.apply_music_info_setting(self.ctx.screensaver_vgm)
        ggdb = self.services.ggdb
        if ggdb is not None:
            ggdb.nonmame = settings.nonmame
            ggdb.region_preferences = settings.region_preferences
            ggdb.art_queries.set_archive_cache(self.services.archive_cache)

    # --- emulators ------------------------------------------------------

    def run_emulator(self, emu_infos):
        """Prepare commandline options for emulator and start emulator."""

        if emu_infos.get('exe') == 'kodi':
            self.services.music_session.stop()
            rp_ctx = RetroplayerCtx(
                actset=self.software.actset,
                emulation=self.services.emulation,
                ggdb=self.services.ggdb,
                emu_dialog=self.services.emu_dialog,
                dialog=self.services.dialog,
                player=self.services.player,
                rom_cache=self.settings.rom_cache,
                cache_layout=self.settings.cache_layout,
                wait=self.services.abort_wait,
                game_client=emu_infos.get('game_client', ''),
                stop_screensaver=screensaver_vgm.stop_screensaver,
                exit=self.exit,
                on_started=self.retroplayer_watch.arm,
            )
            run_retroplayer(rp_ctx)
            return

        ctx = LaunchCtx(
            actset=self.software.actset,
            emu_infos=emu_infos,
            emulation=self.services.emulation,
            ggdb=self.services.ggdb,
            emu_dialog=self.services.emu_dialog,
            dialog=self.services.dialog,
            player=self.services.player,
            mame_dir=self.settings.mame_dir,
            emulation_start=self.settings.emulation_start,
            keep_video=bool(self.software.already_playing),
            stop_screensaver=screensaver_vgm.stop_screensaver,
            stop_sid=self.services.music_session.stop,
            get_screensaver_mode=screensaver_vgm.get_screensaver_mode,
            set_emulator_running=set_emulator_running,
            search_snaps=functools.partial(
                artwork_presenter.search_snaps, self.ctx.artwork_presenter),
            show_artwork=functools.partial(
                artwork_presenter.show_artwork, self.ctx.artwork_presenter),
            add_or_update_emu_output=functools.partial(
                emulator_setup.add_or_update_emu_output, self.ctx.emulator_setup),
            refresh_played=functools.partial(
                artwork_presenter.refresh_played, self.ctx.artwork_presenter),
            notify_final=functools.partial(
                emulator_setup.notify_final_launch, self.ctx.emulator_setup),
            sleep=xbmc.sleep,
            wait=self.services.abort_wait,
            on_shutdown=self.exit,
            offer_default=functools.partial(
                default_emulator.offer_default, self.ctx.default_emulator),
        )
        launch_emulator(ctx)

    # --- scans ----------------------------------------------------------

    def _scan_running(self):
        """Return whether a scan thread is alive; forget a finished one."""

        if self.scan_thread and not self.scan_thread.is_alive():
            self.scan_thread = None
        return bool(self.scan_thread)

    def _refuse_while_scanning(self):
        """Tell the user that a scan runs; True when the caller must stop."""

        if not self._scan_running():
            return False
        self.services.dialog.notification(
            tr(S.SCAN_STATUS), tr(S.SCAN_ALREADY_RUNNING),
            xbmcgui.NOTIFICATION_ERROR, 4000)
        return True

    def _start_scan(self, what):
        """Run ``update(what)`` in the scan thread."""

        self._scan_ended = False
        self.scan_thread = Thread(target=self._run_scan, args=(what,))
        self.scan_thread.start()

    def _run_scan(self, what):
        """Body of the scan thread.

        A scan that outlived ``release_resources()`` closes the databases
        itself: they are never closed under a running scan.
        """

        try:
            scan_orchestrator.update(self.ctx.scan_orchestrator, what, CORE_DATA_PATHS)
        except Exception as error:  # noqa: BLE001 - safety net of the scan thread
            error_notify.report_unexpected(
                self.services.dialog, f'scan {what}', error,
                notify=not self._resources_released)
        finally:
            with _SCAN_LOCK:
                self._scan_ended = True
                if self._close_db_after_scan:
                    xbmc.log("UMSA gui: scan ended after exit, closing database")
                    _close_database(self)

    def _handle_request(self, kind, value):
        """Run a queued request of the monitor (``self.requests``)."""

        if self._resources_released:
            return
        try:
            if kind == REQUEST_CLOSE:
                self.exit()
            elif kind == REQUEST_OPEN_SOFTWARE:
                software_selector.open_software(self.ctx.software_selector, value)
            elif kind == REQUEST_PLAY_VIDEO:
                software_selector.play_requested_video(self.ctx.software_selector, value)
        except Exception as error:  # noqa: BLE001 - safety net of the monitor
            error_notify.report_unexpected(
                self.services.dialog, 'monitor request', error,
                notify=not self._resources_released)

    def exit(self):
        self.release_resources()
        self.close()

    def release_resources(self):
        """Stop VGM and scans, close the databases; repeated calls are safe.

        ``exit()`` calls it before closing the window; ``main()`` calls it
        when Kodi closed the window without ``exit()`` (shutdown), so a
        playing VGM or a running scan does not keep the script alive.

        A scan that does not stop in time keeps the databases: its thread
        closes them when it ends (``_run_scan``).
        """

        if self._resources_released:
            return
        self._resources_released = True

        set_frontend_window(0)
        self.requests.close()
        self.gamelist_settle.cancel()

        if self._initialized:
            try:
                software_selector.save_history_position(self.ctx.software_selector)
            except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                xbmc.log(f"UMSA gui: exit: could not save the history position: {exc}",
                         xbmc.LOGERROR)

        random_music = self.services.random_music
        if random_music is not None and random_music.active:
            try:
                random_music.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                xbmc.log(f"UMSA gui: exit: could not stop random music: {exc}", xbmc.LOGERROR)

        # a window that closed before its first init has no emulation yet
        emulation = self.services.emulation
        if emulation is not None and emulation.playvgm:
            try:
                emulation.stop_vgm()
            except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                xbmc.log(f"UMSA gui: exit: could not stop VGM playback: {exc}", xbmc.LOGERROR)
            try:
                clear_vgm_info()
            except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                xbmc.log(f"UMSA gui: exit: could not clear VGM info: {exc}", xbmc.LOGERROR)

        try:
            if self.services.scans is not None:
                self.services.scans.state.request_stop()
                xbmc.log('UMSA gui: exit: requested scan stop', xbmc.LOGDEBUG)
        except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
            xbmc.log(f"UMSA gui: exit: could not request scan stop: {exc}", xbmc.LOGERROR)

        music_session = self.services.music_session
        if music_session is not None:
            try:
                music_session.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                xbmc.log(f"UMSA gui: exit: could not stop music playback: {exc}", xbmc.LOGERROR)

        scan_alive = False
        try:
            scan_thread = self.scan_thread
            if scan_thread and scan_thread.is_alive():
                try:
                    scan_thread.join(timeout=5)
                except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
                    xbmc.log(f"UMSA gui: exit: could not join scan thread: {exc}", xbmc.LOGERROR)
                scan_alive = scan_thread.is_alive()
        except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
            xbmc.log(f"UMSA gui: exit: could not inspect scan thread: {exc}", xbmc.LOGERROR)

        with _SCAN_LOCK:
            if scan_alive and not self._scan_ended:
                # never close the databases under a running scan
                self._close_db_after_scan = True
                xbmc.log(
                    "UMSA gui: exit: scan still running, its thread closes "
                    "the database", xbmc.LOGWARNING)
                return

        # databases are closed: the maintenance script may go on
        _close_database(self)


FRONTEND_REACTIVATE_TIMEOUT_S = 2.0
FRONTEND_REACTIVATE_STEP_S = 0.1


def _activate_running_instance(argv):
    """Bring the window of an already running frontend to the front.

    A software argument (``select_software <id>``) is handed to the running
    instance first. Returns True when that window became the current one and
    this start has nothing left to do. When it does not come up in time the
    published state is stale (a frontend that was killed): both properties are
    cleared and False is returned, so the caller starts a new instance. On a
    Kodi abort nothing is started either.
    """

    window_id = get_frontend_window()
    if not window_id or not is_frontend_running():
        return False
    if len(argv) > 2 and argv[1] == "select_software":
        try:
            send_software_open(int(argv[2]))
        except ValueError:
            xbmc.log("UMSA gui: invalid software selection argument", xbmc.LOGERROR)
    xbmc.executebuiltin(f"ActivateWindow({window_id})")
    monitor = xbmc.Monitor()
    waited = 0.0
    while xbmcgui.getCurrentWindowId() != window_id:
        if monitor.waitForAbort(FRONTEND_REACTIVATE_STEP_S):
            return True
        if waited >= FRONTEND_REACTIVATE_TIMEOUT_S:
            xbmc.log("UMSA gui: published frontend window did not come up, "
                     "starting a new instance", xbmc.LOGWARNING)
            set_frontend_running(False)
            set_frontend_window(0)
            return False
        waited += FRONTEND_REACTIVATE_STEP_S
    xbmc.log("UMSA gui: frontend already running, window reactivated")
    return True


def main():
    """Start Kodi UI."""

    set_log(lambda *args, level='debug': xbmc.log(' '.join(map(str, args)),
        {'debug': xbmc.LOGDEBUG, 'info': xbmc.LOGINFO, 'warning': xbmc.LOGWARNING,
         'error': xbmc.LOGERROR}
        .get(level, xbmc.LOGDEBUG)))
    if _activate_running_instance(sys.argv):
        return
    # flags of a screensaver that was killed would block every later start
    clear_stale_screensaver_state()
    gui = UMSA("umsa_estuary.xml", ADDON_PATH, "default", "1080i")
    if len(sys.argv) > 2 and sys.argv[1] == "select_software":
        try:
            gui.initial_software_id = int(sys.argv[2])
        except ValueError:
            xbmc.log("UMSA gui: invalid software selection argument", xbmc.LOGERROR)
    try:
        gui.doModal()
    finally:
        # Kodi closes the window at shutdown without exit() - and before the
        # monitor reports the abort request: always stop VGM and scans here
        # (a no-op after exit()), a non-daemon VGM thread blocks the script
        # end and with it the Kodi shutdown
        try:
            gui.release_resources()
        except Exception as exc:  # noqa: BLE001 - shutdown cleanup must not mask the original error
            xbmc.log(f"UMSA gui: cleanup after the window closed failed: {exc}",
                     xbmc.LOGERROR)
        _close_archive_cache(gui)
        # also covers windows closed without exit() (e.g. failed first start);
        # a scan that still runs clears the flag when it closed the databases
        if not gui._close_db_after_scan:
            set_frontend_running(False)
    del gui
