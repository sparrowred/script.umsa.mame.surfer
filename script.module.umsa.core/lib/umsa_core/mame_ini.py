"""Read mame.ini like MAME does and resolve its folders.

Used by the emulator launch and by the music service (VGM ROM folders).
"""

import os

# MAME's own defaults of the options UMSA reads, relative to its working folder.
MAME_DEFAULTS = {
    'rompath': ['roms'],
    'hashpath': ['hash'],
    'snapshot_directory': 'snap',
    'state_directory': 'sta',
    'input_directory': 'inp',
}


def _option_value(data):
    """Return an option value the way MAME's ``parse_ini_file`` reads it.

    A ``#`` outside quotes starts a comment; white space around the value and
    then one pair of surrounding quotes are removed.
    """

    in_quotes = False
    for index, char in enumerate(data):
        if char == '"':
            in_quotes = not in_quotes
        elif char == '#' and not in_quotes:
            data = data[:index]
            break
    data = data.strip()
    if len(data) >= 2 and data[0] == '"' and data[-1] == '"':
        data = data[1:-1]
    return data


def parse_mame_ini(ini_file):
    """Return the ``path`` (lists) and ``directory`` options of mame.ini.

    Name and value are split at the first white space; an option without a
    value is skipped, like MAME does. ``$HOME`` is replaced by the home folder;
    an undecodable byte becomes U+FFFD. Never raises: a missing or unreadable
    file gives ``{}``.
    """

    options = {}
    try:
        with open(ini_file, encoding='utf-8', errors='replace') as fobj:
            lines = fobj.readlines()
    except (OSError, ValueError):
        return options
    home_dir = os.path.expanduser('~')
    for raw in lines:
        parts = raw.strip().split(None, 1)
        if len(parts) < 2 or parts[0].startswith('#'):
            continue
        name = parts[0]
        value = _option_value(parts[1]).replace('$HOME', home_dir)
        if 'path' in name:
            options[name] = value.split(';')
        elif 'directory' in name:
            options[name] = value
    return options


def resolve_mame_paths(mame_ini, mame_dir):
    """Resolve mame.ini path/directory options against the MAME directory.

    ``path`` options are semicolon-separated lists, ``directory`` options are
    single values. Absolute entries are kept as they are (os.path.join
    semantics), matching the cwd (mame_dir) MAME is launched with.
    Environment variables and ``~`` are expanded first, like MAME does
    (the mame.ini of some distributions uses ``$HOME/.mame/...``).
    """

    def resolve(entry):
        return os.path.join(
            mame_dir, os.path.expanduser(os.path.expandvars(entry)))

    resolved = {}
    for key, value in mame_ini.items():
        if isinstance(value, list):
            resolved[key] = [resolve(entry) for entry in value]
        elif 'directory' in key:
            resolved[key] = resolve(value)
        else:
            resolved[key] = value
    return resolved


def load_mame_options(ini_file, mame_dir):
    """Return the MAME options UMSA uses, resolved against ``mame_dir``.

    Options missing in mame.ini (or without a mame.ini) get MAME's defaults
    (:data:`MAME_DEFAULTS`). Without an ini and without a working folder the
    result is ``{}``: there is no MAME to resolve against. Never raises.
    """

    if not ini_file and not mame_dir:
        return {}
    options = {key: list(value) if isinstance(value, list) else value
               for key, value in MAME_DEFAULTS.items()}
    if ini_file:
        options.update(parse_mame_ini(ini_file))
    return resolve_mame_paths(options, mame_dir)
