"""Pure parser for the GameBase64 ``VERSION.NFO`` of one archive.

Takes the bytes of the file and returns its head values, the ``GAME INFO`` and
``VERSION INFO`` fields and the notes. No database, filesystem or archive access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SECTION_GAME = "game"
SECTION_VERSION = "version"

_SECTIONS = {
    "GAME INFO:": SECTION_GAME,
    "VERSION INFO:": SECTION_VERSION,
    "NOTES:": "notes",
}
# "Key:  value": the first colon that is followed by white space or ends the
# line. A colon inside a value (``http://``) is no separator.
_KEY_VALUE = re.compile(r"^([^:]*?):(?:\s+(.*))?$")
_INTRO_SID = "Intro SID:"


@dataclass(frozen=True)
class Gb64Nfo:
    """The parsed content of one ``VERSION.NFO``.

    Attributes:
        gb_version: ``GB-Version`` of the head block.
        filename: ``Filename`` of the head block with ``/`` separators.
        screenshot: ``Screenshot`` of the head block as written, ``''`` when empty.
        sid: ``SID`` of the head block as written.
        intro_sid: Value of the ``Intro SID:`` line of the notes as written.
        unique_id: ``Unique-ID`` of ``GAME INFO``.
        fields: ``(section, key, value)`` in file order; the sections are
            ``game`` and ``version`` (``Comment`` exists in both).
        notes: The ``NOTES`` lines without the ``Intro SID`` line, trailing
            empty lines dropped.
    """

    gb_version: int | None
    filename: str
    screenshot: str
    sid: str
    intro_sid: str
    unique_id: int | None
    fields: tuple
    notes: tuple

    def value(self, key, section=SECTION_GAME) -> str:
        """Return the value of the first ``key`` of ``section``, ``''`` when absent."""

        for field_section, field_key, text in self.fields:
            if field_section == section and field_key == key:
                return text
        return ""


def decode_nfo(data: bytes) -> str:
    """Decode the bytes of a ``VERSION.NFO``.

    Strict UTF-8 (a byte order mark is allowed) when the file is valid UTF-8,
    otherwise cp1252, which the collection's files use. The five bytes cp1252
    leaves undefined make that file fall back to latin-1.
    """

    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _is_separator(text) -> bool:
    """Return ``True`` for a line of only ``=`` or only ``-``."""

    return bool(text) and (set(text) == {"="} or set(text) == {"-"})


def _to_int(text) -> int | None:
    """Return ``text`` as an integer, ``None`` when it is not one."""

    try:
        return int(text)
    except ValueError:
        return None


def parse_version_nfo(data: bytes) -> Gb64Nfo:
    """Parse the bytes of a ``VERSION.NFO`` into a :class:`Gb64Nfo`.

    Lines before the first section belong to the head block. In ``NOTES`` only
    the ``Intro SID:`` line is taken out; every other line stays as written.
    A line of a field section that is no ``Key:  value`` continues the
    previous value.
    """

    head: dict = {}
    fields: list = []
    notes: list = []
    intro_sid = ""
    section = "head"

    for line in decode_nfo(data).splitlines():
        text = line.strip()
        if _is_separator(text):
            continue
        if text in _SECTIONS:
            section = _SECTIONS[text]
            continue
        if section == "notes":
            if text.startswith(_INTRO_SID):
                intro_sid = text[len(_INTRO_SID):].strip()
            else:
                notes.append(line.rstrip())
            continue
        if not text:
            continue
        found = _KEY_VALUE.match(text)
        if found is None:
            if fields and section != "head":
                section_name, key, value = fields[-1]
                fields[-1] = (section_name, key, f"{value}\n{text}")
            continue
        key, value = found.group(1).strip(), (found.group(2) or "").strip()
        if section == "head":
            head.setdefault(key, value)
        else:
            fields.append((section, key, value))

    while notes and not notes[-1]:
        notes.pop()

    unique = next(
        (value for sec, key, value in fields
         if sec == SECTION_GAME and key == "Unique-ID"), "")
    return Gb64Nfo(
        gb_version=_to_int(head.get("GB-Version", "")),
        filename=head.get("Filename", "").replace("\\", "/"),
        screenshot=head.get("Screenshot", ""),
        sid=head.get("SID", ""),
        intro_sid=intro_sid,
        unique_id=_to_int(unique),
        fields=tuple(fields),
        notes=tuple(notes),
    )


def entry_text(nfo: Gb64Nfo) -> str:
    """Return the text stored in ``dat.entry`` for one game.

    The game lines, the version lines and the notes, each block as ``Key: value``
    lines separated by an empty line. A line with an empty value is dropped;
    ``(Unknown)`` is a value and stays. Plain text: no Kodi markup.
    """

    blocks = []
    for section in (SECTION_GAME, SECTION_VERSION):
        lines = [f"{key}: {value}" for sec, key, value in nfo.fields
                 if sec == section and value]
        if lines:
            blocks.append("\n".join(lines))
    if nfo.notes:
        blocks.append("\n".join(nfo.notes))
    return "\n\n".join(blocks)
