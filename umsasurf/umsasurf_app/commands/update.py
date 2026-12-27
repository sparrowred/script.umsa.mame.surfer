"""``update``: download the game database and prepare the others."""

import http.client

from umsa_core.umsa_db_download import UmsaDbDownloadError, download_and_update_umsa_db
from umsa_core_python import CoreLog

from ..terminal.output import ProgressLine, say, usage_error


def add_commands(commands) -> None:
    update = commands.add_parser(
        'update', help='download the current game database',
        description='Download the current umsa.db when another one is published, and create or '
                    'update the other databases. The first command of the portable mode.')
    update.add_argument('--force', action='store_true',
                        help='download also when the installed one is current')
    update.set_defaults(handler=_update)


def _update(args, home) -> int:
    return load_database(home.host(), args.force)[0]


def load_database(host, force: bool = False) -> tuple[int, str]:
    """Download the game database when another one is published, and prepare the others.

    A ``KeyboardInterrupt`` ends it, an installed database stays. Everything is
    told in the terminal.

    Args:
        force: Download also when the installed one is current.

    Returns:
        ``(exit code, how it ended in a few words)``.
    """

    line = ProgressLine()

    def progress(percent, _title, message):
        line.show(f'{percent:3} %  {message or "downloading umsa.db"}')

    say(f'updating {host.paths.data_dir}')
    log = CoreLog()
    try:
        with log:
            installed = download_and_update_umsa_db(host.paths.data_dir, progress, force=force)
            line.show('preparing the databases')
            host.create_databases()
    except KeyboardInterrupt:
        line.end()
        say('cancelled')
        return 1, 'cancelled'
    except (UmsaDbDownloadError, OSError, http.client.HTTPException) as error:
        line.end()
        # Windows does not replace a file that is open
        hint = '; close Kodi first' if not host.settings_writable and isinstance(error, PermissionError) else ''
        say(f'the update failed, an installed umsa.db is unchanged: {error}{hint}')
        return 1, 'the update failed'
    except ValueError as error:
        line.end()
        return usage_error(f'the settings cannot be read: {error}'), 'the settings cannot be read'
    finally:
        line.end()
    for warning in log.warnings():
        say(warning)
    told = 'a new umsa.db was installed' if installed else 'umsa.db is current'
    print(told)
    return 0, told
