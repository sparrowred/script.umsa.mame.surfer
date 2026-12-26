"""The texts about a set as a program shows them: which parts, in which order."""

from __future__ import annotations

from .dat_parser import DAT_HISTORY, DRIVER_WIP, INFO_WIP_LABELS, split_info_text
from .exodos.parser import DAT_FILE as DAT_EXODOS
from .gb64.names import DAT_FILE as DAT_GB64

# placeholder in TEXT_ORDER for support files with another name; they sort alphabetically
_OTHER_LABELS = None
# The label of a text is the name of its support file without the extension.
TEXT_ORDER = (
    DAT_HISTORY,
    'mameinfo',
    'messinfo',
    'sysinfo',
    DAT_EXODOS,
    DAT_GB64,
    'gameinit',
    'command',
    'mamescore',
    _OTHER_LABELS,
    # the WIP sections of the info texts
    INFO_WIP_LABELS['mameinfo'],
    INFO_WIP_LABELS['messinfo'],
    DRIVER_WIP,
)
_RANKS = {label: rank for rank, label in enumerate(TEXT_ORDER)}


def shown_texts(set_dat: dict) -> dict:
    """Return the texts of a set (``DatRepository.get_dat_for_sets``) by label, in display order.

    The info texts of ``INFO_WIP_LABELS`` are split: the rest without
    ``Recommended Games`` keeps the label, the ``WIP:`` section gets the
    label ``WIP Mame``/``WIP Mess``; an empty part is left out.
    """

    shown = {}
    for label, text in set_dat.items():
        wip_label = INFO_WIP_LABELS.get(label)
        if wip_label is None:
            shown[label] = text
            continue
        rest, wip = split_info_text(text)
        if rest:
            shown[label] = rest
        if wip:
            shown[wip_label] = wip
    return {label: shown[label] for label in sorted(
        shown, key=lambda label: (_RANKS.get(label, _RANKS[_OTHER_LABELS]), label))}
