"""Voice isolation sidecar.

One CPU-only Flask app around Inworld's Voice Isolator. The web application never
imports the model: it posts a file here and receives a 16-bit PCM WAV back.

Contract
--------
GET  /health                    -> {"ok": true, "model": str, "ready": bool}
POST /isolate?max_minutes=N     -> audio/wav (16-bit PCM, 48 kHz, mono)
                                   413 {"ok": false, "reason": "too_long"}
                                   413 {"ok": false, "reason": "too_large"}
                                   503 {"ok": false, "reason": "busy"}

Any input container is accepted: ffmpeg extracts and normalises the audio track
before the model runs, so a video attachment works the same way as a recording.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import wave

from flask import Flask, jsonify, request, send_file

MODEL_NAME = os.environ.get("VOICE_ISOLATOR_MODEL", "voice-isolator-v1")
MAX_MB = int(os.environ.get("VOICE_ISOLATOR_MAX_MB", "100"))
MAX_MINUTES = int(os.environ.get("VOICE_ISOLATOR_MAX_MINUTES", "30"))
CALL_TIMEOUT_S = int(os.environ.get("VOICE_ISOLATOR_CALL_TIMEOUT_S", "1800"))
MODELS_DIR = os.environ.get("VOICE_ISOLATOR_MODELS", "/models")


def _device() -> str:
    """The device the CLI will use: the configured one, else CUDA when present.

    The parent process never runs the model (the CLI child does), so it must
    not import torch just to answer /health: the healthcheck hits it every 30 s
    and the import costs ~100 MB resident for the whole container lifetime.
    A CUDA device node is the same fact without loading the framework.
    """
    configured = os.environ.get("VOICE_ISOLATOR_DEVICE", "").strip().lower()
    if configured in ("cpu", "cuda", "mps"):
        return configured
    if os.path.exists("/dev/nvidia0"):
        return "cuda"
    return "cpu"

app = Flask(__name__)
_lock = threading.Lock()
_state = {"ready": False, "last_error": None}

# The process the current request is waiting on, so /cancel can end it. One
# request runs at a time (_lock), so one slot is enough.
_proc_lock = threading.Lock()
_active: subprocess.Popen | None = None
_cancelled = threading.Event()


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    """Run a child and remember it, so /cancel can terminate it from another thread."""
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


def _terminate_active() -> bool:
    """End the running child and report whether there was one.

    Shared by ``/cancel`` and the lifecycle ``/v1/unload``: both mean "stop what
    is running", and a second implementation would drift (measured 2026-12-04:
    the roadmap counts the cancel-by-killing-a-child path as the isolator's gap).
    """
    _cancelled.set()
    with _proc_lock:
        proc = _active
    if proc is None or proc.poll() is not None:
        return False
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    return True


@app.post("/cancel")
def cancel():
    """End the running child. Safe to call when nothing is running."""
    return jsonify(ok=True, cancelled=_terminate_active())


# The module sits beside this file and is loaded by path in the tests, so the
# directory is put on the path explicitly: `from lifecycle import ...` alone
# fails when app.py is imported through importlib rather than run as a script.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lifecycle import register_lifecycle  # noqa: E402

register_lifecycle(app, is_busy=_lock.locked, cancel_active=_terminate_active)


def _duration_s(path: str) -> float:
    result = _run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        timeout=60,
    )
    try:
        return float((result.stdout or b"").decode().strip())
    except (TypeError, ValueError):
        return 0.0


def _to_wav(source: str, target: str) -> None:
    result = _run(
        ["ffmpeg", "-y", "-v", "error", "-i", source, "-vn", "-ac", "1", "-ar", "48000",
         "-c:a", "pcm_s16le", target],
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or b"").decode()[:400] or "ffmpeg failed")


def _to_mp3(source: str, target: str) -> None:
    result = _run(
        ["ffmpeg", "-y", "-v", "error", "-i", source, "-vn", "-ac", "1", "-ar", "48000",
         "-c:a", "libmp3lame", "-b:a", "192k", target],
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or b"").decode()[:400] or "ffmpeg failed")


def _isolate(source: str, target: str, chunk_seconds: float = 0.0, overlap_seconds: float = 0.0) -> None:
    """Run the package CLI on a 48 kHz mono WAV and keep the isolated track."""
    # --no-background: the removed track is not part of the contract, and writing
    # it costs an extra file per request. The device follows the image: the CUDA
    # build reports cuda in /health and the web app takes the GPU gate for it.
    args = [
        "voice-isolate", source, target, "--no-background", "--device", _device(),
        # auto runs bf16 on a card; the offline model then pumps the level.
        "--precision", "fp32",
    ]
    # The render chunk is the whole working buffer: measured 2026-12-04, 8 s
    # chunks peak at 8 500 MB and 0.5 s at 1 200 MB. The caller sends it so the
    # gate reserves the same number the call will take.
    if chunk_seconds and chunk_seconds > 0:
        args += ["--chunk-seconds", str(float(chunk_seconds))]
    if overlap_seconds and overlap_seconds > 0:
        args += ["--overlap-seconds", str(float(overlap_seconds))]
    result = _run(args, timeout=CALL_TIMEOUT_S)
    if result.returncode != 0 or not os.path.exists(target):
        raise RuntimeError((result.stderr or b"").decode()[:400] or "voice-isolate failed")


@app.post("/duration")
def duration():
    """The length of an upload, so the caller can refuse before promising work."""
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


@app.get("/health")
def health():
    return jsonify(
        ok=True,
        model=MODEL_NAME,
        device=_device(),
        ready=bool(_state["ready"]),
        last_error=_state["last_error"],
        ffmpeg=bool(shutil.which("ffmpeg")),
        cli=bool(shutil.which("voice-isolate")),
    )


@app.post("/isolate")
def isolate():
    upload = request.files.get("file")
    if upload is None:
        return jsonify(ok=False, reason="no_file"), 400
    try:
        max_minutes = int(request.args.get("max_minutes", MAX_MINUTES))
    except ValueError:
        max_minutes = MAX_MINUTES
    max_minutes = max(1, min(max_minutes, MAX_MINUTES))

    upload.stream.seek(0, os.SEEK_END)
    size = upload.stream.tell()
    upload.stream.seek(0)
    if size > MAX_MB * 1024 * 1024:
        return jsonify(ok=False, reason="too_large"), 413
    if not _lock.acquire(blocking=False):
        return jsonify(ok=False, reason="busy"), 503
    _cancelled.clear()
    try:
        with tempfile.TemporaryDirectory() as work:
            raw = os.path.join(work, "input.bin")
            upload.save(raw)
            seconds = _duration_s(raw)
            if seconds and seconds > max_minutes * 60:
                return jsonify(ok=False, reason="too_long", duration_s=round(seconds, 1)), 413
            normalised = os.path.join(work, "input.wav")
            _to_wav(raw, normalised)
            cleaned = os.path.join(work, "clean.wav")
            _isolate(
                normalised,
                cleaned,
                chunk_seconds=request.args.get("chunk_seconds", type=float) or 0.0,
                overlap_seconds=request.args.get("overlap_seconds", type=float) or 0.0,
            )

            # The CLI writes its own sample format; re-encode so the contract holds.
            final = os.path.join(work, "out.wav")
            _to_wav(cleaned, final)
            with wave.open(final, "rb") as handle:
                rate, channels, width = handle.getframerate(), handle.getnchannels(), handle.getsampwidth()
            if (rate, channels, width) != (48000, 1, 2):
                raise RuntimeError(f"unexpected output format {rate}/{channels}/{width}")

            # The whole file, header included: sending the frames alone answers
            # audio/wav with raw PCM, and every player calls it corrupt.
            # mp3 keeps the delivered file small; wav stays available.
            output_format = (request.args.get("format") or "wav").strip().lower()
            if output_format == "mp3":
                mp3 = os.path.join(work, "out.mp3")
                _to_mp3(final, mp3)
                with open(mp3, "rb") as handle:
                    payload = handle.read()
                return send_file(
                    io.BytesIO(payload),
                    mimetype="audio/mpeg",
                    as_attachment=False,
                    download_name="voice.mp3",
                )
            with open(final, "rb") as handle:
                payload = handle.read()

            _state["ready"] = True
            _state["last_error"] = None
            return send_file(
                io.BytesIO(payload),
                mimetype="audio/wav",
                as_attachment=False,
                download_name="voice.wav",
            )
    except subprocess.TimeoutExpired:
        _state["last_error"] = "timeout"
        return jsonify(ok=False, reason="timeout"), 504
    except Exception as exc:  # noqa: BLE001 - the reason must reach the caller
        if _cancelled.is_set():
            _state["last_error"] = "cancelled"
            return jsonify(ok=False, reason="cancelled"), 499
        _state["last_error"] = str(exc)[:200]
        app.logger.exception("voice isolation failed")
        return jsonify(ok=False, reason="failed", detail=str(exc)[:200]), 500
    finally:
        _lock.release()


if __name__ == "__main__":
    os.makedirs(MODELS_DIR, exist_ok=True)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8002")), threaded=True)
