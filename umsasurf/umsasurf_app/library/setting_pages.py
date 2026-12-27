"""The settings of Core that a person changes here: their pages, texts and paths."""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from umsa_core.settings import NO_COUNTRY, path_settings, setting_choices

from .emulators import program_path
from .settings import emulation_paths, full_path


class Entry(NamedTuple):
    """A setting in the dialog; ``choices`` are the texts of its values where they need one."""

    name: str
    label: str
    help: str
    choices: dict[str, str] | None = None


PAGES = {
    'Folders': (
        Entry('mame_exe', 'MAME', 'The program file. Empty: the MAME of the PATH.'),
        Entry('progettosnaps_dir', 'Progetto-SNAPS',
              'Pictures from progettosnaps.net, unpacked: snap, titles, cabinets, flyers …'),
        Entry('support_files_dir', 'Support files',
              'Texts for MAME: history.xml, mameinfo.dat, gameinit.dat …'),
        Entry('own_artwork_dir', 'Own pictures', 'In the same folders as Progetto-SNAPS; they come first.'),
        Entry('gb64_dir', 'GameBase64', 'The folder of the collection for the C64.'),
        Entry('exodos_dir', 'eXoDOS', 'The folder of the collection for DOS.'),
        Entry('whdload_dir', 'WHDLoad', 'The folder of the collection for the Amiga.'),
        Entry('spcsets_dir', 'SPC sets', 'Music of the Super Nintendo from snesmusic.org, one .rsn per set.'),
        Entry('rom_temp_dir', 'Folder for copies',
              'For ROMs that are unpacked and for the ROM cache. Empty: a folder of the system.'),
    ),
    'Emulation': (
        Entry('emulation_start', 'Start mode', 'How MAME is started.', {
            '0': 'normal', '1': 'watch: shows the output after an error',
            '2': 'fallback: in a terminal, "Stop" cannot end it'}),
        Entry('terminal', 'Terminal', 'For the mode "fallback", for example xterm. Not needed on Windows.'),
        Entry('rom_cache', 'Start from a copy of the ROMs',
              'Copies ROMs and CHDs first, good for a slow network.'),
        Entry('batocera_layout', 'Sort the copies as Batocera does',
              'One folder per system. Off: one folder per set.'),
        Entry('mame_ini', 'mame.ini', 'Empty: the one MAME would use itself.'),
        Entry('mame_working_dir', 'MAME works in', 'Relative folders of the mame.ini begin here.'),
        Entry('chdman_exe', 'chdman', 'Unpacks CHDs. Empty: the one beside MAME or of the PATH.'),
    ),
    'Display': (
        Entry('pref_country', 'Region 1', 'The version that is chosen first when a game has several.'),
        Entry('pref_country2', 'Region 2', 'When there is no version for region 1.'),
        Entry('pref_country3', 'Region 3', 'When there is none for the regions 1 and 2.'),
        Entry('vgm_show_machine_list', 'Show the music sets of a game', 'As versions beside its games.'),
        Entry('media_cache_mode', 'Copy pictures before they are shown', 'Good for a slow network.', {
            '0': 'only those in archives', '1': 'all of an archive at once',
            '3': 'those in archives, and videos', '2': 'always'}),
        Entry('media_cache_mb', 'Space for copies (MB)', 'The oldest ones are deleted first.'),
    ),
    'Music': (
        Entry('vgm_max_duration', 'Longest VGM (seconds)',
              'A VGM title stops after this time, 20 to 300.'),
        Entry('vgmplay_exe', 'MAME for VGM',
              'A MAME of its own for Video Game Music. Empty: the MAME of the games.'),
        Entry('sidplay_exe', 'Player for SIDs', 'For example sidplayfp. Empty: the sidplayfp of the PATH.'),
        Entry('spcplay_exe', 'Player for SPCs',
              'gme-pulse, or ffplay or mpv with libgme. Empty: the ffplay or mpv of the PATH.'),
        Entry('archiver_exe', 'Unpacks .rsn',
              'unar, unrar or a 7z that knows RAR. Empty: what the PATH has of them.'),
    ),
}
# the paths of a file, all others are folders
FILES = ('mame_exe', 'terminal', 'mame_ini', 'chdman_exe', 'vgmplay_exe', 'sidplay_exe', 'spcplay_exe',
         'archiver_exe')
# what stands in for an empty setting, by the attribute of EmulationPaths
_STAND_INS = ('mame_exe', 'mame_ini', 'mame_working_dir', 'chdman_exe')


def value_texts(entry: Entry) -> dict[str, str]:
    """Return the texts of the values ``entry`` can have, empty for free text and for a number."""

    return entry.choices or {
        value: 'no other' if value == NO_COUNTRY else value for value in setting_choices(entry.name)}


def typed_path(text: str) -> str:
    """Return the full path a person typed or pasted, ``''`` for none."""

    # Windows copies a path with quotes
    text = text.strip().strip('"')
    return full_path(text) if text else ''


def store_setting(host, name: str, text: str) -> str:
    """Store a setting and return its new value: an application of macOS gives the program inside of it.

    Raises:
        UsageError: There is no such program.
        KeyError, ValueError, OSError: As ``PythonHost.change_setting``.
    """

    if name in FILES and text.endswith('.app'):
        text = program_path(Path(text))
    host.change_setting(name, text)
    return text


def look_for_paths(settings) -> tuple[dict[str, str], set[str]]:
    """Look at the paths of ``settings``: a folder in the network can take seconds.

    Returns:
        ``(what stands in for an empty setting, settings whose path does not
        exist)``, both by the name of the setting.
    """

    texts = {name: getattr(settings, name) for name in path_settings()}
    paths = emulation_paths(settings)
    stand_ins = {name: getattr(paths, name) for name in _STAND_INS if not texts[name]}
    return ({name: text for name, text in stand_ins.items() if text},
            {name for name, text in texts.items() if text and not os.path.exists(text)})
