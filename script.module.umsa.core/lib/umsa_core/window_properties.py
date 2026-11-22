"""Names of the Kodi home-window properties shared by the UMSA add-ons.

Defined once here, because a copy would silently break when the other side is
renamed. Also holds the VGM action verbs sent through ``NotifyAll``. The
screensaver skin ``umsa_saver.xml`` has to repeat ``SCREENSAVER_MODE_PROPERTY``
and ``umsa_overlay.xml`` ``VGM_INFO_PROPERTY`` literally.
"""

SHARED_WINDOW_ID = 10000

SCREENSAVER_MODE_PROPERTY = "UMSA.Screensaver.Mode"
SCREENSAVER_RUNNING_PROPERTY = "UMSA.Screensaver.Running"
SCREENSAVER_MANUAL_PROPERTY = "UMSA.Screensaver.Manual"
EMULATOR_RUNNING_PROPERTY = "UMSA.Emulator.Running"
# Set while the frontend window is open (maintenance closes it first).
FRONTEND_RUNNING_PROPERTY = "UMSA.Frontend.Running"
VGM_INFO_PROPERTY = "UMSA.VGM.Info"
VGM_PLAYING_PROPERTY = "UMSA.VGM.Playing"

VGM_ACTION_VOLUME_UP = "volume_up"
VGM_ACTION_VOLUME_DOWN = "volume_down"
VGM_ACTION_NEXT = "next"
VGM_ACTION_STOP = "stop"
VGM_ACTION_FAVORITE = "favorite"
VGM_ACTION_START_RANDOM = "start_random"
VGM_ACTIONS = (VGM_ACTION_VOLUME_UP, VGM_ACTION_VOLUME_DOWN, VGM_ACTION_NEXT,
               VGM_ACTION_STOP, VGM_ACTION_FAVORITE, VGM_ACTION_START_RANDOM)
