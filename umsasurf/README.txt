umsasurf - the UMSA game database on the command line

Needs Python 3.10 or later, nothing else.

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

A Kodi in another place: --kodi DIR, the folder with "addons" and "userdata".

To call it as "umsasurf" on Linux and macOS:

  ln -s "$PWD/umsasurf.py" ~/.local/bin/umsasurf
