"""eXoDOS artwork indexer for the image tree and the GameData videosnaps.

Each tree is walked once and every scan unit replaced atomically. A unit that
cannot be read completely keeps its previous artwork; stale units are removed
only after a complete, successful, non-cancelled phase, so an unavailable root
never looks like an empty one.
"""

from __future__ import annotations

import os
import posixpath
import re
import sqlite3
import stat
from zipfile import ZipFile

from .artwork import root_key_for_path
from .logging import log
from .support import exodos_type_convert, md5sum

SOURCE = "exodos"

IMAGE_EXTENSIONS = ('.gif', '.png', '.jpg')
VIDEO_EXTENSION = '.mp4'
VIDEOSNAP_TYPE = 'videosnaps'
TITLE_CATEGORY = 'Screenshot - Game Title'
BOX_FRONT_CATEGORY = 'Box - Front'

IMAGES_SUBDIR = ('Images', 'MS-DOS')
GAMEDATA_SUBDIR = ('Content', 'GameData', 'eXoDOS')

# Per-phase inventory outcomes. Only ``complete`` (possibly empty) allows
# stale-unit cleanup; every other value means the root was not read in full.
# ``inaccessible``: exists but cannot be examined; ``incomplete``: the walk hit
# an error; ``skipped``: the phase never started.
STATE_COMPLETE = 'complete'
STATE_MISSING = 'missing'
STATE_INACCESSIBLE = 'inaccessible'
STATE_NOT_A_DIRECTORY = 'not_a_directory'
STATE_INCOMPLETE = 'incomplete'
STATE_CANCELLED = 'cancelled'
STATE_SKIPPED = 'skipped'

# GameData archives are named "<Game Name> (<Year>).zip", so only a trailing
# four-digit year group may be peeled. Other parenthetical groups are NOT
# stripped: dropping an author/publisher group could collapse an ambiguous
# title into a different game's set.
_YEAR_SUFFIX = re.compile(r'\s*\(\d{4}\)\s*$')
_UNIT_SEPARATORS = re.compile(r'[\\/]+')


def _noop_progress(percent=None, what=None):
    """Default progress callback that ignores every update."""


def _never_cancelled():
    """Default cancellation predicate that never requests a stop."""

    return False


def _normalize_name(name):
    """Normalize a game name the same way the set mapping keys are built."""

    return (name or '').replace(':', '_').replace(
        "'", '_').replace('?', '_').lower()


def _split_unit(scan_unit):
    """Split a stored scan unit into path components (portable separators)."""

    return [part for part in _UNIT_SEPARATORS.split(scan_unit or '') if part]


def _first_component(relative_path):
    """Return the top-level component of a relative path, or ``None``."""

    parts = _split_unit(relative_path)
    return parts[0] if parts else None


def _is_videosnap_unit(scan_unit):
    """Return whether a stored unit is a ``.zip`` under ``Content/GameData/eXoDOS``.

    Anything else never classifies and is never removed.
    """

    parts = _split_unit(scan_unit)
    if len(parts) < len(GAMEDATA_SUBDIR) + 1:
        return False
    if tuple(parts[:len(GAMEDATA_SUBDIR)]) != GAMEDATA_SUBDIR:
        return False
    return parts[-1].lower().endswith('.zip')


def _match_set_name(base_name, exodos_sets):
    """Return the ``exodos_sets`` key of a GameData archive basename, or ``None``.

    The exact stem is tried first, then without one trailing year group.
    """

    candidate = posixpath.splitext(base_name or '')[0]
    key = _normalize_name(candidate)
    if key in exodos_sets:
        return key
    stripped = _YEAR_SUFFIX.sub('', candidate).rstrip()
    if stripped != candidate:
        key = _normalize_name(stripped)
        if key in exodos_sets:
            return key
    return None


class _Inventory:
    """The result of one ``os.walk`` over a root.

    ``state`` starts at ``missing`` so an unclassified root is never taken for
    a successful empty one.
    """

    def __init__(self, root):
        self.root = root
        self.state = STATE_MISSING
        self.files = []
        self.dirs = []


def _probe_root(root):
    """Classify a root path before walking it.

    ``complete`` here only means an existing, statable directory. A permission
    error or a file is never taken for an empty tree.
    """

    try:
        info = os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        return STATE_MISSING
    except OSError:
        # E.g. EACCES on the path or a parent directory.
        return STATE_INACCESSIBLE
    if not stat.S_ISDIR(info.st_mode):
        return STATE_NOT_A_DIRECTORY
    return STATE_COMPLETE


def _walk_inventory(root, is_cancelled):
    """Walk ``root`` once, recording files, directories and the final state."""

    result = _Inventory(root)
    if not root:
        return result

    root_state = _probe_root(root)
    if root_state != STATE_COMPLETE:
        result.state = root_state
        return result

    failed = False

    def onerror(exc):
        """Mark the walk incomplete and log the error."""
        nonlocal failed
        failed = True
        log(f"UMSA exodos artwork: cannot read "
            f"'{getattr(exc, 'filename', root)}': {exc}", level='error')

    for dirpath, _dirnames, filenames in os.walk(root, onerror=onerror):
        if is_cancelled():
            result.state = STATE_CANCELLED
            return result
        if dirpath != root:
            result.dirs.append(dirpath)
        for name in filenames:
            # Checked per file: one directory can hold very many files.
            if is_cancelled():
                result.state = STATE_CANCELLED
                return result
            result.files.append(os.path.join(dirpath, name))

    result.state = STATE_INCOMPLETE if failed else STATE_COMPLETE
    return result


def _cleanup_obsolete_units(art_repo, root_key, present_units, classify):
    """Remove persisted units that ``classify`` recognizes but that no longer exist.

    A failed delete is rolled back and leaves every unit in place.

    Returns:
        ``{'removed': int, 'error': str | None}``; the caller must count a
        non-``None`` error as a failed cleanup.
    """

    present = {tuple(_split_unit(unit)) for unit in present_units}
    try:
        persisted = art_repo.list_scan_units(SOURCE, root_key)
    except Exception as exc:  # noqa: BLE001 - a failed cleanup is logged and returned as an error
        log(f"UMSA exodos artwork: cannot list existing units: {exc}",
            level='error')
        return {'removed': 0, 'error': f'list failed: {exc}'}

    obsolete = [
        unit for unit in persisted
        if classify(unit) and tuple(_split_unit(unit)) not in present
    ]
    if not obsolete:
        return {'removed': 0, 'error': None}

    try:
        removed = art_repo.delete_scan_units(SOURCE, root_key, obsolete)
    except Exception as exc:  # noqa: BLE001 - a failed cleanup is logged and returned as an error
        log(f"UMSA exodos artwork: cannot remove obsolete units: {exc}",
            level='error')
        return {'removed': 0, 'error': f'delete failed: {exc}'}
    log(f"UMSA exodos artwork: removed {removed} artwork rows of "
        f"{len(obsolete)} obsolete unit(s)", level='info')
    return {'removed': removed, 'error': None}


def _scan_images(exodos_path, exodos_sets, art_repo, root_key,  # noqa: C901, PLR0912, PLR0915 - one branch per image layout
                 report_progress, is_cancelled):
    """Index the ``Images/MS-DOS`` tree in one pass.

    Returns ``{'units', 'rows', 'errors', 'aborted', 'state'}`` where ``state``
    is ``complete`` or one of the non-publishing states ``missing``,
    ``inaccessible``, ``not_a_directory``, ``incomplete`` or ``cancelled``.
    """

    result = {'units': 0, 'rows': 0, 'errors': 0, 'aborted': False,
              'state': STATE_COMPLETE}
    images_root = os.path.join(exodos_path, *IMAGES_SUBDIR)
    report_progress(None, 'scan all exodos art...')

    inventory = _walk_inventory(images_root, is_cancelled)
    if inventory.state == STATE_CANCELLED:
        result['aborted'] = True
        result['state'] = STATE_CANCELLED
        return result
    if inventory.state != STATE_COMPLETE:
        # Not read in full: nothing is replaced or cleaned up.
        result['state'] = inventory.state
        if inventory.state == STATE_INCOMPLETE:
            result['errors'] += 1
            log("UMSA exodos artwork: incomplete Images/MS-DOS inventory, "
                "keeping existing image artwork", level='error')
        else:
            log(f"UMSA exodos artwork: Images/MS-DOS is "
                f"{inventory.state}, skipping image scan", level='debug')
        return result

    def record_error(scan_unit, exc):
        """Count a unit error, log it and mark the unit errored."""
        result['errors'] += 1
        log(f"UMSA exodos artwork: unit '{scan_unit}' failed: {exc}",
            level='error')
        try:
            art_repo.set_scan_unit_error(SOURCE, root_key, scan_unit, str(exc))
        except Exception as status_exc:  # noqa: BLE001 - error status is best effort; must not mask the original error
            log(f"UMSA exodos artwork: could not record error for unit "
                f"'{scan_unit}': {status_exc}", level='error')

    # Every recognized category that exists (even an empty directory) is an
    # observed unit, so its stale rows are cleared by the normal replacement.
    observed = set()
    for directory in inventory.dirs:
        category = _first_component(os.path.relpath(directory, images_root))
        if category in exodos_type_convert:
            observed.add(category)
    for path in inventory.files:
        if os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS:
            category = _first_component(os.path.relpath(path, images_root))
            if category in exodos_type_convert:
                observed.add(category)

    image_units = {category: [] for category in observed}
    failed_units = set()

    # Hash the title screenshots once, from the same inventory, so mislabelled
    # Box - Front covers can be dropped without a second traversal.
    title_hashes = set()
    hashes = {}
    titles_complete = True
    title_files = [
        path for path in inventory.files
        if os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS
        and _first_component(os.path.relpath(path, images_root)) == TITLE_CATEGORY
    ]
    maxno = len(title_files)
    report_progress(None, 'scan md5sum for titles...')
    for count, path in enumerate(title_files, 1):
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result
        try:
            digest = md5sum(path)
            hashes[path] = digest
            title_hashes.add(digest)
        except OSError as exc:
            titles_complete = False
            result['errors'] += 1
            log(f"UMSA exodos artwork: cannot hash title screenshot "
                f"'{path}': {exc}", level='error')
        report_progress(int(count / maxno * 100) if maxno else 100, None)

    if not titles_complete:
        log("UMSA exodos artwork: title screenshots incomplete, keeping "
            "existing image artwork", level='error')
        return result

    maxno = len(inventory.files)
    for count, path in enumerate(inventory.files, 1):
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result
        extension = os.path.splitext(path)[1].lower()
        if extension not in IMAGE_EXTENSIONS:
            continue
        category = _first_component(os.path.relpath(path, images_root))
        if category not in exodos_type_convert or category in failed_units:
            continue
        basename = os.path.basename(path)
        pic_fullname = os.path.splitext(basename)[0]
        pic_name, _separator, _pic_no = pic_fullname.rpartition('-')
        if _normalize_name(pic_name) not in exodos_sets:
            continue
        try:
            if category == BOX_FRONT_CATEGORY:
                digest = hashes.get(path)
                if digest is None:
                    digest = md5sum(path)
                    hashes[path] = digest
                if digest in title_hashes:
                    continue
            image_units[category].append(
                (exodos_sets[_normalize_name(pic_name)], SOURCE, root_key,
                 category, exodos_type_convert[category], extension[1:],
                 os.path.relpath(path, exodos_path) if exodos_path else path,
                 None)
            )
        except Exception as exc:  # noqa: BLE001 - a failed unit is recorded and not published; the scan goes on
            # A partially collected unit is not published.
            failed_units.add(category)
            image_units.pop(category, None)
            record_error(category, exc)
        report_progress(int(count / maxno * 100) if maxno else 100, None)

    if result['aborted']:
        return result

    for category, rows in image_units.items():
        if category in failed_units:
            continue
        # No new replacement after a cancel; published units stay.
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result
        try:
            art_repo.replace_scan_unit(SOURCE, root_key, category, rows)
            result['units'] += 1
            result['rows'] += len(rows)
        except Exception as exc:  # noqa: BLE001 - a failed unit is recorded; the scan goes on
            failed_units.add(category)
            record_error(category, exc)

    # A failed unit was seen, so it is never a cleanup candidate.
    if result['errors'] == 0 and not result['aborted']:
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
        else:
            cleanup = _cleanup_obsolete_units(
                art_repo, root_key, set(image_units),
                lambda unit: unit in exodos_type_convert)
            if cleanup['error']:
                result['errors'] += 1
                log("UMSA exodos artwork: image cleanup failed: "
                    f"{cleanup['error']}", level='error')

    return result


def _scan_videosnaps(exodos_path, exodos_sets, art_repo, root_key,  # noqa: C901, PLR0912 - one branch per video layout
                     report_progress, is_cancelled):
    """Index the ``Content/GameData/eXoDOS`` archives in one pass.

    Returns ``{'units', 'rows', 'errors', 'aborted', 'unmatched', 'state'}``
    where ``state`` is ``complete`` or one of the non-publishing states
    ``missing``, ``inaccessible``, ``not_a_directory``, ``incomplete`` or
    ``cancelled``.
    """

    result = {
        'units': 0, 'rows': 0, 'errors': 0,
        'aborted': False, 'unmatched': 0, 'state': STATE_COMPLETE,
    }
    gamedata_root = os.path.join(exodos_path, *GAMEDATA_SUBDIR)
    report_progress(None, 'scan GameData zips...')

    inventory = _walk_inventory(gamedata_root, is_cancelled)
    if inventory.state == STATE_CANCELLED:
        result['aborted'] = True
        result['state'] = STATE_CANCELLED
        return result
    if inventory.state != STATE_COMPLETE:
        # Not read in full: nothing is replaced or cleaned up.
        result['state'] = inventory.state
        if inventory.state == STATE_INCOMPLETE:
            result['errors'] += 1
            log("UMSA exodos artwork: incomplete Content/GameData/eXoDOS "
                "inventory, keeping existing videosnaps", level='error')
        else:
            log(f"UMSA exodos artwork: Content/GameData/eXoDOS is "
                f"{inventory.state}, skipping videosnap scan", level='debug')
        return result

    def record_error(scan_unit, exc):
        """Count a unit error, log it and mark the unit errored."""
        result['errors'] += 1
        log(f"UMSA exodos artwork: unit '{scan_unit}' failed: {exc}",
            level='error')
        try:
            art_repo.set_scan_unit_error(SOURCE, root_key, scan_unit, str(exc))
        except Exception as status_exc:  # noqa: BLE001 - error status is best effort; must not mask the original error
            log(f"UMSA exodos artwork: could not record error for unit "
                f"'{scan_unit}': {status_exc}", level='error')

    present_units = []
    maxno = len(inventory.files)
    for count, archive_path in enumerate(inventory.files, 1):
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result
        if not archive_path.lower().endswith('.zip'):
            continue

        # The archive is the scan unit; its relative path is also the stored
        # relative path.
        scan_unit = os.path.relpath(archive_path, exodos_path)
        # The archive exists, so it is present for cleanup even if unreadable.
        present_units.append(scan_unit)

        rows = []
        matched = _match_set_name(os.path.basename(archive_path), exodos_sets)
        if matched is None:
            result['unmatched'] += 1
            log(f"UMSA exodos artwork: archive "
                f"'{os.path.basename(archive_path)}' matched no set",
                level='warning')
        cancelled = False
        try:
            with ZipFile(archive_path, 'r') as archive:
                for entry in archive.namelist():
                    # Checked per member: one archive can hold thousands.
                    if is_cancelled():
                        cancelled = True
                        break
                    if entry.endswith('/'):
                        continue
                    if posixpath.splitext(entry)[1].lower() != VIDEO_EXTENSION:
                        continue
                    if matched is None:
                        continue
                    rows.append(
                        (exodos_sets[matched], SOURCE, root_key, scan_unit,
                         VIDEOSNAP_TYPE, 'mp4', scan_unit, entry)
                    )
        except Exception as exc:  # noqa: BLE001 - a damaged archive is recorded; the scan goes on
            record_error(scan_unit, exc)
            report_progress(int(count / maxno * 100) if maxno else 100, None)
            continue

        if cancelled:
            # Partially inventoried: never published.
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result

        # No new replacement after a cancel; published units stay.
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
            return result

        try:
            # Also with zero rows: an archive without a set is a valid empty
            # unit.
            art_repo.replace_scan_unit(SOURCE, root_key, scan_unit, rows)
            result['units'] += 1
            result['rows'] += len(rows)
        except Exception as exc:  # noqa: BLE001 - a failed unit is recorded; the scan goes on
            record_error(scan_unit, exc)
        report_progress(int(count / maxno * 100) if maxno else 100, None)

    if result['errors'] == 0 and not result['aborted']:
        if is_cancelled():
            result['aborted'] = True
            result['state'] = STATE_CANCELLED
        else:
            cleanup = _cleanup_obsolete_units(
                art_repo, root_key, present_units, _is_videosnap_unit)
            if cleanup['error']:
                result['errors'] += 1
                log("UMSA exodos artwork: videosnap cleanup failed: "
                    f"{cleanup['error']}", level='error')

    return result


def scan_exodos_artwork(exodos_path, exodos_sets, art_repo,
                        report_progress=None, is_cancelled=None):
    """Index eXoDOS images and GameData videosnaps through ``art_repo``.

    ``exodos_sets`` maps the normalized gamename to the set id. When
    ``is_cancelled()`` returns ``True`` the current phase stops without
    publishing a partial unit or cleaning up, and the next phase is skipped.

    Returns:
        ``{'units', 'rows', 'errors', 'aborted', 'unmatched', 'image_state',
        'videosnap_state'}``; the states are the ``STATE_*`` values.
    """

    if report_progress is None:
        report_progress = _noop_progress
    if is_cancelled is None:
        is_cancelled = _never_cancelled

    summary = {
        'units': 0, 'rows': 0, 'errors': 0,
        'aborted': False, 'unmatched': 0,
        'image_state': STATE_SKIPPED, 'videosnap_state': STATE_SKIPPED,
    }
    if not exodos_path:
        summary['aborted'] = True
        return summary

    root_key = root_key_for_path(exodos_path)

    image_result = _scan_images(
        exodos_path, exodos_sets, art_repo, root_key,
        report_progress, is_cancelled)
    summary['units'] += image_result['units']
    summary['rows'] += image_result['rows']
    summary['errors'] += image_result['errors']
    summary['image_state'] = image_result['state']
    summary['aborted'] = summary['aborted'] or image_result['aborted']

    # A cancel at the phase boundary must not look like success.
    if summary['aborted']:
        summary['videosnap_state'] = STATE_SKIPPED
        return summary
    if is_cancelled():
        summary['aborted'] = True
        summary['videosnap_state'] = STATE_CANCELLED
        return summary

    video_result = _scan_videosnaps(
        exodos_path, exodos_sets, art_repo, root_key,
        report_progress, is_cancelled)
    summary['units'] += video_result['units']
    summary['rows'] += video_result['rows']
    summary['errors'] += video_result['errors']
    summary['unmatched'] += video_result['unmatched']
    summary['videosnap_state'] = video_result['state']
    summary['aborted'] = summary['aborted'] or video_result['aborted']

    # Rows of an earlier eXoDOS folder (other root key) can never be resolved
    # again: drop them after a complete, successful scan only.
    if not summary['aborted'] and summary['errors'] == 0:
        try:
            removed = art_repo.delete_other_roots(SOURCE, [root_key])
            if removed:
                log(f"UMSA exodos artwork: removed {removed} artwork record(s) "
                    "of roots no longer configured")
        except sqlite3.Error as exc:
            summary['errors'] += 1
            log(f"UMSA exodos artwork: old root cleanup failed: {exc}",
                level='error')

    return summary
