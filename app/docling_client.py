"""Client for the optional Docling sidecar.

The sidecar turns complex PDF/DOCX files into structured Markdown. Every failure
is non-fatal: the caller falls back to the built-in extraction path, so a stopped
or misconfigured container never breaks document indexing.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests
from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

AVAILABILITY_TTL_S = 30
HEALTH_TIMEOUT_S = 1.0
_available: tuple[float, bool] | None = None


def _setting(key: str, default: Any) -> Any:
    if has_app_context():
        return current_app.config.get(key, default)
    raw = os.getenv(key)
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return raw


def reset_availability_cache() -> None:
    global _available
    _available = None


def _base_url() -> str:
    return str(_setting("DOCLING_URL", "") or "").strip().rstrip("/")


def _auth() -> dict[str, str]:
    token = str(_setting("DOCLING_API_TOKEN", "") or "")
    return {"Authorization": f"Bearer {token}"} if token else {}


def enabled() -> bool:
    return bool(_setting("DOCLING_ENABLED", False)) and bool(_base_url())


def _probe() -> bool:
    try:
        response = requests.get(f"{_base_url()}/health", headers=_auth(), timeout=HEALTH_TIMEOUT_S)
    except requests.RequestException as exc:
        logger.debug(f"docling health check failed: {exc}")
        return False
    return response.status_code == 200 and bool((response.json() or {}).get("ok"))


def available(ttl_s: int = AVAILABILITY_TTL_S) -> bool:
    """Whether Docling is enabled and currently answering."""
    global _available
    if not enabled():
        return False
    now = time.monotonic()
    if _available is not None and (now - _available[0]) < ttl_s:
        return _available[1]
    verdict = _probe()
    _available = (now, verdict)
    return verdict


def convert_document(file_path: str, timeout: float | None = None) -> str | None:
    """Convert one document to Markdown, or return None to use the fallback."""
    if not enabled():
        return None
    limit = timeout if timeout is not None else float(_setting("DOCLING_TIMEOUT_S", 300) or 300)
    try:
        with open(file_path, "rb") as handle:
            response = requests.post(
                f"{_base_url()}/convert",
                files={"file": (os.path.basename(file_path), handle)},
                headers=_auth(),
                timeout=limit,
            )
    except OSError as exc:
        logger.warning(f"docling could not read {os.path.basename(file_path)}: {exc}")
        return None
    except requests.RequestException as exc:
        logger.warning(f"docling conversion failed: {exc}")
        return None
    if response.status_code != 200:
        logger.warning(f"docling rejected {os.path.basename(file_path)} ({response.status_code})")
        return None
    try:
        payload = response.json() or {}
    except ValueError:
        logger.warning("docling returned a non-JSON response")
        return None
    if not payload.get("ok"):
        logger.warning(f"docling conversion failed: {str(payload.get('error') or 'unknown error')[:200]}")
        return None
    markdown = str(payload.get("markdown") or "").strip()
    if not markdown:
        return None
    return markdown
