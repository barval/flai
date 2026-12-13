# tests/test_video_frames_task.py
"""The hybrid clip path: stills plus a Whisper transcript on the resident model.

Wiring assertions follow tests/test_wemm_task.py; the frame helpers are exercised
on a real clip when ffmpeg is installed.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from app.queue import _clip_has_audio, _extract_clip_frames

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_the_task_is_slow_and_locks_the_resident_model_on_a_cuda_host():
    queue = _read("app/queue.py")
    assert 'if task_type in ("video_understand", "video_frames"):\n            return "slow"' in queue
    assert (
        'if task_type == "video_frames":\n'
        "            # The resident multimodal model reads the stills; on a CPU host there\n"
        "            # is no card to lock.\n"
        '            return "multimodal" if self._wemm_needs_gpu() else "none"' in queue
    )
    assert 'if task_type == "video_frames":\n            return self._process_video_frames_task(task)' in queue


def test_the_task_reads_the_clip_and_does_not_apply_the_wemm_cap():
    queue = _read("app/queue.py")
    block = queue.split("def _process_video_frames_task(", 1)[1].split("\n    def ", 1)[0]
    # The 120 s ceiling belongs to the WeMM sidecar: the stills path takes frames
    # from anywhere in the clip (measured 2026-12-14: it refused a 9-minute cartoon).
    # The duration is still read, but only to say how far the transcript reached.
    assert "WEMM_VIDEO_MAX_SECONDS" not in block
    assert 'setting("VIDEO_TRANSCRIPT_MAX_SECONDS"' in block
    assert 'base._("The video is longer than' not in block
    assert 'setting("VIDEO_FRAMES_COUNT", 8)' in block
    assert "_extract_clip_frames" in block
    assert "_clip_has_audio" in block
    assert 'chat_with_images(prompt, frames_b64, model_type="multimodal"' in block
    assert '{"stage": "watching_video"}' in block
    assert '"model_type": "video"' in block


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
def test_frames_are_extracted_from_a_real_clip(tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:d=2",
         "-pix_fmt", "yuv420p", "-y", str(clip)],
        check=True,
        timeout=60,
    )

    frames = _extract_clip_frames(str(clip), 3, tmp_path)

    assert len(frames) == 3
    assert all(frame.stat().st_size for frame in frames)
    assert not _clip_has_audio(str(clip)), "a colour clip carries no soundtrack"


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")
def test_a_soundtrack_is_detected(tmp_path):
    clip = tmp_path / "clip-audio.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=green:s=320x180:d=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-shortest",
         "-pix_fmt", "yuv420p", "-y", str(clip)],
        check=True,
        timeout=60,
    )

    assert _clip_has_audio(str(clip))
