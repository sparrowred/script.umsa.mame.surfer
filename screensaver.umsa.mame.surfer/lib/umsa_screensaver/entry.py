"""Shared startup dispatch for both Kodi screensaver entry points."""


def run_automatic():
    from .runtime import ScreensaverRuntime

    ScreensaverRuntime().run_automatic()


def run_script(arguments):
    from .runtime import ScreensaverRuntime

    ScreensaverRuntime().run_script(arguments)
