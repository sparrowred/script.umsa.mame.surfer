umsasurf - the UMSA game database on the command line

Needs Python 3.10 or later, nothing else.

  python3 umsasurf.py                   the UI for the terminal
  python3 umsasurf.py --help            all commands
  python3 umsasurf.py config list       which data are in use, all settings

With the UMSA add-ons of an installed Kodi, umsasurf uses their modules,
settings and databases. The settings of Kodi are only read.

Without them, with --portable or with a file named "portable" in this folder,
it uses its own data in the folder "data":

  python3 umsasurf.py --portable update
  python3 umsasurf.py --portable config set mame_exe /usr/games/mame
  python3 umsasurf.py --portable search "metal slug"
  python3 umsasurf.py --portable start mslug

The zip "umsasurf-cli-kodi" has no folder "core" and no data of its own: it only
works with the add-ons of an installed Kodi, and says when they do not fit.

The UI has six pages: the player for random music, the search, all games by
folders and as a list, favourites, history, and the library with statistics,
saved filters, updates and settings. A game opens a page of its own with its
versions, texts and tracks; it starts there, with another emulator if you like.
? shows the keys, the first ones: space plays, Tab goes to the next page,
/ searches, q ends. It needs a window of 40 x 10 characters, better 80 x 24.
--no-live-search turns the search while typing off (F2 does it in the UI), then
only Enter searches.

The Python for Windows needs one more package for the UI, the commands do not:

  py -m pip install windows-curses

Music of a command plays until the command ends. VGM needs MAME, SID sidplayfp,
SPC ffplay or mpv. SIDs come from GameBase64 (setting gb64_dir):

  python3 umsasurf.py scan gb64
  python3 umsasurf.py music play --kinds vgm,sid
  python3 umsasurf.py music list mslug
  python3 umsasurf.py music track mslug 4

Keys: n or space next title, f favourite, + and - volume (only VGM, needs
MAME 0.278 or later), q end.

Games of software lists start only after a scan of the machine index of MAME:

  python3 umsasurf.py scan dats

"folders" shows the folders with the number of their games, "list" the games of
one of them. --sets lists every set with its short name for "start":

  python3 umsasurf.py folders genres
  python3 umsasurf.py list genres/maze --order year
  python3 umsasurf.py list years/1980s --sets --text "pac man"

"info" names the pictures of a game after a scan of their folders: those of
progettosnaps.net (setting progettosnaps_dir) and your own (own_artwork_dir):

  python3 umsasurf.py scan artwork

About a game and the whole library:

  python3 umsasurf.py info mslug --text history
  python3 umsasurf.py favourites add mslug
  python3 umsasurf.py history --order time_played
  python3 umsasurf.py stats

Saved filters. A * stands for any text. In the UI: page "Library", Enter edits a
filter, c copies, r renames and x deletes it; / finds entries in the long lists:

  python3 umsasurf.py filters create shmups
  python3 umsasurf.py filters edit shmups --none years --add years "198*"
  python3 umsasurf.py search star --filter shmups

Other emulators than MAME, for a software list or a driver of MAME:

  python3 umsasurf.py emulators add fceux nes
  python3 umsasurf.py emulators default nes/smb --emulator fceux --whole-list

ROMs. "scan roms" remembers which sets are there, "roms check" names the files
that a game misses. "roms download" and "start" load them, when the file
romlinks.txt beside the databases names a source for a collection (mame, swl,
gb64, exodos or whdload), one per line, for example mame:https://server/folder/

  python3 umsasurf.py scan roms
  python3 umsasurf.py roms check mslug

"maintenance" cleans up or deletes databases. With the data of Kodi, close Kodi
before. Changes of a filter count in Kodi after its next start; while Kodi runs,
its frontend may overwrite them.

A Kodi in another place: --kodi DIR, the folder with "addons" and "userdata".

To call it as "umsasurf" on Linux and macOS:

  ln -s "$PWD/umsasurf.py" ~/.local/bin/umsasurf

Then the Tab key can complete commands, options, games, filters, emulators and
settings. Add the line of your shell:

  bash 4.4 or later, in ~/.bashrc:
    . <(umsasurf completion bash)
  zsh, in ~/.zshrc, below the line with compinit or oh-my-zsh if there is one:
    . <(umsasurf completion zsh)
  fish, once in the shell, again after an update of umsasurf:
    umsasurf completion fish > ~/.config/fish/completions/umsasurf.fish

Names of games are completed from two letters on, "nes/" shows the games of a
software list.

There is also a window, with pictures and tiles, in the zips "umsasurf" and
"umsasurf-qt" (README-qt.txt). As a program for Windows it needs no Python;
elsewhere it needs the package PySide6-Essentials:

  python3 -m pip install PySide6-Essentials
  python3 umsasurf_qt.py

umsasurf is free software under the GNU GPL, version 3, see LICENSE.txt. The
source: https://github.com/sparrowred/script.umsa.mame.surfer
