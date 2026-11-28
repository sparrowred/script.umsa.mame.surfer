"""Recognise eXoDOS videosnaps stored in ZIP archives.

Kodi cannot play a ZIP member; the screensaver extracts such a videosnap
through the Core archive cache before it queues it.
"""


def is_archive_videosnap(art):
    """Return ``True`` when the artwork is a videosnap inside a ZIP archive.

    Only those have to be extracted; others play from their resolved path.
    """

    return bool(
        art.get('source') == 'exodos'
        and art.get('type') == 'videosnaps'
        and art.get('archive_member')
        and art.get('relative_path'))
