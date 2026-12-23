"""Screensaver settings model.

The settings are read in one place and exposed as typed dataclasses and as
the dictionary the Kodi window code uses (``Saver.settings``).
"""

from dataclasses import dataclass, field
from random import choice

import xbmc

from .constants import AR_NORM, MODE_CROSS, MODE_SLIDE, MODE_VIDEOS, MODE_WALL
from .wall_layout import MAX_VARIANCE

SETTING_TIME = 'ssaver_time'
SETTING_MODE_SWITCH = 'ssaver_mode_switch_minutes'
SETTING_ROTATION = 'ssaver_rotation'
SETTING_INFO = 'ssaver_info'
SETTING_INFO_DELAY = 'ssaver_info_delay'
SETTING_MUSIC_INFO = 'ssaver_music_info'
SETTING_WAKE_SECOND_KEY = 'ssaver_wake_second_key'
SETTING_VIDEOS = 'ssaver_videos'
SETTING_VIDEO_VOLUME = 'ssaver_video_volume'
SETTING_VIDEO_MUTE_ROTATION = 'ssaver_video_mute_rotation'
SETTING_SLIDE = 'ssaver_slide'
SETTING_SLIDE_TIME = 'ssaver_slide_time'
SETTING_WALL = 'ssaver_wall'
SETTING_WALL_TIME = 'ssaver_wall_time'
SETTING_WALL_PREFILL = 'ssaver_wall_prefill'
SETTING_WALL_VARIANCE = 'ssaver_wall_variance'
SETTING_WALL_CORNER = 'ssaver_wall_corner'
SETTING_CROSS = 'ssaver_cross'
SETTING_CROSS_TIME = 'ssaver_cross_time'
SETTING_CROSS_PREFILL = 'ssaver_cross_prefill'
SETTING_CROSS_FREE = 'ssaver_cross_free'
SETTING_CROSS_FREE_PAUSED = 'ssaver_cross_free_paused'
SETTING_CROSS_MIDDLE_FREE = 'ssaver_cross_middle_free'
SETTING_TROWS = 'ssaver_trows'
SETTING_TROWS_B = 'ssaver_trows_b'
SETTING_SROWS = 'ssaver_srows'
SETTING_SROWS_B = 'ssaver_srows_b'
SETTING_FREE = 'ssaver_free'
SETTING_TITLES = 'ssaver_titles'

# Equal to the <default> values of resources/settings.xml; the type picks the typed getter.
SETTING_DEFAULTS = {
    SETTING_TIME: 10,
    SETTING_MODE_SWITCH: 10,
    SETTING_ROTATION: False,
    SETTING_INFO: True,
    SETTING_INFO_DELAY: 1,
    SETTING_MUSIC_INFO: True,
    SETTING_WAKE_SECOND_KEY: False,
    SETTING_VIDEOS: True,
    SETTING_VIDEO_VOLUME: 100,
    SETTING_VIDEO_MUTE_ROTATION: True,
    SETTING_SLIDE: True,
    SETTING_SLIDE_TIME: 0,
    SETTING_WALL: True,
    SETTING_WALL_TIME: 0,
    SETTING_WALL_PREFILL: False,
    SETTING_WALL_VARIANCE: 10,
    SETTING_WALL_CORNER: True,
    SETTING_CROSS: True,
    SETTING_CROSS_TIME: 0,
    SETTING_CROSS_PREFILL: False,
    SETTING_CROSS_FREE: 5,
    SETTING_CROSS_FREE_PAUSED: 18,
    SETTING_CROSS_MIDDLE_FREE: False,
    SETTING_TROWS: 5,
    SETTING_TROWS_B: 7,
    SETTING_SROWS: 3,
    SETTING_SROWS_B: 5,
    SETTING_FREE: 0,
    SETTING_TITLES: 'Random',
}

# Shortest time a picture stays on screen, in seconds.
MIN_SECONDS = 4

# Largest share of the background the cross pictures may leave free, in percent.
MAX_CROSS_FREE = 50


def effective_seconds(value, fallback):
    """Return the picture time of a mode in seconds, at least ``MIN_SECONDS``.

    ``value`` 0 (or less) means "use ``fallback``" (the Main time).
    """

    return max(MIN_SECONDS, value if value > 0 else fallback)


def _read(values, setting_id):
    """Return the value of ``setting_id`` from the Kodi ``Settings`` object ``values``.

    Kodi's typed getters raise for an unknown id or a value of another type;
    then the default of :data:`SETTING_DEFAULTS` is returned (logged).
    """

    default = SETTING_DEFAULTS[setting_id]
    if isinstance(default, bool):
        getter = values.getBool
    elif isinstance(default, int):
        getter = values.getInt
    else:
        getter = values.getString
    try:
        return getter(setting_id)
    except Exception as error:  # noqa: BLE001 - Kodi's typed getters may raise anything for a missing or mistyped setting
        xbmc.log(f"UMSA SSaver: setting {setting_id} unreadable, default used: {error}", xbmc.LOGDEBUG)
        return default


@dataclass(frozen=True)
class WallSettings:
    """Wall mode layout options."""

    trows: int = 0
    trows_b: int = 0
    srows: int = 0
    srows_b: int = 0
    free: int = 0
    titles: str = ''
    variance: int = 0
    corner: bool = False

    def as_dict(self):
        """Return the layout options as a plain dict."""

        return {
            'trows': self.trows,
            'trows_b': self.trows_b,
            'srows': self.srows,
            'srows_b': self.srows_b,
            'free': self.free,
            'titles': self.titles,
            'variance': self.variance,
            'corner': self.corner,
        }


def _read_cross_free(values, setting_id):
    return min(MAX_CROSS_FREE, max(0, _read(values, setting_id)))


@dataclass(frozen=True)
class ScreensaverSettings:
    """All settings the screensaver needs."""

    own_artwork: str = ''
    progettosnaps: str = ''
    ar_norm: float = AR_NORM
    ar_x: float = 1.0
    time: int = 0
    info: bool = False
    types: tuple = ()
    info_delay: int = 0
    mode_times: dict = field(default_factory=dict)
    cross_prefill: bool = False
    cross_free: int = 0
    cross_free_paused: int = 0
    cross_middle_free: bool = False
    wall_prefill: bool = False
    rotation: bool = False
    rotation_minutes: int = 1
    mode_switch_minutes: int = 0
    video_volume: int = 100
    video_mute_rotation: bool = False
    music_info: bool = True
    wake_second_key: bool = False
    wall: WallSettings = WallSettings()

    @classmethod
    def from_addon(cls, addon, core_settings):
        """Build the settings from the Kodi add-on and the Core settings.

        ``addon`` is the screensaver's ``xbmcaddon.Addon``, ``core_settings``
        the shared Core settings. A setting Kodi cannot read gives its
        default, so this never raises for the add-on settings.
        """

        values = addon.getSettings()
        types = []
        if _read(values, SETTING_VIDEOS):
            types.append(MODE_VIDEOS)
        if _read(values, SETTING_SLIDE):
            types.append(MODE_SLIDE)
        if _read(values, SETTING_WALL):
            types.append(MODE_WALL)
        if _read(values, SETTING_CROSS):
            types.append(MODE_CROSS)

        wall = WallSettings(
            trows=_read(values, SETTING_TROWS),
            trows_b=_read(values, SETTING_TROWS_B),
            srows=_read(values, SETTING_SROWS),
            srows_b=_read(values, SETTING_SROWS_B),
            free=_read(values, SETTING_FREE),
            titles=_read(values, SETTING_TITLES),
            variance=min(MAX_VARIANCE, max(0, _read(values, SETTING_WALL_VARIANCE))),
            corner=_read(values, SETTING_WALL_CORNER),
        )

        time = effective_seconds(_read(values, SETTING_TIME), MIN_SECONDS)
        mode_times = {
            MODE_SLIDE: effective_seconds(_read(values, SETTING_SLIDE_TIME), time),
            MODE_CROSS: effective_seconds(_read(values, SETTING_CROSS_TIME), time),
            MODE_WALL: effective_seconds(_read(values, SETTING_WALL_TIME), time),
        }
        rotation = _read(values, SETTING_ROTATION)
        # A stored 0 of the old "0 = never" setting counts as 1 minute.
        minutes = max(1, _read(values, SETTING_MODE_SWITCH))

        return cls(
            own_artwork=core_settings.own_artwork_dir,
            progettosnaps=core_settings.progettosnaps_dir,
            ar_x=core_settings.aspect_ratio_factor,
            time=time,
            info=_read(values, SETTING_INFO),
            types=tuple(types),
            info_delay=max(0, _read(values, SETTING_INFO_DELAY)),
            mode_times=mode_times,
            cross_prefill=_read(values, SETTING_CROSS_PREFILL),
            cross_free=_read_cross_free(values, SETTING_CROSS_FREE),
            cross_free_paused=_read_cross_free(values, SETTING_CROSS_FREE_PAUSED),
            cross_middle_free=_read(values, SETTING_CROSS_MIDDLE_FREE),
            wall_prefill=_read(values, SETTING_WALL_PREFILL),
            rotation=rotation,
            rotation_minutes=minutes,
            mode_switch_minutes=minutes if rotation else 0,
            video_volume=min(100, max(0, _read(values, SETTING_VIDEO_VOLUME))),
            video_mute_rotation=_read(values, SETTING_VIDEO_MUTE_ROTATION),
            music_info=_read(values, SETTING_MUSIC_INFO),
            wake_second_key=_read(values, SETTING_WAKE_SECOND_KEY),
            wall=wall,
        )

    def as_legacy_dict(self):
        """Return the dictionary the Kodi window code expects.

        ``type`` is a mutable list: the monitor may drop and re-add
        ``videos`` while audio is playing.
        """

        return {
            'ar_norm': self.ar_norm,
            'ar_x': self.ar_x,
            'time': self.time,
            'info': self.info,
            'type': list(self.types),
            'info_delay': self.info_delay,
            'mode_times': dict(self.mode_times),
            'cross_prefill': self.cross_prefill,
            'cross_free': self.cross_free,
            'cross_free_paused': self.cross_free_paused,
            'cross_middle_free': self.cross_middle_free,
            'wall_prefill': self.wall_prefill,
            'rotation': self.rotation,
            'rotation_minutes': self.rotation_minutes,
            'mode_switch_minutes': self.mode_switch_minutes,
            'video_volume': self.video_volume,
            'video_mute_rotation': self.video_mute_rotation,
            'music_info': self.music_info,
            'wake_second_key': self.wake_second_key,
            'wall': self.wall.as_dict(),
        }


def choose_mode(types, chooser=choice):
    """Return a randomly chosen mode of ``types``.

    An empty list raises ``IndexError`` like ``random.choice``.
    """

    return chooser(types)
