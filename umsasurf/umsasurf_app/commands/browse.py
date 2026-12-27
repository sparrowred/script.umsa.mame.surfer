"""``folders`` and ``list``: the whole library, by folder, filter and text."""

from umsa_core.library import open_profile

from ..arguments import add_profile_option
from ..completion import values
from ..errors import UsageError
from ..library.find import filter_selections
from ..library.folder_tree import find_folder, folder_nodes, walk
from ..library.list_rows import ORDERS, PLAY_ORDERS, SetRows, SoftwareRows
from ..library.personal import read_personal
from ..library.settings import read_settings
from ..terminal.output import say


def add_commands(commands) -> None:
    folders = commands.add_parser(
        'folders', help='show the folders of all games: systems, genres, machines, years, players',
        description='Show the folders with the number of their games, without FOLDER only the '
                    'first ones. "list" shows the games of a folder.')
    _add_folder(folders, 'a folder, everything below it is shown (systems or systems/computer)')
    add_profile_option(folders)
    folders.set_defaults(handler=_folders)

    listing = commands.add_parser(
        'list', help='list all games, or those of a folder',
        description='List games by title. An upper or a lower case letter makes no difference.')
    _add_folder(listing, 'only the games of this folder, as "folders" shows it (years/1980s)')
    listing.add_argument('--sets', action='store_true',
                         help='list every set with its short name for "start", not only the games')
    listing.add_argument('--text', metavar='WORDS', default='',
                         help='only titles with all these words, with --sets also short names'
                         ).completer = ()
    listing.add_argument('--filter', metavar='NAME', help='only games of this saved filter'
                         ).completer = values.filters
    listing.add_argument('--order', choices=tuple(ORDERS),
                         help='played: how often, time: how long, last: when (default: title, for '
                              'the folder "played": last)')
    add_profile_option(listing)
    listing.set_defaults(handler=_list)


def _add_folder(parser, text: str) -> None:
    parser.add_argument('folder', nargs='?', metavar='FOLDER', help=text).completer = values.folders


def _find(nodes, text: str):
    """Return the folder ``text``.

    Raises:
        UsageError: There is none.
    """

    folder = find_folder(nodes, text.strip('/'))
    if folder is None:
        raise UsageError(f'there is no folder {text!r}: "umsasurf folders" shows the first ones, '
                         '"umsasurf folders systems" those below')
    return folder


def _folders(args, home) -> int:
    with open_profile(home.host().paths) as profile:
        nodes = [*read_personal(profile).folders(),
                 *folder_nodes(profile.gamelist.folders(profile.gamelist.all_software()))]
    if args.folder is None:
        lines = [(node.name, node) for node in nodes]
    else:
        folder = _find(nodes, args.folder)
        path = next(path for path, node in walk(nodes) if node is folder)
        lines = list(walk([folder], path.removesuffix(folder.name)))
    for path, node in lines:
        print(f'{len(node.software_ids()):7}  {path}')
    return 0


def _list(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    with open_profile(host.paths) as profile:
        gamelist = profile.gamelist
        personal = read_personal(profile)
        software = gamelist.all_software()
        folder = passing = None
        if args.folder is not None:
            nodes = [*personal.folders(), *folder_nodes(gamelist.folders(software))]
            folder = _find(nodes, args.folder)
        rows = SoftwareRows(software)
        if args.sets:
            rows = SetRows(gamelist.all_sets(settings.vgm_show_machine_list), rows.systems())
            rows.clones_below = False
        if args.filter is not None:
            gamelist.define_filter(filter_selections(profile, args.filter))
            passing = gamelist.passing_sets()
    rows.personal = personal
    rows.limit(passing, folder)
    rows.contain(args.text)
    if args.order is not None:
        rows.order(args.order)
    for row in rows.shown:
        text = _set_line(row) if args.sets else (
            f"{row['name']} ({row['year']}) — {row['company']} [ID: {row['id']}]")
        played = rows.cell(row, rows.order_column(args.order)) if args.order in PLAY_ORDERS else ''
        print(f'{text}  {played}' if played else text)
    if not rows.shown:
        say('no game is in this list')
        return 1
    return 0


def _set_line(row) -> str:
    missing = '' if row.found else '  not found by the ROM scan'
    return f'{row.list_name}/{row.name}  {row.title} ({row.year}) — {row.publisher}{missing}'
