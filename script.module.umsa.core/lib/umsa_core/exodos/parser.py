"""Pure parser for the eXoDOS metadata XML ``xml/all/MS-DOS.xml`` (stream in, data out).

Maps every ``<Game>`` to a software set through the last component of its
``RootFolder`` and renders the metadata text. Every field is read afresh for
each game, so a missing tag never inherits the previous game's value.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field

DAT_FILE = "eXoDOS"

_PLAYLIST_PREFIX = "playlist:"


class ExodosParseError(ValueError):
    """Raised when the eXoDOS metadata XML cannot be parsed."""


@dataclass(frozen=True)
class ExodosGame:
    """One matched eXoDOS game, shaped like :class:`~umsa_core.dat_parser.DatEntry`.

    Attributes:
        set_id: Id of the matched software set.
        short_name: The matched ``sets.name`` (the ``!dos`` folder on disk),
            not the spelling of the XML.
        title: The ``<Title>`` of the game.
        game_id: The ``<ID>`` (GUID) in lower case.
        app_path: The ``<ApplicationPath>`` with ``/`` separators, relative to
            the eXoDOS root.
        zip_name: Basename of ``app_path`` with ``.bat`` replaced by ``.zip``.
        manual_path: The ``<ManualPath>`` with ``/`` separators (``""`` when
            missing).
        music_path: The ``<MusicPath>``, like ``manual_path``.
        video_url: The ``<VideoUrl>``.
        wikipedia_url: The ``<WikipediaURL>``.
        note: The rendered metadata text stored in ``dat.entry``.
    """

    set_id: int
    short_name: str
    title: str
    game_id: str
    app_path: str
    zip_name: str
    manual_path: str
    music_path: str
    video_url: str
    wikipedia_url: str
    note: str

    file = DAT_FILE

    @property
    def entry(self) -> str:
        return self.note

    @property
    def set_ids(self) -> tuple:
        return (self.set_id,)


@dataclass
class ExodosParseReport:
    """Counters and lists of one parse.

    Attributes:
        games: Number of ``<Game>`` elements read.
        unmatched: ``"SHORT - Title"`` of every game without a set.
        ambiguous: Short names that match several sets case-insensitively.
        case_matches: Games matched only case-insensitively.
        alternate_names: Number of ``<AlternateName>`` elements read.
        latest_change: Newest ``DateModified`` (``YYYY-MM-DD``), or ``""``.
    """

    games: int = 0
    unmatched: list = field(default_factory=list)
    ambiguous: list = field(default_factory=list)
    case_matches: int = 0
    alternate_names: int = 0
    latest_change: str = ""


@dataclass(frozen=True)
class ExodosParseResult:
    """The outcome of parsing the eXoDOS metadata XML.

    Attributes:
        games: The matched games, in document order.
        report: Counters and lists for the scan log.
    """

    games: tuple
    report: ExodosParseReport


def _value(fields: Mapping, tag: str) -> str:
    """Return the stripped text of ``tag``, ``""`` when missing."""

    return (fields.get(tag) or "").strip()


def _line(label: str, value: str) -> str:
    """Return ``"<label>: <value>"``, or ``""`` for an empty value."""

    return f"{label}: {value}" if value else ""


def _with_detail(value: str, detail: str) -> str:
    """Return ``value`` with ``detail`` in parentheses; each part only when present."""

    if value and detail:
        return f"{value} ({detail})"
    return value or detail


def _community_rating(fields: Mapping) -> str:
    """Return ``"<x.x> / 5 (<n> votes)"`` or ``""`` without a rating and votes."""

    try:
        rating = float(_value(fields, "CommunityStarRating"))
        votes = int(_value(fields, "CommunityStarRatingTotalVotes"))
    except ValueError:
        return ""
    if rating <= 0 or votes <= 0:
        return ""
    return f"{rating:.1f} / 5 ({votes} votes)"


def _split_series(series: str) -> tuple:
    """Split ``Series`` into ``(series parts, playlist parts)``."""

    plain = []
    playlists = []
    for part in series.split(";"):
        part = part.strip()
        if part.lower().startswith(_PLAYLIST_PREFIX):
            part = part[len(_PLAYLIST_PREFIX):].strip()
            if part:
                playlists.append(part)
        elif part:
            plain.append(part)
    return plain, playlists


def render_note(fields: Mapping, alternate_names=()) -> str:
    """Return the metadata text stored in ``dat.entry``.

    ``fields`` maps the ``<Game>`` child tags to their text, ``alternate_names``
    holds ``(name, region)`` pairs. Lines with an empty value are left out;
    blocks are separated by one empty line and the text ends with one line
    break (``""`` when nothing is left).
    """

    series, playlists = _split_series(_value(fields, "Series"))
    alternates = "; ".join(
        _with_detail(name, region) for name, region in alternate_names if name)
    blocks = (
        (
            _line("Genre", _value(fields, "Genre")),
            _line("Players", _with_detail(_value(fields, "MaxPlayers"),
                                          _value(fields, "PlayMode"))),
            _line("Released", _with_detail(
                _value(fields, "ReleaseDate")[:10],
                _value(fields, "ReleaseType"))),
        ),
        (
            _line("Developer", _value(fields, "Developer")),
            _line("Publisher", _value(fields, "Publisher")),
        ),
        (_value(fields, "Notes"),),
        (
            _line("Source", _value(fields, "Source")),
            _line("Rating", _value(fields, "Rating")),
            _line("Community rating", _community_rating(fields)),
            _line("Series", "; ".join(series)),
            _line("Playlists", "; ".join(playlists)),
            _line("Region", _value(fields, "Region")),
            _line("Alternate titles", alternates),
            _line("Wikipedia", _value(fields, "WikipediaURL")),
        ),
    )
    texts = []
    for block in blocks:
        text = "\n".join(line for line in block if line)
        if text:
            texts.append(text)
    return "\n\n".join(texts) + "\n" if texts else ""


def _short_name(root_folder: str) -> str:
    """Return the final path component of a RootFolder value (either separator)."""

    return root_folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _lower_names(set_names: Mapping) -> dict:
    """Return ``{lower-case name: (name, set id)}`` for the case-insensitive match.

    A lower-case name shared by sets with different ids maps to ``None``.
    """

    lowered: dict = {}
    for name, set_id in set_names.items():
        key = name.lower()
        if key not in lowered:
            lowered[key] = (name, set_id)
        elif lowered[key] is not None and lowered[key][1] != set_id:
            lowered[key] = None
    return lowered


def _path(text: str) -> str:
    """Return a path from the XML with ``/`` separators."""

    return text.replace("\\", "/")


class _Parser:
    """State of one parse: the set lookups, the games and the report."""

    def __init__(self, set_names: Mapping) -> None:
        self._set_names = set_names
        self._lowered = _lower_names(set_names)
        self._used: set = set()
        self._games: list = []
        self._pending: list = []
        self._alternates: dict = {}
        self.report = ExodosParseReport()

    def add_alternate_name(self, fields: Mapping) -> None:
        """Remember an ``<AlternateName>`` by the lower-case ``GameID``."""

        self.report.alternate_names += 1
        game_id = _value(fields, "GameID").lower()
        self._alternates.setdefault(game_id, []).append(
            (_value(fields, "Name"), _value(fields, "Region")))

    def add_game(self, fields: Mapping) -> None:
        """Match one ``<Game>``; matched games wait for their alternate names."""

        report = self.report
        report.games += 1
        title = _value(fields, "Title")
        short = _short_name(_value(fields, "RootFolder"))
        modified = _value(fields, "DateModified")[:10]
        if modified > report.latest_change:
            report.latest_change = modified

        set_id, set_name = self._match(short)
        if set_id is None or set_id in self._used:
            label = f"{short or '(no RootFolder)'} - {title}"
            report.unmatched.append(label)
            return
        self._used.add(set_id)
        self._pending.append((set_id, set_name, fields))

    def _match(self, short: str) -> tuple:
        """Return ``(set id, set name)`` of a short name, ``(None, "")`` when unmatched."""

        if not short:
            return None, ""
        if short in self._set_names:
            return self._set_names[short], short
        entry = self._lowered.get(short.lower(), ())
        if entry is None:
            if short not in self.report.ambiguous:
                self.report.ambiguous.append(short)
            return None, ""
        if not entry:
            return None, ""
        self.report.case_matches += 1
        return entry[1], entry[0]

    def finish(self) -> ExodosParseResult:
        """Render the notes (all alternate names are known now) and return the result."""

        games = []
        for set_id, set_name, fields in self._pending:
            game_id = _value(fields, "ID").lower()
            app_path = _path(_value(fields, "ApplicationPath"))
            basename = app_path.rsplit("/", 1)[-1]
            if basename.lower().endswith(".bat"):
                basename = basename[:-4] + ".zip"
            games.append(ExodosGame(
                set_id=set_id,
                short_name=set_name,
                title=_value(fields, "Title"),
                game_id=game_id,
                app_path=app_path,
                zip_name=basename,
                manual_path=_path(_value(fields, "ManualPath")),
                music_path=_path(_value(fields, "MusicPath")),
                video_url=_value(fields, "VideoUrl"),
                wikipedia_url=_value(fields, "WikipediaURL"),
                note=render_note(fields, self._alternates.get(game_id, ())),
            ))
        return ExodosParseResult(tuple(games), self.report)


def _children(element: ET.Element) -> dict:
    """Return ``{tag: text}`` of the direct children of ``element``."""

    return {child.tag: child.text or "" for child in element}


def parse_exodos_metadata(stream, set_names: Mapping) -> ExodosParseResult:
    """Parse the eXoDOS ``MS-DOS.xml`` from a binary ``stream``.

    ``set_names`` maps ``sets.name`` to the set id. An exact match of the short
    name wins; otherwise one case-insensitive hit counts, a name shared by
    several sets stays unmatched. The document is read incrementally, so the
    whole file is never held as one tree.

    Raises:
        ExodosParseError: On malformed XML, so a failed parse never looks like
            an empty result that would wipe existing data.
    """

    parser = _Parser(set_names)
    root: ET.Element | None = None
    depth = 0
    try:
        for event, element in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                if root is None:
                    root = element
                depth += 1
                continue
            depth -= 1
            if depth != 1:
                continue
            if element.tag == "Game":
                parser.add_game(_children(element))
            elif element.tag == "AlternateName":
                parser.add_alternate_name(_children(element))
            if root is not None:
                root.clear()
    except ET.ParseError as exc:
        raise ExodosParseError(str(exc)) from exc
    return parser.finish()
