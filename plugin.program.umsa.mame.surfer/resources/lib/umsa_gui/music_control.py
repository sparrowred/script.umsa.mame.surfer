"""Stop whatever music plays: the playlist, a music session or a MAME VGM."""


def stop_current_music(services):
    """Stop the playlist, a music session and a Core VGM without waiting."""

    music = services.random_music
    if music is not None and music.active:
        music.stop()
        return
    session = services.music_session
    if session is not None and session.active:
        session.stop()
    emulation = services.emulation
    if emulation is not None and emulation.playvgm:
        emulation.stop_vgm(timeout=0)
