"""SPC sets as tune collections: unpacking an RSN, one member, or a track straight from the RSN.

A set is one ``<set>.rsn`` archive of ``.spc`` files. Its tracks are made local
in a cache folder (through an injected :class:`RarReader`, Kodi's ``vfs.rar``,
else an archive program), so Kodi's GME decoder and the command line player
play the same files. :class:`RsnTrack` names a member inside the RSN for the
snesapu decoder and copies nothing.
"""

from __future__ import annotations

import os
import random
import threading
from dataclasses import dataclass
from typing import Protocol

from umsa_core.abort import ShutdownRequested, Wait
from umsa_core.logging import log
from umsa_core.music.db import random_spc_batch
from umsa_core.music.rsn_archive import (
    archiver_candidates,
    empty_folder,
    extract_rsn,
    extract_rsn_member,
    list_rsn,
    rsn_path,
)
from umsa_core.music.vgm_favorites import load_spc_favorites
from umsa_core.spc_tunes import SpcTag, format_spc_title, parse_id666, read_id666, spc_members
from umsa_core.vgm_header import SHORT_VGM_SECONDS

# random members tried when the chosen ones are jingles
SPC_MEMBER_TRIES = 4
LISTING_MEMO_MAX = 64
# member lists of archives, per run; key (path, size, mtime_ns) of the archive
_listing_memo: dict = {}
# Listing and ``os.stat`` stay outside it: two threads may list one archive at once.
_listing_lock = threading.Lock()


@dataclass(frozen=True)
class SpcSet:
    """The unpacked tracks of one SPC set with their ID666 tags.

    Implements :class:`umsa_core.music.session.TuneCollection`.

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

        return f"Track {tune}"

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

    Implements :class:`umsa_core.music.session.TuneCollection` with one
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

        return f"Track {self.number}"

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


class RarReader(Protocol):
    """Access to the members of an RSN (RAR) archive without unpacking it, e.g. Kodi's ``vfs.rar``.

    ``None`` instead of a reader means there is none (the command line);
    then only the archive programs of ``umsa_core.music.rsn_archive`` unpack. A
    method may raise; the caller treats that like a failure and falls back
    to the archive program.
    """

    def available(self) -> bool:
        """Return whether the reader can be used now."""

    def list_members(self, archive: str) -> list[str] | None:
        """Return the ``.spc`` names of the archive root in the reader's own order.

        ``None`` for sub-folders in the archive, no ``.spc`` member or a
        listing that failed. The order is the one snesapu counts in.
        """

    def copy_all(self, archive: str, target: str, wait: Wait | None) -> bool:
        """Copy every ``.spc`` (sub-folders included) below ``target``; return whether any arrived.

        Raises:
            ShutdownRequested: ``wait(0)`` reports a stop request.
        """

    def copy_member(self, archive: str, member: str, target: str, wait: Wait | None) -> bool:
        """Copy the one ``member`` to ``target/member``; return whether a non-empty file arrived.

        Raises:
            ShutdownRequested: ``wait(0)`` reports a stop request.
        """

    def read_member_head(self, archive: str, member: str, size: int) -> bytes | None:
        """Return the first ``size`` bytes of ``member``, ``None`` when it cannot be read."""


def _reader_on(reader):
    """Return ``reader`` when it is there and available, else ``None``."""

    return reader if reader is not None and reader.available() else None


def _unpack(archive, target, settings, wait, reader):
    """Fill ``target`` with the ``.spc`` files of ``archive``: the reader first, then a program.

    Raises:
        LookupError: Neither way unpacked a track.
        ShutdownRequested: The host stops while copying.
    """

    if _reader_on(reader) is not None:
        try:
            if reader.copy_all(archive, target, wait):
                return
        except ShutdownRequested:
            raise
        except Exception as error:  # noqa: BLE001 - any vfs.rar failure falls back to the archive program
            log(f"UMSA music: vfs.rar failed for {archive!r}: {error}", level='warning')
        log(f"UMSA music: vfs.rar gave no tracks of {archive!r}", level='debug')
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
        log(f"UMSA music: SPC tag of {member!r} unreadable: {error}", level='warning')
        stem = os.path.splitext(os.path.basename(member))[0]
        return SpcTag(stem, '', '', '', 0, 0.0)


def prepare_spc_set(set_info, settings, cache, wait, reader=None):
    """Make the tracks of an SPC set local and read their tags.

    ``set_info`` has ``id``, ``name`` and ``gamename``; ``settings`` gives
    ``spcsets_dir`` and ``archiver_exe``. The archive is unpacked once into a
    folder of ``cache`` (``ArchiveCache``) and the folder is reused: through
    ``reader`` (:class:`RarReader`) first, then an archive program. Runs in a
    worker thread; ``wait(milliseconds) -> bool`` is the abort-aware wait.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file in ``spcsets_dir``.
        LookupError: No way to unpack the archive worked, or it holds no track.
        OSError: The cache folder cannot be used.
        ShutdownRequested: The host stops while unpacking.
    """

    archive = rsn_path(settings.spcsets_dir, set_info['name'])
    if archive is None:
        raise FileNotFoundError(f"{set_info['name']}.rsn")
    folder = cache.extract_tree(
        archive, lambda part: _unpack(archive, part, settings, wait, reader))
    members = _members_below(folder)
    if not members:
        raise LookupError(f"no track in {archive!r}")
    return SpcSet(
        set_id=set_info['id'], set_name=set_info['name'], gamename=set_info['gamename'],
        folder=folder, members=tuple(members),
        tags=tuple(_read_tag(folder, member) for member in members))


def _rsn_listing(archive, reader):
    """Return the ``.spc`` names of ``archive`` in the reader's listing order, ``None`` when it cannot.

    snesapu counts the tracks in this order, so a track number is the index
    here plus one. ``None`` means no reader, a failed listing, sub-folders
    or no ``.spc`` member.
    """

    if _reader_on(reader) is None:
        return None
    try:
        listing = reader.list_members(archive)
    except Exception as error:  # noqa: BLE001 - any vfs.rar failure means no listing
        log(f"UMSA music: vfs.rar could not list {archive!r}: {error}", level='debug')
        return None
    return tuple(listing) if listing else None


def list_rsn_members(archive, reader):
    """Return the ``.spc`` members of ``archive`` through ``reader`` in natural order, ``None`` when it cannot.

    Reads only the archive headers. ``None`` means no reader, a listing
    that failed, sub-folders in the archive or no ``.spc`` member.
    """

    listing = _rsn_listing(archive, reader)
    if listing is None:
        return None
    return tuple(spc_members(listing)) or None


def _read_member_tag(archive, member, reader):
    """Return the ID666 tag of a member read through ``reader``; unreadable gives an empty tag with its stem."""

    stem = os.path.splitext(os.path.basename(member))[0]
    try:
        data = reader.read_member_head(archive, member, 0x100)
        if data is None:
            raise OSError("no data")
        return parse_id666(bytes(data), fallback_title=stem)
    except Exception as error:  # noqa: BLE001 - any vfs.rar failure leaves the track without a tag
        log(f"UMSA music: SPC tag of {member!r} in {archive!r} unreadable: {error}",
            level='warning')
        return SpcTag(stem, '', '', '', 0, 0.0)


def _rsn_track(row, archive, listing, member, skip_short, reader):
    """Return the :class:`RsnTrack` of ``member``, ``None`` for a jingle when ``skip_short``.

    Raises:
        LookupError: ``member`` is not in ``listing``; no number outside the
            listing may reach the decoder, which has no bounds check.
    """

    if member not in listing:
        raise LookupError(f"{member!r} is not in {archive!r}")
    number = listing.index(member) + 1
    track = RsnTrack(
        set_id=row['id'], set_name=row['name'], gamename=row['gamename'],
        archive=archive, member=member, number=number, count=len(listing),
        tag=_read_member_tag(archive, member, reader))
    if skip_short and 0 < track.length_of(1) < SHORT_VGM_SECONDS:
        return None
    return track


def _random_rsn_track(row, archive, listing, skip_short, rng, reader):
    """Return an :class:`RsnTrack` of a random member of ``listing``.

    Tries up to ``SPC_MEMBER_TRIES`` members; with ``skip_short`` a jingle
    makes it try another one.

    Raises:
        _OnlyJingles: Every tried member is a jingle.
    """

    for member in rng.sample(list(listing), min(SPC_MEMBER_TRIES, len(listing))):
        track = _rsn_track(row, archive, listing, member, skip_short, reader)
        if track is not None:
            return track
        log(f"UMSA music: SPC {row['name']} {member!r} is a jingle, trying another",
            level='debug')
    raise _OnlyJingles(f"only jingles tried in {row['name']}")


def _list_members(archive, settings, wait, reader):
    """Return the ``.spc`` members of ``archive``: the reader first, then an archive program.

    A found list is remembered for the run, keyed by path, size and
    modification time of the archive. The memo is shared by the prefetch and
    the advance thread; its lock is never held while listing.
    """

    try:
        stat = os.stat(archive)
    except OSError:
        return None
    key = (os.path.abspath(archive), stat.st_size, stat.st_mtime_ns)
    with _listing_lock:
        members = _listing_memo.get(key)
    if members is not None:
        return members
    members = list_rsn_members(archive, reader)
    if members is None:
        candidates = archiver_candidates(settings.archiver_exe)
        members = list_rsn(archive, candidates, wait=wait) if candidates else None
    if members is not None:
        with _listing_lock:
            if key not in _listing_memo and len(_listing_memo) >= LISTING_MEMO_MAX:
                _listing_memo.pop(next(iter(_listing_memo)))
            _listing_memo[key] = members
    return members


def _unpack_member(archive, member, target, settings, wait, reader):
    """Fill ``target`` with the one ``member``: the reader first, then an archive program.

    Raises:
        LookupError: Neither way unpacked the member.
        ShutdownRequested: The host stops while copying.
    """

    if _reader_on(reader) is not None:
        try:
            if reader.copy_member(archive, member, target, wait):
                return
        except ShutdownRequested:
            raise
        except Exception as error:  # noqa: BLE001 - any vfs.rar failure falls back to the archive program
            log(f"UMSA music: vfs.rar failed for {member!r} of {archive!r}: {error}",
                level='warning')
        empty_folder(target)
    candidates = archiver_candidates(settings.archiver_exe)
    if candidates and extract_rsn_member(archive, member, target, candidates, wait=wait):
        return
    raise LookupError(f"no way to unpack {member!r} of {archive!r}")


def prepare_spc_member(set_info, member, settings, cache, wait, reader=None):
    """Make one member of an SPC set local and read its tag.

    Like :func:`prepare_spc_set`, but only ``member`` is copied or unpacked
    into its own cache folder; the result holds that one track.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file in ``spcsets_dir``.
        LookupError: No way to unpack the member worked.
        OSError: The cache folder cannot be used.
        ShutdownRequested: The host stops while unpacking.
    """

    archive = rsn_path(settings.spcsets_dir, set_info['name'])
    if archive is None:
        raise FileNotFoundError(f"{set_info['name']}.rsn")
    folder = cache.extract_tree(
        archive, lambda part: _unpack_member(archive, member, part, settings, wait, reader),
        part_name=member)
    members = _members_below(folder)
    if not members:
        raise LookupError(f"no track {member!r} in {archive!r}")
    return SpcSet(
        set_id=set_info['id'], set_name=set_info['name'], gamename=set_info['gamename'],
        folder=folder, members=tuple(members[:1]), tags=(_read_tag(folder, members[0]),))


class _OnlyJingles(LookupError):
    """Every tried member of a set is a jingle."""


def _random_member(row, members, settings, cache, wait, skip_short, rng, reader):
    """Return a one-member set of a random member of ``members``.

    Tries up to ``SPC_MEMBER_TRIES`` members; with ``skip_short`` a jingle
    makes it try another one.

    Raises:
        _OnlyJingles: Every tried member is a jingle.
    """

    for member in rng.sample(list(members), min(SPC_MEMBER_TRIES, len(members))):
        spc = prepare_spc_member(row, member, settings, cache, wait, reader)
        if not (skip_short and 0 < spc.length_of(1) < SHORT_VGM_SECONDS):
            return spc
        log(f"UMSA music: SPC {row['name']} {member!r} is a jingle, trying another",
            level='debug')
    raise _OnlyJingles(f"only jingles tried in {row['name']}")


def _load_direct_rsn(row, settings, skip_short, rng, reader):
    """Return the :class:`RsnTrack` of ``row``, ``None`` when the archive has no usable listing.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file.
        LookupError: A favourite member is not in the listing, or only jingles.
    """

    archive = rsn_path(settings.spcsets_dir, row['name'])
    if archive is None:
        raise FileNotFoundError(f"{row['name']}.rsn")
    listing = _rsn_listing(archive, reader)
    if listing is None:
        return None
    member = row.get('member')
    if member:
        return _rsn_track(row, archive, listing, member, False, reader)
    return _random_rsn_track(row, archive, listing, skip_short, rng, reader)


def load_random_spc(row, settings, cache, wait, rng=random, skip_short=False,
                    direct_rsn=False, reader=None):
    """Return the :class:`SpcSet` or :class:`RsnTrack` of a row of ``random_spc_batch`` or a favourite.

    With ``direct_rsn`` (the caller found the snesapu decoder and no command
    line player) and a listing of the archive through ``reader`` the result
    is an :class:`RsnTrack` and nothing is copied; a favourite member that
    the listing lacks raises ``LookupError``. Otherwise a favourite row
    (``row['member']``) makes only that member local. For a set the archive
    is listed (``reader``, else an archive program) and only a random member
    is made local; ``skip_short`` tries another member when one is a jingle.
    When nothing can list the archive or unpack a single member, the whole
    set is unpacked for this title. Runs in a picking thread; may take
    seconds.

    Raises:
        FileNotFoundError: The set has no ``.rsn`` file.
        LookupError: The archive cannot be unpacked, holds no track or only jingles.
        OSError: The cache folder cannot be used.
        ShutdownRequested: The host stops while unpacking.
    """

    if direct_rsn:
        track = _load_direct_rsn(row, settings, skip_short, rng, reader)
        if track is not None:
            return track
    member = row.get('member')
    try:
        if member:
            return prepare_spc_member(row, member, settings, cache, wait, reader)
        archive = rsn_path(settings.spcsets_dir, row['name'])
        if archive is None:
            raise FileNotFoundError(f"{row['name']}.rsn")
        members = _list_members(archive, settings, wait, reader)
        if members:
            return _random_member(row, members, settings, cache, wait, skip_short, rng, reader)
    except _OnlyJingles:
        raise
    except LookupError as error:
        log(f"UMSA music: single SPC member failed, unpacking the set: {error}", level='debug')
    return prepare_spc_set(row, settings, cache, wait, reader)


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
