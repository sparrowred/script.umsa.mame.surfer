"""Names of the Kodi home-window properties shared by the UMSA add-ons.

Defined once here, because a copy would silently break when the other side is
renamed. Also holds the VGM action verbs (command names of the music service sent
through ``NotifyAll``), the other protocol names of the music service, the values of the screensaver mode
property, and the add-on id of the frontend, which the screensaver addresses. The
skins have to repeat names literally: ``umsa_saver.xml`` ``SCREENSAVER_MODE_PROPERTY``,
``umsa_overlay.xml`` ``VGM_INFO_PROPERTY``, ``umsa_estuary.xml`` both and
``MUSIC_ACTIVE_PROPERTY``.
"""

SHARED_WINDOW_ID = 10000
FRONTEND_ADDON_ID = "plugin.program.umsa.mame.surfer"

SCREENSAVER_MODE_PROPERTY = "UMSA.Screensaver.Mode"
SCREENSAVER_RUNNING_PROPERTY = "UMSA.Screensaver.Running"
SCREENSAVER_MANUAL_PROPERTY = "UMSA.Screensaver.Manual"
# Values of SCREENSAVER_MODE_PROPERTY; umsa_saver.xml and umsa_estuary.xml repeat names of them.
SCREENSAVER_MODE_NONE = "no"
SCREENSAVER_MODE_STARTING = "starting"
SCREENSAVER_MODE_VIDEOS = "videos"
SCREENSAVER_MODE_CROSS = "cross"
SCREENSAVER_MODE_SLIDE = "slide"
SCREENSAVER_MODE_WALL = "wall"
SCREENSAVER_IMAGE_MODES = (SCREENSAVER_MODE_CROSS, SCREENSAVER_MODE_SLIDE,
                           SCREENSAVER_MODE_WALL)
SCREENSAVER_MODES = (SCREENSAVER_MODE_VIDEOS, *SCREENSAVER_IMAGE_MODES)
EMULATOR_RUNNING_PROPERTY = "UMSA.Emulator.Running"
# Set while the frontend window is open (maintenance closes it first).
FRONTEND_RUNNING_PROPERTY = "UMSA.Frontend.Running"
# Id of the open frontend window: a second start activates it instead of opening another.
FRONTEND_WINDOW_PROPERTY = "UMSA.Frontend.WindowId"
VGM_INFO_PROPERTY = "UMSA.VGM.Info"
VGM_PLAYING_PROPERTY = "UMSA.VGM.Playing"
# Set while the music runs in Kodi's own player (an audiodecoder add-on): a
# video would end it. Stays set between two tracks, unlike Player.HasAudio.
VGM_KODI_PLAYER_PROPERTY = "UMSA.VGM.KodiPlayer"

VGM_ACTION_VOLUME_UP = "volume_up"
VGM_ACTION_VOLUME_DOWN = "volume_down"
VGM_ACTION_NEXT = "next"
VGM_ACTION_STOP = "stop"
VGM_ACTION_FAVORITE = "favorite"
VGM_ACTION_START_RANDOM = "start_random"
VGM_ACTIONS = (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN, VGM_ACTION_NEXT,
               VGM_ACTION_STOP, VGM_ACTION_FAVORITE, VGM_ACTION_START_RANDOM)

# Protocol of the music service: NotifyAll methods "<method>.<name>" with a JSON
# object as data. The six VGM_ACTION_* verbs are command names too.
MUSIC_COMMAND_METHOD = "UMSA.Music.Command"
MUSIC_EVENT_METHOD = "UMSA.Music.Event"
MUSIC_EVENT_FAVORITE_CHANGED = "favorite_changed"
MUSIC_COMMAND_PLAY_PLAYLIST = "play_playlist"
MUSIC_COMMAND_PLAY_TUNES = "play_tunes"
MUSIC_COMMAND_PLAY_VGM = "play_vgm"
MUSIC_COMMAND_PLAY_VGM_ALBUM = "play_vgm_album"
MUSIC_COMMAND_STOP_ALL = "stop_all"
MUSIC_COMMAND_SUSPEND = "suspend"
MUSIC_COMMAND_RESUME = "resume"
MUSIC_COMMAND_TOGGLE_FAVORITE = "toggle_favorite"
MUSIC_COMMANDS = (MUSIC_COMMAND_PLAY_PLAYLIST, MUSIC_COMMAND_PLAY_TUNES,
                  MUSIC_COMMAND_PLAY_VGM, MUSIC_COMMAND_PLAY_VGM_ALBUM,
                  MUSIC_COMMAND_STOP_ALL, MUSIC_COMMAND_SUSPEND, MUSIC_COMMAND_RESUME,
                  MUSIC_COMMAND_TOGGLE_FAVORITE, *VGM_ACTIONS)
# State of the music service; the kind is "vgm", "sid", "spc" or empty.
MUSIC_ACTIVE_PROPERTY = "UMSA.Music.Active"
MUSIC_KIND_PROPERTY = "UMSA.Music.Kind"
