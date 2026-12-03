"""SPC side of the music playback: the set of tracks, the unpacking and the track list.

A set is one ``<set>.rsn`` archive of ``.spc`` files. Its tracks are made
local in a cache folder (through Kodi's ``vfs.rar``, else an archive program),
so Kodi's GME decoder and the command line player play the same files. The
track list unpacks the whole set; a random title lists the archive and
copies only the chosen member. With the snesapu decoder a random title is not
copied at all: :class:`RsnTrack` names the member inside the RSN. :class:`SpcSet`
and :class:`RsnTrack` are the tune collections the generic session of
``music_session`` plays.
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass
from urllib.parse import quote

import xbmcvfs
from umsa_core import ShutdownRequested, log
from umsa_core.background_call import CallCancelled
from umsa_core.game_repository import random_spc_batch
from umsa_core.rsn_archive import (
    archiver_candidates,
    empty_folder,
    extract_rsn,
    extract_rsn_member,
    list_rsn,
    rsn_path,
)
from umsa_core.spc_tunes import SpcTag, format_spc_title, parse_id666, read_id666, spc_members
from umsa_core.vgm_favorites import load_spc_favorites
from umsa_core.vgm_header import SHORT_VGM_SECONDS

from . import error_notify, optional_plugins, progress_call, screensaver_vgm
from . import gamelist as gamelist_workflows
from . import strings as S
from .constants import ENTRY_SPC_TRACK, KIND_SPC_TRACKS
from .sid_playback import format_minutes
from .strings import tr

# random members tried when the chosen ones are jingles
SPC_MEMBER_TRIES = 4
LISTING_MEMO_MAX = 64
# member lists of archives, per frontend run; key (path, size, mtime_ns) of the archive
_listing_memo: dict = {}


@dataclass
class SpcPlaybackCtx:
    """Services, settings and lists the SPC workflows use.

    Attributes:
        software: State block with the SPC sets of the shown software.
        gamelist: Context of the game list the tracks are shown in.
        music: Context of the music info (``screensaver_vgm``).
    """

    services: object = None
    settings: object = None
    software: object = None
    gamelist: object = None
    music: object = None


@dataclass(frozen=True)
class SpcSet:
    """The unpacked tracks of one SPC set with their ID666 tags.

    Implements the tune collection protocol of ``music_session``.

    Attributes:
        folder: Local folder the tracks were unpacked into.
        members: Track files relative to ``folder``, in play order.
        tags: ID666 tag of every member.
    """

    set_id: int
    set_name: str
    gamename: str
    folder: str
    members: tuple
    tags: tuple

    kind = 'spc'

    @property
    def songs(self):
        """Return the number of tracks."""

        return len(self.members)

    @property
    def artist(self):
        """Return the first artist of the tags, empty when none has one."""

        return next((tag.artist for tag in self.tags if tag.artist), '')

    @property
    def log_name(self):
        """Return the set name used in log lines."""

        return self.set_name

    def length_of(self, tune):
        """Return the length of the 1-based ``tune`` before its fade in seconds, ``0`` when unknown."""

        return self.tags[tune - 1].seconds if 0 < tune <= len(self.tags) else 0

    def title_of(self, tune):
        """Return the music info title of the 1-based ``tune``."""

        return format_spc_title(self.tags[tune - 1], tune, self.songs, self.gamename)

    def label_of(self, tune):
        """Return the playlist label of the 1-based ``tune``."""

        return tr(S.SPC_TRACK, tune)

    def process_file(self, tune):
        """Return the local file of the 1-based ``tune``."""

        return os.path.join(self.folder, self.members[tune - 1])

    def kodi_url(self, tune):
        """Return what Kodi's player opens for the 1-based ``tune``: the local file."""

        return self.process_file(tune)

    def tune_of_url(self, url):
        """Return the tune of a playing ``url``, ``None`` for a file of another set.

        A decoder with track support may report ``<file>/<stem>-1.spc_adecstrm``;
        that counts as the file.
        """

        for tune in range(1, self.songs + 1):
            path = self.process_file(tune)
            if url == path or url.startswith(path + '/'):
                return tune
        return None


@dataclass(frozen=True)
class RsnTrack:
    """One track of an RSN that Kodi's snesapu decoder plays straight from the archive.

    Implements the tune collection protocol of ``music_session`` with one
    tune. Nothing is copied; the command line player cannot play it.

    Attributes:
        archive: Path of the ``.rsn`` file.
        member: Name of the ``.spc`` member in the archive.
        number: 1-based position of the member in the ``vfs.rar`` listing, the
            index snesapu reads from the URL.
        count: Number of ``.spc`` members in that listing.
        tag: ID666 tag of the member.
    """

    set_id: int
    set_name: str
    gamename: str
    archive: str
    member: str
    number: int
    count: int
    tag: SpcTag

    kind = 'spc'
    songs = 1

    @property
    def members(self):
        """Return the one member, so favourites treat it like a set of one track."""

        return (self.member,)

    @property
    def artist(self):
        """Return the artist of the tag."""

        return self.tag.artist

    @property
    def log_name(self):
        """Return the set name used in log lines."""

        return self.set_name

    def length_of(self, tune):
        """Return the length of the tune before its fade in seconds, ``0`` when unknown."""

        return self.tag.seconds if tune == 1 else 0

    def title_of(self, tune):
        """Return the music info title of the tune."""

        return format_spc_title(self.tag, self.number, self.count, self.gamename)

    def label_of(self, tune):
        """Return the playlist label of the tune."""

        return tr(S.SPC_TRACK, self.number)

    def process_file(self, tune):
        """Refuse to name a file: the command line player needs files and never gets this track.

        Raises:
            NotImplementedError: Always.
        """

        raise NotImplementedError("an RSN track has no local file")

    def kodi_url(self, tune):
        """Return the URL snesapu plays: ``<archive>/<stem>-<number>.spc_adecstrm``.

        Only the ``-<number>`` suffix and the ending count for the decoder; the
        number is the position in the listing of the same archive.
        """

        stem = os.path.splitext(os.path.basename(self.member))[0]
        return os.path.join(self.archive, f"{stem}-{self.number}.spc_adecstrm")

    def tune_of_url(self, url):
        """Return ``1`` for the URL of this track, ``None`` for any other."""

        return 1 if url == self.kodi_url(1) else None


def _vfs_url(archive):
    """Return the ``rar://`` URL of the root of ``archive`` (Kodi encodes the archive path)."""

    return f"rar://{quote(archive, safe='')}/"


def _copy_through_vfs(archive, target, wait):
    """Copy the ``.spc`` files of ``archive`` into ``target`` with Kodi's VFS.

    Folders inside the archive are recreated below ``target``. A copy that
    fails or gives an empty file is dropped.

    Returns:
        The number of files that arrived.

    Raises:
        ShutdownRequested: ``wait(0)`` reports that Kodi shuts down.
    """

    copied = 0
    pending = [('', _vfs_url(archive))]
    while pending:
        relative, url = pending.pop()
        folders, files = xbmcvfs.listdir(url)
        pending.extend((os.path.join(relative, name), f"{url}{name}/") for name in folders)
        for name in spc_members(files):
            if wait is not None and wait(0):
                raise ShutdownRequested()
            destination = os.path.join(target, relative, name)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if xbmcvfs.copy(f"{url}{name}", destination) and os.path.getsize(destination) > 0:
                copied += 1
            else:
                log(f"UMSA gui: vfs.rar could not copy {url}{name}", level='debug')
                if os.path.exists(destination):
                    os.remove(destination)
    return copied


def _unpack(archive, target, settings, wait):
    """Fill ``target`` with the ``.spc`` files of ``archive``: ``vfs.rar`` first, then a program.

    Raises:
        LookupError: Neither way unpacked a track.
        ShutdownRequested: Kodi shuts down while copying.
    """

    if optional_plugins.rar_vfs_available():
        try:
            if _copy_through_vfs(archive, target, wait):
                return
        except ShutdownRequested:
            raise
        except Exception as error:  # noqa: BLE001 - any vfs.rar failure falls back to the archive program
            log(f"UMSA gui: vfs.rar failed for {archive!r}: {error}", level='warning')
        log(f"UMSA gui: vfs.rar gave no tracks of {archive!r}", level='debug')
        empty_folder(target)
    candidates = archiver_candidates(settings.archiver_exe)
    if candidates and extract_rsn(archive, target, candidates, wait=wait):
        return
    raise LookupError(f"no way to unpack {archive!r}")


def _members_below(folder):
    """Return the ``.spc`` files below ``folder`` relative to it, in natural order."""

    names = []
    for root, _folders, files in os.walk(folder):
        names.extend(os.path.relpath(os.path.join(root, name), folder) for name in files)
    return spc_members(names)


def _read_tag(folder, member):
    """Return the ID666 tag of a member; an unreadable file gets an empty tag with its stem."""

    try:
        return read_id666(os.path.join(folder, member))
    except (OSError, ValueError) as error:
        log(f"UMSA gui: SPC tag of {member!r} unreadable: {error}", level='warning')
        stem = os.path.splitext(os.path.basename(member))[0]
        return SpcTag(stem, '', '', '', 0, 0.0)


def prepare_spc_set(set_info, settings, cache, wait):
    """Make the tracks of an SPC set local and read their tags.

    ``set_info`` has ``id``, ``name`` and ``gamename``. The archive is
    unpacked once into a folder of ``cache`` and the folder is reused. Runs in
    a worker thread; ``wait(milliseconds) -> bool`` is the abort-aware wait of
    the window.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file in ``spcsets_dir``.
        LookupError: No way to unpack the archive worked, or it holds no track.
        OSError: The cache folder cannot be used.
        ShutdownRequested: Kodi shuts down while unpacking.
    """

    archive = rsn_path(settings.spcsets_dir, set_info['name'])
    if archive is None:
        raise FileNotFoundError(f"{set_info['name']}.rsn")
    folder = cache.extract_tree(
        archive, lambda part: _unpack(archive, part, settings, wait))
    members = _members_below(folder)
    if not members:
        raise LookupError(f"no track in {archive!r}")
    return SpcSet(
        set_id=set_info['id'], set_name=set_info['name'], gamename=set_info['gamename'],
        folder=folder, members=tuple(members),
        tags=tuple(_read_tag(folder, member) for member in members))


def list_rsn_members(archive):
    """Return the ``.spc`` members of ``archive`` through ``vfs.rar``, ``None`` when it cannot.

    Reads only the archive headers. ``None`` means no ``vfs.rar``, a listing
    that failed, sub-folders in the archive or no ``.spc`` member.
    """

    if not optional_plugins.rar_vfs_available():
        return None
    try:
        folders, files = xbmcvfs.listdir(_vfs_url(archive))
    except Exception as error:  # noqa: BLE001 - any vfs.rar failure means no listing
        log(f"UMSA gui: vfs.rar could not list {archive!r}: {error}", level='debug')
        return None
    if folders:
        return None
    return tuple(spc_members(files)) or None


def _rsn_listing(archive):
    """Return the ``.spc`` names of ``archive`` in ``vfs.rar`` listing order, ``None`` when it cannot.

    snesapu counts the tracks in this order, so a track number is the index
    here plus one. ``None`` means no ``vfs.rar``, a failed listing, sub-folders
    or no ``.spc`` member.
    """

    if not optional_plugins.rar_vfs_available():
        return None
    try:
        folders, files = xbmcvfs.listdir(_vfs_url(archive))
    except Exception as error:  # noqa: BLE001 - any vfs.rar failure means no listing
        log(f"UMSA gui: vfs.rar could not list {archive!r}: {error}", level='debug')
        return None
    if folders:
        return None
    return tuple(name for name in files if name.lower().endswith('.spc')) or None


def _read_member_tag(archive, member):
    """Return the ID666 tag of a member read through ``vfs.rar``; unreadable gives an empty tag with its stem."""

    stem = os.path.splitext(os.path.basename(member))[0]
    handle = None
    try:
        handle = xbmcvfs.File(f"{_vfs_url(archive)}{member}")
        data = bytes(handle.readBytes(0x100))
        return parse_id666(data, fallback_title=stem)
    except Exception as error:  # noqa: BLE001 - any vfs.rar failure leaves the track without a tag
        log(f"UMSA gui: SPC tag of {member!r} in {archive!r} unreadable: {error}", level='warning')
        return SpcTag(stem, '', '', '', 0, 0.0)
    finally:
        if handle is not None:
            handle.close()


def _rsn_track(row, archive, listing, member, skip_short):
    """Return the :class:`RsnTrack` of ``member``, ``None`` for a jingle when ``skip_short``.

    Raises:
        LookupError: ``member`` is not in ``listing``; no number outside the
            listing may reach the decoder, which has no bounds check.
    """

    if member not in listing:
        raise LookupError(f"{member!r} is not in {archive!r}")
    number = listing.index(member) + 1
    if not 1 <= number <= len(listing):
        raise LookupError(f"track {number} outside 1..{len(listing)} of {archive!r}")
    track = RsnTrack(
        set_id=row['id'], set_name=row['name'], gamename=row['gamename'],
        archive=archive, member=member, number=number, count=len(listing),
        tag=_read_member_tag(archive, member))
    if skip_short and 0 < track.length_of(1) < SHORT_VGM_SECONDS:
        return None
    return track


def _random_rsn_track(row, archive, listing, skip_short, rng):
    """Return an :class:`RsnTrack` of a random member of ``listing``.

    Tries up to ``SPC_MEMBER_TRIES`` members; with ``skip_short`` a jingle
    makes it try another one.

    Raises:
        _OnlyJingles: Every tried member is a jingle.
    """

    for member in rng.sample(list(listing), min(SPC_MEMBER_TRIES, len(listing))):
        track = _rsn_track(row, archive, listing, member, skip_short)
        if track is not None:
            return track
        log(f"UMSA gui: SPC {row['name']} {member!r} is a jingle, trying another", level='debug')
    raise _OnlyJingles(f"only jingles tried in {row['name']}")


def _list_members(archive, settings, wait):
    """Return the ``.spc`` members of ``archive``: ``vfs.rar`` first, then an archive program.

    A found list is remembered for the run, keyed by path, size and
    modification time of the archive.
    """

    try:
        stat = os.stat(archive)
    except OSError:
        return None
    key = (os.path.abspath(archive), stat.st_size, stat.st_mtime_ns)
    members = _listing_memo.get(key)
    if members is not None:
        return members
    members = list_rsn_members(archive)
    if members is None:
        candidates = archiver_candidates(settings.archiver_exe)
        members = list_rsn(archive, candidates, wait=wait) if candidates else None
    if members is not None:
        if len(_listing_memo) >= LISTING_MEMO_MAX:
            _listing_memo.pop(next(iter(_listing_memo)))
        _listing_memo[key] = members
    return members


def _copy_member_through_vfs(archive, member, target, wait):
    """Copy the one ``member`` of ``archive`` into ``target`` with Kodi's VFS.

    Returns:
        Whether a non-empty file arrived; an empty or failed copy is removed.

    Raises:
        ShutdownRequested: ``wait(0)`` reports that Kodi shuts down.
    """

    if wait is not None and wait(0):
        raise ShutdownRequested()
    url = f"{_vfs_url(archive)}{member.replace(os.sep, '/')}"
    destination = os.path.join(target, member)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    if xbmcvfs.copy(url, destination) and os.path.getsize(destination) > 0:
        return True
    log(f"UMSA gui: vfs.rar could not copy {url}", level='debug')
    if os.path.exists(destination):
        os.remove(destination)
    return False


def _unpack_member(archive, member, target, settings, wait):
    """Fill ``target`` with the one ``member``: ``vfs.rar`` first, then an archive program.

    Raises:
        LookupError: Neither way unpacked the member.
        ShutdownRequested: Kodi shuts down while copying.
    """

    if optional_plugins.rar_vfs_available():
        try:
            if _copy_member_through_vfs(archive, member, target, wait):
                return
        except ShutdownRequested:
            raise
        except Exception as error:  # noqa: BLE001 - any vfs.rar failure falls back to the archive program
            log(f"UMSA gui: vfs.rar failed for {member!r} of {archive!r}: {error}",
                level='warning')
        empty_folder(target)
    candidates = archiver_candidates(settings.archiver_exe)
    if candidates and extract_rsn_member(archive, member, target, candidates, wait=wait):
        return
    raise LookupError(f"no way to unpack {member!r} of {archive!r}")


def prepare_spc_member(set_info, member, settings, cache, wait):
    """Make one member of an SPC set local and read its tag.

    Like :func:`prepare_spc_set`, but only ``member`` is copied or unpacked
    into its own cache folder; the result holds that one track.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file in ``spcsets_dir``.
        LookupError: No way to unpack the member worked.
        OSError: The cache folder cannot be used.
        ShutdownRequested: Kodi shuts down while unpacking.
    """

    archive = rsn_path(settings.spcsets_dir, set_info['name'])
    if archive is None:
        raise FileNotFoundError(f"{set_info['name']}.rsn")
    folder = cache.extract_tree(
        archive, lambda part: _unpack_member(archive, member, part, settings, wait),
        part_name=member)
    members = _members_below(folder)
    if not members:
        raise LookupError(f"no track {member!r} in {archive!r}")
    return SpcSet(
        set_id=set_info['id'], set_name=set_info['name'], gamename=set_info['gamename'],
        folder=folder, members=tuple(members[:1]), tags=(_read_tag(folder, members[0]),))


class _OnlyJingles(LookupError):
    """Every tried member of a set is a jingle."""


def _random_member(row, members, settings, cache, wait, skip_short, rng):
    """Return a one-member set of a random member of ``members``.

    Tries up to ``SPC_MEMBER_TRIES`` members; with ``skip_short`` a jingle
    makes it try another one.

    Raises:
        _OnlyJingles: Every tried member is a jingle.
    """

    for member in rng.sample(list(members), min(SPC_MEMBER_TRIES, len(members))):
        spc = prepare_spc_member(row, member, settings, cache, wait)
        if not (skip_short and 0 < spc.length_of(1) < SHORT_VGM_SECONDS):
            return spc
        log(f"UMSA gui: SPC {row['name']} {member!r} is a jingle, trying another", level='debug')
    raise _OnlyJingles(f"only jingles tried in {row['name']}")


def _load_direct_rsn(row, settings, skip_short, rng):
    """Return the :class:`RsnTrack` of ``row``, ``None`` when the archive has no usable listing.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file.
        LookupError: A favourite member is not in the listing, or only jingles.
    """

    archive = rsn_path(settings.spcsets_dir, row['name'])
    if archive is None:
        raise FileNotFoundError(f"{row['name']}.rsn")
    listing = _rsn_listing(archive)
    if listing is None:
        return None
    member = row.get('member')
    if member:
        return _rsn_track(row, archive, listing, member, False)
    return _random_rsn_track(row, archive, listing, skip_short, rng)


def load_random_spc(row, settings, cache, wait, rng=random, skip_short=False):
    """Return the :class:`SpcSet` or :class:`RsnTrack` of a row of ``random_spc_batch`` or a favourite.

    With the snesapu decoder and no command line player (``spc_direct_rsn``)
    and a ``vfs.rar`` listing of the archive the result is an :class:`RsnTrack`
    and nothing is copied; a favourite member that the listing lacks raises
    ``LookupError``. Otherwise a favourite row (``row['member']``) makes only
    that member local. For a set the archive is listed (``vfs.rar``, else an
    archive program) and only a random member is made local; ``skip_short``
    tries another member when one is a jingle. When nothing can list the
    archive or unpack a single member, the whole set is unpacked for this
    title. Runs in a picking thread; may take seconds.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file.
        LookupError: The archive cannot be unpacked, holds no track or only jingles.
        OSError: The cache folder cannot be used.
        ShutdownRequested: Kodi shuts down while unpacking.
    """

    if optional_plugins.spc_direct_rsn(settings):
        track = _load_direct_rsn(row, settings, skip_short, rng)
        if track is not None:
            return track
    member = row.get('member')
    try:
        if member:
            return prepare_spc_member(row, member, settings, cache, wait)
        archive = rsn_path(settings.spcsets_dir, row['name'])
        if archive is None:
            raise FileNotFoundError(f"{row['name']}.rsn")
        members = _list_members(archive, settings, wait)
        if members:
            return _random_member(row, members, settings, cache, wait, skip_short, rng)
    except _OnlyJingles:
        raise
    except LookupError as error:
        log(f"UMSA gui: single SPC member failed, unpacking the set: {error}", level='debug')
    return prepare_spc_set(row, settings, cache, wait)


def favorite_spc_candidates(db_path, batch_size):
    """Return ``(row, None)`` for every favourite SPC track whose set is still known.

    A row is the set (``id``, ``name``, ``gamename``) plus the favourite
    ``member`` and an ``art_id`` that tells two favourites of one set apart.
    ``spc_member_tune`` turns the member into the track number.
    """

    favorites = load_spc_favorites(db_path)
    if not favorites:
        return []
    sets = {row['id']: row for row in random_spc_batch(
        db_path, batch_size, {fav['set_id'] for fav in favorites})}
    return [(dict(sets[fav['set_id']], member=fav['member'],
                  art_id=f"{fav['set_id']}:{fav['member']}"), None)
            for fav in favorites if fav['set_id'] in sets]


def sets_with_archive(rows, spcsets_dir):
    """Return the set ``rows`` that have an ``.rsn`` file in ``spcsets_dir``."""

    return [row for row in rows if rsn_path(spcsets_dir, row['name'])]


def spc_member_tune(collection, row):
    """Return the 1-based track of the favourite ``row['member']`` in ``collection``, ``None`` when gone."""

    try:
        return collection.members.index(row['member']) + 1
    except ValueError:
        pass
    # a member unpacked alone lies directly in its folder, whatever its path in the archive
    if collection.songs == 1 and (os.path.basename(collection.members[0])
                                  == os.path.basename(row['member'].replace('\\', '/'))):
        return 1
    return None


def open_spc(ctx, set_name):
    """Unpack the SPC set ``set_name`` behind the progress dialog and show its tracks.

    A failure is reported with one notification; a cancel and a Kodi shutdown
    stay silent.
    """

    set_info = {
        'id': ctx.software.spc_ids.get(set_name), 'name': set_name,
        'gamename': ctx.software.spc_titles.get(set_name) or set_name}
    settings = ctx.settings
    cache = ctx.services.archive_cache
    wait = ctx.services.abort_wait
    try:
        spc = progress_call.call_with_progress(
            ctx.services, S.CHOOSE_MEDIA, S.LOADING,
            lambda: prepare_spc_set(set_info, settings, cache, wait))
    except CallCancelled:
        log('UMSA gui: SPC unpacking cancelled', level='debug')
        return
    except ShutdownRequested:
        log('UMSA gui: SPC unpacking stopped by Kodi shutdown')
        return
    except LookupError as error:
        log(f"UMSA gui: SPC set {set_name} failed: {error}", level='error')
        error_notify.notify_error(
            ctx.services.dialog, S.SPC_FAILED, reason_id=S.REASON_SPC_NO_ARCHIVER, error=error)
        return
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: SPC set {set_name} failed: {error}", level='error')
        error_notify.notify_error(ctx.services.dialog, S.SPC_FAILED, error=error)
        return
    ctx.gamelist.listing.spc_set = spc
    show_spc_tracks(ctx)


def _track_label(spc, number, favorite):
    """Return the list label of a track: number, title, length, favourites in red."""

    tag = spc.tags[number - 1]
    label = f"{number}. {tag.title or tr(S.SPC_TRACK, number)}"
    length = spc.length_of(number)
    if length:
        label = tr(S.VGM_TRACK_LENGTH, label, format_minutes(length))
    return f"[COLOR red]{label}[/COLOR]" if favorite else label


def show_spc_tracks(ctx, pos=0):
    """Show the tracks of the remembered SPC set in the game list.

    Raises:
        sqlite3.Error: status.db could not be read.
    """

    spc = ctx.gamelist.listing.spc_set
    favorites = ctx.services.ggdb.status.get_spc_favorite_members(spc.set_id)
    rows = [{'id': f"{ENTRY_SPC_TRACK}::{number}",
             'name': _track_label(spc, number, member in favorites),
             'year': '', 'maker': ''}
            for number, member in enumerate(spc.members, start=1)]
    gamelist_workflows.popup_gamelist(
        ctx.gamelist, rows, tr(S.LIST_SPC_TRACKS, spc.gamename),
        pos=pos, kind=KIND_SPC_TRACKS)


def play_spc_track(ctx, number):
    """Play the 1-based track ``number`` of the remembered SPC set.

    A VGM that plays or a random music playback refuses the start silently.
    A failure is reported with one notification.
    """

    emulation = ctx.services.emulation
    music = ctx.services.random_music
    if ((emulation is not None and emulation.playvgm)
            or (music is not None and music.active)):
        log("UMSA gui: SPC start refused, music plays", level='debug')
        return
    spc = ctx.gamelist.listing.spc_set
    try:
        ctx.services.music_session.start(
            spc, number, ctx.settings.vgm_max_duration,
            on_info=lambda text: screensaver_vgm.show_vgm_info(ctx.music, text),
            on_end=lambda: screensaver_vgm.hide_vgm_info(ctx.music), single=True)
    except Exception as error:  # noqa: BLE001 - reported to the user
        log(f"UMSA gui: SPC {spc.set_name} track {number} failed: {error}", level='error')
        error_notify.notify_error(ctx.services.dialog, S.SPC_FAILED, error=error)


def toggle_spc_track_favorite(ctx, number):
    """Add the 1-based track ``number`` of the shown SPC set to the favourites, or remove it.

    The list is shown again at the same position with the new colour.

    Raises:
        sqlite3.Error: status.db could not be written.
    """

    spc = ctx.gamelist.listing.spc_set
    ctx.services.ggdb.status.toggle_spc_favorite(spc.set_id, spc.members[number - 1])
    show_spc_tracks(ctx, pos=number - 1)
