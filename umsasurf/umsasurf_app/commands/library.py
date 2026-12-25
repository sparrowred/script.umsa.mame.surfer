"""``search``, ``filters`` and ``favourites``: read the library of the profile."""

from pathlib import Path

from umsa_core.data_paths import CoreDataPaths
from umsa_core.library import open_catalog, open_profile
from umsa_core.software_details import FAVORITE_DEFAULT, FAVORITE_ORDERS

from ..arguments import add_profile_option
from ..completion import values
from ..library.find import filter_selections
from ..terminal.output import say, usage_error


def add_commands(commands) -> None:
    search = commands.add_parser(
        'search', help='find games by the words of their name',
        description='Search the profile like the frontend. With DATABASE only the first game '
                    'whose name starts with QUERY is shown.')
    database = search.add_argument('database', type=Path, nargs='?', help='path to a umsa.db')
    # the first word is nearly always the query
    database.completer = ()
    search.add_argument('query', help='words of the game name (quoted)')
    search.add_argument('--filter', metavar='NAME',
                        help='only games of this saved filter (default: all games)'
                        ).completer = values.filters
    add_profile_option(search)
    search.set_defaults(handler=_search)

    filters = commands.add_parser('filters', help='list the saved filters, last used first')
    add_profile_option(filters)
    filters.set_defaults(handler=_filters)

    favourites = commands.add_parser('favourites', help='list the favourite games')
    favourites.add_argument('--order', choices=FAVORITE_ORDERS, default=FAVORITE_DEFAULT)
    add_profile_option(favourites)
    favourites.set_defaults(handler=_favourites)


def _search(args, home) -> int:
    if args.database is None:
        return _search_profile(args, home)
    if args.profile is not None or args.filter is not None:
        return usage_error('--profile and --filter do not go with a database file')
    if not args.database.is_file():
        return usage_error(f'{args.database} is no database file '
                            '(a query of several words needs quotes)')
    with open_catalog(args.database.resolve()) as catalog:
        game = catalog.games.search_single(args.query)
    if game is None:
        print(f'No game found for {args.query!r}')
        return 1
    print(f"{game['name']} ({game['year']}) — {game['company']} [ID: {game['id']}]")
    return 0


def _search_profile(args, home) -> int:
    """Print what the search of the frontend finds and shows, best first."""

    with open_profile(CoreDataPaths(home.data_dir)) as profile:
        gamelist = profile.gamelist
        if args.filter is not None:
            gamelist.define_filter(filter_selections(profile, args.filter))
        found = gamelist.search(args.query)
        if not found.rows:
            say(f'No game found for {args.query!r}')
            gamelist.set_filter_enabled(False)
            hidden = gamelist.search(args.query)
            if hidden.rows and not hidden.fuzzy:
                say(f'{hidden.count} hidden by the filter {args.filter!r}')
            return 1
    if found.fuzzy:
        say(f'nothing matches {args.query!r}, similar names:')
    for row in found.rows:
        print(f"{row['set_name']} ({row['year']}) — {row['company']} [ID: {row['id']}]")
    if found.count > len(found.rows):
        say(f'{len(found.rows)} of {found.count} games shown')
    return 0


def _filters(_args, home) -> int:
    with open_profile(CoreDataPaths(home.data_dir)) as profile:
        names = profile.history.list_filter_names()
    for name in names:
        print(name)
    return 0 if names else 1


def _favourites(args, home) -> int:
    with open_profile(CoreDataPaths(home.data_dir)) as profile:
        rows = profile.software.get_favorites(args.order)
    for row in rows:
        print(f"{row['name']} ({row['year']}) — {row['company']} [{row['swl']}, ID: {row['id']}]")
    if not rows:
        say('no favourites')
        return 1
    return 0
