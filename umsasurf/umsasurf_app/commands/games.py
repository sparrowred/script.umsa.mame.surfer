"""``info``, ``history`` and ``stats``: what the profile knows about the games."""

from umsa_core.dat_parser import split_text_lines
from umsa_core.library import open_profile
from umsa_core.status_repository import PLAY_STATUS_ORDERS

from ..arguments import add_game_arguments, add_profile_option
from ..completion import values
from ..errors import UsageError
from ..library.find import find_game
from ..library.info import info_lines, picture_lines, set_label
from ..library.settings import emulation_paths, read_settings
from ..library.statistics import statistics
from ..terminal.output import say

ALL_TEXTS = 'all'
_HISTORY_DEFAULT = 'last_played'


def add_commands(commands) -> None:
    info = commands.add_parser(
        'info', help='show a game: data, sets, play time and the texts of the support files',
        description='Show what is known about a game and where its pictures are. Without --text '
                    'its texts are only named.')
    add_game_arguments(info)
    info.add_argument('--text', metavar='NAME',
                      help='print this text, for example history, or "all"'
                      ).completer = values.texts
    add_profile_option(info)
    info.set_defaults(handler=_info)

    history = commands.add_parser('history', help='list the played games, the last one first')
    history.add_argument('--order', choices=PLAY_STATUS_ORDERS, default=_HISTORY_DEFAULT)
    add_profile_option(history)
    history.set_defaults(handler=_history)

    stats = commands.add_parser(
        'stats', help='show play time, favourites, files, ROMs and the state of the databases')
    add_profile_option(stats)
    stats.set_defaults(handler=_stats)


def _info(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    mame = emulation_paths(settings).mame_exe
    with open_profile(host.paths, settings.region_preferences) as profile:
        game = find_game(profile, args, settings.vgm_show_machine_list)
        if args.text is not None:
            _print_texts(game, args.text)
            return 0
        lines = info_lines(profile, game, bool(mame))
    print(game.actset['gamename'])
    for name, value in lines:
        print(f'  {name:12} {value}')
    sets = [set_info for machine in game.visible or game.machines for set_info in machine]
    if len(sets) > 1:
        print('  sets, * is the favourite')
        for set_info in sets:
            mark = '*' if set_info['favorite'] else ' '
            print(f"  {mark} {set_label(set_info):28} {set_info['gamename']}")
    if game.texts:
        print(f"  {'texts':12} {', '.join(game.texts)}")
    pictures = picture_lines(game, settings.artwork_roots())
    if pictures:
        print('  pictures')
    for kind, place in pictures:
        print(f'    {kind:10} {place}')
    return 0


def _print_texts(game, name) -> None:
    """Print the text ``name`` of ``game``, or all of them with their names.

    Raises:
        UsageError: There is no such text.
    """

    texts = game.texts
    if name != ALL_TEXTS:
        label = next((label for label in texts if label.casefold() == name.casefold()), None)
        if label is None:
            raise UsageError(f"{game.actset['gamename']} has no text {name!r}, "
                             f"there are: {', '.join(texts) or 'none'}")
        texts = {label: texts[label]}
    for number, (label, text) in enumerate(texts.items()):
        if name == ALL_TEXTS:
            print(f"{chr(10) if number else ''}=== {label} ===")
        print('\n'.join(split_text_lines(text)).rstrip())


def _history(args, home) -> int:
    with open_profile(home.host().paths) as profile:
        rows, _position = profile.software.get_last_played(args.order)
    for row in rows:
        print(f"{row['year']:>8}  {row['name']} [ID: {row['id']}]  {row['company']}")
    if not rows:
        say('nothing was played yet')
        return 1
    return 0


def _stats(_args, home) -> int:
    paths = home.host().paths
    with open_profile(paths) as profile:
        sections = statistics(profile, paths)
    for number, (heading, lines) in enumerate(sections):
        print(f"{chr(10) if number else ''}{heading}")
        for name, value in lines:
            print(f'  {name:16} {value}')
    return 0
