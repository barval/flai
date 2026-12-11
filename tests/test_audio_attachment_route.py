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


def test_the_mux_branch_is_reachable_for_media_mux():
    """It used to sit inside `if request_type == "audio"` — mutually exclusive."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert 'if request_type in ("audio", "media_mux"):' in source
    assert 'if request_type == "audio":\n        current_app.logger.info' not in source


def test_a_picture_counts_even_when_audio_took_the_legacy_slot():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert "has_image=bool(extra_images)" in source
    assert 'image_b64, image_name = extra_images[0]["data"], extra_images[0]["name"]' in source


def test_the_audio_file_is_saved_once():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert "soundtrack_path = file_path" in source
    assert "soundtrack_path_for_text" not in source


def test_the_soundtrack_upload_uses_its_own_limit():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert "MAX_SOUNDTRACK_SIZE_MB" in source


def test_the_mux_resolves_uploads_to_absolute_paths():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_media_mux_task(", 1)[1].split("\n    def ", 1)[0]

    assert 'upload_root = Path(self.app.config["UPLOAD_FOLDER"])' in body
    assert "visual.is_absolute()" in body
    assert "audio.is_absolute()" in body


def test_a_clip_is_classified_before_an_audio_file():
    """An .mp4 is a clip even when the browser calls it audio/mp4.

    Measured 2026-12-02: the audio branch ran first and `is_audio_file` accepts
    every container Whisper can read, so `video_part` was never set and the mux
    path could not be reached.
    """
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert "def _is_video_attachment(" in source
    assert source.index("_is_video_attachment(part_type, part_name, file_bytes)") < source.index(
        'elif current_app.modules["audio"].is_audio_file(part_type, part_name):'
    )


def test_the_clip_path_travels_with_the_transcript():
    """The requeued text task needs the clip to mux it."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    messages = (root / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    queue = (root / "app" / "queue.py").read_text(encoding="utf-8")

    assert '"video_path": (video_part or {}).get("path"),' in messages
    assert 'requeue_request_data["video_path"] = request_data["video_path"]' in queue


def test_a_soundtrack_is_not_transcribed_when_the_text_asks_for_media():
    """The router reads the text before Whisper reads the file (design 2026-12-02)."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_transcribe_task(", 1)[1].split("\n    def ", 1)[0]

    decision = body.index("file_is_soundtrack = bool(")
    loop = body.index("for audio in audios:")
    assert decision < loop
    assert "self._text_asks_for_media(" in body
    # A skipped file must not raise "Failed to recognize speech".
    assert 'if not transcribed and not file_is_soundtrack and not str(request_data.get("text") or "").strip():' in body


def test_the_media_intent_is_video_or_a_song():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _text_asks_for_media(", 1)[1].split("\n    def ", 1)[0]

    assert 'result.get("action") == "video"' in body
    assert '"generate_music" in (result.get("tools") or [])' in body


def test_a_clip_and_a_soundtrack_are_muxed_not_generated():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _route_text_action(", 1)[1]
    body = body.split("\n    def ", 1)[0]

    assert "if video_path and soundtrack_path:" in body
    assert "_requeue_media_mux_task(" in body
    assert body.index("_requeue_media_mux_task(") < body.index("_requeue_video_task(")


def test_the_mux_requeue_carries_the_visual_and_the_score():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _requeue_media_mux_task(", 1)[1].split("\n    def ", 1)[0]

    assert '"type": "media_mux"' in body
    assert '"kind": "video"' in body
    assert '"visual_path": visual_path' in body
    assert '"soundtrack_path": soundtrack_path' in body


def test_a_clip_alone_with_sound_still_goes_to_transcription():
    """A lone clip with a soundtrack is a recording ("what does the person
    say?") — only a clip that accompanies an audio file is the visual half of a
    mux."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")

    assert "lone_clip = video_part is not None and not audio_parts and not voice_file_data" in source
    assert 'demoted["role"] = "file"' in source


def test_a_soundless_clip_is_watched_not_transcribed():
    """Measured 2026-12-11: a generated 10 s clip arrived as `audio/mp4`, was
    demoted to audio by its extension, ffmpeg found no stream, Whisper answered
    500 and the question failed instead of being answered from the stills.

    The demotion now asks the file whether it has sound instead of trusting the
    MIME type, and a soundless clip stays a clip for the video path.
    """
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    body = source.split("lone_clip = video_part", 1)[1].split("max_chat_audio", 1)[0]

    assert "has_audio_stream(" in body
    assert "if not soundless:" in body


def test_a_transcription_error_carries_the_saved_message_id():
    """The handler saves the error row (published as a `message_new`) and returns
    the same error in the result. Without the id the client rendered both: one
    bubble from `message_new`, one from `result_completed` — measured 2026-12-11.
    """
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_transcribe_task(", 1)[1].split("\n    def ", 1)[0]
    errors = re.findall(r'return \{"error": [^}]+\}', body)

    assert errors, "the handler must keep its early error returns"
    for error in errors:
        assert '"message_id"' in error, error
