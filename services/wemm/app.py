"""Thin HTTP wrapper around Tencent's `wemm-native` video-understanding runtime.

The binary is a one-shot CLI, not a server: it loads the WeMM GGUF bundle, reads
a clip and writes a JSON result. This app gives FLAI one stable contract —
`/health`, `/v1/understand`, `/cancel` — and runs exactly one request at a time,
like the voice isolator.

Measured 2026-12-09 on the reference host: a 55 s clip with 16 frames at 192x128
takes 12.5 s and 6 859 MiB on the GPU, 35.3 s on six CPU threads.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

from flask import Flask, jsonify, request

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("wemm")

BIN = os.environ.get("WEMM_BIN", "/opt/wemm/bin/wemm-native")
MODEL = os.environ.get("WEMM_MODEL", "/models/wemm/language.gguf")
MMPROJ = os.environ.get("WEMM_MMPROJ", "/models/wemm/mmproj.gguf")
AUDIO = os.environ.get("WEMM_AUDIO", "/models/wemm/audio.gguf")
GPU_LAYERS = int(os.environ.get("WEMM_GPU_LAYERS", "0"))
MAX_BYTES = int(os.environ.get("WEMM_MAX_BYTES", str(25 * 1024 * 1024)))
TIMEOUT_S = int(os.environ.get("WEMM_TIMEOUT_S", "900"))
DEFAULT_CONTEXT = int(os.environ.get("WEMM_CONTEXT", "32768"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES

_lock = threading.Lock()
_active: dict[str, object] = {"process": None, "cancelled": False}


def _model_ready() -> bool:
    return all(Path(path).is_file() for path in (MODEL, MMPROJ, AUDIO)) and Path(BIN).is_file()


def _parse_int(value, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _parse_float(value, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


@app.get("/health")
def health():
    ready = _model_ready()
    return (
        jsonify({"status": "ok" if ready else "model_missing", "busy": _lock.locked()}),
        200 if ready else 503,
    )


@app.post("/v1/understand")
def understand():
    """Analyse one clip: multipart `file` plus the sampling parameters."""
    if not _model_ready():
        return jsonify({"error": "model_missing"}), 503
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "no_file"}), 400

    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return jsonify({"error": "too_large", "max_bytes": MAX_BYTES}), 413

    prompt = (request.form.get("prompt") or "Describe what happens in the video and summarize the speech.").strip()
    fps = _parse_float(request.form.get("fps"), 1.0, 0.01, 30.0)
    max_frames = _parse_int(request.form.get("max_frames"), 32, 4, 128)
    total_pixels = _parse_int(request.form.get("total_pixels"), 262144, 4096, 25165824)
    context = _parse_int(request.form.get("context"), DEFAULT_CONTEXT, 2048, 131072)
    threads = _parse_int(request.form.get("threads"), 0, 0, 64)
    max_tokens = _parse_int(request.form.get("max_tokens"), 512, 32, 4096)
    with_audio = str(request.form.get("audio", "1")).strip().lower() not in ("0", "false", "no")

    if not _lock.acquire(blocking=False):
        return jsonify({"error": "busy"}), 503

    suffix = Path(upload.filename or "clip.mp4").suffix or ".mp4"
    workdir = tempfile.mkdtemp(prefix="wemm-")
    source = Path(workdir) / f"input{suffix}"
    output = Path(workdir) / "result.json"
    try:
        source.write_bytes(data)
        command = [
            BIN,
            "--model", MODEL,
            "--mmproj", MMPROJ,
            "--audio-proj", AUDIO,
            "--video-audio" if with_audio else "--video", str(source),
            "--prompt", prompt,
            "--output", str(output),
            "--context", str(context),
            "--fps", str(fps),
            "--max-frames", str(max_frames),
            "--total-pixels", str(total_pixels),
            "--max-new-tokens", str(max_tokens),
            "--gpu-layers", str(GPU_LAYERS),
        ]
        if threads:
            command += ["--threads", str(threads)]

        logger.info("understand: %s bytes, fps=%s frames=%s ctx=%s audio=%s", len(data), fps, max_frames, context, with_audio)
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        # The lock is already held for this request; a second acquire here
        # would deadlock (threading.Lock is not reentrant).
        _active["process"] = process
        _active["cancelled"] = False
        try:
            _, stderr = process.communicate(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _terminate(process)
            return jsonify({"error": "timeout", "timeout_s": TIMEOUT_S}), 504
        finally:
            _active["process"] = None

        if _active.get("cancelled"):
            return jsonify({"error": "cancelled"}), 499
        if process.returncode != 0 or not output.is_file():
            logger.warning("understand failed (%s): %s", process.returncode, (stderr or "")[-800:])
            return jsonify({"error": "failed", "detail": (stderr or "")[-800:]}), 500

        result = json.loads(output.read_text(encoding="utf-8"))
        return jsonify({
            "text": result.get("text") or "",
            "seconds": result.get("seconds"),
            "prefill_seconds": result.get("prefill_seconds"),
            "input_tokens": result.get("input_tokens"),
            "finish_reason": result.get("finish_reason"),
        })
    finally:
        _lock.release()
        for path in (source, output):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            Path(workdir).rmdir()


@app.post("/cancel")
def cancel():
    """Kill the running child; the request itself answers 499."""
    with _lock:
        process = _active.get("process")
        _active["cancelled"] = True
    if not process:
        return jsonify({"status": "idle"})
    _terminate(process)
    return jsonify({"status": "cancelled"})


def _terminate(process: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("WEMM_PORT", "8020")), threaded=True)
