"""What the user did with the games: favourites and play times. Without Qt."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from umsa_core.library import open_profile

from .folder_tree import SetFolder

# SQLite: no limit
_ALL = -1


@dataclass(frozen=True)
class PlayTime:
    """How often and how long something was played.

    Attributes:
        last: Date and time (``%Y-%m-%d %H:%M``), ``''`` for never.
    """

    count: int = 0
    seconds: int = 0
    last: str = ''


NEVER = PlayTime()


@dataclass(frozen=True)
class Personal:
    """Favourites and play times of the sets and of their software.

    Attributes:
        favourites: Software id by favourite set id.
        played: Software id by set id, the set played last first.
    """

    favourites: dict[int, int] = field(default_factory=dict)
    played: dict[int, int] = field(default_factory=dict)
    set_times: dict[int, PlayTime] = field(default_factory=dict)
    software_times: dict[int, PlayTime] = field(default_factory=dict)

    @cached_property
    def favourite_software(self) -> frozenset[int]:
        """The software that has a favourite set."""
        return frozenset(self.favourites.values())

    def folders(self) -> tuple[SetFolder, SetFolder]:
        """Return the folders of the favourites and of the played games."""

        return (SetFolder('Favourites', self.favourites), SetFolder('Played', self.played, ordered=True))


def read_personal(profile) -> Personal:
    """Read favourites and play times; sets that umsa.db no longer has are left out."""

    favourites = profile.status.get_favorite_set_ids()
    rows = profile.status.get_played_sets('last_played', _ALL)
    infos = profile.games.get_set_infos_by_ids({*favourites, *(row['id'] for row in rows)})
    set_times: dict = {}
    software_times: dict = {}
    for row in rows:
        if row['id'] not in infos:
            continue
        time = PlayTime(row['play_count'] or 0, row['time_played'] or 0, row['last_played'] or '')
        set_times[row['id']] = time
        software_id = infos[row['id']]['software_id']
        before = software_times.get(software_id, NEVER)
        software_times[software_id] = PlayTime(
            before.count + time.count, before.seconds + time.seconds, max(before.last, time.last))

    def software_by_set(set_ids) -> dict:
        return {set_id: infos[set_id]['software_id'] for set_id in set_ids if set_id in infos}

    return Personal(software_by_set(favourites), software_by_set(set_times), set_times, software_times)


def toggle_favourite(paths, set_id: int) -> Personal:
    """Make a set the favourite of its game, or take that away, and read everything again.

    Raises:
        sqlite3.Error: ``status.db`` cannot be written, for example while it is locked.
    """

    with open_profile(paths, write_status=True) as profile:
        if profile.status.get_favorites_among([set_id]):
            profile.status.delete_favorite(set_id)
        else:
            profile.software.save_favorite(set_id)
        return read_personal(profile)
