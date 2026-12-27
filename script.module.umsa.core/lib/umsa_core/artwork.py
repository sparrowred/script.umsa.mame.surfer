"""Artwork paths, root keys and layout categories of artwork types."""

from __future__ import annotations

import hashlib
import os
import re
import zipfile
from typing import Any
from urllib.parse import quote

from .abort import Wait
from .archive_cache import (
    MEDIA_CACHE_ALWAYS,
    MEDIA_CACHE_ARCHIVES,
    MEDIA_CACHE_NEEDED,
    MEDIA_CACHE_VIDEOS,
    ArchiveCache,
)
from .logging import log
from .machine_type import TUNE_PICTURE
from .media_files import art_file_name, media_kind

# Width / height of a 4:3 screen and of one turned by 90 degrees.
HORIZONTAL_RATIO = 4 / 3
VERTICAL_RATIO = 3 / 4

_FIXED_ASPECT = re.compile(r'([1-9][0-9]*):([1-9][0-9]*)')


def display_ratio(set_info: dict) -> float | None:
    """Return width / height of a snap on screen, ``None`` for the proportions of its file.

    ``set_info`` needs the display columns of the machine: ``display_rotation``,
    ``display_type`` and ``display_aspect``. The latter is ``''`` for a 4:3
    screen, ``'native'`` when the image file has the right proportions,
    ``'W:H'`` for a fixed ratio before the rotation and ``None`` on a umsa.db
    without the column. An unreadable value counts as 4:3.
    """

    aspect = set_info['display_aspect']
    if aspect is None and set_info['display_type'] in ('lcd', 'svg'):
        aspect = 'native'
    if aspect == 'native':
        return None
    fixed = _FIXED_ASPECT.fullmatch(aspect or '')
    width, height = (int(fixed[1]), int(fixed[2])) if fixed else (4, 3)
    if set_info['display_rotation'] in (90, 270):
        width, height = height, width
    return width / height


def check_image_aspect(set_info: dict) -> str:
    """Return the skin orientation of a snap.

    ``'Horizontal'`` (4:3), ``'Vertical'`` (3:4), ``'NotScaled'`` (the
    proportions of the file) or ``'Fixed'`` (any other :func:`display_ratio`,
    which needs the same columns of ``set_info``).
    """

    ratio = display_ratio(set_info)
    if ratio is None:
        return 'NotScaled'
    return {HORIZONTAL_RATIO: 'Horizontal', VERTICAL_RATIO: 'Vertical'}.get(ratio, 'Fixed')


def fit_box(ratio: float, width: float, height: float) -> tuple[int, int]:
    """Return ``(width, height)`` of the largest rectangle with ``ratio`` inside a box."""

    if height * ratio > width:
        return round(width), round(width / ratio)
    return round(height * ratio), round(height)


LEFT_IMAGELIST = (
    'snap', 'titles', 'howto', 'logo', 'bosses', 'ends',
    'gameover', 'scores', 'select', 'versus', 'warning'
)

RIGHT_IMAGELIST = (
    'cabinets', 'cpanel', 'flyers', 'marquees', 'media',
    'cabdevs', 'pcb', 'artpreview', 'covers',
    'projectmess_covers', 'covers - back', 'box', 'fanart'
)

# Front covers only (no back covers); a subset of ``RIGHT_IMAGELIST``.
COVER_ART_TYPES = ('covers', 'projectmess_covers', 'box')
# What shows a game from outside: MAME has flyers, the software lists have covers.
COVER_FLYER_ART_TYPES = (*COVER_ART_TYPES, 'flyers')
SCREEN_ART_TYPES = ('snap', 'titles')

# Excludes the media types and ips.
IMAGE_ART_TYPES = LEFT_IMAGELIST + RIGHT_IMAGELIST


def find_local_snapshots(snapshot_dir: str, set_info: dict) -> list[str]:
    """Return the paths of every entry in the set's MAME snapshot directory.

    ``snapshot_dir`` is the snapshot directory of mame.ini; ``set_info``
    needs ``swl_name`` and ``name``. Unfiltered and unsorted; ``[]`` when the
    directory does not exist.
    """

    if set_info['swl_name'] == 'mame':
        snap_dir = os.path.join(snapshot_dir, set_info['name'])
    else:
        snap_dir = os.path.join(snapshot_dir, set_info['swl_name'], set_info['name'])
    if not os.path.isdir(snap_dir):
        return []
    return [os.path.join(snap_dir, name) for name in os.listdir(snap_dir)]


def categorize_art_type(art_type: str) -> str:
    """Return the layout slot of an artwork type.

    The slot is ``right``, ``left``, ``video``, ``manual``, ``audio``
    (soundtrack), ``extra`` or ``unknown``.
    """

    if art_type in RIGHT_IMAGELIST:
        return 'right'
    if art_type in LEFT_IMAGELIST:
        return 'left'
    if art_type == 'videosnaps':
        return 'video'
    if art_type == 'manuals':
        return 'manual'
    if art_type == 'soundtrack':
        return 'audio'
    if art_type == 'extras':
        return 'extra'
    return 'unknown'


# Root keys computed by root_key_for_path, by root path string. The resolver
# reads them instead of calling realpath for every artwork row.
_ROOT_KEYS: dict[str, str] = {}
_ROOT_KEYS_MAX = 64


def root_key_for_path(root_path: str) -> str:
    """Return the SHA256 root key of a path (realpath, no trailing separator).

    Records of a previous root can then never be resolved against a new one.
    The key is always computed afresh and stored for
    :func:`resolve_artwork_path`, so a scan also refreshes the key the
    resolver uses (e.g. after a symlinked root was moved).
    """

    if root_path is None:
        return ''

    try:
        normalized = os.path.realpath(os.path.abspath(root_path))
    except OSError:
        normalized = os.path.abspath(root_path)

    normalized = normalized.rstrip(os.sep)
    if os.altsep:
        normalized = normalized.rstrip(os.altsep)
    # Windows paths are case-insensitive; a no-op on POSIX, so the keys
    # stored on Linux stay valid.
    normalized = os.path.normcase(normalized)

    key = hashlib.sha256(normalized.encode('utf-8', errors='replace')).hexdigest()
    if len(_ROOT_KEYS) >= _ROOT_KEYS_MAX and root_path not in _ROOT_KEYS:
        _ROOT_KEYS.clear()
    _ROOT_KEYS[root_path] = key
    return key


def _cached_root_key(root_path: str) -> str:
    """Return the root key of ``root_path``, computed once per path string."""

    key = _ROOT_KEYS.get(root_path)
    if key is None:
        key = root_key_for_path(root_path)
    return key


def _safe_relative(relative_path: str) -> bool:
    """Return whether a stored ``relative_path`` stays inside its root.

    Absolute paths (also ``\\``-rooted or with a drive letter) and paths with
    a ``..`` component are unsafe: ``os.path.join`` would drop or leave the
    configured root.
    """

    if os.path.isabs(relative_path) or relative_path[:1] in ('/', '\\'):
        return False
    if relative_path[1:2] == ':':
        return False
    parts = relative_path.replace('\\', '/').split('/')
    return '..' not in parts


def _source_root(art: dict[str, Any], source_roots: dict[str, str]) -> str:
    """Return the configured root of the source of ``art``.

    ``''`` when the source has no root or the row's ``root_key`` belongs to
    another folder.
    """

    source = art.get('source')
    current_root = source_roots.get(source) if source and source_roots else None
    if not current_root:
        return ''

    art_root_key = art.get('root_key', '')
    current_root_key = _cached_root_key(current_root)
    if art_root_key and current_root_key and art_root_key != current_root_key:
        return ''
    return current_root


# Kodi's URL parser cuts a ``zip://`` path at these: ``#`` starts a fragment,
# ``?`` the options, ``;`` the parameters and ``|`` the protocol options.
_KODI_URL_UNSAFE = frozenset('#?;|')


def _kodi_url_safe(member: str) -> bool:
    """Return whether ``member`` survives Kodi's URL parser in a ``zip://`` path."""

    return _KODI_URL_UNSAFE.isdisjoint(member)


def kodi_zip_url(archive: str, member: str) -> str:
    """Return the Kodi ``zip://`` URL of ``member`` in the ZIP ``archive``.

    The URL-encoded archive path is the host part:
    ``/tmp/x/a.zip`` gives ``zip://%2ftmp%2fx%2fa.zip/member.mp4``.
    ``member`` must not contain ``#?;|`` (see :func:`_kodi_url_safe`).
    """

    return f"zip://{quote(archive, safe='')}/{member}"


def archive_location(art: dict[str, Any],
                     source_roots: dict[str, str]) -> tuple[str, str] | None:
    """Return ``(archive path, member)`` of an artwork row stored in an archive.

    ``None`` for a row without ``source``, ``relative_path`` and
    ``archive_member``, for a root that does not match (see
    :func:`resolve_artwork_path`) and for an absolute path or a ``..`` in the
    relative path or the member.
    """

    member = art.get('archive_member')
    relative_path = art.get('relative_path')
    if not art.get('source') or not member or not relative_path:
        return None
    root = _source_root(art, source_roots)
    if not root:
        return None
    if not _safe_relative(relative_path) or not _safe_relative(member):
        return None
    return os.path.join(root, relative_path), member


def _extract_member(archive_cache: ArchiveCache, archive_full: str, member: str,
                    wait: Wait | None = None) -> str:
    """Return the extracted file of an archive member, ``''`` when it fails."""

    if not _safe_relative(member):
        return ''
    try:
        return archive_cache.extract(archive_full, member, wait)
    except (OSError, KeyError, zipfile.BadZipFile) as error:
        log(f"UMSA artwork: cannot extract {member} from {archive_full}: {error}",
            level='warning')
        return ''


def _archive_member_path(archive_cache: ArchiveCache | None, archive_full: str,
                         member: str) -> str:
    """Return the path or URL under which Kodi opens ``member`` of an archive.

    The cache serves the member (extracted, or a copy that exists) when Kodi
    cannot read the archive, when the name would be cut by Kodi's URL parser
    and, in the modes that copy readable members, when a copy exists (else a
    background copy is queued). ``''`` when no URL is possible or the
    extraction fails.
    """

    if archive_cache is not None and not archive_cache.kodi_reads_zip(archive_full):
        return _extract_member(archive_cache, archive_full, member)
    if not _kodi_url_safe(member):
        if archive_cache is None:
            log(f"UMSA artwork: {member} in {archive_full} has no zip:// URL and "
                "no cache is available", level='debug')
            return ''
        return _extract_member(archive_cache, archive_full, member)
    if (archive_cache is not None
            and archive_cache.mode in (MEDIA_CACHE_ARCHIVES, MEDIA_CACHE_ALWAYS)
            and _safe_relative(member)):
        local = archive_cache.cached(archive_full, member)
        if local:
            return local
        archive_cache.warm(archive_full, member)
    return kodi_zip_url(archive_full, member)


def resolve_artwork_path(art: dict[str, Any], set_info: dict[str, Any],
                         source_roots: dict[str, str],
                         archive_cache: ArchiveCache | None = None) -> str:
    """Return the full path of an artwork row, or ``''`` if it cannot be resolved.

    A ZIP member gives a Kodi ``zip://`` path, unless an ``archive_cache`` is
    given and Kodi cannot read the archive (ZIP64 before Kodi 22) or the member
    name contains ``#?;|``, which Kodi's URL parser cuts: then the member is
    extracted into the cache and its file path is returned (``''`` when that
    fails; ``''`` too for such a member without a cache). With a cache the call
    may do file I/O. The row's ``root_key`` must match the configured root of
    its source; a ``relative_path`` that is absolute or contains ``..`` gives
    ``''``.

    The cache mode decides what else comes from the cache. A copy that exists
    is returned; otherwise the call queues a background copy (``warm``) and
    returns the original at once, so the next call is served from the cache:
    ``MEDIA_CACHE_ARCHIVES`` does this for members Kodi reads, ``MEDIA_CACHE_ALWAYS``
    also for single files; ``MEDIA_CACHE_VIDEOS`` behaves like ``MEDIA_CACHE_NEEDED``
    here, it copies only in :func:`local_media_path`.

    Args:
        art: Artwork row (``source``, ``root_key``, ``type``, ``extension``,
            ``relative_path``, ``archive_member``).
        set_info: Set info with ``swl_name`` and ``name``.
        source_roots: ``{source name: configured root directory}``.
        archive_cache: Cache for members of archives Kodi cannot read.
    """

    source = art.get('source')
    if not source:
        return ''

    current_root = _source_root(art, source_roots)
    if not current_root:
        return ''

    archive_member = art.get('archive_member')
    relative_path = art.get('relative_path')
    # A DB row must never point outside its root (absolute path or "..").
    if relative_path and not _safe_relative(relative_path):
        return ''

    if archive_member:
        if relative_path:
            archive_full = os.path.join(current_root, relative_path)
            return _archive_member_path(archive_cache, archive_full, archive_member)
        return ''

    if relative_path:
        return _lazy_cached_file(archive_cache, os.path.join(current_root, relative_path))

    # Without a relative path the location follows the progettosnaps layout.
    art_type = art.get('type', '')
    extension = art.get('extension', '')

    if set_info.get('swl_name') == 'mame':
        filename = os.path.join(
            current_root, art_type, art_type,
            f"{set_info['name']}.{extension}"
        )
    elif (set_info.get('swl_name') == 'exodos') or (
        set_info.get('swl_name', '')[:5] == 'gb64_'
    ):
        # eXoDOS/GB64 rows normally carry a relative path.
        filename = os.path.join(current_root, art_type, f"{set_info['name']}.{extension}")
    else:
        filename = os.path.join(
            current_root, art_type, set_info.get('swl_name', ''),
            f"{set_info['name']}.{extension}"
        )
    return _lazy_cached_file(archive_cache, filename)


def _lazy_cached_file(archive_cache: ArchiveCache | None, path: str) -> str:
    """Return the cached copy of a single file, else queue the copy and return ``path``.

    Only in mode ``MEDIA_CACHE_ALWAYS``; otherwise ``path`` unchanged.
    """

    if archive_cache is None or archive_cache.mode != MEDIA_CACHE_ALWAYS:
        return path
    local = archive_cache.cached(path)
    if local:
        return local
    archive_cache.warm(path)
    return path


def copies_media(archive_cache: ArchiveCache | None, art: dict[str, Any]) -> bool:
    """Return whether the cache mode asks for a copy of the artwork row before it is opened.

    ``False`` without a cache and in ``MEDIA_CACHE_NEEDED``; in
    ``MEDIA_CACHE_ARCHIVES`` only for an archive member, in
    ``MEDIA_CACHE_VIDEOS`` only for a video file or member.
    """

    if archive_cache is None or archive_cache.mode == MEDIA_CACHE_NEEDED:
        return False
    if archive_cache.mode == MEDIA_CACHE_ARCHIVES:
        return bool(art.get('archive_member'))
    if archive_cache.mode == MEDIA_CACHE_VIDEOS:
        return media_kind(art_file_name(art)) == 'video'
    return True


def local_media_path(art: dict[str, Any], set_info: dict[str, Any],
                     source_roots: dict[str, str], archive_cache: ArchiveCache | None,
                     wait: Wait | None = None) -> str:
    """Return a file of the artwork row that any program can open, never a ``zip://`` URL.

    Meant for what is opened or played (videos, manuals, music, extras). An
    archive member is extracted into the cache in every mode, a single file is
    copied there when the mode asks for it (:func:`copies_media`), otherwise its
    own path is returned without a check that it exists. The call may take long:
    run it in a worker or behind a progress dialog, or pass ``wait``, which is
    asked during the copy.

    Raises:
        LookupError: The row cannot be located (see :func:`resolve_artwork_path`),
            is not in its archive (``KeyError``) or needs a cache and there is none.
        OSError: The file, the archive or the cache folder cannot be used.
        zipfile.BadZipFile: The archive or the member is damaged.
        ShutdownRequested: ``wait`` reported a stop request during the copy.
    """

    if art.get('archive_member'):
        location = archive_location(art, source_roots)
        if location is None or archive_cache is None:
            raise LookupError(f"archive of artwork row {art.get('art_id')}")
        return archive_cache.extract(location[0], location[1], wait)
    path = resolve_artwork_path(art, set_info, source_roots)
    if not path:
        raise LookupError(f"file of artwork row {art.get('art_id')}")
    if archive_cache is not None and copies_media(archive_cache, art):
        return archive_cache.copy_file(path, wait)
    return path


def cached_media_path(art: dict[str, Any], set_info: dict[str, Any],
                      source_roots: dict[str, str], archive_cache: ArchiveCache) -> str:
    """Return the copy :func:`local_media_path` has made of the artwork row, ``''`` without one.

    Never copies.
    """

    if art.get('archive_member'):
        location = archive_location(art, source_roots)
        return (archive_cache.cached(*location) or '') if location is not None else ''
    path = resolve_artwork_path(art, set_info, source_roots)
    return (archive_cache.cached(path) or '') if path else ''


def cabinet_dir(roots: dict) -> str:
    """Return the progettosnaps cabinet folder of ``roots``, ``''`` without progettosnaps.

    ``roots`` is ``SharedSettings.artwork_roots()``.
    """

    progettosnaps = roots.get("progettosnaps", "")
    if not progettosnaps:
        return ""
    return os.path.join(progettosnaps, "cabinets/cabinets")


def machine_set_name(set_info: dict) -> str | None:
    """Return the MAME set name whose cabinet shows the machine of ``set_info``.

    Software list sets use their machine (``machine_name``), MAME sets with
    an own picture (``is_machine``: hardware, handhelds, TV games, …)
    themselves; other MAME sets (arcade games) and the sets of the music lists
    have none (``None``).
    """

    if set_info.get("machine_picture") == TUNE_PICTURE:
        return None
    if set_info["machine_name"] != "mame":
        return set_info["machine_name"]
    if set_info["is_machine"]:
        return set_info["name"]
    return None


def machine_cabinet_names(set_info: dict) -> list:
    """Return the MAME set names whose cabinet may show the machine of ``set_info``.

    The machine of :func:`machine_set_name` first, then its stand-ins
    (``machine_alternatives``: other machines of the software list, the
    default system and the set's country first); empty without the former.
    """

    machine = machine_set_name(set_info)
    if machine is None:
        return []
    return [machine, *set_info.get("machine_alternatives", ())]


def scanned_machine_cabinet(
    set_info: dict, cabinets: dict | None, source_roots: dict | None,
) -> tuple[str, str] | None:
    """Return ``(path, set name)`` of the scanned cabinet shown for the machine of ``set_info``.

    The first machine of :func:`machine_cabinet_names` with a row in
    ``cabinets`` wins; the set name names the set the picture belongs to
    (the machine, its parent or clone, or a stand-in machine). ``None``
    without such a cabinet.
    """

    for name in machine_cabinet_names(set_info):
        art = (cabinets or {}).get(name)
        if not art:
            continue
        # set_name: parent or clone whose cabinet stands in for the machine.
        set_name = art.get("set_name", name)
        # The rows of the cabinet pack bring their path along.
        path = art.get("path") or resolve_artwork_path(
            art, {"name": set_name, "swl_name": "mame"}, source_roots or {})
        # Empty when the source root changed since the scan.
        if path:
            return path, set_name
    return None


def machine_cabinet_stands_in(
    set_info: dict, cabinets: dict | None, source_roots: dict | None,
) -> bool:
    """Return whether the scanned cabinet shown for ``set_info`` belongs to another set.

    ``True`` for the cabinet of a parent, clone or stand-in machine; ``False``
    for the machine's own one and without a scanned cabinet.
    """

    scanned = scanned_machine_cabinet(set_info, cabinets, source_roots)
    return scanned is not None and scanned[1] != machine_set_name(set_info)


def get_machine_artwork_path(
    set_info: dict, cab_path: str, pictures_dir: str,
    cabinets: dict | None = None, source_roots: dict | None = None,
    guess_cabinet: bool = True,
) -> str:
    """Return the path of the machine picture of a set.

    Args:
        set_info: Dict with ``machine_name``, ``name``, ``is_machine`` and
            ``machine_picture``, optionally ``machine_alternatives``.
        cab_path: Cabinet folder (e.g. ``/progettosnaps/cabinets/cabinets``),
            used when the artwork database has no cabinet for the machine.
        pictures_dir: Folder of the generic pictures; games that are no
            machine of their own and machines without a cabinet get the one
            named by ``machine_picture``.
        cabinets: Optional ``{machine set name: art row}`` from
            ``ArtworkQueries.get_machine_cabinets``; the first machine of
            :func:`machine_cabinet_names` with a cabinet wins.
        source_roots: Artwork source roots to resolve the ``cabinets`` rows.
        guess_cabinet: Whether a machine without a ``cabinets`` row gets the
            path in ``cab_path``. ``False`` after a cabinet scan: a missing
            file would make Kodi try the share again on every display, so
            the result is the generic picture instead.
    """

    machine = machine_set_name(set_info)
    if machine is not None:
        scanned = scanned_machine_cabinet(set_info, cabinets, source_roots)
        if scanned:
            return scanned[0]
        if guess_cabinet:
            return os.path.join(cab_path, machine + ".png")
    return os.path.join(pictures_dir, set_info["machine_picture"])


def is_generic_machine_picture(path: str, pictures_dir: str) -> bool:
    """Return whether ``path`` is a generic picture: white, to be coloured by the skin."""

    return os.path.dirname(path) == pictures_dir
