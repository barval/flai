"""Per-user scheduler webhook destination.

A single installation-wide URL sends every person's reminders to one receiver;
on a multi-user install that is a leak. The account carries its own destination
and secret, and the panel setting stays as the fallback for an install that has
one receiver by design.
"""

from __future__ import annotations

from app.database import get_db

MAX_URL_CHARS = 500
MAX_SECRET_CHARS = 200


def get_webhook(login: str) -> tuple[str, str] | None:
    """(url, secret) for this account, or None when it has no own destination."""
    if not login:
        return None
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT webhook_url, webhook_secret FROM users WHERE login = %s", (login,))
        row = cursor.fetchone()
    if not row:
        return None
    url = str(row.get("webhook_url") or "").strip()
    if not url:
        return None
    return url, str(row.get("webhook_secret") or "")


def set_webhook(login: str, url: str, secret: str) -> None:
    """Store one account's destination; an empty URL clears it."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE users
               SET webhook_url = %s, webhook_secret = %s, updated_at = CURRENT_TIMESTAMP
             WHERE login = %s
            """,
            (url.strip()[:MAX_URL_CHARS] or None, secret.strip()[:MAX_SECRET_CHARS] or None, login),
        )


def mask_secret(secret: str) -> str:
    """Never return a stored secret to the browser."""
    value = str(secret or "")
    if not value:
        return ""
    if len(value) <= 4:
        return "•" * len(value)
    return value[:2] + "•" * (len(value) - 4) + value[-2:]
