"""Medium and variant of a software list, derived from its name and description.

Kodi-free. The keys are data, not texts; the frontend maps them to strings.
"""

from __future__ import annotations

import re

MEDIUM_CARTRIDGE = 'cartridge'
MEDIUM_FLOPPY = 'floppy'
MEDIUM_CASSETTE = 'cassette'
MEDIUM_CD = 'cd'
MEDIUM_DVD = 'dvd'
MEDIUM_HDD = 'hdd'
MEDIUM_CARD = 'card'
MEDIUM_QUICKLOAD = 'quickload'
MEDIUM_SNAPSHOT = 'snapshot'
MEDIUM_ROM = 'rom'

VARIANT_ORIGINAL = 'original'
VARIANT_MISC = 'misc'
VARIANT_CRACKED = 'cracked'
VARIANT_525 = '525'

# Order matters: the first pattern that matches the description wins.
_DESCRIPTION_RULES = (
    (re.compile(r'\bhard\s+disks?\b'), MEDIUM_HDD),
    (re.compile(r'\bcd-?rom\b|\bcd\s+images?\b|\bcd\b'), MEDIUM_CD),
    (re.compile(r'\bdvd\b'), MEDIUM_DVD),
    (re.compile(r'\bcassettes?\b|\btapes?\b'), MEDIUM_CASSETTE),
    (re.compile(r'\bfloppy\b|\bfloppies\b|\bdisks?\b|\bdiskettes?\b'), MEDIUM_FLOPPY),
    (re.compile(r'\bcartridges?\b'), MEDIUM_CARTRIDGE),
    (re.compile(r'\bhucards?\b|\bcards?\b'), MEDIUM_CARD),
    (re.compile(r'\bquickloads?\b'), MEDIUM_QUICKLOAD),
    (re.compile(r'\bsnapshots?\b'), MEDIUM_SNAPSHOT),
    (re.compile(r'\brom\s+images?\b'), MEDIUM_ROM),
)

_NAME_RULES = (
    (re.compile(r'_hdd(?:_|$)'), MEDIUM_HDD),
    (re.compile(r'_cd(?:rom)?(?:_|$)'), MEDIUM_CD),
    (re.compile(r'_cass(?:_|$)'), MEDIUM_CASSETTE),
    (re.compile(r'_flop(?:_|$)'), MEDIUM_FLOPPY),
    (re.compile(r'_cart(?:_|$)'), MEDIUM_CARTRIDGE),
    (re.compile(r'_quik(?:_|$)'), MEDIUM_QUICKLOAD),
    (re.compile(r'_snap(?:_|$)'), MEDIUM_SNAPSHOT),
    (re.compile(r'_rom(?:_|$)'), MEDIUM_ROM),
)

_VARIANT_TOKENS = {
    'orig': VARIANT_ORIGINAL,
    'misc': VARIANT_MISC,
    'clcracked': VARIANT_CRACKED,
    'cracked': VARIANT_CRACKED,
    '525': VARIANT_525,
}


def medium_of(name: str, description: str | None) -> str | None:
    """Return the medium key of a software list, or ``None`` when none is recognised.

    The words of the description are checked first, then the ending of the
    short name (``_flop``, ``_cart``, ...).
    """
    text = (description or '').lower()
    for pattern, medium in _DESCRIPTION_RULES:
        if pattern.search(text):
            return medium
    lowered = (name or '').lower()
    for pattern, medium in _NAME_RULES:
        if pattern.search(lowered):
            return medium
    return None


def variant_of(name: str) -> str | None:
    """Return the variant key (``original``, ``misc``, ...) of a short name, or ``None``."""
    for token in (name or '').lower().split('_'):
        variant = _VARIANT_TOKENS.get(token)
        if variant:
            return variant
    return None
