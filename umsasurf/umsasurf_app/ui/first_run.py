"""The first start: the databases of the own data."""

from __future__ import annotations

from umsa_core.library import ProfileError, open_profile

from ..commands.update import load_database
from ..errors import UsageError
from ..home import PORTABLE
from ..terminal.confirm import confirm


def prepare_data(home) -> bool:
    """Make the databases usable; the download of the game database is asked for.

    The data of a Kodi are never changed.

    Returns:
        Whether the game database was loaded, so nothing was set or read yet.

    Raises:
        ProfileError: A database cannot be used, or the user wants no download.
        UsageError: The databases cannot be created.
    """

    host = home.host()
    try:
        with open_profile(host.paths):
            return False
    except ProfileError as error:
        if home.kind != PORTABLE:
            raise
        load = error.path == host.paths.umsa_db
        if load:
            agreed = confirm('The game database is not there yet. '
                             'Load it from umsa.info (about 9 MB)?', yes=False)
            if not agreed or load_database(host)[0]:
                raise
    if not load:
        try:
            host.create_databases()
        except (OSError, ValueError) as error:
            raise UsageError(f'the databases cannot be created: {error}') from error
    return load
