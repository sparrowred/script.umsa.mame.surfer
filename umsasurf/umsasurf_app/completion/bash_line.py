"""The command line as bash hands it over: raw text, with quotes and backslashes."""

import re

_SPECIAL = re.compile(r'([^\w@%+=:,./~-])')
_SPECIAL_IN_QUOTES = re.compile(r'([$`"\\])')


class BashLine:
    """A line up to the cursor.

    bash cuts words at ``=`` and ``:`` too and replaces only the last piece, so
    a reply must leave out what stands before it.

    Attributes:
        words: The words before the one at the cursor, without quotes.
        current: The word at the cursor without quotes, ``''`` behind a space.
    """

    def __init__(self, line: str, piece: str) -> None:
        """Split ``line``; ``piece`` is the part that a reply replaces (``$2``)."""

        self.words: list = []
        self._quote = ''
        # start of the word at the cursor, and what is typed before the open quote
        self._start, self._head, self._quoted_from = len(line), '', 0
        word = None
        escaped = False
        for position, char in enumerate(line):
            if word is None:
                if char.isspace():
                    continue
                word, self._start = '', position
            if escaped:
                word, escaped = word + char, False
            elif char == '\\' and self._quote != "'":
                escaped = True
            elif self._quote:
                if char == self._quote:
                    self._quote = ''
                else:
                    word += char
            elif char in '"\'':
                self._quote, self._head, self._quoted_from = char, word, position + 1
            elif char.isspace():
                self.words.append(word)
                word, self._start = None, len(line)
            else:
                word += char
        self.current = word or ''
        self._raw = line[self._start:]
        self._piece = piece

    def reply(self, word: str) -> str:
        """Return ``word`` as bash must insert it, ``''`` when it cannot continue what is typed.

        An open quote stays open, bash closes it itself.
        """

        if self._quote:
            rest = word[len(self._head):]
            rest = (_SPECIAL_IN_QUOTES.sub(r'\\\1', rest) if self._quote == '"'
                    else rest.replace("'", "'\\''"))
            written = self._raw[:self._quoted_from - self._start] + rest
            if rest.endswith(self._quote):
                # bash takes this one for the closing quote
                written += self._quote
        else:
            written = _SPECIAL.sub(r'\\\1', word)
            if not written.startswith(self._raw):
                return ''
        kept = len(self._raw) - len(self._piece) if self._raw.endswith(self._piece) else 0
        return written[kept:]
