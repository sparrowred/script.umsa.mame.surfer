"""``maintenance``: clean up and delete the databases, like the settings of the add-on."""

from umsa_core.data_paths import maintenance_targets
from umsa_core.status_cleanup import UmsaDatabaseUnusable, count_orphans, remove_orphans

from ..errors import UsageError
from ..home import KODI
from ..terminal.confirm import add_yes_option, confirm
from ..terminal.output import say

# what is lost and how it comes back
_DATABASES = {
    'umsa': ('delete_umsa_db', 'the games', '"umsasurf update" downloads them again'),
    'status': ('delete_status_db', 'play time, favourites, filters and emulators',
               'nothing brings them back'),
    'media': ('delete_media_db', 'artwork and texts', 'the scans read them again'),
}


def add_commands(commands) -> None:
    maintenance = commands.add_parser(
        'maintenance', help='clean up or delete the databases',
        description='Close Kodi before: a frontend that runs keeps the databases open.')
    actions = maintenance.add_subparsers(dest='action', required=True)
    clean = actions.add_parser(
        'clean', help='remove play data, favourites and links of games that umsa.db no longer has')
    add_yes_option(clean)
    clean.set_defaults(handler=_clean)
    delete = actions.add_parser(
        'delete', help='delete a database',
        description='; '.join(f'{name}: {what}, {back}'
                              for name, (_command, what, back) in _DATABASES.items()) + '.')
    delete.add_argument('database', choices=tuple(_DATABASES))
    add_yes_option(delete)
    delete.set_defaults(handler=_delete)


def _hint(home) -> str:
    return ' Kodi must not run.' if home.kind == KODI else ''


def _clean(args, home) -> int:
    paths = home.host().paths
    try:
        counts = count_orphans(paths)
        lost = ', '.join(f'{area}: {count}' for area, count in counts.items() if count)
        if not lost:
            print('nothing to clean up')
            return 0
        if not confirm(f'Remove {sum(counts.values())} entries ({lost})?{_hint(home)}', args.yes):
            return 1
        removed = remove_orphans(paths)
    except UmsaDatabaseUnusable as error:
        raise UsageError(f'{paths.umsa_db} cannot be used: {error}') from error
    print(f'removed: {sum(removed.values())} entries')
    return 0


def _delete(args, home) -> int:
    command, what, back = _DATABASES[args.database]
    files = [path for path in maintenance_targets(home.host().paths, command) if path.is_file()]
    if not files:
        say('nothing to delete')
        return 1
    names = ' and '.join(map(str, files))
    if not confirm(f'Delete {names} ({what}; {back})?{_hint(home)}', args.yes):
        return 1
    failed = False
    for path in files:
        try:
            path.unlink()
        except OSError as error:
            say(f'cannot delete {path}: {error}')
            failed = True
        else:
            print(f'deleted: {path}')
    return 1 if failed else 0
