UMSA MAME Surfer - the window

The program for Windows: unpack the whole folder and start umsasurf-qt.exe.
Windows 10 (64 bit) or later; Python is not needed. The program is not signed:
Windows may ask once, then choose "More info" and "Run anyway".

The zip for Python, for every system, needs Python 3.10 or later and a package:

  python3 -m pip install PySide6-Essentials
  python3 umsasurf_qt.py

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
  Ctrl+T               tiles with pictures instead of the list, and back
  Ctrl+Enter           from a set to its title in the software list
  Ctrl+Shift+F         edit the filters
  Ctrl+N               random music, the next title; Ctrl+Shift+N ends it
  F6, Shift+F6         to the next part of the window, back
  F1                   all keys

  List beside search   the saved filters, those of Kodi too; "..." beside it
                       changes them, makes new ones, renames and deletes them
  Folders on the left  show only the games of a system, genre, year ...
  Tab "Sets"           every single version, clones below their parent;
                       "Also on" names other systems
  Table below          the versions of the game on every system
  Tab "Music"          the tracks of the game, a double click plays one
  Right click on the   choose the columns; drag them to another place
  names of columns

Tiles: the menu "View" has the kind of picture (snapshot, title, cover, cabinet,
flyer) and three sizes. They have the filter, the folder and the order of the
list; games without a picture stay there with their title, year and system.

On the right are the pictures and tracks of the game, below them its info: the
box above the text chooses between History, MAMEinfo and the other files.
"View" > "Show" hides the folders, the player, the versions, the pictures and
the info, one by one; the status bar names a folder whose tree is hidden.

Music: the player below the folders plays random music, the menu "Music"
chooses the formats, a filter or only favourites. It waits while a game runs.
VGM is played by MAME and needs the ROMs of its list "vgmplay". SID needs the
program sidplayfp and the collection GameBase64, SPC the program ffplay or mpv;
these are not part of this program. "Options" > "Settings" has a page for them,
and the player says what is missing.

The window opens as it was left. With own data this is kept in
"data/umsasurf_qt.ini", with the data of Kodi in your user folder.

Missing ROMs are loaded when the file romlinks.txt names a source for them. It
lies beside the databases (with own data in the folder "data") and has a line
for every collection, mame, swl, gb64, exodos or whdload:
  mame:https://server/folder/
CHDs are not loaded.

The log of the last run is the file umsasurf_qt.log in the folder of the
temporary files ("data/temp" with own data).

Licences: UMSA MAME Surfer is free software under the GNU GPL, version 3. The
program for Windows also contains Qt and PySide6 of The Qt Company, under the
same licence, with parts of other authors, further Python and the start of
PyInstaller. Its folder "licences" has all texts, the file Sources.txt there
says where the source of each of them is.
