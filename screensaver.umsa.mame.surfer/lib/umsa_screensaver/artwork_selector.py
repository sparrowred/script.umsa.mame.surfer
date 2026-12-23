"""Artwork selection, path resolution and machine picture helpers.

Wraps the shared Core resolver and derives the aspect handling of an
artwork row. No Kodi controls are touched.
"""

from umsa_core import display_ratio, get_machine_artwork_path, resolve_artwork_path
from umsa_core.artwork import cabinet_dir, local_media_path, machine_set_name

from .constants import ART_TYPES_BY_MODE

SNAPSHOT_TYPES = ('snap', 'titles', 'covers')

# Types shown in the aspect ratio of the machine; every other type keeps its file proportions.
ASPECT_TYPES = ('snap', 'titles')


def art_types_for_mode(mode):
    return list(ART_TYPES_BY_MODE.get(mode, []))


def resolve_art_path(art, roots, archive_cache=None):
    """Resolve an artwork path with the shared Core resolver.

    ``art`` carries the ``art_set`` fields (source, root_key,
    relative_path, archive_member). With an ``archive_cache`` members of
    archives Kodi cannot read are extracted into it (file I/O).
    """

    return resolve_artwork_path(art, art, roots, archive_cache)


def local_video_path(art, roots, archive_cache, wait=None):
    """Return a local path of a video row, copied into the media cache if its mode asks for it.

    Blocks while the copy runs; ``''`` when the video cannot be resolved or copied.
    ``wait`` (``umsa_core.abort.Wait``) stops the copy with ``ShutdownRequested``.
    """

    return local_media_path(art, art, roots, archive_cache, wait)


def machine_picture(use_set, ggdb, roots, media_folder):
    """Return the full path of the machine picture of a set.

    The scanned cabinet (own artwork before progettosnaps) wins; without a
    cabinet scan the fixed progettosnaps cabinet path is used, after one a
    machine without a cabinet gets ``''``. Pinballs, slot machines and arcade
    games get the internal pictures.
    """

    machine = machine_set_name(use_set)
    cabinets = ggdb.art_queries.get_machine_cabinets([machine]) if machine else {}
    return get_machine_artwork_path(
        use_set, cabinet_dir(roots), media_folder, cabinets, roots,
        guess_cabinet=not ggdb.art_queries.has_cabinet_scan())


def aspect_for(art):
    """Return width / height an artwork row is shown with.

    ``None`` keeps the proportions of the file: every type outside
    ``ASPECT_TYPES`` and the machines without a known ratio.
    """

    if art['type'] not in ASPECT_TYPES:
        return None
    return display_ratio(art)


def display_for(art):
    """Return width / height of the game screen of a row, ``None`` if unknown.

    Unlike ``aspect_for`` independent of the artwork type of the row.
    """

    return display_ratio(art)


def needs_snapshot_check(art_type):
    return art_type in SNAPSHOT_TYPES


def left_picture_type(art):
    return 'flyers' if art['swl_name'] == 'mame' else 'covers'
