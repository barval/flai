"""A generated clip takes the attached soundtrack instead of a composed song.

The soundtrack path travels with the message (Task 2). When it is present the
video task must not call ACE-Step: the file is looped or cut to the clip's length,
which also means no music VRAM is touched at all.
"""

from pathlib import Path

import pytest

from app.media_mux import build_clip_music_command

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def test_the_attached_track_is_looped_to_the_clip():
    command = build_clip_music_command("clip.mp4", "song.mp3", "out.mp4", seconds=8)

    assert command[command.index("-stream_loop") + 1] == "-1"
    assert command[command.index("-t") + 1] == "8"
    assert command[command.index("-c:v") + 1] == "copy"


def test_the_attached_track_is_leveled():
    command = build_clip_music_command("clip.mp4", "song.mp3", "out.mp4", seconds=8)

    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in command


def test_the_video_task_prefers_the_attached_file_over_the_music_model():
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "audio_path" in body
    assert body.index("if audio_path:") < body.index("module.generate(")


def test_the_attached_file_is_not_deleted_after_the_mux():
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "if not audio_path" in body


def test_the_mux_answers_an_absolute_path():
    """The caller sizes the file and stores the relative path itself.

    Measured 2026-12-02: a relative return reached os.path.getsize() and the chat
    showed a raw "[Errno 2] No such file or directory" message naming an internal
    path.
    """
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "mixed.relative_to(upload_root)" not in body
    assert "return str(mixed), None" in body


def test_the_muxed_clip_keeps_a_readable_name():
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_video_gen_task(", 1)[1].split("\n    def ", 1)[0]

    assert 'os.path.relpath(mixed_path, self.app.config["UPLOAD_FOLDER"])' in body
    assert 'f"clip-audio-{_datetime.now():%Y-%m-%d_%H-%M-%S}.mp4"' in body
    assert "os.path.getsize(mixed_path)" in body
