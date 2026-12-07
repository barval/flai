"""Which route an audio attachment takes.

A microphone recording and an attached audio file are not the same thing. The
voice note is always transcribed; a file is a soundtrack only when the message is
a video request with no text of its own. Typed text leaves the decision to the
router, so the file is transcribed and its path travels with the message for the
video task to pick up if the intent turns out to be video.
"""

from __future__ import annotations


def choose_audio_route(
    *,
    has_voice: bool,
    audio_files: int,
    has_image: bool,
    has_video: bool,
    text: str,
) -> str:
    """Return ``"transcribe"``, ``"media_mux"``, or ``""`` when there is no audio."""
    if audio_files <= 0:
        return ""
    if has_voice:
        return "transcribe"
    if text.strip():
        return "transcribe"
    if has_video or has_image:
        return "media_mux"
    return "transcribe"
