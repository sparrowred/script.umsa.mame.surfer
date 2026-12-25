"""Show what plays and pass the keys on until the music ends."""

from __future__ import annotations

import queue
import re

from umsa_core.music.controller import NOTICE_PLAY_FAILED, MusicState
from umsa_core.music.kinds import KIND_VGM
from umsa_core.music.playlist import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_FAILED,
    NOTICE_FAVORITE_REMOVED,
    NOTICE_NO_FAVORITES,
    NOTICE_NOTHING_FOUND,
)
from umsa_core.window_properties import (
    VGM_ACTION_NEXT,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

from ..terminal.keys import Keys
from ..terminal.output import ProgressLine, say

POLL_SECONDS = 0.1
# a notice may follow the state that reports the end
LAST_NOTICE_SECONDS = 0.3
KEY_HELP = 'n or space: next, f: favourite, + and -: volume (VGM), q: quit'
_NOTICES = {
    NOTICE_FAVORITE_ADDED: 'favourite saved',
    NOTICE_FAVORITE_EXISTS: 'is a favourite already',
    NOTICE_FAVORITE_REMOVED: 'favourite removed',
    NOTICE_FAVORITE_FAILED: 'the favourite could not be changed',
    NOTICE_NO_FAVORITES: 'there are no favourites',
    NOTICE_NOTHING_FOUND: 'nothing was found that can play',
    NOTICE_PLAY_FAILED: 'the title could not be played',
}
# the music did not end because the user or the last track ended it
_FAILURES = (NOTICE_NOTHING_FOUND, NOTICE_NO_FAVORITES, NOTICE_PLAY_FAILED)
_VOLUME_KEYS = {'+': VGM_ACTION_VOLUME_UP, '-': VGM_ACTION_VOLUME_DOWN}
# the countdown of the music info: Song "Stage" from "Game" -02:41 (+1.5 dB auto)
_COUNTDOWN = re.compile(r' -\d+:\d\d(?: \([^)]*\))?$')


class Playback:
    """One run of music in the terminal.

    :meth:`publish` and :meth:`notice` are the callbacks of the ``MusicPlayer``;
    they only fill a queue, :meth:`run` prints in the main thread.
    """

    def __init__(self) -> None:
        self._events: queue.Queue = queue.Queue()
        self._line = ProgressLine()
        self._state: MusicState | None = None
        self._title = ''
        self._ended = False
        self._failed = False

    def publish(self, state) -> None:
        self._events.put(state)

    def notice(self, event, **_data) -> None:
        self._events.put(event)

    def run(self, player, start, interrupt) -> bool:
        """Call ``start()`` and show the music until it ends, ``q`` or a signal of ``interrupt``.

        Returns:
            Whether the music ended by the user or after its last track, not by a failure.
        """

        try:
            with Keys() as keys:
                if keys.active:
                    say(KEY_HELP)
                if not start():
                    return False
                while not self._ended:
                    if interrupt.pressed() or self._press(player, keys.read(POLL_SECONDS)):
                        return True
                    self._drain(0)
                self._drain(LAST_NOTICE_SECONDS)
        finally:
            self._line.end()
        return bool(self._title) and not self._failed and not player.title_failed

    def _drain(self, timeout) -> None:
        """Show the waiting events, and those that come within ``timeout`` seconds of each other."""

        while True:
            try:
                event = self._events.get(timeout=timeout) if timeout else self._events.get_nowait()
            except queue.Empty:
                return
            if isinstance(event, MusicState):
                self._show(event)
                continue
            self._failed = self._failed or event in _FAILURES
            self._ended = self._ended or self._failed
            if event in _NOTICES:
                self._say(_NOTICES[event])

    def _show(self, state) -> None:
        self._state = state
        self._ended = self._ended or not state.active
        if not state.info:
            self._line.show('...')
            return
        self._line.show(f"{'* ' if state.favorite else ''}{state.info}")
        title = _COUNTDOWN.sub('', state.info)
        if title != self._title and not self._line.active:
            print(title, flush=True)
        self._title = title

    def _say(self, text) -> None:
        self._line.end()
        say(text)

    def _press(self, player, keys) -> bool:
        """Run the commands of ``keys``; return whether one of them ends the music."""

        for key in keys:
            if key in 'qQ':
                return True
            if key in 'nN ':
                player.handle(VGM_ACTION_NEXT)
            elif key in 'fF':
                player.toggle_favorite()
            elif key in _VOLUME_KEYS:
                if self._state is not None and self._state.kind == KIND_VGM:
                    player.handle(_VOLUME_KEYS[key])
                else:
                    self._say('only the volume of a VGM can be changed here')
        return False
