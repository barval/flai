"""Idle unloading for optional CPU sidecars (svg-trace, Whisper, crawler).

The three containers keep a model or a browser resident after the last request.
An optional idle timeout stops the container (``docker stop``) when nothing used
it for the configured seconds; the next real use starts it again through the
Docker socket the web container already mounts. The container is only a process
boundary: stopping it loses no data and changes no output, only the first request
after a long pause pays the cold start.

The service is opt-in per sidecar through ``*_IDLE_TIMEOUT_S`` (seconds, 0 =
never stop). Redis keeps the last-use timestamp and a busy flag (set around an
actual request) so a watcher thread in the web process cannot stop a container
while a trace/transcription/crawl is in flight.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

import requests
from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 60.0
WAKE_TIMEOUT_S = 60.0
_KEY_LAST_USED = "sidecar:last_used:{}"
_KEY_BUSY = "sidecar:busy:{}"
_KEY_IDLE = "sidecar:idle:{}"
_KEY_TTL_S = 30 * 24 * 3600
_BUSY_TTL_S = 7200
_STOP_GRACE_S = 5

# container is a name or a callable taking the Flask app (Whisper has two
# containers: flai-whisper for CPU and flai-whisper-gpu for the CUDA profile).
_SPECS: dict[str, dict[str, Any]] = {
    "svg-trace": {
        "container": "flai-svg-trace",
        "timeout_key": "SVG_TRACE_IDLE_TIMEOUT_S",
        "url_key": "SVG_TRACE_URL",
        "health_path": "/health",
    },
    "whisper": {
        "container": lambda app: "flai-whisper-gpu" if app.config.get("WHISPER_GPU") else "flai-whisper",
        "timeout_key": "WHISPER_IDLE_TIMEOUT_S",
        "url_key": "WHISPER_API_URL",
        "health_path": "/docs",
    },
    "crawler": {
        "container": "flai-crawler",
        "timeout_key": "CRAWLER_IDLE_TIMEOUT_S",
        "url_key": "CRAWLER_URL",
        "health_path": "/health",
    },
}


def _resolve_app(app: Any = None) -> Any:
    if app is not None:
        return app
    if has_app_context():
        return current_app._get_current_object()  # type: ignore[attr-defined]  # noqa: SLF001
    return None


def _shared_redis(app: Any) -> Any:
    """The queue's long-lived Redis client, when the app has one."""
    if app is None:
        return None
    queue = getattr(app, "request_queue", None)
    return getattr(queue, "redis", None) if queue is not None else None


def _ephemeral_redis(app: Any) -> Any:
    """Short-lived client for startup checks before the queue object exists."""
    config = getattr(app, "config", None)
    if config is None or not hasattr(config, "get"):
        return None
    url = config.get("REDIS_URL")
    if not url:
        return None
    try:
        import redis as redis_lib

        return redis_lib.from_url(
            url,
            decode_responses=True,
            socket_timeout=1,
            socket_connect_timeout=1,
        )
    except Exception:  # noqa: BLE001 — Redis is optional for a startup probe
        return None


def _redis_for_read(app: Any) -> tuple[Any, Any]:
    """Return ``(client, owned)``; ``owned`` is a client the caller must close."""
    shared = _shared_redis(app)
    if shared is not None:
        return shared, None
    client = _ephemeral_redis(app)
    return client, client


def _client_container(app: Any, name: str) -> str:
    spec = _SPECS[name]
    container = spec["container"]
    return str(container(app) if callable(container) else container)


def _ready_url(app: Any, name: str) -> str | None:
    config = getattr(app, "config", None)
    if config is None or not hasattr(config, "get"):
        return None
    spec = _SPECS[name]
    if name == "whisper":
        value = str(config.get("WHISPER_API_URL") or "").strip()
        if value:
            base = value.replace("/asr", "").rstrip("/")
        else:
            host = "flai-whisper-gpu" if config.get("WHISPER_GPU") else "flai-whisper"
            base = f"http://{host}:9000"
        return f"{base}{spec['health_path']}"
    value = str(config.get(spec["url_key"]) or "").strip().rstrip("/")
    if not value:
        return None
    return f"{value}{spec['health_path']}"


def is_sidecar_idled(name: str, app: Any = None) -> bool:
    """True when this sidecar was stopped by the idle watcher on purpose."""
    resolved = _resolve_app(app)
    if resolved is None:
        return False
    client, owned = _redis_for_read(resolved)
    if client is None:
        return False
    try:
        value = client.exists(_KEY_IDLE.format(name))
        return bool(value) if isinstance(value, (bool, int)) else False
    except Exception:  # noqa: BLE001 — availability must never fail on Redis
        return False
    finally:
        if owned is not None:
            with suppress(Exception):
                owned.close()


def clear_idle_marker(name: str, app: Any = None) -> None:
    resolved = _resolve_app(app)
    if resolved is None:
        return
    client, owned = _redis_for_read(resolved)
    if client is None:
        return
    try:
        client.delete(_KEY_IDLE.format(name))
    except Exception:  # noqa: BLE001
        pass
    finally:
        if owned is not None:
            with suppress(Exception):
                owned.close()


def _touch(redis_client: Any, name: str, busy: bool = False) -> None:
    now = str(time.time())
    last_key = _KEY_LAST_USED.format(name)
    busy_key = _KEY_BUSY.format(name)
    try:
        pipe = redis_client.pipeline()
        pipe.set(last_key, now, ex=_KEY_TTL_S)
        if busy:
            pipe.set(busy_key, "1", ex=_BUSY_TTL_S)
        pipe.execute()
    except Exception:  # noqa: BLE001 — tracking is best effort
        pass


@contextmanager
def sidecar_activity(name: str) -> Iterator[None]:
    """Mark a sidecar busy for the duration of one real request."""
    app = _resolve_app()
    redis_client = _shared_redis(app)
    if redis_client is None:
        yield
        return
    _touch(redis_client, name, busy=True)
    try:
        yield
    finally:
        with suppress(Exception):
            redis_client.delete(_KEY_BUSY.format(name))
        _touch(redis_client, name)


def _container_state(container: str) -> str:
    """'running', 'stopped' or 'missing' (also on a host without Docker CLI)."""
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", container],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return "missing"
    if result.returncode != 0:
        return "missing"
    return "running" if result.stdout.strip() == "true" else "stopped"


def _docker_control(action: str, container: str, timeout: float = 30.0) -> bool:
    command = ["docker", action]
    if action == "stop":
        command += ["--time", str(_STOP_GRACE_S)]
    command.append(container)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        logger.debug(f"sidecar-idle: docker {action} {container} failed: {exc}")
        return False
    if result.returncode != 0:
        logger.debug(f"sidecar-idle: docker {action} {container} rc={result.returncode}: {result.stderr.strip()}")
        return False
    return True


def _http_ok(url: str | None) -> bool:
    if not url:
        return False
    try:
        response = requests.get(url, timeout=2)
        try:
            return response.status_code == 200
        finally:
            response.close()
    except (requests.RequestException, OSError):
        return False


def ensure_sidecar_running(name: str, timeout: float = WAKE_TIMEOUT_S, app: Any = None) -> bool:
    """Start an idle-stopped container on demand and wait for its health URL.

    Returns True when the sidecar is already up or started successfully. Without
    a Flask app context (CLI, unit tests) it is a no-op: there is nothing to
    control and the caller's normal availability check decides.
    """
    resolved = _resolve_app(app)
    if resolved is None:
        return True
    url = _ready_url(resolved, name)
    if url and _http_ok(url):
        clear_idle_marker(name, app=resolved)
        return True

    container = _client_container(resolved, name)
    state = _container_state(container)
    if state == "stopped":
        logger.info(f"sidecar-idle: starting {name} ({container}) on demand")
        if not _docker_control("start", container, timeout=30):
            return False
    elif state != "running":
        return False

    if not url:
        clear_idle_marker(name, app=resolved)
        return True

    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        if _http_ok(url):
            clear_idle_marker(name, app=resolved)
            logger.info(f"sidecar-idle: {name} is ready after wake")
            return True
        time.sleep(0.5)
    logger.warning(f"sidecar-idle: {name} did not become ready within {timeout:.0f}s")
    return False


def _check_once(app: Any) -> None:
    """Stop every configured sidecar whose idle time exceeded its timeout."""
    redis_client = _shared_redis(app)
    if redis_client is None:
        return
    for name, spec in _SPECS.items():
        try:
            timeout = int(app.config.get(spec["timeout_key"], 0) or 0)
        except (TypeError, ValueError):
            continue
        if timeout <= 0:
            continue
        container = _client_container(app, name)
        if _container_state(container) != "running":
            continue
        last_key = _KEY_LAST_USED.format(name)
        try:
            busy = redis_client.exists(_KEY_BUSY.format(name))
            if busy is True or (isinstance(busy, int) and busy):
                continue
            last = redis_client.get(last_key)
        except Exception:  # noqa: BLE001 — a Redis hiccup skips this tick
            continue
        if last is None:
            _touch(redis_client, name)
            continue
        try:
            idle_s = time.time() - float(last)
        except (TypeError, ValueError):
            _touch(redis_client, name)
            continue
        if idle_s < timeout:
            continue
        if _docker_control("stop", container):
            with suppress(Exception):
                redis_client.set(_KEY_IDLE.format(name), str(time.time()), ex=_KEY_TTL_S)
            logger.info(f"sidecar-idle: stopped {name} ({container}) after {idle_s:.0f}s idle")


def _idle_loop(app: Any, stop: threading.Event) -> None:
    if stop.wait(POLL_INTERVAL_S):
        return
    while not stop.is_set():
        try:
            _check_once(app)
        except Exception:  # noqa: BLE001 — the watcher must never kill the app
            logger.exception("sidecar-idle: watcher tick failed")
        if stop.wait(POLL_INTERVAL_S):
            return


def start_sidecar_idle_watcher(app: Any) -> None:
    """Start the daemon that stops idle optional sidecars."""
    running = getattr(app, "_sidecar_idle_thread", None)
    if isinstance(running, threading.Thread) and running.is_alive():
        return
    stop = threading.Event()
    app._sidecar_idle_stop = stop
    thread = threading.Thread(target=_idle_loop, args=(app, stop), daemon=True, name="sidecar-idle")
    app._sidecar_idle_thread = thread
    thread.start()
    logger.info("sidecar-idle: watcher started (every %ss)", int(POLL_INTERVAL_S))


def stop_sidecar_idle_watcher(app: Any, timeout: float = 5.0) -> bool:
    stop = getattr(app, "_sidecar_idle_stop", None)
    thread = getattr(app, "_sidecar_idle_thread", None)
    if isinstance(stop, threading.Event):
        stop.set()
    if isinstance(thread, threading.Thread) and thread.is_alive():
        thread.join(timeout=timeout)
        return not thread.is_alive()
    return True
