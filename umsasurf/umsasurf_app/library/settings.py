"""The settings of the profile for a command."""

from ..errors import UsageError


def read_settings(host):
    """Return the ``SharedSettings`` of ``host`` (``PythonHost``).

    Raises:
        UsageError: They cannot be read.
    """

    try:
        return host.settings()
    except (OSError, ValueError) as error:
        raise UsageError(f'the settings cannot be read: {error}') from error
