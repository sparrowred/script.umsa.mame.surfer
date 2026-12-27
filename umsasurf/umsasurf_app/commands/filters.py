"""``filters``: list, show and edit the saved filters."""

from umsa_core.default_filter import DEFAULT_FILTER_NAME
from umsa_core.library import open_profile

from ..arguments import add_profile_option
from ..completion import values
from ..errors import UsageError
from ..library.filters import (
    CATEGORIES,
    SWITCH_TEXTS,
    SWITCHES,
    create_filter,
    delete_filter,
    filter_entries,
    find_entries,
    open_filter,
    passing_games,
    rename_filter,
    reset_filter,
    split_entries,
)
from ..library.settings import read_settings
from ..terminal.confirm import add_yes_option, confirm


def add_commands(commands) -> None:
    filters = commands.add_parser(
        'filters', help='list, show and edit the saved filters',
        description='Without a further command the filters are listed, last used first. A game '
                    'passes a filter when the entries of all its categories are selected. The '
                    'frontend in Kodi keeps its filter in memory: a change of the one it uses '
                    'counts there after its next start and is lost when it is edited there too.')
    add_profile_option(filters)
    filters.set_defaults(handler=_list)
    actions = filters.add_subparsers(dest='action')

    show = actions.add_parser('show', help='show what a filter selects')
    _add_name(show)
    show.add_argument('category', nargs='?', choices=tuple(CATEGORIES),
                      help='list all entries of this category, * marks a selected one')
    show.set_defaults(handler=_show)

    create = actions.add_parser('create', help='save a copy of a filter under a new name')
    create.add_argument('name', metavar='NAME', help='the new name').completer = ()
    create.add_argument('--from', dest='source', metavar='FILTER', default=DEFAULT_FILTER_NAME,
                        help='the filter to copy (default: %(default)s)'
                        ).completer = values.filters
    create.set_defaults(handler=_create)

    edit = actions.add_parser(
        'edit', help='select and unselect the entries of a filter',
        description='Change a filter. --all and --none come first, then --add, then --remove. '
                    'ENTRY is a name of "filters show", * stands for any text: '
                    '--none years --add years "198*"')
    _add_name(edit)
    for option, text in (('--all', 'select every entry'), ('--none', 'unselect every entry')):
        edit.add_argument(option, action='append', default=[], metavar='CATEGORY',
                          choices=tuple(CATEGORIES), help=text)
    for option, text in (('--add', 'select an entry'), ('--remove', 'unselect an entry')):
        edit.add_argument(option, action='append', default=[], nargs=2,
                          metavar=('CATEGORY', 'ENTRY'), help=text
                          ).completer = values.filter_entry
    for switch, text in SWITCH_TEXTS.items():
        edit.add_argument(f'--{switch}', choices=('yes', 'no'), help=text)
    edit.set_defaults(handler=_edit)

    rename = actions.add_parser('rename', help='rename a filter')
    _add_name(rename)
    rename.add_argument('new', metavar='NEW', help='the new name').completer = ()
    rename.set_defaults(handler=_rename)

    delete = actions.add_parser('delete', help='delete a filter')
    _add_name(delete)
    add_yes_option(delete)
    delete.set_defaults(handler=_delete)

    reset = actions.add_parser('reset', help=f'restore the filter "{DEFAULT_FILTER_NAME}"')
    add_yes_option(reset)
    reset.set_defaults(handler=_reset)
    for parser in (show, create, edit, rename, delete, reset):
        add_profile_option(parser, inner=True)


def _add_name(parser) -> None:
    parser.add_argument('name', metavar='NAME', help='name of the filter').completer = values.filters


def _open(home, write=True):
    host = home.host()
    return open_profile(host.paths, write_status=write, nonmame=read_settings(host).nonmame)


def _list(_args, home) -> int:
    with open_profile(home.host().paths) as profile:
        names = profile.history.list_filter_names()
    for name in names:
        print(name)
    return 0 if names else 1


def _show(args, home) -> int:
    with _open(home, write=False) as profile:
        session = open_filter(profile, args.name)
        if args.category is not None:
            active = set(session.selections[CATEGORIES[args.category]])
            for entry in filter_entries(profile.games, args.category):
                title = f'  {entry.title}' if entry.title != entry.name else ''
                print(f"{'*' if entry.entry_id in active else ' '} {entry.name}{title} ({entry.count})")
            return 0
        print(f'{session.name}: {passing_games(session)}')
        for category in CATEGORIES:
            print(f'  {category:9} {_selection(profile.games, session, category)}')
        for switch, text in SWITCH_TEXTS.items():
            print(f"  {switch:9} {text if session.is_on(SWITCHES[switch]) else 'all games'}")
    return 0


def _selection(games, session, category) -> str:
    """Return the selected entries, or the others when these are fewer."""

    entries = filter_entries(games, category)
    selected, others = ([entry.name for entry in part]
                        for part in split_entries(session, category, entries))
    if not others:
        return 'all'
    if not selected:
        return 'none'
    if len(selected) <= len(others):
        return f"{len(selected)} of {len(entries)}: {', '.join(selected)}"
    return f"all but {len(others)}: {', '.join(others)}"


def _create(args, home) -> int:
    with _open(home) as profile:
        session = create_filter(profile, args.name, args.source)
        print(f'{session.name}: {passing_games(session)}')
    return 0


def _edit(args, home) -> int:
    pairs = [*args.add, *args.remove]
    unknown = next((category for category, _text in pairs if category not in CATEGORIES), None)
    if unknown is not None:
        raise UsageError(f"there is no category {unknown!r}, there are: {', '.join(CATEGORIES)}")
    switches = {SWITCHES[name]: getattr(args, name) == 'yes'
                for name in SWITCHES if getattr(args, name)}
    if not (args.all or args.none or pairs or switches):
        options = ', '.join(f'--{name}' for name in ('add', 'remove', 'all', 'none', *SWITCHES))
        raise UsageError(f'nothing to change, there are: {options}')
    with _open(home) as profile:
        session = open_filter(profile, args.name)
        for option, categories in (('all', args.all), ('none', args.none)):
            for category in categories:
                session.apply_option(CATEGORIES[category], option)
        for selected, wanted in ((True, args.add), (False, args.remove)):
            for category, text in wanted:
                for entry in find_entries(profile.games, category, text):
                    active = session.selections[CATEGORIES[category]]
                    if (entry.entry_id in active) != selected:
                        session.toggle(CATEGORIES[category], entry.entry_id)
        for switch, wanted in switches.items():
            if session.is_on(switch) != wanted:
                session.toggle_switch(switch)
        saved = session.save(used=False)
        print(f"{session.name}: {passing_games(session)}{'' if saved else ', nothing changed'}")
    return 0


def _rename(args, home) -> int:
    with _open(home) as profile:
        rename_filter(profile, args.name, args.new)
    print(f'{args.name} is now {args.new}')
    return 0


def _delete(args, home) -> int:
    with _open(home) as profile:
        open_filter(profile, args.name)
        if args.name != DEFAULT_FILTER_NAME and not confirm(
                f'Delete the filter {args.name!r}?', args.yes):
            return 1
        delete_filter(profile, args.name)
    print(f'deleted: {args.name}')
    return 0


def _reset(args, home) -> int:
    with _open(home) as profile:
        if not confirm(f'Restore the filter {DEFAULT_FILTER_NAME!r}? Its changes are lost.', args.yes):
            return 1
        reset_filter(profile)
        session = open_filter(profile, DEFAULT_FILTER_NAME)
        print(f'{session.name}: {passing_games(session)}')
    return 0
