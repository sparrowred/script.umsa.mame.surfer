"""The music of a user interface: what plays, what is picked next and the commands."""

from __future__ import annotations

import queue
import time
from collections import deque
from dataclasses import dataclass

from umsa_core.music.controller import MusicState
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.music.playlist import (
    NOTICE_FAVORITE_ADDED,
    NOTICE_FAVORITE_EXISTS,
    NOTICE_FAVORITE_REMOVED,
)
from umsa_core.window_properties import (
    MUSIC_COMMAND_PLAY_PLAYLIST,
    MUSIC_COMMAND_RESUME,
    MUSIC_COMMAND_STOP_ALL,
    MUSIC_COMMAND_SUSPEND,
    VGM_ACTION_NEXT,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)

from .now_playing import FAILURES, NOTICES, ONLY_VGM_VOLUME, TitleInfo, read_info
from .tracks import why_not

# what a notice says about the title that plays; the next state of Core comes later
_FAVOURITE_NOTICES = {
    NOTICE_FAVORITE_ADDED: True, NOTICE_FAVORITE_EXISTS: True, NOTICE_FAVORITE_REMOVED: False}
KINDS = (KIND_VGM, KIND_SID, KIND_SPC)
PLAYED_TITLES = 100
# how long the music that plays may take to end before the next start gives up
START_SECONDS = 10.0


@dataclass
class Played:
    """A title of this run."""

    song: str
    game: str
    kind: str
    favourite: bool


class Jukebox:
    """The music and its choices.

    :meth:`publish` and :meth:`notice` are the callbacks of the ``MusicPlayer``;
    they only fill a queue, everything else belongs to the main thread.

    Attributes:
        kinds: Whether a format is picked, by its name.
        available: The formats that have a player.
        filter_name: Saved filter of the random SIDs and SPCs, ``None`` without one.
        info: Title and time left of what plays, empty between two titles.
        kind: Format of what plays, ``''`` between two titles.
        active: Music plays or its next title is on the way.
        played: The titles of this run, the latest first.
    """

    def __init__(self, warnings=list) -> None:
        """``warnings()`` returns the warnings of Core so far; the last one explains a failure."""

        self._events: queue.Queue = queue.Queue()
        self._warnings = warnings
        self._player = None
        # random music played when the last player ended
        self._go_on = False
        self.available: tuple = ()
        self.kinds = dict.fromkeys(KINDS, False)
        self.jingles = False
        self.favourites = False
        self.filter_name: str | None = None
        self._selections: dict | None = None
        # the choice changed since the playlist started
        self._changed = False
        # until when the start of a playlist is tried again
        self._start_until: float | None = None
        # a start was accepted; Core tells its state only with the first title
        self._awaited = False
        self._track_plays = False
        self.info = TitleInfo()
        self.kind = ''
        self.active = False
        # of the title that was heard last: name, length, the last report and its time
        self._title = ''
        self._length = 0
        self._left = 0
        # nothing was heard since that report
        self._paused = False
        self._told_at = 0.0
        self._known_warnings = 0
        self.played: deque = deque(maxlen=PLAYED_TITLES)

    def connect(self, player) -> None:
        """Take the ``MusicPlayer`` whose callbacks this object has; the formats it can play are picked.

        After another player the choice stays, and random music goes on.
        """

        # the last player may have reported its end
        self._events = queue.Queue()
        self._player = player
        self.find_formats()
        if self._go_on:
            self._go_on = False
            self.next()

    def find_formats(self) -> None:
        """Look which formats can play now; one that is new is picked."""

        before, self.available = self.available, self._player.available_kinds()
        self.kinds = {kind: kind in self.available and (self.kinds[kind] or kind not in before)
                      for kind in KINDS}

    def disconnect(self) -> None:
        """Forget what plays: its player ends."""

        self._go_on = ((self.active or self._awaited or self._start_until is not None)
                       and not self._track_plays)
        self._forget_start()
        self.info, self.kind, self.active = TitleInfo(), '', False

    def publish(self, state) -> None:
        self._events.put(state)

    def notice(self, event, **_data) -> None:
        self._events.put(event)

    @property
    def starting(self) -> bool:
        """Whether a title is on the way but not heard yet."""

        return (self._start_until is not None or self._awaited
                or (self.active and not self.info.title))

    @property
    def favourite(self) -> bool:
        """Whether what plays is a favourite; not known while only favourites play."""

        return bool(self.info.title and self.played[0].favourite)

    @property
    def before(self) -> list[Played]:
        """The titles of this run without the one that plays, the latest first."""

        return list(self.played)[1 if self.info.title else 0:]

    @property
    def part(self) -> float:
        """How much of the title was played, from 0 to 1."""

        if self.info.left is None or not self._length:
            return 0.0
        left = self.info.left - (time.monotonic() - self._told_at)
        return 1.0 - max(left, 0.0) / self._length

    def tick(self) -> list[str]:
        """Take over what happened; return the messages for the user."""

        messages = []
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if isinstance(event, MusicState):
                messages += self._take(event)
            elif event in NOTICES:
                if event in FAILURES:
                    self._forget_start()
                    messages.append(self._explained(NOTICES[event]))
                else:
                    messages.append(NOTICES[event])
                    if event in _FAVOURITE_NOTICES and self.played:
                        self.played[0].favourite = _FAVOURITE_NOTICES[event]
        if self._start_until is not None:
            messages += self._try_start()
        return messages

    # -- the choice -------------------------------------------------------

    def toggle_kind(self, kind: str) -> str:
        """Pick the format ``kind`` or not; return why that is not possible, else ``''``."""

        if kind not in self.available:
            return why_not(kind, self._player.settings)
        self.kinds[kind] = not self.kinds[kind]
        self._changed = True
        return ''

    def toggle_jingles(self) -> None:
        self.jingles = not self.jingles
        self._changed = True

    def toggle_favourites(self) -> None:
        self.favourites = not self.favourites
        self._changed = True

    def set_filter(self, name: str | None, selections: dict | None) -> None:
        self.filter_name, self._selections = name, selections
        self._changed = True

    # -- the commands -----------------------------------------------------

    def next(self) -> str:
        """Go on to the next title, start random music or take over a changed choice.

        Returns:
            Why that is not possible, else ``''``.
        """

        if self._start_until is not None:
            return ''
        if not self._changed and (
                self._awaited or (self.active and self._player.handle(VGM_ACTION_NEXT))):
            return ''
        if not any(self.kinds.values()):
            return 'no format is switched on'
        # the playlist refuses to start while something plays
        if self.active or self._awaited:
            self._player.handle(MUSIC_COMMAND_STOP_ALL)
        self._forget_start()
        self._changed = False
        self._known_warnings = len(self._warnings())
        self._start_until = time.monotonic() + START_SECONDS
        return ' '.join(self._try_start())

    def stop(self) -> None:
        self._forget_start()
        self._player.handle(MUSIC_COMMAND_STOP_ALL)

    def toggle_favourite(self) -> str:
        """Make the title a favourite or no longer; return why that is not possible, else ``''``."""

        return '' if self.info.title and self._player.toggle_favorite() else 'nothing plays'

    def change_volume(self, louder: bool) -> str:
        """Change the volume of a VGM; return why that is not possible, else ``''``."""

        if self.kind != KIND_VGM:
            return ONLY_VGM_VOLUME if self.active else 'nothing plays'
        self._player.handle(VGM_ACTION_VOLUME_UP if louder else VGM_ACTION_VOLUME_DOWN)
        return ''

    def play_track(self, track, gamename: str, album: bool) -> str:
        """Play a ``Track`` of a game, with ``album`` on to the last one of its set.

        Returns:
            Why that is not possible, else ``''``.
        """

        self._forget_start()
        self._known_warnings = len(self._warnings())
        try:
            started = self._player.play(track.loaded, track.in_set, gamename, album=album)
        except Exception as error:  # noqa: BLE001 - a broken file must not end the UI
            return f'the title could not be played: {error or type(error).__name__}'
        self._track_plays = self._awaited = started
        if started:
            # what played before ends now
            self.info = TitleInfo()
        return '' if started else 'the title could not be played'

    def suspend(self) -> None:
        """End the music before a game starts; :meth:`resume` goes on with the next title."""

        self._forget_start()
        self._player.handle(MUSIC_COMMAND_SUSPEND)

    def resume(self) -> None:
        self._player.handle(MUSIC_COMMAND_RESUME)

    # -- what happened ----------------------------------------------------

    def _take(self, state) -> list[str]:
        self._awaited = False
        info = read_info(state.info)
        if info.title:
            # a late report of the title that was stopped goes on counting down
            again = self._paused and (info.left or 0) > self._left
            self._paused, self._left = False, info.left or 0
            if info.title != self._title or again:
                self._title, self._length = info.title, 0
                self._known_warnings = len(self._warnings())
                self.played.appendleft(Played(info.song, info.game, state.kind, False))
            self.played[0].favourite = state.favorite
            self._length = max(self._length, self._left)
            self._told_at = time.monotonic()
        else:
            self._paused = True
        self.active, self.kind, self.info = state.active, state.kind, info
        if self._track_plays and not state.active and self._player.title_failed:
            self._track_plays = False
            return [self._explained('the title could not be played')]
        return []

    def _forget_start(self) -> None:
        """The user or a failure ended what :meth:`next` or :meth:`play_track` began."""

        self._start_until = None
        self._awaited = self._track_plays = False

    def _try_start(self) -> list[str]:
        """Start the playlist, once the music before has ended."""

        kinds = tuple(kind for kind, picked in self.kinds.items() if picked)
        if self._player.handle(
                MUSIC_COMMAND_PLAY_PLAYLIST, kinds=kinds, jingles=self.jingles,
                favorites=self.favourites, filter=self._selections):
            self._start_until = None
            self._awaited = True
        elif time.monotonic() > self._start_until:
            self._start_until = None
            return ['the music could not be started']
        return []

    def _explained(self, text: str) -> str:
        """Return ``text`` with the last warning of Core since the title began."""

        reasons = self._warnings()[self._known_warnings:]
        return f'{text}: {reasons[-1]}' if reasons else text
