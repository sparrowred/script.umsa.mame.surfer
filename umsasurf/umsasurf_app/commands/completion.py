"""``completion``: print the script for the Tab key."""

from ..completion.scripts import SCRIPTS


def add_commands(commands) -> None:
    completion = commands.add_parser(
        'completion', help='print the script for the Tab key in bash, zsh or fish',
        description='Print the script that completes commands, options, games and settings with '
                    'the Tab key. Its first lines say where it belongs. The program must be '
                    'found as "umsasurf" in the PATH.')
    completion.add_argument('shell', choices=tuple(SCRIPTS))
    completion.set_defaults(handler=_completion)


def _completion(args, _home) -> int:
    print(SCRIPTS[args.shell], end='')
    return 0
