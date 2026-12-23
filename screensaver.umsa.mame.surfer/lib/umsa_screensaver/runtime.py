"""Kodi runtime and lifecycle for the standalone screensaver add-on."""

import traceback

import xbmc
import xbmcgui
from umsa_core import set_log
from umsa_core.database import DBMod
from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.screensaver_request import REQUEST_MODE_ROTATION, decode_request
from umsa_core.window_properties import FRONTEND_ADDON_ID
from umsa_core_kodi import (
    get_archive_cache,
    get_core_data_paths,
    get_core_settings,
    is_emulator_running,
    is_frontend_running,
    send_software_open,
    set_screensaver_manual,
)

from . import strings as S
from .availability import REASON_NO_VIDEOS, AvailabilityError, plan_request
from .constants import (
    DPMS_ACTIVE_CONDITION,
    MODE_PROPERTY,
    MODE_STARTING,
    RUNNING_PROPERTY,
    WINDOW_ID,
)
from .strings import tr
from .ui import Monitor, notify_user


class ScreensaverRuntime:
    """Own screensaver settings, Core database access, and run lifecycle."""

    def __init__(self):
        self.ggdb = None
        self.monitor = None
        self.settings_folder = None
        self.nonmame = {}
        self.core_settings = None
        self.artwork_roots = {}
        self.archive_cache = None

    def _nonmame_roots(self):
        """Return the configured non-MAME roots for artwork path resolution."""

        settings = get_core_settings()
        self.core_settings = settings
        nonmame = settings.nonmame
        self.nonmame = nonmame
        return nonmame

    def _artwork_roots(self):
        """Store and return the configured folder of every artwork source.

        Read after ``_nonmame_roots()``, from the same Core settings.
        """

        self.artwork_roots = self.core_settings.artwork_roots()
        return self.artwork_roots

    def open_software(self, software_id):
        """Open the currently displayed software in the Games frontend."""

        try:
            software_id = int(software_id)
        except (TypeError, ValueError):
            xbmc.log(
                f"UMSA Screensaver: invalid software id: {software_id!r}",
                xbmc.LOGWARNING,
            )
            return

        if is_frontend_running():
            xbmc.log(
                f"UMSA Screensaver: reusing running GUI for software {software_id}",
                xbmc.LOGDEBUG,
            )
            send_software_open(software_id)
        else:
            xbmc.log(
                f"UMSA Screensaver: starting GUI for software {software_id}",
                xbmc.LOGDEBUG,
            )
            # The frontend starts asynchronously and treats flags it finds as
            # left behind by a killed screensaver; the "finally" of _run clears
            # them again (idempotent).
            window = xbmcgui.Window(WINDOW_ID)
            window.clearProperty(MODE_PROPERTY)
            window.clearProperty(RUNNING_PROPERTY)
            set_screensaver_manual(False)
            xbmc.executebuiltin(
                f"RunScript({FRONTEND_ADDON_ID},select_software,{software_id})")

    def run_automatic(self):
        self._run()

    def run_script(self, arguments):
        """Start the requested screensaver mode after validating its payload."""

        try:
            request = decode_request(arguments)
        except ValueError as error:
            xbmc.log(f"UMSA Screensaver: invalid launch request: {error}", xbmc.LOGERROR)
            return
        self._run(request)

    def _open_library(self):
        """Open the databases and the archive cache with the last used filter."""

        self.ggdb = DBMod(self.settings_folder, self._nonmame_roots())
        # Rows of a moved folder cannot be resolved until the next artwork scan.
        self.ggdb.art_queries.set_source_roots(self._artwork_roots())
        self.archive_cache = get_archive_cache(self.core_settings)
        self.ggdb.art_queries.set_archive_cache(self.archive_cache)
        self.ggdb.ensure_default_filter()
        start_filter = self.ggdb.history.last_used_filter() or DEFAULT_FILTER_NAME
        self.ggdb.gamelist.define_filter(self.ggdb.history.load_filter_selections(start_filter))
        self.ggdb.gamelist.set_filter_enabled(True)

    def _run(self, request=None):
        window = xbmcgui.Window(WINDOW_ID)
        if window.getProperty(RUNNING_PROPERTY):
            xbmc.log("UMSA Screensaver: another screensaver instance is active", xbmc.LOGWARNING)
            return
        # An external emulator must not be interrupted by the screensaver.
        if is_emulator_running():
            xbmc.log("UMSA saver: emulator running, not starting", xbmc.LOGINFO)
            return
        # Nobody sees a saver on a sleeping display; it would only read the share.
        if xbmc.getCondVisibility(DPMS_ACTIVE_CONDITION):
            xbmc.log("UMSA saver: display sleeps (DPMS), not starting", xbmc.LOGINFO)
            return

        manual = request is not None
        if manual:
            set_screensaver_manual(True)

        window.setProperty(RUNNING_PROPERTY, "true")
        window.setProperty(MODE_PROPERTY, MODE_STARTING)
        try:
            set_log(lambda *args, level="debug": xbmc.log(
                " ".join(map(str, args)),
                {
                    "debug": xbmc.LOGDEBUG,
                    "info": xbmc.LOGINFO,
                    "warning": xbmc.LOGWARNING,
                    "error": xbmc.LOGERROR,
                }.get(level, xbmc.LOGDEBUG),
            ))
            self.core_data_paths = get_core_data_paths(create=True)
            self.settings_folder = self.core_data_paths.data_dir
            if not self.core_data_paths.umsa_db.is_file():
                xbmc.log(
                    "UMSA Screensaver: UMSA database is missing from the Core data directory",
                    xbmc.LOGWARNING,
                )
                return

            unknown_art_types = set()
            try:
                self._open_library()
                if manual and request["art_types"] is not None:
                    unknown_art_types = (
                        set(request["art_types"]) - set(self.ggdb.artwork.get_art_types()))
            except Exception:  # noqa: BLE001 - reported; the start ends here
                xbmc.log(
                    f"UMSA Screensaver: could not start\n{traceback.format_exc()}",
                    xbmc.LOGERROR)
                # after an idle start nobody sits in front of the screen
                if manual:
                    notify_user(tr(S.START_FAILED))
                return
            if unknown_art_types:
                xbmc.log(
                    f"UMSA Screensaver: ignoring request with unknown artwork types {sorted(unknown_art_types)}",
                    xbmc.LOGERROR,
                )
                notify_user(tr(S.UNKNOWN_ART_TYPES))
                return
            self.monitor = Monitor(itself=self)
            if request is None:
                self.monitor.startme()
            else:
                self._start_request(request, window, self.monitor)
        finally:
            # Kodi may close the saver window without Saver.close().
            if self.monitor is not None:
                self.monitor.saver.close_overlay()
                self.monitor.saver.restore_video_sound()
            # Also covers an instance that kept running after Kodi woke it.
            inhibited = self.monitor is not None and getattr(
                self.monitor, 'inhibits_kodi_screensaver', False)
            if manual or inhibited:
                set_screensaver_manual(False)
            try:
                if self.ggdb is not None:
                    self.ggdb.close()
            finally:
                if self.archive_cache is not None:
                    self.archive_cache.close()
                window.clearProperty(MODE_PROPERTY)
                window.clearProperty(RUNNING_PROPERTY)

    def _start_request(self, request, window, monitor):
        """Start the explicitly requested screensaver mode.

        The rotation request starts like the idle start and rotates the modes,
        also when the rotation setting is off. Any other request only starts
        when the artwork database has something to show. The video mode
        falls back to an artwork mode; any other mode does not start without
        artwork.
        """

        if request["mode"] == REQUEST_MODE_ROTATION:
            monitor.start_planned(rotate=True)
            return
        saver = monitor.saver
        configured = list(saver.settings.get('type') or [])
        try:
            plan = plan_request(
                self.ggdb,
                request["mode"],
                request["art_types"],
                configured=configured)
        except AvailabilityError as error:
            xbmc.log(
                f"UMSA Screensaver: artwork check failed: {error}",
                xbmc.LOGERROR)
            saver.notify_user(tr(S.ARTWORK_CHECK_FAILED))
            return
        if not plan.ok:
            monitor.report_no_content(plan)
            return
        if plan.reason == REASON_NO_VIDEOS:
            xbmc.log(
                "UMSA Screensaver: no videosnap available, "
                f"using the {plan.mode} mode instead",
                xbmc.LOGWARNING)
            saver.notify_user(tr(S.NO_VIDEOS))
        # A fallback mode uses its own artwork types, not those of the request.
        saver.running = plan.mode
        saver.art_types = request["art_types"] if plan.mode == request["mode"] else None
        window.setProperty(MODE_PROPERTY, saver.running)
        saver.doModal()
