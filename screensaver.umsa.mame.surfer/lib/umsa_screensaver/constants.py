"""Shared constants of the UMSA screensaver add-on.

Pure data, no Kodi imports and no side effects.
"""

from umsa_core.window_properties import (
    SCREENSAVER_IMAGE_MODES,
    SCREENSAVER_MODE_CROSS,
    SCREENSAVER_MODE_NONE,
    SCREENSAVER_MODE_PROPERTY,
    SCREENSAVER_MODE_SLIDE,
    SCREENSAVER_MODE_STARTING,
    SCREENSAVER_MODE_VIDEOS,
    SCREENSAVER_MODE_WALL,
    SCREENSAVER_RUNNING_PROPERTY,
    SHARED_WINDOW_ID,
)

ACTION_PLAY_NEXTITEM = (14, 112)
ACTION_MOVEMENT_RIGHT = (2,)
ACTION_MOVEMENT_UP = (3,)
ACTION_MOVEMENT_DOWN = (4,)
ACTION_CONTEXT = (117,)
ACTION_VOLUME_UP = 88
ACTION_VOLUME_DOWN = 89
ACTION_STOP = 13
# FastForward: key 'f' of Kodi's keyboard map, FF of a remote
ACTION_PLAYER_FORWARD = 77
# Number0 / Number1: free in a script window, also the CEC digits 0 and 1.
ACTION_MUSIC_FAVORITE = 58
ACTION_MUSIC_NEXT = 59
# Also raised by Kodi itself when the mute changes.
ACTION_MUTE = 91
# Kodi raises it for nothing; the frontend's Action(noop) arrives as 999.
ACTION_NONE = 0
ACTION_NOOP = 999

# Control ids of umsa_overlay.xml.
INFO_LABEL = 102
INFO_DETAIL = 108
PIC_MACHINE = 105
# The generic pictures lie in a control of their own, which colours them.
PIC_MACHINE_GENERIC = 111
LEFT_ART = 104

# Control ids of umsa_saver.xml
IMAGE = [1, 2]
# The stretched counterparts of IMAGE, for pictures with a known aspect ratio.
IMAGE_STRETCHED = [3, 4]
BACKG = [5, 6]

SKIN_NAME = "default"
SKIN_RESOLUTION = "1080i"
SAVER_XML = "umsa_saver.xml"
OVERLAY_XML = "umsa_overlay.xml"

# Coordinate space of SKIN_RESOLUTION for the dynamic controls.
SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080

WINDOW_ID = SHARED_WINDOW_ID
MODE_PROPERTY = SCREENSAVER_MODE_PROPERTY
RUNNING_PROPERTY = SCREENSAVER_RUNNING_PROPERTY

# Kodi stops a woken Python screensaver 15 s later through this alarm
# (SCRIPT_ALARM / SCRIPT_TIMEOUT in Kodi's ApplicationPowerHandling.cpp)
KODI_SCREENSAVER_STOP_ALARM = "sssssscreensaver"

# Seconds between two keys that end an image mode (ssaver_wake_second_key).
LEAVE_WINDOW_SECONDS = 3
# A second event so soon belongs to the same key press.
SAME_KEY_SECONDS = 0.15

# Kodi conditions, true for any video in Kodi's player, also one of the saver.
VIDEO_PAUSED_CONDITION = "Player.HasVideo + Player.Paused"
VIDEO_PLAYS_CONDITION = "Player.HasVideo + !Player.Paused"

# Kodi condition, true while the display sleeps.
DPMS_ACTIVE_CONDITION = "System.DPMSActive"

MODE_NONE = SCREENSAVER_MODE_NONE
MODE_STARTING = SCREENSAVER_MODE_STARTING
MODE_VIDEOS = SCREENSAVER_MODE_VIDEOS
MODE_CROSS = SCREENSAVER_MODE_CROSS
MODE_SLIDE = SCREENSAVER_MODE_SLIDE
MODE_WALL = SCREENSAVER_MODE_WALL
IMAGE_MODES = SCREENSAVER_IMAGE_MODES

ART_TYPES_BY_MODE = {
    MODE_VIDEOS: ['videosnaps'],
    MODE_CROSS: ['covers', 'flyers'],
    MODE_SLIDE: ["covers", "flyers", "cabinets", "cpanel", "marquees"],
    # The wall setting picks among them.
    MODE_WALL: ['snap', 'titles'],
}

AR_NORM = 1.7777
