"""``roms``: look for the files of a game and download the missing ones."""

import sys
from pathlib import Path

from umsa_core.launch.emulation import Emulation
from umsa_core.launch.workflow import mame_machine
from umsa_core.library import open_profile
from umsa_core.settings import EmulationPaths
from umsa_core_python import CoreLog

from ..arguments import add_game_arguments, add_profile_option
from ..errors import UsageError
from ..library.find import find_game
from ..library.info import set_label
from ..library.rom_files import Downloads, find_files
from ..library.settings import read_settings
from ..terminal.interrupt import Interrupt
from ..terminal.launch_ui import TerminalUi
from ..terminal.output import say


def add_commands(commands) -> None:
    roms = commands.add_parser(
        'roms', help='look for the ROMs of a game and download the missing ones')
    actions = roms.add_subparsers(dest='action', required=True)
    check = actions.add_parser(
        'check', help='show which files of a game are there and which are missing',
        description='Look for the files of a set and of the parent, BIOS and device sets it '
                    'needs, in the ROM folders of the settings and in the ROM cache.')
    check.set_defaults(handler=_check)
    download = actions.add_parser(
        'download', help='download the missing archives of a game into the ROM cache',
        description='Download what "roms check" misses from the sources in the file '
                    'romlinks.txt beside the databases. It has a line for every collection, '
                    'mame, swl, gb64, exodos or whdload: "mame:https://server/folder/". '
                    'CHDs are not downloaded.')
    download.set_defaults(handler=_download)
    for parser in (check, download):
        add_game_arguments(parser)
        add_profile_option(parser)


def _search(args, home, choose_system=None) -> tuple:
    """Return ``(set, its RomFiles, the Emulation, its MAME machine)``.

    ``choose_system`` as in ``Emulation.from_settings``.
    """

    host = home.host()
    settings = read_settings(host)
    paths = EmulationPaths.from_core(settings, sys.platform, str(Path.home()))
    emulation = Emulation.from_settings(settings, paths, str(host.paths.dat_db), choose_system)
    with open_profile(host.paths, settings.region_preferences) as profile:
        actset = find_game(profile, args, settings.vgm_show_machine_list).actset
        machine = mame_machine(actset) if paths.mame_exe else None
        files = find_files(emulation, profile, actset, machine)
        if actset['swl_name'] == 'mame' and profile.dats.get_mame_source() is None:
            say('without the machine index of MAME only the set and its parent are checked: '
                'run "umsasurf scan dats"')
    return actset, files, emulation, machine


def _check(args, home) -> int:
    with CoreLog():
        actset, files, _emulation, _machine = _search(args, home)
    print(f"{actset['gamename']} [{set_label(actset)}]")
    for path in files.found:
        print(f'  found    {path}')
    for name in files.missing:
        print(f'  missing  {name}')
    for name in files.missing_disks:
        print(f'  missing  {name}.chd')
    if files.missing or files.missing_disks:
        return 1
    if not files.found:
        print('  nothing is missing: the set needs no files, or they are in the zip of its parent')
    return 0


def _download(args, home) -> int:
    interrupt = Interrupt()
    links_file = home.host().paths.romlinks_file
    if not links_file.is_file():
        raise UsageError(f'{links_file} is missing: it names the sources, a line for every '
                         'collection, for example "mame:https://server/folder/"')
    with CoreLog() as log:
        actset, files, emulation, machine = _search(
            args, home, TerminalUi(interrupt).choose_system)
        for name in files.missing_disks:
            say(f'missing, and never downloaded: {name}.chd')
        if not files.missing:
            say(f"no archive of {actset['gamename']} is missing")
            return 1 if files.missing_disks else 0
        downloads = Downloads(emulation, links_file, interrupt)
        plan = downloads.plan(machine)
        without = [name for name in files.missing if name not in {entry.name for entry in plan}]
        for name in without:
            say(f'no source for {name} in {links_file}')
        loaded = downloads.run(plan)
    for warning in dict.fromkeys(log.warnings()):
        say(warning)
    return 0 if loaded and not without and not files.missing_disks else 1
