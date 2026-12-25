"""``resolve`` and ``export``: from a list of game names to a folder with their ROMs."""

import shutil
import sys
from functools import partial
from pathlib import Path

from umsa_core.abort import ShutdownRequested
from umsa_core.launch.rom_cache import find_in_rompath
from umsa_core.launch.rom_export import (
    ExportLayout,
    merged_check,
    plan_export,
    run_export,
)
from umsa_core.launch.rom_list import (
    MARK_COPY,
    MARK_DECIDE,
    MARK_DUPLICATE,
    read_review,
    resolve_list,
    write_review,
)
from umsa_core.library import open_catalog
from umsa_core.mame_ini import load_mame_options
from umsa_core.mame_xml import read_set_roms
from umsa_core.paths import load_batocera_mapping
from umsa_core.settings import resolve_mame_setup

from ..arguments import add_profile_option
from ..completion.walk import FOLDERS
from ..terminal.interrupt import Interrupt
from ..terminal.output import say, usage_error


def add_commands(commands) -> None:
    resolve = commands.add_parser(
        'resolve', help='turn a list of game names into a review list')
    resolve.add_argument('list', type=Path, help='text file, one game name per line')
    resolve.add_argument('-o', '--output', type=Path,
                         help='review list to write (default: <list>.review.txt)')
    resolve.add_argument('--max-candidates', type=int, default=15,
                         help='candidates listed for an ambiguous name (default 15)')
    _add_folder_options(resolve)
    resolve.set_defaults(handler=_resolve)

    export = commands.add_parser('export', help='copy the ROMs of a reviewed list')
    export.add_argument('review', type=Path, help='review list written by resolve')
    export.add_argument('target', type=Path, help='folder to copy into').completer = FOLDERS
    export.add_argument('--layout', choices=('mame', 'batocera'), default='mame')
    export.add_argument('--dry-run', action='store_true', help='copy nothing, list what would happen')
    _add_folder_options(export)
    export.set_defaults(handler=_export)


def _add_folder_options(parser) -> None:
    add_profile_option(parser)
    parser.add_argument('--mame-ini', type=Path, help='mame.ini to read the rompath from')
    parser.add_argument('--rompath', action='append', type=Path, metavar='DIR',
                        help='ROM folder (repeatable); replaces the mame.ini')


def _mame_paths(args) -> tuple:
    """Return the ROM folders (``--rompath``, else the rompath of the mame.ini) and the hash folders."""

    mame_ini, working_dir = (str(args.mame_ini), str(args.mame_ini.parent)) if args.mame_ini \
        else resolve_mame_setup(shutil.which('mame') or '', platform=sys.platform,
                                home=str(Path.home()))
    options = load_mame_options(mame_ini, working_dir)
    rom_paths = [str(path) for path in args.rompath] if args.rompath \
        else list(options.get('rompath', []))
    return rom_paths, list(options.get('hashpath', []))


def _resolve(args, home) -> int:
    try:
        lines = args.list.read_text(encoding='utf-8-sig').splitlines()
    except OSError as error:
        return usage_error(f'cannot read {args.list}: {error}')
    rom_paths, _hash_paths = _mame_paths(args)
    interrupt = Interrupt()

    def progress(done, total, term):
        interrupt.check()
        say(f'[{done}/{total}] {term}')

    try:
        with open_catalog(home.data_dir / 'umsa.db') as catalog:
            blocks = resolve_list(
                lines, catalog.games,
                partial(catalog.search.search, swl_name='mame', fuzzy_in_filter=True),
                args.max_candidates,
                available=lambda name: find_in_rompath(f'{name}.zip', rom_paths) is not None,
                progress=progress)
    except ShutdownRequested:
        say('interrupted, nothing written')
        return 1
    output = args.output or args.list.with_name(args.list.name + '.review.txt')
    with open(output, 'w', encoding='utf-8', newline='\n') as stream:
        write_review(blocks, stream, args.list.name)
    say(_resolve_summary(blocks, output))
    return 0


def _resolve_summary(blocks, output) -> str:
    entries = [entry for block in blocks for entry in block.entries]
    decide = sum(1 for block in blocks
                 if any(entry.mark == MARK_DECIDE for entry in block.entries))
    nothing = sum(1 for block in blocks if not block.entries)
    return (f'{len(blocks)} lines: {len(blocks) - decide - nothing} resolved, '
            f'{decide} to decide, {nothing} no hit; entries: '
            f'{sum(1 for e in entries if e.mark == MARK_COPY)} +, '
            f'{sum(1 for e in entries if e.mark == MARK_DECIDE)} ?, '
            f'{sum(1 for e in entries if e.mark == MARK_DUPLICATE)} duplicates\n'
            f'review list: {output}')


def _export(args, home) -> int:
    try:
        with open(args.review, encoding='utf-8-sig') as stream:
            entries = read_review(stream)
    except (OSError, ValueError) as error:
        return usage_error(f'{args.review}: {error}')
    with open_catalog(home.data_dir / 'umsa.db', home.data_dir / 'dat.db') as catalog:
        if catalog.index is None:
            return usage_error('no machine index in dat.db: run the DAT scan first')
        rom_paths, hash_paths = _mame_paths(args)
        if not rom_paths:
            return usage_error('no rompath: give --mame-ini or --rompath')
        return _export_entries(args, entries, catalog, rom_paths, hash_paths)


def _export_entries(args, entries, catalog, rom_paths, hash_paths) -> int:
    """Copy the ROMs of ``entries``, report the result and return the exit code."""

    interrupt = Interrupt()
    layout = ExportLayout(
        str(args.target), args.layout == 'batocera',
        load_batocera_mapping() if args.layout == 'batocera' else None)

    def progress(done, total, rel):
        interrupt.check()
        say(f'[{done}/{total}] {rel}')

    in_parent = merged_check(catalog.index, rom_paths, partial(
        read_set_roms, hash_paths=hash_paths, mame_exe=shutil.which('mame') or ''))
    try:
        plan = plan_export(entries, catalog.games, catalog.index)
        report = run_export(plan, layout, rom_paths, interrupt.wait, progress,
                            args.dry_run, in_parent)
    except ShutdownRequested:
        say('interrupted; partial files removed, run again to continue')
        return 1
    for path in report.planned:
        print(f'would copy {path}')
    say(_export_summary(plan, report, args.dry_run))
    if report.error:
        say(f'stopped, a copy failed: {report.error}')
        return 1
    return 1 if (report.missing or plan.unknown or plan.unindexed) else 0


def _export_summary(plan, report, dry_run) -> str:
    done = (f'{len(report.planned)} would be copied' if dry_run
            else f'{len(report.copied)} copied')
    files = (len(report.copied) + len(report.planned) + report.current
             + len(report.missing))
    lines = [f'{plan.sets} sets, {files} files: {done}, '
             f'{report.current} already current, {len(report.missing)} missing']
    if report.merged:
        lines.append(f"{report.merged} sets have no zip of their own, "
                     "their files are in the parent's zip (merged)")
    lines.extend(f'  missing: {rel} (needed by {name})' for rel, name in report.missing)
    lines.extend(f'  unknown in umsa.db: {name}' for name in plan.unknown)
    lines.extend(f'  not in the machine index: {name}' for name in plan.unindexed)
    if plan.undecided:
        lines.append(f'{plan.undecided} entries still marked ? were not copied')
    return '\n'.join(lines)
