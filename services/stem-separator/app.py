"""Stem separation sidecar.

Demucs splits a recording into what a denoiser cannot: the voice and everything
else, as two files. The model was measured to be the wrong tool for cleaning a
recording (the isolator removes background without touching the speaker), and the
right tool for a song, where the point is to keep both halves.

Contract
--------
GET  /health                    -> {"ok": true, "model": "htdemucs", "device": ..., "ready": ...}
GET  /duration                  -> {"ok": true, "seconds": 12.3}
POST /separate?max_minutes=N    -> application/zip with vocals.mp3 and accompaniment.mp3
                                   413 {"ok": false, "reason": "too_long"} / "too_large"
                                   503 {"ok": false, "reason": "busy"}
POST /cancel                    -> {"ok": true, "cancelled": bool}

Any input container is accepted: ffmpeg extracts the audio track first.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import threading
import zipfile

from flask import Flask, jsonify, request, send_file
from lifecycle import register_lifecycle

MODEL_NAME = os.environ.get("STEM_MODEL", "htdemucs")
MAX_MB = int(os.environ.get("STEM_MAX_MB", "100"))
MAX_MINUTES = int(os.environ.get("STEM_MAX_MINUTES", "15"))
CALL_TIMEOUT_S = int(os.environ.get("STEM_CALL_TIMEOUT_S", "3600"))
TORCH_HOME = os.environ.get("TORCH_HOME", "/models")

app = Flask(__name__)

_lock = threading.Lock()
_state = {"ready": False, "last_error": None}

_proc_lock = threading.Lock()
_active: subprocess.Popen | None = None


def _device() -> str:
    """The device the CLI will use, without importing torch in the parent.

    The model runs in the CLI child; importing torch here only to answer
    /health (every 30 s) or to pick --device would keep ~100 MB resident.
    """
    configured = os.environ.get("STEM_DEVICE", "").strip().lower()
    if configured in ("cpu", "cuda"):
        return configured
    if os.path.exists("/dev/nvidia0"):
        return "cuda"
    return "cpu"


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    """Run a child and remember it, so /cancel can end it from another thread."""
    global _active
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with _proc_lock:
        _active = proc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise
    finally:
        with _proc_lock:
            if _active is proc:
                _active = None
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def _busy() -> bool:
    """Whether a child is running right now: the model lives only as long as it."""
    with _proc_lock:
        return _active is not None and _active.poll() is None


def _terminate_active() -> bool:
    with _proc_lock:
        proc = _active
    if proc is None or proc.poll() is not None:
        return False
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return True


def _duration_s(path: str) -> float:
    result = _run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
        60,
    )
    try:
        return float((result.stdout or b"").decode().strip())
    except ValueError:
        return 0.0


def _to_wav(source: str, target: str) -> None:
    """44.1 kHz stereo, which is what Demucs was trained on."""
    result = _run(
        ["ffmpeg", "-y", "-v", "error", "-i", source, "-vn", "-ac", "2", "-ar", "44100", target],
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or b"").decode()[:400] or "ffmpeg failed")


def _separate(source: str, out_dir: str) -> tuple[str, str]:
    """Run Demucs and return (vocals, accompaniment) paths."""
    result = _run(
        [
            "demucs",
            "--two-stems=vocals",
            "-n",
            MODEL_NAME,
            "--mp3",
            "--mp3-bitrate",
            "192",
            "-j",
            "1",
            "--device",
            _device(),
            "-o",
            out_dir,
            source,
        ],
        timeout=CALL_TIMEOUT_S,
    )
    base = os.path.splitext(os.path.basename(source))[0]
    root = os.path.join(out_dir, MODEL_NAME, base)
    vocals = os.path.join(root, "vocals.mp3")
    accompaniment = os.path.join(root, "no_vocals.mp3")
    if result.returncode != 0 or not os.path.exists(vocals):
        raise RuntimeError((result.stderr or b"").decode()[:400] or "demucs failed")
    return vocals, accompaniment


@app.get("/health")
def health() -> object:
    return jsonify(
        ok=True,
        model=MODEL_NAME,
        device=_device(),
        ready=bool(_state["ready"]),
        last_error=_state["last_error"],
        ffmpeg=bool(shutil.which("ffmpeg")),
        cli=bool(shutil.which("demucs")),
    )


@app.route("/duration", methods=["GET", "POST"])
def duration() -> object:
    upload = request.files.get("file")
    if upload is None:
        return jsonify(ok=False, reason="no_file"), 400
    upload.stream.seek(0, os.SEEK_END)
    size = upload.stream.tell()
    upload.stream.seek(0)
    if size > MAX_MB * 1024 * 1024:
        return jsonify(ok=False, reason="too_large"), 413
    with tempfile.TemporaryDirectory() as work:
        raw = os.path.join(work, "input.bin")
        upload.save(raw)
        seconds = _duration_s(raw)
    return jsonify(ok=True, seconds=round(seconds, 3))


@app.post("/cancel")
def cancel() -> object:
    return jsonify(ok=True, cancelled=_terminate_active())


@app.post("/separate")
def separate() -> object:
    upload = request.files.get("file")
    if upload is None:
        return jsonify(ok=False, reason="no_file"), 400

    max_minutes = request.args.get("max_minutes", type=int) or MAX_MINUTES
    if not _lock.acquire(blocking=False):
        return jsonify(ok=False, reason="busy"), 503
    try:
        with tempfile.TemporaryDirectory() as work:
            raw = os.path.join(work, "input.bin")
            upload.save(raw)
            if os.path.getsize(raw) > MAX_MB * 1024 * 1024:
                return jsonify(ok=False, reason="too_large"), 413
            if _duration_s(raw) > max_minutes * 60:
                return jsonify(ok=False, reason="too_long"), 413
            wav = os.path.join(work, "input.wav")
            _to_wav(raw, wav)
            vocals, accompaniment = _separate(wav, os.path.join(work, "out"))
            payload = io.BytesIO()
            with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.write(vocals, "vocals.mp3")
                bundle.write(accompaniment, "accompaniment.mp3")
            payload.seek(0)
            _state["ready"] = True
            _state["last_error"] = None
            return send_file(payload, mimetype="application/zip", as_attachment=True, download_name="stems.zip")
    except subprocess.TimeoutExpired:
        _state["last_error"] = "timeout"
        return jsonify(ok=False, reason="timeout"), 504
    except Exception as exc:  # noqa: BLE001 - the answer names the failure
        _state["last_error"] = str(exc)[:400]
        app.logger.exception("stem separation failed")
        return jsonify(ok=False, reason="failed", detail=str(exc)[:400]), 500
    finally:
        _lock.release()


register_lifecycle(app, is_busy=lambda: _lock.locked() or _busy(), cancel_active=_terminate_active)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("STEM_PORT", "8003")), threaded=True)
