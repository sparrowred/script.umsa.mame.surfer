"""The daemon thread start shared by the music controller, the playlist and the frontend."""

import threading


def spawn_thread(target, *args, name):
    """Run ``target(*args)`` in a daemon thread called ``name``."""

    threading.Thread(target=target, args=args, name=name, daemon=True).start()
