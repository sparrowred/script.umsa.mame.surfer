"""``emulators``: list, add and change the configured emulators and the default ones."""

from pathlib import Path

from umsa_core.launch.emulator_choice import (
    clear_default,
    default_emulator,
    emulator_link,
    new_emulator,
    store_default,
)
from umsa_core.library import open_profile

from ..arguments import add_game_arguments, add_profile_option
from ..completion import values
from ..errors import UsageError
from ..library.emulators import (
    ARCHIVES,
    MODES,
    change_emulator,
    choose_emulator,
    find_emulator,
    find_link,
    name_is_taken,
    program_path,
    value_name,
)
from ..library.find import find_game
from ..library.info import set_label
from ..library.settings import emulation_paths, read_settings
from ..terminal.confirm import add_yes_option, confirm
from ..terminal.output import say


def add_commands(commands) -> None:
    emulators = commands.add_parser(
        'emulators', help='list and change the emulators beside MAME',
        description='An emulator is linked to software lists and MAME drivers: their games can '
                    'start with it.')
    actions = emulators.add_subparsers(dest='action', required=True)
    show = actions.add_parser('list', help='list the emulators, their links and defaults')
    show.set_defaults(handler=_list)

    add = actions.add_parser('add', help='add an emulator')
    add.add_argument('exe', type=Path, metavar='PROGRAM', help='path or name of the program')
    _add_target(add)
    _add_values(add)
    add.set_defaults(handler=_add)

    edit = actions.add_parser('edit', help='change an emulator')
    _add_emulator(edit)
    edit.add_argument('--exe', type=Path, metavar='PROGRAM', help='path or name of the program')
    _add_values(edit)
    edit.set_defaults(handler=_edit)

    remove = actions.add_parser('remove', help='delete an emulator with its links and defaults')
    _add_emulator(remove)
    add_yes_option(remove)
    remove.set_defaults(handler=_remove)

    for name, text, handler in (
            ('link', 'link an emulator to a software list or a MAME driver', _link),
            ('unlink', 'remove such a link', _unlink)):
        parser = actions.add_parser(name, help=text)
        _add_emulator(parser)
        _add_target(parser)
        parser.set_defaults(handler=handler)
        add_profile_option(parser)

    default = actions.add_parser(
        'default', help='show or change the emulator a game starts with',
        description='Without --emulator and --clear the emulator is only shown.')
    add_game_arguments(default)
    change = default.add_mutually_exclusive_group()
    change.add_argument('--emulator', metavar='NAME', help='mame, exodos, exodos_alt or a '
                        'configured emulator').completer = values.emulators
    change.add_argument('--clear', action='store_true', help='remove the default')
    default.add_argument('--whole-list', action='store_true',
                         help='for all games of its software list or MAME driver')
    default.set_defaults(handler=_default)
    for parser in (show, add, edit, remove, default):
        add_profile_option(parser)


def _add_emulator(parser) -> None:
    parser.add_argument('emulator', metavar='EMULATOR', help='name of the emulator'
                        ).completer = values.configured_emulators


def _add_target(parser) -> None:
    parser.add_argument('target', metavar='TARGET', help='software list (nes) or MAME driver '
                        '(snk/neogeo.cpp)').completer = values.links


def _add_values(parser) -> None:
    parser.add_argument('--name', metavar='TEXT', help='name in the lists (new: the program)'
                        ).completer = ()
    parser.add_argument('--dir', type=Path, metavar='DIR',
                        help='folder to start it in (new: the one of the program)')
    parser.add_argument('--archive', choices=tuple(ARCHIVES),
                        help='zips and CHDs: extract them before the start (new) or keep them')
    parser.add_argument('--mode', choices=tuple(MODES),
                        help='how to start it, as the setting emulation_start (new: this setting)')


def _take_values(args, emulator) -> None:
    """Write the options of :func:`_add_values` into the row ``emulator``."""
    change_emulator(emulator, args.name, args.dir, args.archive, args.mode)


def _open(home):
    return open_profile(home.host().paths, write_status=True)


def _list(_args, home) -> int:
    with open_profile(home.host().paths) as profile:
        emulators = profile.emulators
        rows = emulators.get_emulators()
        for row in rows:
            _print_emulator(row, emulators.get_emulator_connections(row['id']),
                            emulators.get_emulator_defaults(row['id']))
        builtin = [mapping for mapping in emulators.get_default_mappings() if mapping['builtin']]
        for mapping in builtin:
            print(f"{mapping['builtin']} is the default of {_default_of(mapping)}")
    if not rows:
        say('no emulators configured')
    return 0 if rows or builtin else 1


def _print_emulator(row, links, defaults) -> None:
    print(f"{row['name']}  (number {row['id']})")
    lines = [('program', row['exe']), ('folder', row['dir']),
             ('archives', value_name(ARCHIVES, row['zip'])), ('mode', value_name(MODES, row['mode'])),
             ('linked to', ', '.join(dict.fromkeys(link['swl'] or link['source'] for link in links))),
             ('default of', ', '.join(map(_default_of, defaults)))]
    for name, value in lines:
        if value:
            print(f'  {name:11} {value}')


def _default_of(mapping) -> str:
    if mapping['set_name']:
        return f"{mapping['swl']}/{mapping['set_name']}"
    return mapping['swl'] or mapping['source']


def _add(args, home) -> int:
    host = home.host()
    emulator = new_emulator(program_path(args.exe), read_settings(host).emulation_start)
    _take_values(args, emulator)
    with _open(home) as profile:
        link = find_link(profile.games, args.target)
        if name_is_taken(profile.emulators, emulator['name']):
            raise UsageError(f"there is an emulator {emulator['name']!r} already: link it with "
                             '"umsasurf emulators link", or use another --name')
        profile.emulators.save_emulator(emulator, False, **link)
    print(f"added: {emulator['name']} for {args.target}")
    return 0


def _edit(args, home) -> int:
    if all(value is None for value in (args.exe, args.name, args.dir, args.archive, args.mode)):
        raise UsageError('nothing to change: use --name, --exe, --dir, --archive or --mode')
    with _open(home) as profile:
        emulator = find_emulator(profile.emulators, args.emulator)
        if args.exe is not None:
            emulator['exe'] = program_path(args.exe)
        _take_values(args, emulator)
        profile.emulators.save_emulator(emulator, True)
    print(f"changed: {emulator['name']}")
    return 0


def _remove(args, home) -> int:
    with _open(home) as profile:
        emulator = find_emulator(profile.emulators, args.emulator)
        if not confirm(f"Delete the emulator {emulator['name']!r} with its links and defaults?",
                       args.yes):
            return 1
        profile.emulators.delete_emulator(emulator['id'])
    print(f"deleted: {emulator['name']}")
    return 0


def _links_of(emulators, emulator) -> list:
    """Return ``(ID, link as of find_link)`` of the links of ``emulator``."""

    return [(row['id'], {'swl_name': row['swl']} if row['swl'] else {'source': row['source']})
            for row in emulators.get_emulator_connections(emulator['id'])]


def _link(args, home) -> int:
    with _open(home) as profile:
        emulator = find_emulator(profile.emulators, args.emulator)
        profile.emulators.connect_emulator(emulator['id'], **find_link(profile.games, args.target))
    print(f"{emulator['name']} is linked to {args.target}")
    return 0


def _unlink(args, home) -> int:
    with _open(home) as profile:
        emulators = profile.emulators
        emulator = find_emulator(emulators, args.emulator)
        links = _links_of(emulators, emulator)
        # the target may be gone from umsa.db; older versions could store a link twice
        found = [link_id for link_id, link in links if args.target in link.values()]
        if not found:
            raise UsageError(f"{emulator['name']} is not linked to {args.target!r}")
        if len(found) == len(links):
            raise UsageError(f"this is the only link of {emulator['name']}: without one no game "
                             'offers it; "umsasurf emulators remove" deletes it')
        for link_id in found:
            emulators.delete_emulator_connection(link_id)
    print(f"{emulator['name']} is no longer linked to {args.target}")
    return 0


def _default(args, home) -> int:
    host = home.host()
    settings = read_settings(host)
    mame = bool(emulation_paths(settings).mame_exe)
    changes = args.clear or args.emulator is not None
    if args.whole_list and not changes:
        raise UsageError('--whole-list goes with --emulator or --clear')
    with open_profile(host.paths, settings.region_preferences, write_status=changes) as profile:
        actset = find_game(profile, args, settings.vgm_show_machine_list).actset
        target = set_label(actset) if not args.whole_list else next(iter(emulator_link(actset).values()))
        if args.emulator is not None:
            emulator = choose_emulator(actset, profile.emulators, args.emulator, mame)
            store_default(actset, profile.emulators, emulator, args.whole_list)
        elif args.clear and not clear_default(actset, profile.emulators, args.whole_list):
            say(f'{target} has no default')
            return 1
        emulator, _scope = default_emulator(actset, profile.emulators, mame)
    if changes:
        print(f"{'removed' if args.clear else 'stored'}: default of {target}")
    print(f"{set_label(actset)} starts with {emulator['name']}")
    return 0
