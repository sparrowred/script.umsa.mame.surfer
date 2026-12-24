"""GUI-side emulator launch workflow: preparation, run, status and notifications."""

from __future__ import annotations

import os
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from umsa_core import ShutdownRequested, log
from umsa_core.background_call import CallCancelled, run_in_background
from umsa_core.game_labels import make_time_nice
from umsa_core.launch.emulation import CHDExtractionCancelled
from umsa_core.launch.emurun import new_emurun
from umsa_core.launch.preparer import RomNotFoundError
from umsa_core.launch.rom_cache import CacheCopyCancelled
from umsa_core.launch.savestates import list_savestates, with_savestate
from umsa_gui import error_notify
from umsa_gui import strings as S
from umsa_gui.strings import tr

# a shorter run is not counted as played (status.db play time and count)
PLAYTIME_MIN_SECONDS = 60


@dataclass
class LaunchCtx:
    """Data and callbacks one emulator launch needs.

    Attributes:
        wait: Abort-aware wait (``umsa_core.abort.Wait``); True when Kodi shuts down.
        on_shutdown: Called once after a shutdown request ended the launch.
        detached: Set when Kodi shut down while the emulator ran; it keeps running.
        keep_video: A video that played before UMSA started is paused, not stopped.
        media_paused: Tells whether the media in Kodi's player are paused.
        suspend_music: Ends the music of the service right before the run and
            waits for it; music in Kodi's player is paused with the other media.
        resume_music: Goes on with the next title after the run or a failed start.
        refresh_played: Reads the play status of the set again and redraws
            the text list after a recorded run.
        offer_default: Called once after a finished run with the emulator, the
            run time in seconds and whether the run succeeded.
        offer_rom_download: Called with the MAME machine of a software-list
            start with MAME (else ``None``) and ``set_found``: when no file of
            the set was found, and for MAME also when only its parent, BIOS or
            device sets may be missing; ``True`` when a download runs or the
            user cancelled it, and the launch ends here.
    """

    actset: dict = None
    emu_infos: dict = None
    emulation: Any = None
    ggdb: Any = None
    emu_dialog: Any = None
    dialog: Any = None
    player: Any = None
    mame_dir: str = ''
    emulation_start: int = 0
    keep_video: bool = False

    stop_screensaver: Callable[[], None] = lambda: None
    suspend_music: Callable[[], Any] = lambda: None
    resume_music: Callable[[], Any] = lambda: None
    media_paused: Callable[[], bool] = lambda: False
    set_emulator_running: Callable[[bool], None] = lambda flag: None
    search_snaps: Callable[[dict], Any] = lambda actset: []
    show_artwork: Callable[[str], None] = lambda kind: None
    add_or_update_emu_output: Callable[[str, str, int, list], None] = lambda out, err, code, args: None
    refresh_played: Callable[[], None] = lambda: None
    notify_final: Callable[[str, str], None] = lambda notif, name: None
    sleep: Callable[[int], None] = lambda ms: None
    wait: Callable[[int], bool] = lambda ms: False
    on_shutdown: Callable[[], None] = lambda: None
    detached: bool = False
    offer_default: Callable[[dict, int, bool], None] = lambda emu, seconds, ok: None
    offer_rom_download: Callable[..., bool] = lambda machine, set_found=False: False


def _close_emu_dialog(ctx: LaunchCtx, reason: str) -> None:
    try:
        ctx.emu_dialog.close()
    except Exception as error:  # noqa: BLE001 - a dialog failure must not block the shutdown
        log(
            f'UMSA gui: could not close emulator dialog after {reason}: '
            f'{error}', level='warning')


def _end_failed_launch(ctx: LaunchCtx) -> None:
    """Stop the screensaver and close the dialog of a failed launch.

    The caller logged the error and tells the user next.
    """

    ctx.stop_screensaver()
    _close_emu_dialog(ctx, 'launch failure')


def _average_speed(out: str) -> str:
    """Return the emulation speed of the MAME output, or ``''`` at full speed."""

    if "Average speed:" not in out:
        return ''
    # MAME prints: "Average speed: 97.51% (12 seconds)"; the text is read
    # backwards to take the last occurrence.
    rev = out[::-1]
    percent = rev[rev.find('( %') + 2:rev.find(' :deeps')][::-1]
    return '' if percent == "100.00%" else percent


def _choose_savestate(ctx: LaunchCtx) -> bool:
    """Offer the save states of the set before a MAME start.

    Adds ``-state <slot>`` to ``emurun.args`` for a chosen state.
    Returns False when the user cancelled the selection (no start).
    """

    emurun = ctx.emulation.emurun
    states = list_savestates(
        getattr(ctx.emulation, 'state_directory', ''), emurun.state_subdir)
    if not states:
        return True
    labels = [tr(S.RUN_START_WITHOUT_SAVESTATE)] + [
        tr(S.RUN_SAVESTATE_ENTRY, state.slot,
           time.strftime('%Y-%m-%d %H:%M', time.localtime(state.mtime)))
        for state in states]
    try:
        choice = ctx.dialog.select(tr(S.RUN_SELECT_SAVESTATE), labels)
    except Exception as error:  # noqa: BLE001 - a dialog failure starts without a state
        log(f'UMSA gui: save state selection failed: {error}', level='warning')
        return True
    if choice < 0:
        return False
    if choice > 0:
        slot = states[choice - 1].slot
        emurun.args = with_savestate(emurun.args, slot)
        log(f'UMSA gui: loading save state {slot!r}', level='debug')
    return True


def choose_cache_system(dialog, systems) -> str:
    """Let the user choose the Batocera system folder a set gets in the ROM cache.

    Raises:
        CacheCopyCancelled: The user closed the selection.
    """

    choice = dialog.select(tr(S.RUN_SELECT_CACHE_FOLDER), systems)
    if choice < 0:
        raise CacheCopyCancelled('selection of the ROM cache folder cancelled')
    return systems[choice]


def _choose_disc(ctx: LaunchCtx, launch_id, emu_infos) -> bool:
    """Let the user choose the CHD to start when the set has several.

    The chosen one becomes ``emurun.disc``. MAME and MARP get no selection: it
    does not change their command line.

    Returns:
        ``False`` when the launch ends: the selection was cancelled (silent)
        or the dialog failed (one notification).
    """

    emurun = ctx.emulation.emurun
    names = [disk['disk'] for disk in emurun.disks or [] if disk['disk']]
    if len(names) < 2 or emu_infos.get('exe') in ('mame', 'marp'):
        return True
    try:
        picked = ctx.dialog.select(tr(S.RUN_SELECT_CHD), names)
    except Exception as error:  # noqa: BLE001 - Kodi dialog; the launch ends with a notification
        log(f'UMSA gui: CHD selection failed: {error}', level='warning')
        _end_failed_launch(ctx)
        error_notify.notify_error(
            ctx.dialog, S.RUN_PREPARE_FAILED, emu_infos.get('name', ''), error=error)
        return False
    if picked < 0:
        log(f'UMSA gui: launch={launch_id} CHD selection cancelled', level='debug')
        ctx.stop_screensaver()
        _close_emu_dialog(ctx, 'CHD selection')
        return False
    emurun.disc = names[picked]
    return True


def _choose_extracted_file(ctx: LaunchCtx, exe: str, launch_id, emu_infos) -> bool:
    """Let the user choose the file to start when there are several.

    Offers the files of the extraction, or the archive and the files of its
    existing temp folder when the archive is started.

    Returns:
        ``False`` when the launch ends: the selection was cancelled (silent)
        or the dialog failed (one notification).
    """

    emurun = ctx.emulation.emurun
    # FS-UAE gets every disk on its command line: nothing to choose.
    if 'fs-uae' in exe.lower():
        return True
    choices = list(emurun.archive_choices or [])
    archive = isinstance(emurun.args, str) and bool(choices)
    if archive:
        choices.insert(0, os.path.basename(emurun.args))
    elif emurun.extract_files is not None and len(emurun.extract_files) > 1:
        choices = emurun.extract_files
    else:
        return True
    try:
        which_file = ctx.dialog.select(tr(S.RUN_SELECT_FILE), choices)
    except Exception as error:  # noqa: BLE001 - Kodi dialog; the launch ends with a notification
        log(f'UMSA gui: extracted file selection failed: {error}', level='warning')
        _end_failed_launch(ctx)
        error_notify.notify_error(
            ctx.dialog, S.RUN_PREPARE_FAILED, emu_infos.get('name', ''), error=error)
        return False
    if which_file < 0:
        log(f'UMSA gui: launch={launch_id} extracted file selection cancelled',
            level='debug')
        ctx.stop_screensaver()
        _close_emu_dialog(ctx, 'file selection')
        return False
    if archive and which_file == 0:
        return True
    try:
        emurun.args = os.path.join(emurun.folder, choices[which_file])
    except (KeyError, IndexError, TypeError) as error:
        log(f'UMSA gui: could not select extracted file: {error}', level='warning')
    return True


def _mame_machine(actset: dict) -> Any:
    """Return the MAME machine of a software-list set, ``None`` for an arcade or GB64 set."""

    swl_name = actset.get('swl_name') or ''
    if swl_name == 'mame' or swl_name.startswith('gb64_'):
        return None
    return actset.get('machine_name')


def _rom_download_started(ctx: LaunchCtx, launch_id, machine, dependencies=False) -> bool:
    """Offer the download of the missing files of the set; True ends the launch.

    Without a file of the set the download of the set is offered;
    ``dependencies`` (MAME) also offers missing parent, BIOS and device sets
    of a set whose own file is there. The start goes on as before when
    nothing can be downloaded.
    """

    emurun = ctx.emulation.emurun
    set_found = bool(emurun.zips or emurun.chds)
    if set_found and not dependencies:
        return False
    if not ctx.offer_rom_download(machine, set_found=set_found):
        return False
    missing = 'parent/BIOS sets' if set_found else 'ROM'
    log(f'UMSA gui: launch={launch_id} no {missing} of {emurun.swl_name!r}/'
        f'{emurun.set_name!r}, start ends with the offered download', level='info')
    ctx.stop_screensaver()
    _close_emu_dialog(ctx, 'ROM download')
    return True


def _mame_ready(ctx: LaunchCtx, launch_id) -> bool:
    """Offer the download of a missing set or its parent/BIOS, then the save states; False ends the launch."""

    if _rom_download_started(ctx, launch_id, _mame_machine(ctx.actset), dependencies=True):
        return False
    if not _choose_savestate(ctx):
        log(f'UMSA gui: launch={launch_id} save state selection cancelled', level='debug')
        ctx.stop_screensaver()
        _close_emu_dialog(ctx, 'save state selection')
        return False
    return True


def _end_without_rom(ctx: LaunchCtx, launch_id, emu_infos) -> None:
    """End a launch without a file of the set: its download runs, else tell the user."""

    if _rom_download_started(ctx, launch_id, None):
        return
    log(f'UMSA gui: launch={launch_id} emulator preparation stopped: '
        f'ROM/CHD not found for {ctx.actset.get("swl_name")!r}/'
        f'{ctx.actset.get("name")!r}', level='warning')
    _end_failed_launch(ctx)
    error_notify.notify_error(
        ctx.dialog, S.RUN_PREPARE_FAILED, emu_infos.get('name', ''),
        reason_id=S.RUN_ROM_NOT_FOUND)


def _suspend_music(ctx: LaunchCtx) -> None:
    """End the music of the service before the run; a failure is logged and the launch goes on."""

    try:
        ctx.suspend_music()
    except Exception as error:  # noqa: BLE001 - Kodi call; the launch goes on, logged
        log(f'UMSA gui: could not stop the music before emulator launch: {error}',
            level='warning')


def _resume_music(ctx: LaunchCtx) -> None:
    try:
        ctx.resume_music()
    except Exception as error:  # noqa: BLE001 - Kodi call; must not hide the run result, logged
        log(f'UMSA gui: could not resume the music after emulator run: {error}',
            level='warning')


def _pause_media(ctx: LaunchCtx) -> bool:
    """Stop a video of UMSA or pause the other media (also UMSA music in Kodi's player) before the run.

    ``pause()`` toggles, so media the user has paused are left alone.

    Returns:
        ``True`` when media were paused here and are to be resumed.
    """

    try:
        video = ctx.player.isPlayingVideo()
        if video and not ctx.keep_video:
            ctx.player.stop()
        elif (video or ctx.player.isPlayingAudio()) and not ctx.media_paused():
            ctx.player.pause()
            return True
    except Exception as error:  # noqa: BLE001 - Kodi player call; the launch goes on, logged
        log(
            f'UMSA gui: could not pause media before emulator launch: {error}',
            level='warning')
    return False


def _resume_media(ctx: LaunchCtx) -> None:
    """Resume the media paused for the run, unless they ended or play again."""

    try:
        if ((ctx.player.isPlayingVideo() or ctx.player.isPlayingAudio())
                and ctx.media_paused()):
            ctx.player.pause()
    except Exception as error:  # noqa: BLE001 - Kodi player call; must not hide the run result, logged
        log(
            f'UMSA gui: could not resume media after emulator run: {error}',
            level='warning')


def _show_emulator_output(ctx: LaunchCtx, out: str, err: str, exit_code: int) -> None:
    """Show command line, exit code and captured output of a failed run in the text list."""

    try:
        emurun = ctx.emulation.emurun
        args = [emurun.args] if isinstance(emurun.args, str) else list(emurun.args or [])
        if emurun.emu_exe:
            args.insert(0, emurun.emu_exe)
        ctx.add_or_update_emu_output(out or '', err or '', int(exit_code), args)
    except Exception as error:  # noqa: BLE001 - output window is optional; must not hide the run result
        log(
            f'UMSA gui: could not show emulator output: {error}',
            level='warning')


def _launch_emulator(ctx: LaunchCtx) -> None:  # noqa: C901, PLR0912, PLR0915 - one branch per launch kind
    """Run the launch workflow of every emulator except RetroPlayer."""

    emu_infos = ctx.emu_infos or {}
    launch_id = uuid4().hex[:8]

    try:
        ctx.emu_dialog.create(
            tr(S.RUN_TITLE, emu_infos.get('name', '')), tr(S.RUN_WARM_UP))
    except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
        log(
            f'UMSA gui: could not create emulator progress dialog: {error}',
            level='warning')
    ctx.stop_screensaver()

    ctx.emulation.emurun = new_emurun(
        ctx.actset, ctx.ggdb.games if ctx.ggdb else None, ctx.emulation_start,
        ctx.mame_dir, launch_id, dats=ctx.ggdb.dats if ctx.ggdb else None,
        hash_paths=ctx.emulation.mame_ini.get('hashpath', []))
    log(
        f'UMSA gui: launch={launch_id} selected emulator='
        f'{emu_infos.get("name", "")!r} exe={emu_infos.get("exe", "")!r} '
        f'swl={ctx.actset.get("swl_name")!r} set={ctx.actset.get("name")!r} '
        f'description={ctx.actset.get("gamename")!r} '
        f'mode={ctx.emulation_start} zip_setting={emu_infos.get("zip")!r}',
        level='debug',
    )

    exe = emu_infos.get('exe', '') or ''
    if (exe in ('mame', 'marp')
            and not (getattr(ctx.emulation, 'mame_exe', '') or '').strip()):
        log(f'UMSA gui: launch={launch_id} MAME executable not configured and '
            f'not found; set mame_exe in the Core settings', level='error')
        _end_failed_launch(ctx)
        error_notify.notify_error(
            ctx.dialog, S.RUN_START_FAILED, emu_infos.get('name', ''),
            reason_id=S.REASON_MAME_MISSING)
        return

    if not _choose_disc(ctx, launch_id, emu_infos):
        return

    # A preparation failure is reported here and ends the launch.
    try:
        if 'exodos' in exe:
            try:
                ctx.emu_dialog.update(10, tr(S.RUN_SEARCHING_SHELLSCRIPT))
            except Exception as dialog_error:  # noqa: BLE001 - a dialog that only shows progress
                log(
                    f'UMSA gui: could not update emulator progress: {dialog_error}',
                    level='debug')
            ctx.emulation.prepare_exodos_run(emu_infos)
        elif exe == "marp":
            try:
                ctx.emu_dialog.update(20, tr(S.RUN_DOWNLOAD_REPLAY))
            except Exception as dialog_error:  # noqa: BLE001 - a dialog that only shows progress
                log(
                    f'UMSA gui: could not update emulator progress: {dialog_error}',
                    level='debug')
            run_in_background(
                lambda: ctx.emulation.prepare_marp_run(emu_infos),
                wait=ctx.wait, is_cancelled=ctx.emu_dialog.iscanceled)
        elif exe == "mame":
            ctx.emulation.prepare_mame_run(
                ctx.ggdb, ctx.actset, dialog=ctx.emu_dialog, wait=ctx.wait)
        else:
            ctx.emulation.other_emulator(
                emu_infos, sleep=ctx.sleep, dialog=ctx.emu_dialog,
                wait=ctx.wait)
    except ShutdownRequested:
        log(
            f'UMSA gui: launch={launch_id} Kodi shuts down, emulator '
            f'preparation stopped', level='warning')
        _close_emu_dialog(ctx, 'shutdown')
        ctx.on_shutdown()
        return
    except (CHDExtractionCancelled, CacheCopyCancelled, CallCancelled):
        log(
            f'UMSA gui: launch={launch_id} extraction, cache copy or download cancelled for '
            f'{ctx.actset.get("swl_name")!r}/{ctx.actset.get("name")!r}',
            level='debug')
        ctx.stop_screensaver()
        _close_emu_dialog(ctx, 'cancellation')
        return
    except RomNotFoundError:
        _end_without_rom(ctx, launch_id, emu_infos)
        return
    except Exception as prepare_error:  # noqa: BLE001 - reported to the user
        log(
            f'UMSA gui: launch={launch_id} emulator preparation failed '
            f'for {ctx.actset.get("swl_name")!r}/'
            f'{ctx.actset.get("name")!r} with '
            f'{emu_infos.get("name", "")!r}: {prepare_error}\n'
            f'{traceback.format_exc()}',
            level='error')
        _end_failed_launch(ctx)
        error_notify.notify_error(
            ctx.dialog, S.RUN_PREPARE_FAILED, emu_infos.get('name', ''),
            error=prepare_error)
        return

    if exe == "mame":
        if not _mame_ready(ctx, launch_id):
            return
    elif ('exodos' not in exe and exe != "marp"
            and not _choose_extracted_file(ctx, exe, launch_id, emu_infos)):
        return

    _suspend_music(ctx)
    media_paused = _pause_media(ctx)

    try:
        ctx.emu_dialog.update(50, tr(S.RUN_RUNNING))
    except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
        log(
            f'UMSA gui: could not update emulator progress: {error}',
            level='debug')
    ctx.sleep(100)
    emurun = ctx.emulation.emurun
    uses_process_runner = emurun.emulation_start in (0, 1)
    ctx.set_emulator_running(True)
    out = ''
    err = ''
    start = time.time()
    try:
        try:
            log(
                f'UMSA gui: launch={launch_id} starting emulator='
                f'{emu_infos.get("name", "")!r} '
                f'mode={emurun.emulation_start}',
                level='debug')
            if uses_process_runner:
                ctx.emulation.start_managed_process(
                    capture_output=(emurun.emulation_start == 1)
                )
            else:
                ctx.emulation.run()
        except Exception as error:  # noqa: BLE001 - reported to the user
            # ProcessLaunchError (reason) and e.g. a TypeError of the terminal
            log(
                f'UMSA gui: launch={launch_id} '
                f'{emu_infos.get("name", "")} launch failed: {error}\n'
                f'{traceback.format_exc()}',
                level='error')
            _end_failed_launch(ctx)
            error_notify.notify_error(
                ctx.dialog, S.RUN_START_FAILED, emu_infos.get('name', ''),
                error=error)
            return
        try:
            out, err = ctx.emulation.wait_for_completion(
                dialog=ctx.emu_dialog, sleep=ctx.sleep, wait=ctx.wait)
        except ShutdownRequested:
            # the emulator keeps running; nothing is recorded or shown
            ctx.detached = True
            log(
                f'UMSA gui: launch={launch_id} Kodi shuts down, emulator '
                f'{emu_infos.get("name", "")!r} left running', level='warning')
            _close_emu_dialog(ctx, 'shutdown')
    finally:
        ctx.set_emulator_running(False)
        if not ctx.detached:
            if media_paused:
                _resume_media(ctx)
            _resume_music(ctx)
    if ctx.detached:
        ctx.on_shutdown()
        return

    end = time.time()
    try:
        ctx.emu_dialog.update(75, tr(S.RUN_STOPPED))
    except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
        log(
            f'UMSA gui: could not update emulator progress: {error}',
            level='debug')
    notif = tr(
        S.RUN_PLAYED,
        make_time_nice(end - start))
    ctx.stop_screensaver()

    percent = _average_speed(out)
    if percent:
        notif += f" - {percent}"

    exit_code = None
    if uses_process_runner:
        try:
            st = ctx.emulation.managed_process_status()
            exit_code = getattr(st, 'exit_code', None)
        except Exception as error:  # noqa: BLE001 - exit status is optional; logged and treated as unknown
            log(
                f'UMSA gui: launch={launch_id} could not read emulator exit '
                f'status: {error}',
                level='warning')
            exit_code = None
    log(
        f'UMSA gui: launch={launch_id} emulator run completed: '
        f'emulator={emu_infos.get("name", "")!r} '
        f'swl={ctx.actset.get("swl_name")!r} set={ctx.actset.get("name")!r} '
        f'mode={emurun.emulation_start} '
        f'duration={end - start:.3f}s managed_exit_code={exit_code!r}',
        level='debug')

    try:
        if emu_infos.get('exe') != "marp":
            recorded = False
            if int(end - start) > PLAYTIME_MIN_SECONDS:
                try:
                    ctx.ggdb.status.write_status_after_play(ctx.actset.get('id'), int(end - start))
                    recorded = True
                except Exception as error:  # noqa: BLE001 - play time is optional; must not hide the run result
                    log(
                        f'UMSA gui: could not record emulator play time: {error}',
                        level='warning')
            if emu_infos.get('exe') == "mame":
                ctx.sleep(100)
                try:
                    ctx.actset['localsnaps'] = ctx.search_snaps(ctx.actset)
                except Exception as error:  # noqa: BLE001 - snapshot refresh after the run; logged
                    log(
                        f'UMSA gui: could not search snapshots after emulator '
                        f'run: {error}', level='warning')
                try:
                    ctx.show_artwork('set')
                except Exception as error:  # noqa: BLE001 - Kodi artwork call after the run; logged
                    log(
                        f'UMSA gui: could not show artwork after emulator run: '
                        f'{error}', level='warning')
            if recorded:
                try:
                    ctx.refresh_played()
                except Exception as error:  # noqa: BLE001 - statistics display after the run; logged
                    log(
                        f'UMSA gui: could not refresh the play statistics: {error}',
                        level='warning')
    except Exception as error:  # noqa: BLE001 - post-run bookkeeping must not hide the run result
        log(
            f'UMSA gui: could not finalize emulator status: {error}',
            level='warning')

    if exit_code:
        # after the statistics: they fill the text list again
        _show_emulator_output(ctx, out, err, exit_code)
        notif += f"\n{tr(S.RUN_SEE_OUTPUT)}"

    try:
        ctx.notify_final(notif, emu_infos.get('name', ''))
    except Exception as error:  # noqa: BLE001 - Kodi notification at the end of the run; logged
        log(
            f'UMSA gui: could not show final emulator notification: {error}',
            level='warning')

    try:
        ctx.offer_default(emu_infos, int(end - start), exit_code in (0, None))
    except Exception as error:  # noqa: BLE001 - optional question after the run; logged
        log(
            f'UMSA gui: could not offer the default emulator: {error}',
            level='warning')


def launch_emulator(ctx: LaunchCtx) -> None:
    """Run the launch workflow and release launch-owned symlinks.

    The symlinks are kept only when Kodi shut down while the emulator ran:
    the emulator is left running and still uses them.
    """

    try:
        _launch_emulator(ctx)
    finally:
        if ctx.detached:
            # the still running emulator uses the launch symlinks
            log(
                'UMSA gui: emulator left running at shutdown, launch '
                'symlinks are kept', level='warning')
        else:
            cleanup = getattr(ctx.emulation, 'after_run', None)
            if callable(cleanup):
                # a cleanup failure must not hide the report of the launch
                try:
                    cleanup()
                except Exception as error:  # noqa: BLE001 - only logged
                    log(f'UMSA gui: cleanup after the emulator run failed: '
                        f'{error}\n{traceback.format_exc()}', level='warning')
