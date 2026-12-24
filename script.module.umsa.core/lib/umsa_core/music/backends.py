"""Backends of the music session: the backend protocol and the command line player backend.

Kodi's player is the other backend (``umsa_core_kodi.KodiMusicBackend``); the
session treats both alike.
"""

from __future__ import annotations

from typing import Protocol

from umsa_core.abort import Wait
from umsa_core.music.process_player import KILL_GRACE_SECONDS
from umsa_core.sid_tunes import play_seconds

REAP_POLL_SECONDS = 0.1


class MusicBackend(Protocol):
    """What :class:`umsa_core.music.session.MusicSession` asks of a backend.

    Attributes:
        external_stop: Whether something else than the session can end a
            tune (Kodi's stop key ends its own player).
        end_grace: Seconds a tune may play past its length before the
            session ends it: the time the player gets to end it by itself.
    """

    external_stop: bool
    end_grace: float

    def start(self, collection, tune: int, max_seconds: float, single: bool = False) -> None:
        """Play ``tune`` of ``collection``; raise when the player cannot start."""

    def playing_tune(self, collection) -> int | None:
        """Return the tune of ``collection`` that plays, ``None`` for any other file."""

    def elapsed(self) -> float:
        """Return the play time of the current tune in seconds."""

    def is_playing(self) -> bool:
        """Return whether the player plays."""

    def next(self, collection) -> None:
        """Play the next tune of ``collection``."""

    def stop(self) -> None:
        """Stop the player; never waits."""

    def exit_note(self) -> str:
        """Return the output tail of a player that failed, else an empty text."""

    def reap(self, wait: Wait | None = None) -> None:
        """Clean up a stopped player; ``wait`` is given only to a thread that may block."""


class ProcessMusicBackend:
    """Play one tune at a time through a command line player.

    Every tune is its own process that ends at its play length; the player
    has no volume control and no playlist, so ``next`` starts the next tune.
    Only the session stops it (``external_stop`` is off).
    """

    external_stop = False
    end_grace = 0.0

    def __init__(self, process_player, exe_getter):
        self._player = process_player
        self._exe_getter = exe_getter
        self._max_seconds = 0

    def start(self, collection, tune, max_seconds, single=False):
        """Play ``tune`` for its play length, capped by ``max_seconds``.

        Raises:
            ProcessLaunchError: The player cannot be started.
            NotImplementedError: ``collection`` has no local file to play
                (``process_file``; an RSN or VGM collection).
        """

        self._max_seconds = max_seconds
        self._player.play(self._exe_getter(), collection.process_file(tune), tune,
                          play_seconds(collection.length_of(tune), max_seconds))

    def playing_tune(self, collection):
        """Return the tune of the running process, ``None`` when none runs."""

        return self._player.tune if self._player.running else None

    def elapsed(self):
        """Return the seconds since the tune started."""

        return self._player.elapsed()

    def is_playing(self):
        """Return whether the player process runs."""

        return self._player.running

    def next(self, collection):
        """Play the next tune of ``collection``; after the last one stop."""

        tune = self._player.tune
        if not tune:
            return
        if tune >= collection.songs:
            self._player.stop()
            return
        self.start(collection, tune + 1, self._max_seconds)

    def stop(self):
        """Ask the player process to end; never waits."""

        self._player.stop()

    def exit_note(self):
        """Return the output tail of a process that failed, else an empty text."""

        return self._player.exit_tail()

    def reap(self, wait=None):
        """Kill stopped processes that did not end in time.

        With ``wait(milliseconds) -> bool`` (the abort-aware wait of a thread
        that may block) the grace time is waited for first.
        """

        if wait is not None:
            for _ in range(int(KILL_GRACE_SECONDS / REAP_POLL_SECONDS)):
                if not self._player.kill_if_alive() or wait(int(REAP_POLL_SECONDS * 1000)):
                    break
        self._player.kill_if_alive(force=wait is not None)
