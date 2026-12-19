# app/update_check.py
"""Read-only release check for the admin panel.

Only an explicit admin button calls this; there is no background polling and no
telemetry. The result is cached in-process and the GitHub API failure is returned
as data rather than an exception.
"""

from __future__ import annotations

import re
import time
from typing import Any

import requests

RELEASES_URL = "https://api.github.com/repos/barval/flai/releases/latest"
TAGS_URL = "https://api.github.com/repos/barval/flai/tags?per_page=1"
CACHE_TTL_S = 6 * 3600
FAILURE_TTL_S = 600
_TIMEOUT_S = 5

_cache: dict[str, Any] = {"at": 0.0, "data": None}


def _version_tuple(value: str) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(value or ""))
    if not match:
        return ()
    return tuple(int(part or 0) for part in match.groups())


def _normalize_tag(value: str) -> str:
    match = re.search(r"(\d+\.\d+(?:\.\d+)?)", str(value or ""))
    return match.group(1) if match else ""


def _fetch_latest_release() -> tuple[str, str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "flai-update-check"}
    response = requests.get(RELEASES_URL, headers=headers, timeout=_TIMEOUT_S)
    if response.status_code == 200:
        payload = response.json()
        tag = _normalize_tag(payload.get("tag_name") or payload.get("name") or "")
        url = str(payload.get("html_url") or "")
        if tag and url.startswith(("https://", "http://")):
            return tag, url
    response = requests.get(TAGS_URL, headers=headers, timeout=_TIMEOUT_S)
    if response.status_code == 200:
        payload = response.json()
        if isinstance(payload, list) and payload:
            tag = _normalize_tag(payload[0].get("name") or "")
            url = f"https://github.com/barval/flai/releases/tag/{tag}" if tag else ""
            if tag:
                return tag, url
    raise RuntimeError("release endpoint unavailable")


def check_for_update(current_version: str, *, force: bool = False) -> dict[str, Any]:
    """Return the newest published release compared with ``current_version``."""
    from flask import current_app

    now = time.time()
    cached = _cache.get("data")
    ttl = CACHE_TTL_S if cached and not cached.get("error") else FAILURE_TTL_S
    if not force and cached and now - float(_cache.get("at") or 0) < ttl:
        return {**cached, "current": current_version}
    try:
        latest, url = _fetch_latest_release()
        current = _version_tuple(current_version)
        newest = _version_tuple(latest)
        data = {
            "current": current_version,
            "latest": latest,
            "update_available": bool(newest and current and newest > current),
            "url": url,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - a check failure is reported, not raised
        current_app.logger.warning(f"Update check failed: {exc}")
        data = {
            "current": current_version,
            "latest": None,
            "update_available": False,
            "url": "",
            "error": "unavailable",
        }
    _cache["at"] = now
    _cache["data"] = data
    return dict(data)
