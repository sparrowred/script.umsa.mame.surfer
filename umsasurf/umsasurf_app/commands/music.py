"""``music``: random music, the tracks of a game and the favourite titles."""

from __future__ import annotations

import argparse

from umsa_core.library import open_profile
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.window_properties import MUSIC_COMMAND_PLAY_PLAYLIST
from umsa_core_python import CoreLog, MusicPlayer

from ..arguments import (
    add_game_arguments,
    add_profile_option,
    add_track_arguments,
    track_number,
)
from ..completion import values
from ..library.find import Game, filter_selections, find_game
from ..library.settings import read_settings
from ..music.playback import Playback
from ..music.tracks import MISSING_PLAYER, GameTracks, favourite_lines, track_lines
from ..terminal.interrupt import END_SIGNALS, Interrupt
from ..terminal.output import ProgressLine, UsageError, say

KINDS = (KIND_VGM, KIND_SID, KIND_SPC)


def _kinds(text: str) -> tuple:
    kinds = tuple(dict.fromkeys(text.lower().split(',')))
    if not set(kinds) <= set(KINDS):
        raise argparse.ArgumentTypeError(f"{text!r} is no list of {', '.join(KINDS)}")
    return kinds


def _complete_kinds(request) -> list:
    """Return the formats, behind a comma those that are not in the list yet."""

    chosen = request.typed.split(',')[:-1]
    return [(','.join([*chosen, kind]), '') for kind in KINDS if kind not in chosen]


def add_commands(commands) -> None:
    music = commands.add_parser(
        'music', help='play random music or the music of a game',
        description='VGM plays with MAME, SID with sidplayfp, SPC with ffplay or mpv (settings '
                    'mame_exe, sidplay_exe, spcplay_exe). The music ends with the command.')
    actions = music.add_subparsers(dest='action', required=True)

    play = actions.add_parser('play', help='play random titles until q or Ctrl+C')
    play.add_argument('--kinds', type=_kinds, metavar='LIST',
                      help='formats, for example vgm,sid (default: all that can play)'
                      ).completer = _complete_kinds
    play.add_argument('--favourites', action='store_true', help='only favourite titles')
    play.add_argument('--jingles', action='store_true', help='also very short titles')
    play.add_argument('--filter', metavar='NAME',
                      help='only SIDs and SPCs of the games in this saved filter'
                      ).completer = values.filters
    add_profile_option(play)
    play.set_defaults(handler=_play)

    show = actions.add_parser('list', help='list the tracks of a game, * marks a favourite')
    add_game_arguments(show)
    add_profile_option(show)
    show.set_defaults(handler=_list)

    track = actions.add_parser('track', help='play a track of a game')
    add_track_arguments(track)
    track.add_argument('--album', action='store_true',
                       help='play on to the last track of the same set')
    add_profile_option(track)
    track.set_defaults(handler=_track)

    favourites = actions.add_parser('favourites', help='list the favourite titles')
    add_profile_option(favourites)
    favourites.set_defaults(handler=_favourites)


def _play(args, home) -> int:
    host = home.host()
    read_settings(host)
    selections = None
    with open_profile(host.paths) as profile:
        if args.filter is not None:
            selections = filter_selections(profile, args.filter)
    playback = Playback()
    with CoreLog() as log, MusicPlayer(host, playback.publish, playback.notice) as player:
        available = player.available_kinds()
        missing = [kind for kind in args.kinds or KINDS if kind not in available]
        if missing and (args.kinds or not available):
            raise UsageError('\n  '.join(['cannot play:', *(
                _why_not(kind, player.settings) for kind in missing)]))
        played = playback.run(player, lambda: player.handle(
            MUSIC_COMMAND_PLAY_PLAYLIST, kinds=args.kinds or available, jingles=args.jingles,
            favorites=args.favourites, filter=selections), Interrupt(END_SIGNALS))
    return _result(played, log)


def _why_not(kind, settings) -> str:
    """Return what the format ``kind`` needs to play."""

    if kind == KIND_SID and settings.sidplay_exe:
        return 'there are no SIDs: run "umsasurf scan gb64"'
    return MISSING_PLAYER[kind]


def _result(played, log) -> int:
    """Return the exit code; the warnings of Core tell why something did not play."""

    if played:
        return 0
    for warning in dict.fromkeys(log.warnings()):
        say(warning)
    return 1


def _load_tracks(args, settings, profile, player) -> tuple[Game, GameTracks]:
    """Find the game of ``args``, read its tracks and tell what is left out."""

    game = find_game(profile, args, settings.vgm_show_machine_list)
    line = ProgressLine()
    line.show('reading the tracks')
    try:
        tracks = GameTracks(profile, player, game)
    finally:
        line.end()
    for kind in tracks.missing:
        say(f'left out: {_why_not(kind, player.settings)}')
    for title, reason in tracks.failed:
        say(f'left out: {title}: {reason}')
    if not tracks.count:
        say(f"no music for {game.actset['gamename']}")
    return game, tracks


def _list(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    with CoreLog(), MusicPlayer(host) as player, open_profile(host.paths) as profile:
        _game, tracks = _load_tracks(args, settings, profile, player)
        number = 0
        for loaded in tracks.loaded:
            print(f'{loaded.title} [{loaded.kind.upper()}]')
            for favourite, text in track_lines(loaded, profile.status):
                number += 1
                print(f"{number:4} {'*' if favourite else ' '} {text}")
    return 0 if tracks.count else 1


def _track(args, home) -> int:
    number = track_number(args)
    host = home.host()
    settings = read_settings(host)
    playback = Playback()
    with CoreLog() as log, MusicPlayer(host, playback.publish, playback.notice) as player:
        with open_profile(host.paths) as profile:
            game, tracks = _load_tracks(args, settings, profile, player)
        if not tracks.count:
            return 1
        track = tracks.track(number)
        if track is None:
            raise UsageError(f'there is no track {number}, the last one is {tracks.count}')
        played = playback.run(player, lambda: player.play(
            track.loaded, track.in_set, game.actset['gamename'], album=args.album),
            Interrupt(END_SIGNALS))
    return _result(played, log)


def _favourites(_args, home) -> int:
    with open_profile(home.host().paths) as profile:
        lines = favourite_lines(profile)
    for line in lines:
        print(line)
    if not lines:
        say('no favourites')
        return 1
    return 0
