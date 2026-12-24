"""Client of the music service: the one place of the frontend that sends music commands.

The service of the Core add-on plays the music; this module sends it the
commands (``UMSA.Music.Command.<name>``) and reads the state it publishes on
the shared window. Nothing is played in the frontend.
"""

from __future__ import annotations

from umsa_core.logging import log
from umsa_core.music.availability import any_kind_playable as core_any_kind_playable
from umsa_core.window_properties import (
    MUSIC_COMMAND_PLAY_TUNES,
    MUSIC_COMMAND_PLAY_VGM,
    MUSIC_COMMAND_PLAY_VGM_ALBUM,
    MUSIC_COMMAND_RESUME,
    MUSIC_COMMAND_STOP_ALL,
    MUSIC_COMMAND_SUSPEND,
    MUSIC_COMMAND_TOGGLE_FAVORITE,
    VGM_ACTION_FAVORITE,
    VGM_ACTION_NEXT,
    VGM_ACTION_START_RANDOM,
    VGM_ACTION_VOLUME_DOWN,
    VGM_ACTION_VOLUME_UP,
)
from umsa_core_kodi import (
    music_active,
    music_kind,
    send_music_command,
    vgm_active,
    vgm_in_kodi_player,
)

from . import optional_plugins

# the service ends the music in the background; an emulator start waits this long for it
SUSPEND_WAIT_MS = 5000
SUSPEND_POLL_MS = 100


def any_kind_playable(settings):
    """Return whether the ``MusicSettings`` give a player for any format, without a database query."""

    return core_any_kind_playable(settings, optional_plugins.music_players(settings))


def filter_of(gamelist):
    """Return the selections of the game list filter for a playlist, ``None`` when it is off."""

    if gamelist is None or not gamelist.use_filter:
        return None
    return gamelist.filter_lists or None


def start_random():
    """Start the last playlist again, without one every playable format."""

    return send_music_command(VGM_ACTION_START_RANDOM)


def play_tunes(kind, set_id, tune=1, name='', gamename='', path='', member='', album=False):
    """Play one tune of a track list: a SID by ``path``, an SPC set or VGM zip by ``name`` and ``member``.

    With ``album`` the tunes play on from ``tune`` to the last one.
    """

    return send_music_command(MUSIC_COMMAND_PLAY_TUNES, {
        'kind': kind, 'set_id': set_id, 'tune': tune, 'name': name,
        'gamename': gamename, 'path': path, 'member': member, 'album': bool(album)})


def play_vgm(vgm, info='', plan=None, intro=False, set_id=None, member=''):
    """Play one MAME VGM track (``<set>:<track>``) with the playback plan of its header.

    With ``set_id`` and ``member`` (the file in the zip) the music info shows
    whether the track is a favourite.
    """

    data = {'vgm': vgm, 'info': info, 'intro': bool(intro)}
    if set_id and member:
        data.update(set_id=set_id, member=member)
    if plan is not None:
        data['plan'] = {'seconds_to_run': plan.seconds_to_run, 'fade_out': plan.fade_out}
    return send_music_command(MUSIC_COMMAND_PLAY_VGM, data)


def play_vgm_album(set_name, gamename, set_id=None):
    """Play all MAME VGM tracks of the vgmplay set ``set_name``; the service reads their headers.

    With ``set_id`` the music info shows which tracks are favourites.
    """

    data = {'name': set_name, 'gamename': gamename, 'track': 1}
    if set_id:
        data['set_id'] = set_id
    return send_music_command(MUSIC_COMMAND_PLAY_VGM_ALBUM, data)


def stop_all():
    """Stop every music; the service does not wait."""

    return send_music_command(MUSIC_COMMAND_STOP_ALL)


def suspend(wait, kodi_player=False, paused=lambda: False):
    """End the music for an emulator until :func:`resume` and wait until the service has ended it.

    Waits at most ``SUSPEND_WAIT_MS``; after a timeout (logged) or a shutdown
    the caller goes on.

    Args:
        wait: Abort-aware wait (``umsa_core.abort.Wait``).
        kodi_player: Also end music in Kodi's own player, which RetroPlayer
            needs; else that music plays on and the caller pauses it.
        paused: Tells whether Kodi's player is paused. Music the user paused
            there ends for good.
    """

    def plays():
        return busy() and (kodi_player or not in_kodi_player())

    was_playing = plays()
    if kodi_player and in_kodi_player() and paused():
        stop_all()
    else:
        send_music_command(MUSIC_COMMAND_SUSPEND, {'kodi_player': bool(kodi_player)})
    waited = 0
    while was_playing and plays():
        if waited >= SUSPEND_WAIT_MS:
            log('UMSA gui: the music did not end before the emulator launch', level='warning')
            return
        if wait(SUSPEND_POLL_MS):
            return
        waited += SUSPEND_POLL_MS


def resume():
    """Go on with the next title of the music :func:`suspend` ended, if any."""

    return send_music_command(MUSIC_COMMAND_RESUME)


def next_title():
    """Skip the title that plays."""

    return send_music_command(VGM_ACTION_NEXT)


def toggle_current_favorite():
    """Save the playing title of the playlist as favourite, or remove it."""

    return send_music_command(VGM_ACTION_FAVORITE)


def toggle_favorite(kind, set_id, tune=None, path='', member='', title=''):
    """Toggle the favourite of one tune of a track list, playing or not."""

    data = {'kind': kind, 'set_id': set_id, 'path': path, 'member': member, 'title': title}
    if tune is not None:
        data['tune'] = tune
    return send_music_command(MUSIC_COMMAND_TOGGLE_FAVORITE, data)


def volume(up):
    """Raise or lower the volume of a MAME VGM track."""

    return send_music_command(VGM_ACTION_VOLUME_UP if up else VGM_ACTION_VOLUME_DOWN)


def active():
    """Return whether the service plays music (also between two titles of a playlist)."""

    return music_active()


def busy():
    """Return whether the service still publishes music or a VGM."""

    return music_active() or vgm_active()


def kind():
    """Return the kind of the playing music: ``vgm``, ``sid``, ``spc``, ``''`` for none."""

    return music_kind()


def in_kodi_player():
    """Return whether the music plays in Kodi's own player, which a video would end."""

    return vgm_in_kodi_player()
