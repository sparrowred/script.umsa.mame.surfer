"""Control IDs, action codes and menu codes of the UMSA frontend.

The control IDs are part of the contract with the skin XML
(``umsa_estuary.xml``, the artwork viewer ``umsa_artview.xml``). A control ID that only the skin uses stays here as
documentation; every other constant is used by a frontend module.
"""

# DAT labels, defined once in Core by the parsers that write them
from umsa_core import dat_parser as _dat
from umsa_core.exodos_parser import DAT_FILE as _DAT_EXODOS
from umsa_core.gb64_scanner import DAT_FILE as _DAT_GB64

# Action codes of Kodi (guilib/Key.h)
# ParentDir, PreviousMenu, NavBack
ACTION_CANCEL_DIALOG = (9, 10, 92)
ACTION_MOVEMENT_LEFT = (1,)
ACTION_MOVEMENT_RIGHT = (2,)
ACTION_MOVEMENT_UP = (3,)
ACTION_MOVEMENT_DOWN = (4,)
ACTION_PLAY_NEXTITEM = (14, 112)
# FastForward: key 'f' of Kodi's keyboard map, FF of a remote
ACTION_PLAYER_FORWARD = (77,)
# Number0 / Number1: Kodi does not use them in a script window; the CEC digits 0 and 1
ACTION_MUSIC_FAVORITE = (58,)
ACTION_MUSIC_NEXT = (59,)
ACTION_STOP = (13,)
ACTION_VOLUME_UP = (88,)
ACTION_VOLUME_DOWN = (89,)
ACTION_CONTEXT = (117,)
ACTION_ENTER = (7,)
# scroll down (RB/RT of a gamepad): next title outside the lists
ACTION_SCROLL_DOWN = (112,)
# movement in a vertical list: up/down, page up/down, mouse wheel,
# scroll up/down (analog trigger), next/previous letter, jump to the
# entry of a digit (CEC digits 2-9), first/last page
ACTION_LIST_SCROLL = (3, 4, 5, 6, 104, 105, 111, 112, 140, 141, 142, 143, 144, 145,
                      146, 147, 148, 149, 159, 160)
# sent by GamelistSettle via the builtin Action(noop)
ACTION_NOOP = (999,)

# seconds without list movement before the gamelist entry is (re)loaded
GAMELIST_SETTLE_DELAY = 0.3
# an onAction callback starting less than this many seconds after the previous
# handler ended was queued while that handler ran (held key) and is dropped
ACTION_BACKLOG_THRESHOLD = 0.02

SERIES_LABEL = 2301
COMPILATION_LABEL = 2302
MEDIA_LABEL = 2303
VIDEO_LABEL = 2005
SOFTWARE_BUTTON = 4000
# controls of the artwork viewer dialog (``umsa_artview.xml``)
ARTVIEW_SLIDES = 6000
ARTVIEW_LABEL = 6001
ARTVIEW_TITLE = 6002
# panels of 2, 4, 9 and 16 pictures
ARTVIEW_GRID_2 = 6102
ARTVIEW_GRID_4 = 6104
ARTVIEW_GRID_9 = 6109
ARTVIEW_GRID_16 = 6116
ARTVIEW_XML = 'umsa_artview.xml'
# ListItem properties of the SYSTEM_WRAPLIST tiles, the skin repeats the names
# and values: 'game' marks the tiles of software with the same name (another
# game), 'favorite' a tile with a favourite set, 'cabinet' a tile showing the
# cabinet of another set (parent, clone or stand-in machine)
MACHINE_GAME_PROPERTY = 'game'
MACHINE_GAME_OTHER = 'other'
MACHINE_FAVORITE_PROPERTY = 'favorite'
MACHINE_FAVORITE_YES = 'true'
MACHINE_CABINET_PROPERTY = 'cabinet'
MACHINE_CABINET_STAND_IN = 'standin'
# ListItem property of a GAME_LIST entry whose preview is a machine cabinet;
# the skin repeats name and value and shows it with its aspect ratio kept
GAMELIST_PICTURE_PROPERTY = 'picture'
GAMELIST_PICTURE_CABINET = 'cabinet'
# ListItem properties of the SET_LIST items: emulation status of the set
# ('good', 'imperfect', 'preliminary' or empty); the skin repeats the names and
# builds the texture of the focus arrow from the value (arrow_<value>.png).
# 'emulation_system' is set only when the system of a software-list set has
# another status than the set: the skin then colours the lower half of the
# arrow with it (arrow_lower_<value>.png) and 'emulation' holds the set's own
SET_EMULATION_PROPERTY = 'emulation'
SET_EMULATION_SYSTEM_PROPERTY = 'emulation_system'
MAIN_MENU = 4901
GROUP_GAME_LIST = 407
GROUP_FILTER = 408
TEXTLIST = 4033
# keys of the TEXTLIST entries that are no DAT text (ListItem property 'key');
# the 'no info' entry stands for a missing DAT text and opens no text viewer
TEXTLIST_KEY_PROPERTY = 'key'
TEXTLIST_KEY_NO_INFO = 'no_info'
TEXTLIST_KEY_EMU_OUTPUT = 'emu_output'
# the 'status' entry after the DAT texts shows the favourite set; a click
# saves the selected set as favourite
TEXTLIST_KEY_STATUS = 'status'
# the 'xml_info' entry before the status entry shows the XML of the set once
# a click has read it; 'filled' marks that the text is there
TEXTLIST_KEY_XML_INFO = 'xml_info'
TEXTLIST_FILLED_PROPERTY = 'filled'
# the WIP entries: the context key on 'wip_info' (WIP Mame/Mess) lists the
# software of the driver, on 'wip_driver' it switches to the driver's system
TEXTLIST_KEY_WIP_INFO = 'wip_info'
TEXTLIST_KEY_WIP_DRIVER = 'wip_driver'
# DAT texts that get the play statistics line, the first one present wins
TEXTLIST_PLAYED_TARGETS = (_dat.DAT_HISTORY, _DAT_EXODOS, _DAT_GB64)
DAT_EXODOS = _DAT_EXODOS
DAT_GB64 = _DAT_GB64
# placeholder in TEXTLIST_ORDER for DAT labels not listed by name (support
# files with another name); they sort alphabetically
TEXTLIST_OTHER_CATEGORIES = None
# fixed order of the DAT entries in TEXTLIST ('Emulator output' is appended
# after an emulator run by emulator_setup.add_or_update_emu_output). The DAT
# parser labels an entry with the name of its support file without extension,
# so the names below are the display order of the known files, no parser
# categories.
TEXTLIST_ORDER = (
    _dat.DAT_HISTORY,
    'mameinfo',
    'messinfo',
    'sysinfo',
    _DAT_EXODOS,
    _DAT_GB64,
    'gameinit',
    'command',
    'mamescore',
    TEXTLIST_OTHER_CATEGORIES,
    # WIP sections of the info texts (split off for the display)
    _dat.INFO_WIP_LABELS['mameinfo'],
    _dat.INFO_WIP_LABELS['messinfo'],
    _dat.DRIVER_WIP,
)
IMAGE_RIGHT = 2232
IMAGE_BIG_LIST = 2233
IMAGE_LIST = 2223
LEFT_IMAGE_HORI = 2222
LEFT_IMAGE_VERT = 2221
SET_LIST = 4003
SYSTEM_BORDER = 2405
SYSTEM_WRAPLIST = 4005
MACHINE_PLUS = 4210
MACHINE_COUNT = 4211
MACHINE_SEP1 = 2406
MACHINE_SEP2 = 2407
MACHINE_SEP3 = 2408
LISTMODE_MENU = 4902
GAME_LIST = 4007
GAME_LIST_BG = 4107
GAME_LIST_LABEL = 4117
GAME_LIST_LABEL_ID = 4217
GAME_LIST_OPTIONS = 4118
GAME_LIST_SORT = 4119
GAME_LIST_IMAGE = 4115
GAME_LIST_TEXT = 4114
FILTER_CATEGORY_LIST = 4008
FILTER_CONTENT_LIST_ACTIVE = 4088
FILTER_CONTENT_LIST_INACTIVE = 4089
FILTER_LIST_BG = 4108
FILTER_LABEL = 4109
FILTER_LABEL2 = 4110
FILTER_OPTIONS = 4116
MUSIC_INFO = 4100
MUSIC_INFO_UMSA = 4102
LABEL_STATUS = 4101
SHADOW_MACHINE = 4201
SHADOW_SET = 4202
SHADOW_DAT = 4203
# controls with a list or an option wraplist: the scroll keys move them
LIST_CONTROLS = (
    GAME_LIST, MAIN_MENU, LISTMODE_MENU, FILTER_CATEGORY_LIST, FILTER_CONTENT_LIST_ACTIVE,
    FILTER_CONTENT_LIST_INACTIVE, FILTER_OPTIONS, GAME_LIST_OPTIONS, GAME_LIST_SORT,
)

# kind of the list shown in GAME_LIST (UMSA.gamelist_kind): the handlers
# dispatch on it, never on the visible list title
KIND_SOFTWARE = 'software'
KIND_SELECT = 'select'
KIND_MACHINES = 'machines'
KIND_MEDIA = 'media'
KIND_VGM_TRACKS = 'vgm_tracks'
KIND_SID_TUNES = 'sid_tunes'
KIND_SPC_TRACKS = 'spc_tracks'
KIND_ALL_TRACKS = 'alltracks'

# GAME_LIST entries carry their id in label2, optionally as '<what>::<id>'
ENTRY_ACTION = 'action'
ENTRY_SEARCH = 'search'
ENTRY_SERIES = 'series'
# track row of the VGM track list: 'vgmtrack::<1-based track>'
ENTRY_VGM_TRACK = 'vgmtrack'
# media row of the media list: 'mediafile::<art_id>'
ENTRY_MEDIA_FILE = 'mediafile'
# SID row of the media list: 'sid::<art_id>'
ENTRY_SID = 'sid'
# tune row of the SID tune list: 'sidtune::<1-based tune>'
ENTRY_SID_TUNE = 'sidtune'
# SPC set row of the media list: 'spc::<set name>'
ENTRY_SPC = 'spc'
# track row of the SPC track list: 'spctrack::<1-based track>'
ENTRY_SPC_TRACK = 'spctrack'
# heading row of the media list: 'group::<GROUP_*>'
ENTRY_GROUP = 'group'
GROUP_MUSIC = 'music'
# the keys of the other groups equal the categories of ``categorize_art_type``
GROUP_MANUAL = 'manual'
GROUP_EXTRA = 'extra'
GROUP_VIDEO = 'video'
GROUP_ARTWORK = 'artwork'
# row of the artwork group: 'artwork::<ARTWORK_*>'
ENTRY_ARTWORK = 'artwork'
ARTWORK_COVER = 'cover'
ARTWORK_ALL = 'all'
ARTWORK_COMPARE = 'compare'
# track row of the all-tracks list: 'alltrack::<kind>|<set key>|<1-based track>'
ENTRY_ALL_TRACK = 'alltrack'
# set title row of the all-tracks list: 'alltrackset::<n>', no action
ENTRY_ALL_TRACK_SET = 'alltrackset'
# last row of the VGM track, SID tune and SPC track lists: 'album::1' plays them all
ENTRY_ALBUM = 'album'
ACTION_START_MAME = 'mame'
ACTION_START_KODI = 'kodi'
ACTION_START_EXODOS = 'exodos'
ACTION_START_EXODOS_ALT = 'exodos_alt'
ACTION_CHOOSE_EMULATOR = 'choose_emulator'
SEARCH_YOUTUBE = 'youtube'
SEARCH_MARP = 'marp'
# row after a full page of replays: 'search::marpmore'
SEARCH_MARP_MORE = 'marpmore'

# keys of the GAME_LIST_OPTIONS / FILTER_OPTIONS entries (label2)
OPTION_NEW_SEARCH = 'new search'
OPTIONS_PLAY_STATUS = ('time_played', 'last_played', 'play_count')
OPTIONS_ORDER = ('name', 'year', 'publisher')
# sort options of the favourites list: option key -> SoftwareDetails order
OPTIONS_FAVORITES = {
    'fav_name': 'name', 'fav_year': 'year',
    'fav_publisher': 'publisher', 'fav_swl': 'swl',
    'fav_last_played': 'last_played',
}
OPTIONS_YEAR_SPAN = {'year_span_0': 0, 'year_span_1': 1, 'year_span_2': 2}
FILTER_OPTION_ALL = 'all'
FILTER_OPTION_NONE = 'none'
FILTER_OPTION_INVERT = 'invert'

# keys of the filter category list entries that are no category (label2):
# a saved filter is FILTER_ITEM_PREFIX + its name
FILTER_ITEM_PREFIX = 'filter::'
FILTER_KEY_NEW = 'action::new_filter'
FILTER_KEY_MORE = 'action::more_filters'

M_MACHINE = 21
M_SERIES = 3
M_MEDIA = 4
M_SEARCH = 5
M_SEARCH_NEW = 51
M_ALL = 61
M_MAKER = 62
M_CAT = 63
M_YEAR = 64
M_SOURCE = 65
M_SWL = 66
M_REC = 67
M_FILTER = 7
M_UPD = 81
M_SSAVER = 82
M_PLAYSTAT = 83
M_LSSAVER = 84
M_FAVORITES = 85
M_ASETTINGS = 86
M_EXIT = 9
M_PLAYERS = 90
M_STATUS_OVERVIEW = 201
M_FULLSCREEN = 202
M_PLAY_MUSIC = 203
M_HELP = 204

# order of listmode submenu for select
SUBMENU_ORDER = {
    M_ALL: 0, M_SERIES: 1, M_MAKER: 2, M_CAT: 3, M_REC: 4, M_YEAR: 5, M_PLAYERS: 6,
    M_SWL: 7, M_SOURCE: 7, M_SSAVER: 8, M_FAVORITES: 8, M_LSSAVER: 9, M_PLAYSTAT: 10
}

# public filter category labels in writer/file order
FILTER_CATEGORY_KEYS = (
    "Softwarelists",
    "Game Categories",
    "Machine Categories",
    "Years",
    "Players",
)
