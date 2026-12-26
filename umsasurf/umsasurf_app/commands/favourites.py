"""``favourites``: list, set and remove the favourite games."""

from umsa_core.library import open_profile
from umsa_core.software_details import FAVORITE_DEFAULT, FAVORITE_ORDERS

from ..arguments import add_game_arguments, add_profile_option
from ..library.find import find_game
from ..library.info import set_label
from ..library.settings import read_settings
from ..terminal.output import say


def add_commands(commands) -> None:
    favourites = commands.add_parser(
        'favourites', help='list, set and remove the favourite games',
        description='Without a further command the favourites are listed. A game has one '
                    'favourite set.')
    favourites.add_argument('--order', choices=FAVORITE_ORDERS, default=FAVORITE_DEFAULT)
    add_profile_option(favourites)
    favourites.set_defaults(handler=_list)
    actions = favourites.add_subparsers(dest='action')
    add = actions.add_parser('add', help='make a set the favourite of its game')
    add_game_arguments(add)
    add_profile_option(add, inner=True)
    add.set_defaults(handler=_add)
    remove = actions.add_parser('remove', help='remove the favourite of a game')
    add_game_arguments(remove)
    add_profile_option(remove, inner=True)
    remove.set_defaults(handler=_remove)


def _list(args, home) -> int:
    with open_profile(home.host().paths) as profile:
        rows = profile.software.get_favorites(args.order)
    for row in rows:
        print(f"{row['name']} ({row['year']}) — {row['company']} [{row['swl']}, ID: {row['id']}]")
    if not rows:
        say('no favourites')
        return 1
    return 0


def _add(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    with open_profile(host.paths, settings.region_preferences, write_status=True) as profile:
        game = find_game(profile, args, settings.vgm_show_machine_list)
        actset, before = game.actset, game.favourite
        profile.software.save_favorite(actset['id'])
    replaced = ('' if before is None or before['id'] == actset['id']
                else f', before it was {set_label(before)}')
    print(f"favourite: {actset['gamename']} [{set_label(actset)}]{replaced}")
    return 0


def _remove(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    with open_profile(host.paths, settings.region_preferences, write_status=True) as profile:
        game = find_game(profile, args, settings.vgm_show_machine_list)
        favourite = game.favourite
        if favourite is None:
            say(f"{game.actset['gamename']} has no favourite")
            return 1
        profile.status.delete_favorite(favourite['id'])
    print(f"no longer a favourite: {favourite['gamename']} [{set_label(favourite)}]")
    return 0
