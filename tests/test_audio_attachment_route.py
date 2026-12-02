"""A voice note and an audio file are different things.

The microphone recording is always transcribed; an attached audio file is a
soundtrack when the message is a video request and nothing else. Without a
decision point the two were merged into one list and every file was transcribed —
a music track became text and the clip was answered mute.
"""

import pytest

from app.media_route import choose_audio_route

pytestmark = pytest.mark.unit


def test_a_voice_note_is_always_transcribed():
    assert choose_audio_route(has_voice=True, audio_files=1, has_image=True, has_video=True, text="") == "transcribe"


def test_a_file_with_a_video_and_no_text_is_a_soundtrack():
    assert choose_audio_route(has_voice=False, audio_files=1, has_image=False, has_video=True, text="") == "media_mux"


def test_a_file_with_a_picture_and_no_text_is_a_soundtrack():
    assert choose_audio_route(has_voice=False, audio_files=1, has_image=True, has_video=False, text="") == "media_mux"


def test_a_file_with_typed_text_is_routed_by_the_text():
    """The router decides whether it is a video request; until then the file is kept."""
    assert choose_audio_route(has_voice=False, audio_files=1, has_image=True, has_video=False, text="что на картинке?") == "transcribe"


def test_audio_alone_is_transcribed():
    assert choose_audio_route(has_voice=False, audio_files=1, has_image=False, has_video=False, text="") == "transcribe"


def test_no_audio_means_no_decision():
    assert choose_audio_route(has_voice=False, audio_files=0, has_image=True, has_video=True, text="") == ""


def test_the_route_saves_the_file_and_the_visual_for_the_mux():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert '"role": "file"' in source
    assert '"role": "voice"' in source
    assert '"type": "media_mux"' in source
    assert '"soundtrack_path": soundtrack_path' in source


def test_the_transcript_carries_the_soundtrack_path_for_a_video_intent():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")

    assert 'requeue_request_data["soundtrack_path"] = request_data["soundtrack_path"]' in source
