## Kodi Add-ons: a frontend for MAME with the UMSA twist

What makes this different from all the other emulation frontends?  
It shows all the different ports, conversions and remakes for a software title on one page!  
This is driven by the database from the [UMSA](https://umsa.info) project.

The project consists of three separate Kodi Add-ons:

- plugin.program.umsa.mame.surfer - A frontend for surfing randomly through software lists.
- screensaver.umsa.mame.surfer - A screensaver with multiple modes, also used by the frontend to launch specific modes.
- script.module.umsa.core - Shared modules for database access, artwork scanning and launching external processes. The core Python modules are designed to work independently of Kodi-specific imports.

**Warning** - Development is just for my own fun. Expect lots of bugs. Only tested under Linux.  
Parts of the code have been developed with assistance from large language models.

---

### Features

- Browse related software lists, sources, categories, publishers, years and play status.
- Filter by software lists, categories, number of players and years.
- Attempts to choose a working machine for entries from the MAME software lists.
- Simple support for different emulators which includes chd and zip extraction to a Batocera style directory structure.
- Supports ProgettoSnaps artwork files and a second artwork directory.
- Manuals display in Kodi with [PDF Reader Add-on](https://github.com/i96751414/plugin.image.pdfreader) or an external PDF viewer.
- Screensaver integration with different modes and video play.
- MAME support files scanning.
- Background VGM music playback through MAME's virtual vgmplay driver.
- Choose and start [MAME Action Replays](http://replay.marpirc.net/).
- YouTube videos of a game, played through Kodi's [YouTube Add-on](https://kodi.wiki/view/Add-on:YouTube). The YouTube entries need that add-on installed and enabled; without it they are hidden. UMSA searches through the add-on, which needs your own API keys for searching; without them (or without a result) UMSA searches youtube.com itself. Hits are kept in the media list.
- Support for GameBase64 with MAME, WHDLoad with FS-UAE Launcher and eXoDOS with DOSBox Pure Unleashed.

### Controls

- Directional controls: Navigate in all four directions.
- Select (Enter): Start emulation or open expanded text view.
- Context Menu (C): Open context menus and lists.
- Back (Esc): Close menus and lists.
- VGM playback: Press . (SkipNext) to skip to the next song.
- Screensaver video mode: Press Right to skip to the next video.
- Standard controller configurations are supported.

### Without Kodi

The folder `umsasurf` holds two clients that work with the data of an installed Kodi or without Kodi, with their own data:

- A Qt window with the software lists, filters, pictures as tiles, music, settings and updates.
`python3 umsasurf_qt.py`, see [its instructions](umsasurf/release/README.txt).
- A client for the terminal, with a text interface and commands for scripts.
`python3 umsasurf.py`, see [its instructions](umsasurf/README.txt).

### Screenshots

![screenshot1](plugin.program.umsa.mame.surfer/resources/screenshot1.png)
![screenshot2](plugin.program.umsa.mame.surfer/resources/screenshot2.png)

### Requirements

- Installation of [Kodi](https://kodi.tv) 20 (Nexus) or newer
- [MAME](https://mamedev.org) is optional: UMSA uses the program set in the settings or finds `mame` in the PATH. Without MAME, games start in Kodi RetroPlayer (needs a libretro core installed in Kodi).
- MAME support files for additional information, like [MAME History](https://www.arcade-history.com/index.php?page=download), [Mameinfo](https://mashinfo.github.io/mameinfo) and [Progetto-Snaps DAT](https://www.progettosnaps.net/support/) files
- MAME artwork files, see [Progetto-Snaps](https://www.progettosnaps.net)  
  (the white and empty system boxes are filled with cabinets for example)

### Installation

- Clone the repository or download the zip from '<>Code' > Download ZIP and extract it.
- Copy the three directories to your Kodi Add-ons directory.
- Start Kodi, go to Settings > System > Add-ons and enable 'Unknown sources'.
- Back to Settings > Add-ons > Install from zip file.  
  Search for your downloaded file, select it and Kodi installs all three Add-ons.  
  The UMSA MAME surfer icon should appear in the Program and Games section.
- Start the Add-on and the UMSA settings (owned by the UMSA Core Library) will open.  
  Configure what you can; every setting shows a short help text.  
  The frontend has no settings of its own, its menu entry 'Settings' opens the same dialog.  
  (Artwork: only extracted images supported, like cabinets/cabinets/set.png)
- The Add-on should now start, download the UMSA database and scan the support files.
- Optionally go to Updates and scan your artwork.  
  (runs in the background and takes some time)
- better non-Latin characters support: Settings > Interface > Skin > Fonts > Arial based.  
  (Settings level needs to be at least Standard)
