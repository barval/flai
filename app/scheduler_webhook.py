"""Deliver a scheduler firing to an external webhook.

The two system chats are where FLAI shows a reminder; they cannot reach a person
who is not looking at FLAI. A webhook is the smallest channel that can: no
credentials of ours, no third-party account, and the receiver decides what to do
with the payload.

A delivery is best effort on purpose. The message is already written when this
runs, so a receiver that is down must never lose the reminder or fail the tick —
the failure is logged and the chat still holds the text.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

import requests

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0


def _setting(key: str, default: Any = None) -> Any:
    """Read a panel setting; the module stays importable without an app context."""
    from app.config import setting

    return setting(key, default)


def build_payload(item: dict, text: str, message_id: int) -> dict[str, Any]:
    """The JSON a receiver gets. Stable field names, no rendered markup."""
    return {
        "event": "scheduler",
        "kind": str(item.get("kind") or "reminder"),
        "user": str(item.get("user_id") or ""),
        "item_id": str(item.get("id") or ""),
        "title": str(item.get("title") or ""),
        "text": text,
        "message_id": message_id,
        "fired_at": datetime.now(UTC).isoformat(),
    }


RETRY_DELAYS_S = (0.0, 1.0, 4.0)
DEAD_LETTER_KEY = "scheduler:webhook:dead_letter"
DEAD_LETTER_CAP = 100


def sign(secret: str, body: bytes) -> str:
    """``sha256=<hex>`` over the exact bytes sent, so a receiver can verify them."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _endpoint(item: dict) -> tuple[str, str]:
    """The destination for this delivery: the account's own, else the setting."""
    login = str(item.get("user_id") or "")
    try:
        from app.user_webhooks import get_webhook

        own = get_webhook(login)
    except Exception as exc:  # noqa: BLE001 - a lookup failure falls back to the setting
        logger.warning("scheduler webhook: cannot read the account destination: %s", exc)
        own = None
    if own:
        return own
    return (
        str(_setting("SCHEDULER_WEBHOOK_URL", "") or "").strip(),
        str(_setting("SCHEDULER_WEBHOOK_SECRET", "") or ""),
    )


def _post(url: str, secret: str, body: bytes) -> bool:
    """One attempt, with the timestamp covered by the signature."""
    timestamp = str(int(datetime.now(UTC).timestamp()))
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "FLAI-scheduler/1",
        "X-FLAI-Timestamp": timestamp,
    }
    if secret:
        headers["X-FLAI-Signature"] = sign(secret, timestamp.encode("utf-8") + b"." + body)
    try:
        resp = requests.post(url, data=body, headers=headers, timeout=TIMEOUT_S)
        if 200 <= resp.status_code < 300:
            logger.info("scheduler webhook delivered (%s)", resp.status_code)
            return True
        logger.warning("scheduler webhook answered %s", resp.status_code)
    except Exception as exc:  # noqa: BLE001 - a receiver that is down is not our failure
        logger.warning("scheduler webhook failed: %s", exc)
    return False


def _push_dead_letter(url: str, body: bytes, attempts: int) -> None:
    """Keep a delivery that never landed, bounded, for an administrator to see."""
    try:
        from app.api_bridge import get_redis_client

        client = get_redis_client()
        try:
            entry = json.dumps(
                {
                    "url": url,
                    "attempts": attempts,
                    "failed_at": datetime.now(UTC).isoformat(),
                    "body": body.decode("utf-8", errors="replace")[:4000],
                },
                ensure_ascii=False,
            )
            pipe = client.pipeline()
            pipe.lpush(DEAD_LETTER_KEY, entry)
            pipe.ltrim(DEAD_LETTER_KEY, 0, DEAD_LETTER_CAP - 1)
            pipe.execute()
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001 - the dead letter is a convenience, not a duty
        logger.warning("scheduler webhook dead letter unavailable: %s", exc)


def _deliver_with_retry(url: str, secret: str, body: bytes) -> bool:
    """Three attempts with growing pauses; a lost delivery goes to the dead letter."""
    for delay in RETRY_DELAYS_S:
        if delay:
            time.sleep(delay)
        if _post(url, secret, body):
            return True
    _push_dead_letter(url, body, len(RETRY_DELAYS_S))
    return False


def notify_now(item: dict, text: str, message_id: int) -> bool:
    """POST one delivery. Returns whether the receiver answered 2xx."""
    url, secret = _endpoint(item)
    if not url:
        return False
    body = json.dumps(build_payload(item, text, message_id), ensure_ascii=False).encode("utf-8")
    return _post(url, secret, body)


def notify(app: Any, item: dict, text: str, message_id: int) -> None:
    """Fire the delivery in a daemon thread; the tick never waits for a receiver."""
    url, secret = _endpoint(item)
    if not url:
        return

    def _run() -> None:
        try:
            with app.app_context():
                body = json.dumps(build_payload(item, text, message_id), ensure_ascii=False).encode("utf-8")
                _deliver_with_retry(url, secret, body)
        except Exception as exc:  # noqa: BLE001 - last guard before the thread dies
            logger.warning("scheduler webhook thread failed: %s", exc)

    threading.Thread(target=_run, daemon=True, name="scheduler-webhook").start()
