"""``update``: download the game database and prepare the others."""

import http.client

from umsa_core.umsa_db_download import UmsaDbDownloadError, download_and_update_umsa_db
from umsa_core_python import CoreLog

from ..home import KODI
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
    host = home.host()
    line = ProgressLine()

    def progress(percent, _title, message):
        line.show(f'{percent:3} %  {message or "downloading umsa.db"}')

    say(f'updating {home.data_dir}')
    log = CoreLog()
    try:
        with log:
            installed = download_and_update_umsa_db(host.paths.data_dir, progress, force=args.force)
            line.show('preparing the databases')
            host.create_databases()
    except KeyboardInterrupt:
        line.end()
        say('cancelled')
        return 1
    except (UmsaDbDownloadError, OSError, http.client.HTTPException) as error:
        line.end()
        # Windows does not replace a file that is open
        hint = '; close Kodi first' if home.kind == KODI and isinstance(error, PermissionError) else ''
        say(f'the update failed, an installed umsa.db is unchanged: {error}{hint}')
        return 1
    except ValueError as error:
        line.end()
        return usage_error(f'the settings cannot be read: {error}')
    finally:
        line.end()
    for warning in log.warnings():
        say(warning)
    print('a new umsa.db was installed' if installed else 'umsa.db is current')
    return 0
