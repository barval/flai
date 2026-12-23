"""The code interpreter sidecar: run user code in an isolated CPU workspace.

Each request gets a fresh temporary directory, runs the script as an unprivileged
user with CPU/memory/file-size limits, and returns stdout, stderr and the files
the script created in its working directory. The container itself has no route
to the internet, PostgreSQL or Redis; the HTTP server is only reachable by the
web container on the internal code-interpreter network.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from flask import Flask, jsonify, request

APP_TOKEN = os.getenv("CODE_INTERPRETER_API_TOKEN", "")
MAX_CODE_CHARS = int(os.getenv("CODE_INTERPRETER_MAX_CODE_CHARS", "200000"))
MAX_INPUT_FILES = int(os.getenv("CODE_INTERPRETER_MAX_FILES", "10"))
MAX_INPUT_BYTES = int(os.getenv("CODE_INTERPRETER_MAX_INPUT_MB", "50")) * 1024 * 1024
MAX_OUTPUT_CHARS = int(os.getenv("CODE_INTERPRETER_MAX_OUTPUT_CHARS", "40000"))
MAX_OUTPUT_FILE_BYTES = int(os.getenv("CODE_INTERPRETER_MAX_FILE_MB", "10")) * 1024 * 1024
MAX_OUTPUT_TOTAL_BYTES = int(os.getenv("CODE_INTERPRETER_MAX_OUTPUT_MB", "25")) * 1024 * 1024
MEMORY_MB = int(os.getenv("CODE_INTERPRETER_MEMORY_MB", "1024"))
FILE_SIZE_MB = int(os.getenv("CODE_INTERPRETER_FILE_SIZE_MB", "20"))
OUTPUT_EXTENSIONS = {".png", ".svg", ".csv", ".xlsx", ".json", ".txt", ".md"}
RESERVED_NAMES = {"script.py", "stdout.txt", "stderr.txt"}
MAX_FILENAME_CHARS = 120


class InterpreterError(ValueError):
    """A request this container refuses before starting Python."""


def _safe_name(raw: object) -> str:
    name = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '\x00/\\"\'')
    name = name.strip().strip(".")
    if not name:
        raise InterpreterError("a file name is empty")
    if len(name) > MAX_FILENAME_CHARS:
        stem, suffix = os.path.splitext(name)
        name = stem[: max(1, MAX_FILENAME_CHARS - len(suffix))] + suffix
    return name


def _decode_files(payload: object) -> dict[str, bytes]:
    if payload in (None, ""):
        return {}
    if not isinstance(payload, list):
        raise InterpreterError("files must be a list")
    if len(payload) > MAX_INPUT_FILES:
        raise InterpreterError(f"at most {MAX_INPUT_FILES} input files are accepted")
    result: dict[str, bytes] = {}
    total = 0
    for item in payload:
        if not isinstance(item, dict):
            raise InterpreterError("each input file must be an object")
        name = _safe_name(item.get("name"))
        if name in result or name in RESERVED_NAMES:
            raise InterpreterError(f"duplicate or reserved input file name: {name}")
        try:
            data = base64.b64decode(str(item.get("content_b64") or ""), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise InterpreterError(f"invalid base64 content for {name}") from exc
        total += len(data)
        if total > MAX_INPUT_BYTES:
            raise InterpreterError("the input files are too large")
        result[name] = data
    return result


def _limits(timeout_s: float) -> None:
    """Apply resource ceilings in the child before exec."""
    cpu = max(1, int(timeout_s) + 1)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    if MEMORY_MB > 0:
        limit = MEMORY_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    fsize = max(1, FILE_SIZE_MB) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))


def _read_text(path: str, limit: int) -> str:
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    if len(data) > limit:
        text = text[:limit] + "\n… output truncated"
    return text


def _collect_outputs(folder: str, inputs: dict[str, bytes]) -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    total = 0
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return files
    for name in entries:
        if name in RESERVED_NAMES or name in inputs or name.startswith("."):
            continue
        extension = os.path.splitext(name)[1].lower()
        if extension not in OUTPUT_EXTENSIONS:
            continue
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if size > MAX_OUTPUT_FILE_BYTES or total + size > MAX_OUTPUT_TOTAL_BYTES:
            continue
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        total += len(data)
        files.append(
            {
                "name": name,
                "mime": _mime_for(extension),
                "content_b64": base64.b64encode(data).decode("ascii"),
                "size": size,
            }
        )
        if len(files) >= MAX_INPUT_FILES:
            break
    return files


def _mime_for(extension: str) -> str:
    return {
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".csv": "text/csv",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".json": "application/json",
        ".txt": "text/plain",
        ".md": "text/markdown",
    }.get(extension, "application/octet-stream")


def execute(payload: dict) -> dict:
    code = str(payload.get("code") or "")
    if not code.strip():
        raise InterpreterError("the code is empty")
    if len(code) > MAX_CODE_CHARS:
        raise InterpreterError(f"the code is too long (maximum {MAX_CODE_CHARS} characters)")
    try:
        timeout_s = float(payload.get("timeout_s") or 60)
    except (TypeError, ValueError) as exc:
        raise InterpreterError("timeout_s must be a number") from exc
    timeout_s = max(1.0, min(timeout_s, 600.0))
    inputs = _decode_files(payload.get("files"))

    workspace = tempfile.mkdtemp(prefix="flai-code-", dir="/tmp")
    started = time.monotonic()
    try:
        for name, data in inputs.items():
            with open(os.path.join(workspace, name), "wb") as handle:
                handle.write(data)
        script_path = os.path.join(workspace, "script.py")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(code)
        stdout_path = os.path.join(workspace, "stdout.txt")
        stderr_path = os.path.join(workspace, "stderr.txt")
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": workspace,
            "TMPDIR": workspace,
            "MPLBACKEND": "Agg",
            "MPLCONFIGDIR": os.path.join(workspace, ".mplconfig"),
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
        }
        timed_out = False
        with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
            process = subprocess.Popen(
                [sys.executable, "-I", script_path],
                cwd=workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
                preexec_fn=lambda: _limits(timeout_s),
            )
            try:
                exit_code = process.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
                process.wait()
                exit_code = 124
        stdout = _read_text(stdout_path, MAX_OUTPUT_CHARS)
        stderr = _read_text(stderr_path, MAX_OUTPUT_CHARS)
        if timed_out:
            note = f"execution timed out after {timeout_s:g} s"
            stderr = (stderr + "\n" + note).strip()
        return {
            "ok": True,
            "exit_code": int(exit_code),
            "stdout": stdout,
            "stderr": stderr,
            "duration": round(time.monotonic() - started, 2),
            "files": _collect_outputs(workspace, inputs),
            "timed_out": timed_out,
        }
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


app = Flask(__name__)


@app.before_request
def _require_token():
    if not APP_TOKEN:
        return jsonify({"ok": False, "error": "token is not configured"}), 503
    header = request.headers.get("Authorization", "")
    if not hmac.compare_digest(header, f"Bearer {APP_TOKEN}"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


@app.get("/health")
def health():
    return jsonify({"ok": True, "runtime": "python", "python": sys.version.split()[0]})


@app.post("/run")
def run():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "JSON body required"}), 400
    try:
        result = execute(payload)
    except InterpreterError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001 - an execution failure is a sentence
        app.logger.exception("code interpreter failed")
        return jsonify({"ok": False, "error": str(exc) or "execution failed"}), 500
    return jsonify(result)
