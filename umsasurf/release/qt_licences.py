#!/usr/bin/env python3
"""Collect the licences of the parts of Qt that come from other authors, for one version of Qt.

    python qt_licences.py qtbase-everywhere-src-6.12.1.tar.xz qtsvg-... qtimageformats-...

Writes ``licences/Qt-<version>.txt`` beside this file, without which
``build_windows.py`` packs no program with that version. Needed once for every
version of Qt; the archives are those of
https://download.qt.io/official_releases/qt/, folder "submodules".
"""

from __future__ import annotations

import argparse
import json
import lzma
import posixpath
import shutil
import tarfile
import tempfile
import textwrap
from pathlib import Path

# all modules whose libraries or plugins are in the program
MODULES = ('qtbase', 'qtsvg', 'qtimageformats')
_FOLDER = Path(__file__).resolve().parent / 'licences'
_NAME_PART = '-everywhere-src-'
_NOTES = 'qt_attribution.json'
# what is not in the program: tools and tests of Qt, protocols for servers of Wayland
_OTHER_PARTS = frozenset(('tools', 'tests'))
_OTHER_MODULES = frozenset(('qttestlib', 'qttestinternals_private', 'qtwaylandcompositor'))


class _Sources:
    """The texts of one archive of sources, by their path below its folder."""

    def __init__(self, archive: tarfile.TarFile) -> None:
        self._archive = archive
        self._members = {member.name.partition('/')[2]: member for member in archive if member.isfile()}

    def notes(self) -> list[str]:
        """Return the paths of the files that name parts of other authors."""
        return sorted(path for path in self._members if posixpath.basename(path) == _NOTES)

    def text(self, path: str) -> str:
        """Return the text of a file.

        Raises:
            KeyError: There is no such file.
        """

        raw = self._archive.extractfile(self._members[path]).read()
        try:
            return raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            return raw.decode('latin-1')


def file_name(version: str) -> str:
    """Return the name of the text for a ``version`` of Qt."""
    return f'Qt-{version}.txt'


def parts(sources: _Sources) -> list[tuple[dict, list[str]]]:
    """Return ``(description, licence texts)`` of every part that can be in the program.

    Raises:
        KeyError: A licence text is not in the archive.
    """

    found = []
    for path in sources.notes():
        # Qt writes line breaks into the texts, which JSON does not allow
        content = json.loads(sources.text(path), strict=False)
        for part in content if isinstance(content, list) else [content]:
            if _OTHER_PARTS & set(part.get('QtParts', ())) or part.get('QDocModule') in _OTHER_MODULES:
                continue
            folder = posixpath.dirname(path)
            if 'CopyrightFile' in part:
                part['Copyright'] = sources.text(_beside(folder, part['CopyrightFile']))
            files = part.get('LicenseFiles') or [part.get('LicenseFile')]
            if files == [None]:
                names = part['LicenseId'].replace('(', ' ').replace(')', ' ').split()
                texts = [sources.text(f'LICENSES/{name}.txt') for name in names if name not in ('AND', 'OR')]
            else:
                texts = [sources.text(_beside(folder, name)) for name in files]
            found.append((part, texts))
    return found


def _beside(folder: str, name: str) -> str:
    return posixpath.normpath(posixpath.join(folder, name))


def document(version: str, found: list[tuple[dict, list[str]]]) -> str:
    """Return the text for all parts, with every licence once at the end."""

    title = f'Parts of other authors in Qt {version}'
    blocks = [f"{title}\n{'=' * len(title)}",
              'Qt contains the following parts. Not all of them are in the program for Windows.\n'
              f"Made by qt_licences.py from the sources of {', '.join(MODULES)}."]
    licences: dict[str, int] = {}
    for part, texts in sorted(found, key=lambda entry: entry[0]['Name'].casefold()):
        numbers = [licences.setdefault(text.strip(), len(licences) + 1) for text in texts]
        holders = part.get('Copyright', '')
        lines = [
            ' '.join(filter(None, (part['Name'], part.get('Version', '')))),
            part.get('Homepage', ''),
            textwrap.fill(' '.join(part.get('QtUsage', '').split()), 88),
            (holders if isinstance(holders, str) else '\n'.join(holders)).strip(),
            f"Licence: {part.get('License') or part['LicenseId']}, "
            f"text {', '.join(str(number) for number in numbers)}"]
        first, *rest = filter(None, lines)
        blocks.append(first + '\n' + textwrap.indent('\n'.join(rest), '  '))
    for text, number in licences.items():
        head = f'Text {number}'
        blocks.append(f"{head}\n{'-' * len(head)}\n\n{text}")
    lines = '\n\n\n'.join(blocks).replace('\f', '').splitlines()
    return '\n'.join(line.rstrip() for line in lines) + '\n'


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('archives', type=Path, nargs='+', help=f"sources of {', '.join(MODULES)}")
    parser.add_argument('--output', type=Path, default=_FOLDER, help='folder of the text')
    options = parser.parse_args(arguments)
    names = [path.name.removesuffix('.tar.xz').partition(_NAME_PART) for path in options.archives]
    versions = {version for _module, _part, version in names}
    if sorted(module for module, _part, _version in names) != sorted(MODULES) or len(versions) != 1:
        parser.error(f"one archive of each is needed, all of one version: {', '.join(MODULES)}")
    found = []
    for path in options.archives:
        # in a packed archive every step back starts from the beginning again
        with tempfile.TemporaryFile() as plain:
            with lzma.open(path) as packed:
                shutil.copyfileobj(packed, plain)
            plain.seek(0)
            with tarfile.open(fileobj=plain) as archive:
                found += parts(_Sources(archive))
    version, = versions
    target = options.output / file_name(version)
    target.write_text(document(version, found), encoding='utf-8')
    print(f'{target}: {len(found)} parts')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
