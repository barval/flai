"""The code interpreter sidecar's client: health, execution, quotas and audit."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from typing import Any

import requests
from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

AVAILABILITY_TTL_S = 30
HEALTH_TIMEOUT_S = 1.0
AUDIT_KEY = "code:audit"
AUDIT_MAX = 500
AUDIT_TTL_S = 86_400

_available: tuple[float, bool] | None = None


class CodeInterpreterError(RuntimeError):
    """The sidecar could not execute the request."""


def _setting(key: str, default: Any) -> Any:
    if has_app_context():
        return current_app.config.get(key, default)
    raw = os.getenv(key)
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        try:
            return int(raw)
        except ValueError:
            return default
    return raw


def reset_availability_cache() -> None:
    global _available
    _available = None


def _base_url() -> str:
    return str(_setting("CODE_INTERPRETER_URL", "") or "").strip().rstrip("/")


def _auth() -> dict[str, str]:
    token = str(_setting("CODE_INTERPRETER_API_TOKEN", "") or "")
    return {"Authorization": f"Bearer {token}"} if token else {}


def enabled() -> bool:
    return bool(_setting("CODE_INTERPRETER_ENABLED", False)) and bool(_base_url())


def _probe() -> bool:
    try:
        response = requests.get(f"{_base_url()}/health", headers=_auth(), timeout=HEALTH_TIMEOUT_S)
    except requests.RequestException as exc:
        logger.debug(f"code interpreter health check failed: {exc}")
        return False
    return response.status_code == 200 and bool((response.json() or {}).get("ok"))


def available(ttl_s: int = AVAILABILITY_TTL_S) -> bool:
    """Whether the sidecar is enabled and answering."""
    global _available
    if not enabled():
        return False
    now = time.monotonic()
    if _available is not None and (now - _available[0]) < ttl_s:
        return _available[1]
    verdict = _probe()
    _available = (now, verdict)
    return verdict


def timeout_s() -> float:
    return max(1.0, float(_setting("CODE_INTERPRETER_TIMEOUT_S", 60) or 60))


def run(code: str, files: list[dict[str, str]] | None = None, timeout: float | None = None) -> dict[str, Any]:
    """Execute one script on the sidecar. Raises ``CodeInterpreterError``."""
    if not enabled():
        raise CodeInterpreterError("the code interpreter is not configured")
    limit = timeout if timeout is not None else timeout_s()
    payload = {"code": code, "files": files or [], "timeout_s": limit}
    try:
        response = requests.post(
            f"{_base_url()}/run",
            json=payload,
            headers=_auth(),
            timeout=limit + 15,
        )
    except requests.RequestException as exc:
        raise CodeInterpreterError(f"the code interpreter did not answer: {exc}") from exc
    if response.status_code != 200:
        detail = ""
        with contextlib.suppress(ValueError):
            detail = str((response.json() or {}).get("error") or "")
        raise CodeInterpreterError(detail or f"the code interpreter returned HTTP {response.status_code}")
    try:
        answer = response.json() or {}
    except ValueError as exc:
        raise CodeInterpreterError("the code interpreter returned a non-JSON answer") from exc
    if not answer.get("ok"):
        raise CodeInterpreterError(str(answer.get("error") or "execution failed"))
    return answer


# ── quotas and audit ──────────────────────────────────────────────────────────


def _redis(app: Any = None) -> Any:
    owner = app
    if owner is None and has_app_context():
        owner = current_app
    queue = getattr(owner, "request_queue", None)
    return getattr(queue, "redis", None) if queue is not None else None


def _day() -> str:
    try:
        from app.utils import get_current_time_in_timezone_for_db

        return str(get_current_time_in_timezone_for_db() or "")[:10]
    except Exception:
        import datetime

        return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")


def daily_limit(app: Any = None) -> int:
    raw = app.config.get("CODE_INTERPRETER_DAILY_RUNS", 100) if app is not None else _setting(
        "CODE_INTERPRETER_DAILY_RUNS", 100
    )
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 100


def quota_allowed(app: Any, login: str) -> tuple[bool, int, int]:
    """Return (allowed, used, limit); 0 disables the daily ceiling."""
    limit = daily_limit(app)
    if limit <= 0 or not login:
        return True, 0, limit
    client = _redis(app)
    if client is None:
        return True, 0, limit
    try:
        used = int(client.get(f"code:daily:{login}:{_day()}") or 0)
    except Exception:
        return True, 0, limit
    return used < limit, used, limit


def charge_run(app: Any, login: str) -> None:
    if not login:
        return
    client = _redis(app)
    if client is None:
        return
    key = f"code:daily:{login}:{_day()}"
    try:
        client.incr(key)
        client.expire(key, 2 * 24 * 3600)
    except Exception as exc:  # noqa: BLE001 - a broken counter must not block a paid-for call
        logger.warning(f"code interpreter quota counter failed: {exc}")


def record_call(
    app: Any,
    login: str,
    exit_code: int,
    seconds: float,
    files_written: int,
    timed_out: bool = False,
) -> None:
    client = _redis(app)
    if client is None:
        return
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "login": login,
        "exit_code": int(exit_code),
        "seconds": round(float(seconds), 2),
        "files_written": int(files_written),
        "timed_out": bool(timed_out),
    }
    try:
        client.lpush(AUDIT_KEY, json.dumps(entry, ensure_ascii=False))
        client.ltrim(AUDIT_KEY, 0, AUDIT_MAX - 1)
        client.expire(AUDIT_KEY, AUDIT_TTL_S)
    except Exception as exc:  # noqa: BLE001 - best effort by design
        logger.warning(f"code interpreter audit write failed: {exc}")


def recent_calls(limit: int = 50, app: Any = None) -> list[dict[str, Any]]:
    client = _redis(app)
    if client is None:
        return []
    try:
        raw = client.lrange(AUDIT_KEY, 0, max(0, limit - 1)) or []
    except Exception:
        return []
    entries = []
    for item in raw:
        try:
            entries.append(json.loads(item))
        except (TypeError, ValueError):
            continue
    return entries
