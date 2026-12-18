"""Daily per-account caps for document indexing and scanned-page OCR.

Raising the document quota to 1000 per user made the cost of indexing visible:
a scanned PDF can run dozens of vision-OCR pages under the GPU lock, and an
account that uploads hundreds of files would occupy the card for hours. Two
Redis daily counters bound that work per login: documents submitted for
indexing and pages sent through vision OCR. ``0`` disables either ceiling; the
keys expire after two days, so a new day starts from zero. Indexing remains the
lowest-priority slow-queue work (class 5), so waiting media requests go first.
"""

from __future__ import annotations

from typing import Any

_TTL_S = 2 * 24 * 3600


def _redis(app: Any) -> Any:
    queue = getattr(app, "request_queue", None)
    return getattr(queue, "redis", None) if queue is not None else None


def _day(app: Any) -> str:
    try:
        from app.utils import get_current_time_in_timezone_for_db

        return str(get_current_time_in_timezone_for_db(app) or "")[:10]
    except Exception:
        import datetime

        return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")


def _limit(app: Any, key: str, default: int) -> int:
    value = app.config.get(key)
    if value is None:
        try:
            from app.config import setting

            value = setting(key, default)
        except Exception:
            value = default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _used(redis_client: Any, key: str) -> int:
    if redis_client is None:
        return 0
    try:
        return int(redis_client.get(key) or 0)
    except Exception:
        return 0


def daily_document_limit(app: Any) -> int:
    return _limit(app, "INDEX_DAILY_LIMIT", 100)


def document_used(app: Any, login: str) -> int:
    if not login:
        return 0
    return _used(_redis(app), f"index:daily:documents:{login}:{_day(app)}")


def document_quota_allowed(app: Any, login: str) -> tuple[bool, int, int]:
    limit = daily_document_limit(app)
    if limit <= 0 or not login:
        return True, 0, limit
    used = document_used(app, login)
    return used < limit, used, limit


def charge_document(app: Any, login: str) -> int:
    if not login:
        return 0
    redis_client = _redis(app)
    if redis_client is None:
        return 0
    key = f"index:daily:documents:{login}:{_day(app)}"
    try:
        total = int(redis_client.incr(key))
        redis_client.expire(key, _TTL_S)
        return total
    except Exception:
        return 0


def daily_ocr_page_limit(app: Any) -> int:
    return _limit(app, "OCR_DAILY_PAGES", 100)


def ocr_page_quota_allowed(app: Any, login: str) -> tuple[bool, int, int]:
    limit = daily_ocr_page_limit(app)
    if limit <= 0 or not login:
        return True, 0, limit
    used = _used(_redis(app), f"index:daily:ocr:{login}:{_day(app)}")
    return used < limit, used, limit


def charge_ocr_page(app: Any, login: str) -> bool:
    """Count one OCR page; False when today's quota is already spent."""
    if not login:
        return True
    limit = daily_ocr_page_limit(app)
    if limit <= 0:
        return True
    redis_client = _redis(app)
    if redis_client is None:
        return True
    key = f"index:daily:ocr:{login}:{_day(app)}"
    try:
        used = int(redis_client.get(key) or 0)
        if used >= limit:
            return False
        redis_client.incr(key)
        redis_client.expire(key, _TTL_S)
        return True
    except Exception:
        return True


def limits_snapshot(app: Any, login: str) -> dict[str, dict[str, int]]:
    """Current usage for the help checks (read-only)."""
    doc_limit = daily_document_limit(app)
    ocr_limit = daily_ocr_page_limit(app)
    redis_client = _redis(app)
    day = _day(app)
    return {
        "documents": {
            "used": _used(redis_client, f"index:daily:documents:{login}:{day}"),
            "limit": doc_limit,
        },
        "ocr_pages": {
            "used": _used(redis_client, f"index:daily:ocr:{login}:{day}"),
            "limit": ocr_limit,
        },
    }
