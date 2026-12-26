UMSA MAME Surfer - the window

Unpack the whole folder and start umsasurf-qt.exe. Windows 10 (64 bit) or
later; Python is not needed. The program is not signed: Windows may ask once,
then choose "More info" and "Run anyway".

With the UMSA add-ons of an installed Kodi the program shows their games and
settings and starts games with the MAME set there. The settings of Kodi are only
read; favourites and played games are stored there. Close Kodi before you use
the menu "Update".

Without them, or with a file named "portable" in this folder, it keeps its own
data in the folder "data". The first start loads the game database from
umsa.info (about 9 MB), asks for the program file of MAME and then for the
folders of pictures and texts.

The menu "Options" has the settings: MAME, the folders of Progetto-SNAPS
(pictures), of the support files (texts) and of the collections, regions and the
start of MAME. The menu "Update" reads these folders again after a change, also
after an update of MAME, and loads the current game database. "ROMs that are
there" looks for your files; after it, sets without ROMs are grey.

  Type in the list     search; two letters also find similar names
  Ctrl+F, Esc          go to the search, end it
  Enter, double click  start the chosen game; "Stop" above the list ends it
  Shift+Enter          choose the emulator, for once or for ever, or add one
  Ctrl+D               make the chosen version the favourite, or take that away
  Ctrl+1, Ctrl+2       the tabs "Software" and "Sets"
  Ctrl+Enter           from a set to its title in the software list
  F6, Shift+F6         to the next part of the window, back
  F1                   all keys

  List on the left     a filter saved in Kodi or with "umsasurf filters"
  Folders on the left  show only the games of a system, genre, year ...
  Tab "Sets"           every single version, clones below their parent;
                       "Also on" names other systems
  Table below          the versions of the game on every system
  Right click on the   choose the columns; drag them to another place
  names of columns

The window opens as it was left. With own data this is kept in
"data/umsasurf_qt.ini", with the data of Kodi in your user folder.

Missing ROMs are loaded when the file romlinks.txt names a source for them. It
lies beside the databases (with own data in the folder "data") and has a line
for every collection, mame, swl, gb64, exodos or whdload:
  mame:https://server/folder/
CHDs are not loaded.

The log of the last run is the file umsasurf_qt.log in the folder of the
temporary files ("data/temp" with own data).

Licences: UMSA MAME Surfer is free software under the GNU GPL, version 3
(licences/GPL-3.0.txt). It contains Python (licences/Python.txt) and, also under
the GNU GPL version 3, Qt and PySide6 of The Qt Company:
https://doc.qt.io/qt-6/licensing.html, source https://download.qt.io.
