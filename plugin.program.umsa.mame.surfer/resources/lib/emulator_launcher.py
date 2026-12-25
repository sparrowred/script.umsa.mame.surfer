"""Start of an emulator in the frontend: dialogs, texts, music and media around the Core launch.

What is prepared, asked and recorded is ``umsa_core.launch.workflow``. The
music and the media of Kodi rest during the run, and one place turns the
result into what the user sees.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from umsa_core import log
from umsa_core.game_labels import make_time_nice
from umsa_core.launch import workflow
from umsa_core.launch.rom_cache import CacheCopyCancelled
from umsa_gui import error_notify
from umsa_gui import strings as S
from umsa_gui.strings import tr

# progress of the preparation steps: percent, text
_STEPS = {
    workflow.STEP_SEARCH_SCRIPT: (10, S.RUN_SEARCHING_SHELLSCRIPT),
    workflow.STEP_DOWNLOAD_REPLAY: (20, S.RUN_DOWNLOAD_REPLAY),
}


@dataclass
class LaunchCtx:
    """Data and callbacks one emulator launch needs.

    Attributes:
        wait: Abort-aware wait (``umsa_core.abort.Wait``); True when Kodi shuts down.
        on_shutdown: Called once after a shutdown request ended the launch.
        keep_video: A video that played before UMSA started is paused, not stopped.
        media_paused: Tells whether the media in Kodi's player are paused.
        suspend_music: Ends the music of the service right before the run and
            waits for it; music in Kodi's player is paused with the other media.
        resume_music: Goes on with the next title after the run or a failed start.
        refresh_played: Reads the play status of the set again and redraws
            the text list after a recorded run.
        offer_default: Called once after a finished run with the emulator, the
            run time in seconds and whether the run succeeded.
        offer_rom_download: ``LaunchUi.offer_download``.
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
    offer_default: Callable[[dict, int, bool], None] = lambda emu, seconds, ok: None
    offer_rom_download: Callable[..., bool] = lambda machine, set_found=False: False


def choose_cache_system(dialog, systems) -> str:
    """Let the user choose the Batocera system folder a set gets in the ROM cache.

    Raises:
        CacheCopyCancelled: The user closed the selection.
    """

    choice = dialog.select(tr(S.RUN_SELECT_CACHE_FOLDER), systems)
    if choice < 0:
        raise CacheCopyCancelled('selection of the ROM cache folder cancelled')
    return systems[choice]


def _progress(ctx: LaunchCtx, percent: int, text_id: int) -> None:
    try:
        ctx.emu_dialog.update(percent, tr(text_id))
    except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
        log(f'UMSA gui: could not update emulator progress: {error}', level='debug')


def _close_emu_dialog(ctx: LaunchCtx) -> None:
    try:
        ctx.emu_dialog.close()
    except Exception as error:  # noqa: BLE001 - a dialog failure must not block the shutdown
        log(f'UMSA gui: could not close emulator dialog: {error}', level='warning')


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


class _KodiUi(workflow.LaunchUi):
    """Dialogs, progress, music and media of Kodi during a launch."""

    def __init__(self, ctx: LaunchCtx) -> None:
        self._ctx = ctx
        self._media_paused = False
        self.progress = ctx.emu_dialog

    def _select(self, heading, options):
        picked = self._ctx.dialog.select(heading, options)
        return None if picked < 0 else picked

    def step(self, name):
        _progress(self._ctx, *_STEPS[name])

    def choose_disc(self, names):
        return self._select(tr(S.RUN_SELECT_CHD), names)

    def choose_file(self, names):
        return self._select(tr(S.RUN_SELECT_FILE), names)

    def choose_savestate(self, states):
        labels = [tr(S.RUN_START_WITHOUT_SAVESTATE)] + [
            tr(S.RUN_SAVESTATE_ENTRY, state.slot,
               time.strftime('%Y-%m-%d %H:%M', time.localtime(state.mtime)))
            for state in states]
        try:
            return self._select(tr(S.RUN_SELECT_SAVESTATE), labels)
        except Exception as error:  # noqa: BLE001 - a dialog failure starts without a state
            log(f'UMSA gui: save state selection failed: {error}', level='warning')
            return 0

    def offer_download(self, machine, set_found):
        return self._ctx.offer_rom_download(machine, set_found=set_found)

    def before_run(self):
        ctx = self._ctx
        _suspend_music(ctx)
        self._media_paused = _pause_media(ctx)
        _progress(ctx, 50, S.RUN_RUNNING)
        ctx.sleep(100)
        ctx.set_emulator_running(True)

    def after_run(self, shutdown):
        ctx = self._ctx
        ctx.set_emulator_running(False)
        if not shutdown:
            if self._media_paused:
                _resume_media(ctx)
            _resume_music(ctx)


def _refresh_set(ctx: LaunchCtx, recorded: bool) -> None:
    """Show the new snapshots of a MAME run and the new play statistics."""

    if ctx.emu_infos.get('exe') == 'mame':
        ctx.sleep(100)
        try:
            ctx.actset['localsnaps'] = ctx.search_snaps(ctx.actset)
        except Exception as error:  # noqa: BLE001 - snapshot refresh after the run; logged
            log(f'UMSA gui: could not search snapshots after emulator run: {error}',
                level='warning')
        try:
            ctx.show_artwork('set')
        except Exception as error:  # noqa: BLE001 - Kodi artwork call after the run; logged
            log(f'UMSA gui: could not show artwork after emulator run: {error}',
                level='warning')
    if recorded:
        try:
            ctx.refresh_played()
        except Exception as error:  # noqa: BLE001 - statistics display after the run; logged
            log(f'UMSA gui: could not refresh the play statistics: {error}',
                level='warning')


def _show_finished(ctx: LaunchCtx, result: workflow.LaunchResult) -> None:
    """Show a run that ended: new pictures and statistics, output of an error, the played time."""

    _progress(ctx, 75, S.RUN_STOPPED)
    ctx.stop_screensaver()
    _refresh_set(ctx, result.recorded)
    notif = tr(S.RUN_PLAYED, make_time_nice(result.seconds))
    if result.speed:
        notif += f" - {result.speed}"
    if result.exit_code:
        # after the statistics: they fill the text list again
        try:
            ctx.add_or_update_emu_output(
                result.out, result.err, result.exit_code, list(result.command))
        except Exception as error:  # noqa: BLE001 - output window is optional; must not hide the run result
            log(f'UMSA gui: could not show emulator output: {error}', level='warning')
        notif += f"\n{tr(S.RUN_SEE_OUTPUT)}"

    try:
        ctx.notify_final(notif, ctx.emu_infos.get('name', ''))
    except Exception as error:  # noqa: BLE001 - Kodi notification at the end of the run; logged
        log(f'UMSA gui: could not show final emulator notification: {error}',
            level='warning')
    try:
        ctx.offer_default(ctx.emu_infos, int(result.seconds), result.exit_code in (0, None))
    except Exception as error:  # noqa: BLE001 - optional question after the run; logged
        log(f'UMSA gui: could not offer the default emulator: {error}', level='warning')


def _show_result(ctx: LaunchCtx, result: workflow.LaunchResult) -> None:
    """Close the progress dialog and report the launch: a failure in one notification, a cancelled one not at all."""

    if result.state == workflow.FINISHED:
        # closes the dialog with the final notification
        _show_finished(ctx, result)
        return
    if result.state == workflow.SHUTDOWN:
        _close_emu_dialog(ctx)
        ctx.on_shutdown()
        return
    ctx.stop_screensaver()
    _close_emu_dialog(ctx)
    name = ctx.emu_infos.get('name', '')
    if result.state == workflow.PREPARE_FAILED:
        error_notify.notify_error(ctx.dialog, S.RUN_PREPARE_FAILED, name, error=result.error)
    elif result.state == workflow.START_FAILED:
        error_notify.notify_error(ctx.dialog, S.RUN_START_FAILED, name, error=result.error)
    elif result.state == workflow.RUN_FAILED:
        error_notify.notify_error(ctx.dialog, S.RUN_FAILED, name, error=result.error)


def launch_emulator(ctx: LaunchCtx) -> None:
    """Start every emulator except RetroPlayer, wait for its end and report the result."""

    try:
        ctx.emu_dialog.create(
            tr(S.RUN_TITLE, ctx.emu_infos.get('name', '')), tr(S.RUN_WARM_UP))
    except Exception as error:  # noqa: BLE001 - a dialog that only shows progress
        log(f'UMSA gui: could not create emulator progress dialog: {error}',
            level='warning')
    ctx.stop_screensaver()
    job = workflow.LaunchJob(
        emulation=ctx.emulation, db=ctx.ggdb, actset=ctx.actset, emu_infos=ctx.emu_infos,
        mame_dir=ctx.mame_dir, emulation_start=ctx.emulation_start, wait=ctx.wait)
    _show_result(ctx, workflow.launch(job, _KodiUi(ctx)))
