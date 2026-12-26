"""The error that the command line and the window tell their user."""


class UsageError(Exception):
    """Raised when the arguments or the profile do not allow the command; nothing was done."""
