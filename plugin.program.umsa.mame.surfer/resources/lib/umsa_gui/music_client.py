"""Client of the music service: the one place of the frontend that sends music commands.

The service of the Core add-on plays the music; this module sends it the
commands (``UMSA.Music.Command.<name>``) and reads the state it publishes on
the shared window. Nothing is played in the frontend.
"""

from __future__ import annotations

from umsa_core.music.db import random_sid_batch
from umsa_core.music.kinds import KIND_SID, KIND_SPC, KIND_VGM
from umsa_core.window_properties import (
    MUSIC_COMMAND_PLAY_PLAYLIST,
    MUSIC_COMMAND_PLAY_TUNES,
    MUSIC_COMMAND_PLAY_VGM,
    MUSIC_COMMAND_PLAY_VGM_ALBUM,
    MUSIC_COMMAND_STOP_ALL,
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


def _vgm_playable(settings):
    """Return whether MAME, a VGM player or the GME add-on can play VGMs."""

    return bool(settings.mame_exe or settings.vgmplay_exe
                or optional_plugins.music_players(settings).vgm_addon())


def any_kind_playable(settings):
    """Return whether a player for any format exists, without a database query."""

    players = optional_plugins.music_players(settings)
    return bool(_vgm_playable(settings) or players.sid_playable() or players.spc_playable())


def available_kinds(settings):
    """Return the playable music formats in VGM, SID, SPC order.

    A SID needs a player and one SID row in the database.
    """

    players = optional_plugins.music_players(settings)
    kinds = []
    if _vgm_playable(settings):
        kinds.append(KIND_VGM)
    if players.sid_playable() and random_sid_batch(settings.settings_folder, limit=1):
        kinds.append(KIND_SID)
    if players.spc_playable():
        kinds.append(KIND_SPC)
    return tuple(kinds)


def _filter_of(gamelist):
    """Return the ``filter`` of ``play_playlist`` for the game list filter, ``None`` when it is off."""

    if gamelist is None or not (gamelist.use_filter and gamelist.filter_where):
        return None
    return {'join': list(gamelist.filter_join), 'where': list(gamelist.filter_where),
            'params': list(gamelist.filter_where_params)}


def play_playlist(kinds, jingles=False, favorites=False, gamelist=None):
    """Start the shuffled playlist of the main menu; the game list filter limits SIDs and SPC sets."""

    data = {'kinds': list(kinds), 'jingles': bool(jingles), 'favorites': bool(favorites)}
    music_filter = _filter_of(gamelist)
    if music_filter is not None:
        data['filter'] = music_filter
    return send_music_command(MUSIC_COMMAND_PLAY_PLAYLIST, data)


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


def play_vgm(vgm, info='', plan=None, intro=False):
    """Play one MAME VGM track (``<set>:<track>``) with the playback plan of its header."""

    data = {'vgm': vgm, 'info': info, 'intro': bool(intro)}
    if plan is not None:
        data['plan'] = {'seconds_to_run': plan.seconds_to_run, 'fade_out': plan.fade_out}
    return send_music_command(MUSIC_COMMAND_PLAY_VGM, data)


def play_vgm_album(set_name, gamename):
    """Play all MAME VGM tracks of the vgmplay set ``set_name``; the service reads their headers."""

    return send_music_command(MUSIC_COMMAND_PLAY_VGM_ALBUM, {
        'name': set_name, 'gamename': gamename, 'track': 1})


def stop_all():
    """Stop every music; the service does not wait."""

    return send_music_command(MUSIC_COMMAND_STOP_ALL)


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
