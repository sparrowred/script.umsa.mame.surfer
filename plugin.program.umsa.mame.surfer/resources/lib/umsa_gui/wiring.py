"""Wiring of the workflow contexts.

Every workflow module gets a context of its own: the shared building blocks
it needs (``umsa_gui.state``), the few callbacks of the window and the
contexts of the modules it calls. ``build_contexts`` creates them once.
"""

import functools
from dataclasses import dataclass

from umsa_core.database import DBMod
from umsa_core_kodi import publish_through_kodi

from . import artwork_presenter, default_emulator, software_selector
from . import gamelist as gamelist_workflows
from .artwork_presenter import ArtworkCtx
from .artwork_viewer import ArtworkViewerCtx
from .constants import M_SOURCE
from .default_emulator import DefaultEmulatorCtx
from .emulator_setup import EmulatorSetupCtx
from .filter_ui import FilterCtx
from .gamelist import GamelistUiCtx
from .gamelist_actions import GamelistActionsCtx
from .media_list import MediaCtx
from .menu import MenuCtx
from .rom_download import RomDownloadCtx
from .scan_orchestrator import ScanCtx
from .screensaver_vgm import ScreensaverCtx
from .sid_playback import SidPlaybackCtx
from .software_selector import SoftwareCtx
from .spc_playback import SpcPlaybackCtx
from .startup_import import ImportCtx
from .status_overview import StatusOverviewCtx
from .vgm_addon_playback import VgmAddonCtx
from .xml_info import XmlInfoCtx


@dataclass
class Contexts:
    """The context of every workflow module, named like its module."""

    menu: MenuCtx
    screensaver_vgm: ScreensaverCtx
    filter_ui: FilterCtx
    artwork_presenter: ArtworkCtx
    artwork_viewer: ArtworkViewerCtx
    emulator_setup: EmulatorSetupCtx
    software_selector: SoftwareCtx
    startup_import: ImportCtx
    gamelist: GamelistUiCtx
    media_list: MediaCtx
    gamelist_actions: GamelistActionsCtx
    scan_orchestrator: ScanCtx
    default_emulator: DefaultEmulatorCtx
    sid_playback: SidPlaybackCtx
    spc_playback: SpcPlaybackCtx
    status_overview: StatusOverviewCtx
    vgm_addon_playback: VgmAddonCtx
    xml_info: XmlInfoCtx
    rom_download: RomDownloadCtx


def build_contexts(*, view, services, history, software, filters, listing,  # noqa: PLR0913 - wires one context per workflow module
                   settings, settle, backlog, run_emulator, exit, start_scan,
                   refuse_while_scanning, read_settings, core_data_paths, post_request):
    """Create the contexts of all workflow modules from the shared blocks.

    ``settle`` is the ``GamelistSettle`` and ``backlog`` the software-move
    ``ActionBacklog`` of the window; ``run_emulator``,
    ``exit``, ``start_scan``, ``refuse_while_scanning`` and ``read_settings``
    are its callbacks; ``post_request`` is ``post`` of its ``RequestQueue``;
    ``core_data_paths`` are the data paths of the Core.
    """

    menu = MenuCtx(
        view=view, services=services, settings=settings, software=software, history=history,
        listing=listing, filters=filters, exit=exit, read_settings=read_settings)
    default = DefaultEmulatorCtx(
        services=services, software=software, settings=settings)
    artwork = ArtworkCtx(
        view=view, services=services, software=software, listing=listing,
        settings=settings, menu=menu,
        default_emulator_line=functools.partial(default_emulator.status_line, default))
    # a new default refreshes the text list, which the artwork context draws
    default.show_artwork = functools.partial(artwork_presenter.show_artwork, artwork)
    emulator = EmulatorSetupCtx(
        view=view, services=services, software=software, settings=settings,
        run_emulator=run_emulator)
    menu.emulator = emulator
    selector = SoftwareCtx(
        view=view, services=services, software=software, history=history,
        listing=listing, settings=settings, artwork=artwork, menu=menu,
        backlog=backlog, post_request=post_request)
    gamelist = GamelistUiCtx(
        view=view, services=services, listing=listing, software=software,
        history=history, settings=settings, settle=settle, menu=menu,
        selector=selector)
    # the media list fills the game list, the game list opens the media list
    media = MediaCtx(
        services=services, software=software, gamelist=gamelist, settings=settings)
    gamelist.media = media
    # the WIP entries of the text list open the driver list or another software
    artwork.open_driver_list = functools.partial(
        gamelist_workflows.update_gamelist, gamelist, M_SOURCE)
    artwork.open_software = functools.partial(software_selector.remember_and_select, selector)
    screensaver = ScreensaverCtx(
        view=view, services=services, settings=settings, software=software,
        emulator=emulator)
    sid = SidPlaybackCtx(services=services, gamelist=gamelist)
    spc = SpcPlaybackCtx(
        services=services, settings=settings, software=software, gamelist=gamelist)
    vgm_addon = VgmAddonCtx(software=software)
    artwork_viewer_ctx = ArtworkViewerCtx(software=software, settings=settings)
    filter_ctx = FilterCtx(
        view=view, services=services, filters=filters, listing=listing)
    scan = ScanCtx(
        view=view, services=services, settings=settings, filters=filters,
        listing=listing, start_scan=start_scan,
        refuse_while_scanning=refuse_while_scanning,
        core_data_paths=core_data_paths)
    # the menu opens the lists and dialogs of the other modules
    menu.filter_ui = filter_ctx
    menu.gamelist = gamelist
    menu.scan = scan
    menu.screensaver = screensaver
    menu.media = media
    status_overview = StatusOverviewCtx(
        services=services, core_data_paths=core_data_paths,
        open_db=lambda: DBMod(str(core_data_paths.data_dir)))
    menu.status_overview = status_overview

    return Contexts(
        menu=menu,
        screensaver_vgm=screensaver,
        filter_ui=filter_ctx,
        artwork_presenter=artwork,
        artwork_viewer=artwork_viewer_ctx,
        emulator_setup=emulator,
        software_selector=selector,
        startup_import=ImportCtx(services=services),
        gamelist=gamelist,
        media_list=media,
        gamelist_actions=GamelistActionsCtx(
            view=view, services=services, software=software, listing=listing,
            settings=settings, run_emulator=run_emulator,
            emulator=emulator, gamelist=gamelist, artwork=artwork,
            selector=selector, sid=sid, spc=spc, vgm_addon=vgm_addon,
            artwork_viewer=artwork_viewer_ctx),
        scan_orchestrator=scan,
        default_emulator=default,
        sid_playback=sid,
        spc_playback=spc,
        status_overview=status_overview,
        vgm_addon_playback=vgm_addon,
        xml_info=XmlInfoCtx(services=services, software=software, settings=settings),
        rom_download=RomDownloadCtx(
            services=services, core_data_paths=core_data_paths,
            publish=publish_through_kodi),
    )
