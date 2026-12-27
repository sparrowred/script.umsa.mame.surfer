"""``config``: show and change the settings."""

import sqlite3
from dataclasses import fields
from pathlib import Path

from umsa_core.settings import SharedSettings, path_settings, read_settings_file

from ..completion import values
from ..errors import UsageError
from ..home import KODI, PORTABLE
from ..library.scans import scans_for
from ..library.setting_pages import look_for_paths
from ..library.settings import full_path, setting_text
from ..terminal.output import say, usage_error


def add_commands(commands) -> None:
    config = commands.add_parser('config', help='show and change the settings')
    actions = config.add_subparsers(dest='action', required=True)
    show = actions.add_parser('list', help='show the folders in use and all settings')
    show.set_defaults(handler=_list)
    get = actions.add_parser('get', help='print one setting')
    get.add_argument('name', metavar='ID', help='name of the setting').completer = values.settings
    get.set_defaults(handler=_get)
    change = actions.add_parser(
        'set', help='change a setting of the portable mode',
        description='Change a setting of the portable mode. The settings of Kodi are changed '
                    'in Kodi only.')
    change.add_argument('name', metavar='ID', help='name of the setting').completer = values.settings
    change.add_argument(
        'value', help='new value; "" restores the default').completer = values.setting_values
    change.set_defaults(handler=_set)


def _list(_args, home) -> int:
    settings = _read(home)
    if settings is None:
        return 2
    say(f'mode: {"Kodi" if home.kind == KODI else home.kind}')
    say(f'data: {home.data_dir}')
    say(f'Core: {home.core_dir}')
    defaults = SharedSettings()
    stand_ins, missing = look_for_paths(settings)
    for field in fields(SharedSettings):
        value = getattr(settings, field.name)
        note = '' if value == getattr(defaults, field.name) else '   (changed)'
        if field.name in missing:
            note += '   (does not exist)'
        elif field.name in stand_ins:
            note += f'   (uses {stand_ins[field.name]})'
        print(f'{field.name} = {setting_text(value)}{note}')
    return 0


def _get(args, home) -> int:
    settings = _read(home)
    if settings is None:
        return 2
    if not hasattr(SharedSettings(), args.name):
        return _unknown(args.name)
    print(setting_text(getattr(settings, args.name)))
    return 0


def _set(args, home) -> int:
    if home.kind != PORTABLE:
        return usage_error('the settings belong to Kodi: change them there, in the settings of '
                           'the add-on "UMSA Core", or use --portable with settings of your own')
    value, exists = args.value, True
    if value and args.name in path_settings():
        value = full_path(value)
        exists = Path(value).exists()
        if not exists:
            say(f'warning: {value} does not exist')
    try:
        home.host().change_setting(args.name, value)
    except KeyError:
        return _unknown(args.name)
    except (OSError, ValueError) as error:
        return usage_error(str(error))
    if exists:
        _name_scans(home.host(), args.name)
    return 0


def _name_scans(host, name: str) -> None:
    """Tell which scans read what the changed setting ``name`` names."""

    try:
        kinds = scans_for(host, [name])
    except (UsageError, sqlite3.Error):
        return
    if kinds:
        say(f"read it now: {', '.join(f'umsasurf scan {kind}' for kind in kinds)}")


def _read(home):
    """Return the settings as stored, ``None`` when that was reported as an error."""

    try:
        return read_settings_file(home.host().settings_file)
    except (OSError, ValueError) as error:
        usage_error(f'the settings cannot be read: {error}')
        return None


def _unknown(name: str) -> int:
    names = ', '.join(field.name for field in fields(SharedSettings))
    return usage_error(f'there is no setting {name!r}, there are: {names}')
