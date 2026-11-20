"""Artwork selection, path resolution and machine picture helpers.

Wraps the shared Core resolver and derives the aspect handling of an
artwork row. No Kodi controls are touched.
"""

from os import path

from umsa_core import check_image_aspect, get_machine_artwork_path, resolve_artwork_path
from umsa_core.artwork import machine_set_name

from .constants import ART_TYPES_BY_MODE

SNAPSHOT_TYPES = ('snap', 'titles', 'covers')

# Types whose aspect ratio is detected; every other type is ``NotScaled``.
ASPECT_TYPES = ('snap', 'titles')


def art_types_for_mode(mode):
    return list(ART_TYPES_BY_MODE.get(mode, []))


def source_roots(paths, umsa):
    """Return the source roots used by the Core artwork resolver.

    ``paths`` is the (own_artwork, progettosnaps) pair of the shared
    settings, ``umsa`` the runtime holding the non-MAME roots.
    """

    if hasattr(umsa, "nonmame"):
        exodos = umsa.nonmame.get("exodos")
        gb64 = umsa.nonmame.get("gb64")
    else:
        exodos = ""
        gb64 = ""
    return {
        "progettosnaps": paths[1] if len(paths) > 1 else paths[0],
        "own_artwork": paths[0] if len(paths) > 0 else "",
        "exodos": exodos,
        "gb64": gb64,
    }


def resolve_art_path(art, roots):
    """Resolve an artwork path with the shared Core resolver.

    ``art`` carries the ``art_set`` fields (source, root_key,
    relative_path, archive_member).
    """

    return resolve_artwork_path(art, art, roots)


def machine_picture(use_set, ggdb, roots, media_folder):
    """Return the full path of the machine picture of a set.

    The scanned cabinet (own artwork before progettosnaps) wins; without an
    artwork scan the fixed progettosnaps cabinet path is used. Pinballs,
    reels and arcade games get the internal pictures.
    """

    machine = machine_set_name(use_set)
    cabinets = ggdb.art_queries.get_machine_cabinets([machine]) if machine else {}
    cab_path = path.join(roots.get('progettosnaps', ''), 'cabinets/cabinets')
    return get_machine_artwork_path(use_set, cab_path, media_folder, cabinets, roots)


def aspect_for(art):
    """Return the aspect handling of an artwork row.

    Types outside ``ASPECT_TYPES`` are ``NotScaled``, the rest comes from
    the shared Core detection.
    """

    if art['type'] not in ASPECT_TYPES:
        return 'NotScaled'
    return check_image_aspect(art)


def display_for(art):
    """Return the display orientation of the game screen of a row.

    Unlike ``aspect_for`` independent of the artwork type of the row.
    """

    return check_image_aspect(art)


def needs_snapshot_check(art_type):
    return art_type in SNAPSHOT_TYPES


def left_picture_type(art):
    return 'flyers' if art['swl_name'] == 'mame' else 'covers'
