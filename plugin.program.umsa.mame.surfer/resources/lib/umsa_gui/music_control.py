"""Stop or skip whatever music plays: the commands go to the music service."""

from . import music_client


def stop_current_music():
    """Ask the music service to stop everything; nothing waits."""

    music_client.stop_all()


def next_current_music():
    """Ask the music service to skip the title that plays."""

    music_client.next_title()
