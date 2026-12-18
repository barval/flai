# tests/test_wemm_task.py
"""The video-understanding path: queue wiring, stage and duration probe."""

import shutil
import subprocess
from pathlib import Path

import pytest

from app import media_probe

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_a_clip_takes_the_understand_branch_when_the_card_holds_wemm():
    route = _read("app/routes/messages.py")
    # The choice lives in app/video_mode.py since the hybrid path exists.
    assert "video_mode = mode_for_request()" in route
    assert 'request_type = "video_understand"' in route
    assert 'request_type = "video_frames"' in route
    assert '"video_path": video_part["path"]' in route
    assert '"stream": False' in route


def test_the_task_is_slow_and_holds_the_card_on_a_cuda_host():
    queue = _read("app/queue.py")
    assert 'if task_type in ("video_understand", "video_frames"):\n            return "slow"' in queue
    assert 'return "wemm_video" if self._wemm_needs_gpu() else "none"' in queue
    assert '"wemm_video"' in queue.split("_GPU_LOCK_MODELS = (")[1].split(")")[0]
    assert 'if task_type == "video_understand":\n            return self._process_video_understand_task(task)' in queue


def test_the_task_checks_duration_vram_and_cancellation():
    queue = _read("app/queue.py")
    assert "media_probe.video_duration_seconds" in queue
    assert 'ensure_vram_for("wemm_video", needed_mb=needed, timeout=180)' in queue
    assert "wemm.cancel()" in queue
    assert '{"stage": "watching_video"}' in queue


def test_the_composer_accepts_video_and_the_stage_is_labelled():
    assert "video/*" in _read("app/templates/chat.html")
    assert "watching_video: 'stage_watching_video'" in _read("app/static/js/events.js")
    assert "stage_watching_video" in _read("app/templates/chat.html")


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
def test_the_duration_probe_reads_a_real_clip(tmp_path):
    clip = tmp_path / "one-second.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1",
         "-pix_fmt", "yuv420p", "-y", str(clip)],
        check=True,
        timeout=60,
    )
    seconds = media_probe.video_duration_seconds(str(clip))
    assert seconds is not None
    assert 0.5 < seconds < 2.0


def test_an_unreadable_file_has_no_duration(tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video")
    assert media_probe.video_duration_seconds(str(junk)) is None


def test_wemm_adaptive_sampling_and_second_pass_are_wired():
    queue = _read("app/queue.py")
    assert "wemm.remember_plan(" in queue
    assert "base.llamacpp.chat(second_messages" in queue
    assert 'Covered 0–{covered} s of {total} s.' in queue
    assert "video_fps" in queue and "video_covered_seconds" in queue
