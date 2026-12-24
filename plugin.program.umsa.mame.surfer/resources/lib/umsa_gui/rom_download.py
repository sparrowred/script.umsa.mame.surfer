"""Download of missing ROMs in the background, from the URLs of ``romlinks.txt``.

A start that finds no file of its set offers the download instead of the
"ROM not found" error; a MAME start whose set is there but whose parent,
BIOS or device sets are missing offers them too. The archives go into the
ROM cache (Core ``umsa_core.launch.rom_links`` / ``rom_download``), a notification
tells when they are there, and the user starts again. One download per set
at a time.
"""

from __future__ import annotations

import os
import threading
import traceback
from dataclasses import dataclass, field
from typing import Callable

import xbmc
import xbmcgui
from umsa_core.abort import ShutdownRequested
from umsa_core.launch.rom_cache import CacheCopyCancelled
from umsa_core.launch.rom_download import download_all
from umsa_core.launch.rom_links import load_rom_links

from . import error_notify
from . import strings as S
from .strings import tr

NOTIFY_MS = 5000
# seconds release waits for a running download to notice the stop request
STOP_JOIN_SECONDS = 2


@dataclass
class RomDownloadCtx:
    """What the ROM download needs from the window.

    Attributes:
        services: ``dialog``, ``emulation`` (its ``emurun`` and
            ``download_plan``) and ``abort_wait``.
        core_data_paths: ``romlinks_file``.
        publish: Moves a finished download to its place (``part``, ``target``).
        running: Download thread by ``(software list, set)``.
        stop: Set when the frontend ends; running downloads stop.
        lock: Guards ``running`` and ``failed``.
        failed: ``(software list, set)`` whose download failed in this
            session; a start with the set's own file is no longer held up
            for them.
    """

    services: object = None
    core_data_paths: object = None
    publish: Callable[[str, str], None] = os.replace
    running: dict = field(default_factory=dict)
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    failed: set = field(default_factory=set)


def _notify(ctx, heading, message):
    try:
        ctx.services.dialog.notification(heading, message, xbmcgui.NOTIFICATION_INFO, NOTIFY_MS)
    except Exception as error:  # noqa: BLE001 - only a report
        xbmc.log(f"UMSA romlinks: could not show the notification {message!r}: {error}",
                 xbmc.LOGWARNING)


def offer(ctx, machine=None, set_found=False):
    """Start the download of the missing files of the set in ``emulation.emurun``.

    ``machine`` is the MAME machine of a software-list start with MAME (its
    BIOS and device sets are needed too). ``set_found``: the set's own file
    is there, only its parent, BIOS and device sets can be missing; after a
    failed download of the set in this session nothing is offered then (a
    non-merged set may not need them, and the start must not be held up
    every time).

    Returns:
        ``True`` when a download started now or still runs for the set (the
        user was told), or when the user cancelled the choice of its cache
        folder; ``False`` when there is nothing to download (no
        ``romlinks.txt``, no URL for the collection, nothing missing): the
        caller goes on as before.
    """

    emulation = ctx.services.emulation
    emurun = emulation.emurun
    key = (emurun.swl_name, emurun.set_name)
    heading = tr(S.ROM_DOWNLOAD_TITLE, emurun.set_name)
    with ctx.lock:
        thread = ctx.running.get(key)
        if thread is not None and thread.is_alive():
            _notify(ctx, heading, tr(S.ROM_DOWNLOAD_RUNNING))
            return True
        if set_found and key in ctx.failed:
            return False
    links = load_rom_links(ctx.core_data_paths.romlinks_file)
    if not links:
        return False
    try:
        plan = emulation.download_plan(links, machine)
    except CacheCopyCancelled:
        xbmc.log(f"UMSA romlinks: download for {key} cancelled", xbmc.LOGDEBUG)
        return True
    except Exception as error:  # noqa: BLE001 - no download, the caller reports the missing ROM
        xbmc.log(f"UMSA romlinks: no download plan for {key}: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGWARNING)
        return False
    if not plan:
        xbmc.log(f"UMSA romlinks: nothing to download for {key}", xbmc.LOGDEBUG)
        return False
    xbmc.log(f"UMSA romlinks: downloading {[entry.name for entry in plan]} for {key}",
             xbmc.LOGINFO)
    thread = threading.Thread(
        target=_run, args=(ctx, key, emurun.set_name, plan), name='umsa-rom-download',
        daemon=True)
    with ctx.lock:
        ctx.running[key] = thread
    # before the start: a quick download would otherwise report its end first
    started = (tr(S.ROM_DOWNLOAD_DEPENDENCIES, len(plan)) if set_found
               else tr(S.ROM_DOWNLOAD_STARTED, len(plan)))
    _notify(ctx, heading, started)
    thread.start()
    return True


def _run(ctx, key, set_name, plan):
    """Download ``plan`` (background thread) and tell the user how it ended."""

    def wait(ms):
        if ctx.stop.is_set():
            return True
        abort_wait = ctx.services.abort_wait
        return bool(abort_wait(ms)) if abort_wait is not None else False

    try:
        failed = download_all(plan, wait=wait, publish=ctx.publish)
    except ShutdownRequested:
        xbmc.log(f"UMSA romlinks: download for {key} stopped", xbmc.LOGDEBUG)
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        xbmc.log(f"UMSA romlinks: download for {key} failed: {error}\n"
                 f"{traceback.format_exc()}", xbmc.LOGERROR)
        with ctx.lock:
            ctx.failed.add(key)
        error_notify.notify_error(ctx.services.dialog, S.ROM_DOWNLOAD_FAILED, set_name,
                                  error=error)
        return
    finally:
        with ctx.lock:
            ctx.running.pop(key, None)
    if failed:
        with ctx.lock:
            ctx.failed.add(key)
        xbmc.log(f"UMSA romlinks: not downloaded for {key}: {failed}", xbmc.LOGWARNING)
        error_notify.notify_error(ctx.services.dialog, S.ROM_DOWNLOAD_FAILED, set_name,
                                  reason_id=S.REASON_NETWORK)
        return
    _notify(ctx, tr(S.ROM_DOWNLOAD_TITLE, set_name), tr(S.ROM_DOWNLOAD_DONE))


def stop(ctx):
    """Stop the running downloads; waits up to ``STOP_JOIN_SECONDS`` for each."""

    ctx.stop.set()
    with ctx.lock:
        threads = list(ctx.running.values())
    for thread in threads:
        thread.join(timeout=STOP_JOIN_SECONDS)
