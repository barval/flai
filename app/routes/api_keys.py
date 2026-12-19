"""Session-authenticated key management for the web UI."""

from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import gettext as _

from app.api_tokens import create_api_token, delete_revoked_api_token, list_api_tokens, revoke_api_token
from app.tavily_keys import (
    STATUS_INVALID,
    STATUS_NO_KEY,
    STATUS_UNAVAILABLE,
    cached_tavily_usage,
    delete_tavily_key,
    get_tavily_key,
    is_valid_tavily_key_shape,
    mask_tavily_key,
    set_tavily_key,
)

bp = Blueprint("api_keys", __name__, url_prefix="/api-keys")


def _tavily_disabled() -> bool:
    return not current_app.config.get("TAVILY_ENABLED", True)


def _tavily_usage(login: str, key: str) -> dict:
    """Look up the credit quota, honoring the global kill switch.

    Shares the short cache with the admin Users tab: an answered lookup lives
    for the success TTL, an unreachable endpoint only for the failure TTL.
    """
    if _tavily_disabled():
        return {"status": STATUS_UNAVAILABLE, "plan": None, "limit": None, "used": None, "remaining": None}
    return cached_tavily_usage(
        login,
        key,
        current_app.config.get("TAVILY_API_URL", "https://api.tavily.com"),
        current_app.config.get("TAVILY_USAGE_TIMEOUT", 8),
        current_app.config.get("TAVILY_ADMIN_CACHE_TTL", 300),
        current_app.config.get("TAVILY_NEGATIVE_CACHE_TTL", 60),
    )


def _serialize_token(record: dict) -> dict:
    return {
        "id": record["id"],
        "name": record["name"],
        "token_prefix": record["token_prefix"],
        "created_at": record["created_at"].isoformat() if record.get("created_at") else None,
        "last_used_at": record["last_used_at"].isoformat() if record.get("last_used_at") else None,
        "revoked_at": record["revoked_at"].isoformat() if record.get("revoked_at") else None,
    }


@bp.route("/gpu-budget", methods=["GET"])
def gpu_budget_status():
    """What is left of the account's daily GPU allowance, for the profile popup.

    The ceiling is only discoverable by being refused otherwise: a media task that
    runs out answers with the number, but nobody sees it coming.
    """
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    from app.config import setting
    from app.gpu_budget import remaining_seconds, used_seconds
    from app.utils import get_current_time_in_timezone_for_db

    limit = int(setting("GPU_BUDGET_MINUTES_PER_DAY", 0) or 0)
    if limit <= 0:
        return jsonify({"enabled": False})
    queue = getattr(current_app, "request_queue", None)
    if queue is None or not getattr(queue, "redis", None):
        return jsonify({"enabled": False})
    day = str(get_current_time_in_timezone_for_db(current_app) or "")[:10]
    used = used_seconds(queue.redis, login, day)
    return jsonify(
        {
            "enabled": True,
            "limit_minutes": limit,
            "used_minutes": used // 60,
            "remaining_minutes": int(remaining_seconds(queue.redis, login, limit, day) or 0) // 60,
        }
    )


@bp.route("/webhook", methods=["GET"])
def get_webhook_settings():
    """The account's scheduler webhook; a stored secret is never returned."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    from app.user_webhooks import get_webhook, mask_secret

    own = get_webhook(login)
    url, secret = own if own else ("", "")
    return jsonify({"url": url, "has_secret": bool(secret), "masked_secret": mask_secret(secret)})


@bp.route("/webhook", methods=["POST"])
def set_webhook_settings():
    """Store the account's destination; an empty URL clears it."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    from app.user_webhooks import set_webhook

    payload = request.get_json(silent=True) or {}
    url = str(payload.get("url") or "").strip()
    secret = str(payload.get("secret") or "").strip()
    if url and not (url.startswith("http://") or url.startswith("https://")):
        return jsonify({"error": "⚠️ " + _("The webhook URL must start with http:// or https://")}), 400
    set_webhook(login, url, secret)
    return jsonify({"status": "saved", "url": url, "has_secret": bool(secret)})


@bp.route("/push/key", methods=["GET"])
def get_push_key():
    """Public VAPID key the browser needs to create a push subscription."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    try:
        from app import web_push

        return jsonify({"public_key": web_push.vapid_public_key_b64()})
    except Exception:  # noqa: BLE001 - a missing key file is a localized refusal
        current_app.logger.warning("Web Push key unavailable", exc_info=True)
        return jsonify({"error": "⚠️ " + _("Web Push is not available")}), 503


@bp.route("/push/subscribe", methods=["POST"])
def subscribe_push():
    """Store this browser's push subscription for the signed-in account."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    from app import db, web_push

    try:
        endpoint, p256dh, auth = web_push.validate_subscription(request.get_json(silent=True) or {})
    except web_push.PushError as exc:
        return jsonify({"error": "⚠️ " + _("Invalid push subscription: {detail}").format(detail=str(exc))}), 400
    db.save_push_subscription(login, endpoint, p256dh, auth)
    return jsonify({"status": "subscribed"})


@bp.route("/push/unsubscribe", methods=["POST"])
def unsubscribe_push():
    """Remove a subscription owned by the signed-in account."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    payload = request.get_json(silent=True) or {}
    endpoint = str(payload.get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"error": "⚠️ " + _("Invalid push subscription: {detail}").format(detail="endpoint")}), 400
    from app import db

    deleted = db.delete_push_subscription(login, endpoint)
    return jsonify({"status": "unsubscribed", "deleted": deleted})


@bp.route("/tokens", methods=["GET"])
def get_tokens():
    """List the authenticated user's API keys without secret hashes."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    return jsonify({"tokens": [_serialize_token(row) for row in list_api_tokens(login)]})


@bp.route("/tokens", methods=["POST"])
def create_token():
    """Create an API key and return its plaintext only in this response."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    payload = request.get_json(silent=True) or {}
    name = str(payload.get("name", "api")).strip()[:64] or "api"
    plaintext, record = create_api_token(login, name)
    safe_record = _serialize_token({**record, "last_used_at": None, "revoked_at": None})
    return jsonify({**safe_record, "token": plaintext}), 201


@bp.route("/tokens/<int:token_id>/revoke", methods=["POST"])
def revoke_token(token_id: int):
    """Revoke a key owned by the authenticated user."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    if not revoke_api_token(login, token_id):
        return jsonify({"error": "⚠️ " + _("api_key_not_found")}), 404
    return jsonify({"status": "revoked"})


@bp.route("/tokens/<int:token_id>", methods=["DELETE"])
def delete_token(token_id: int):
    """Delete one of the caller's revoked keys; active keys are refused."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    if not delete_revoked_api_token(login, token_id):
        return jsonify({"error": "⚠️ " + _("api_key_not_found")}), 404
    return jsonify({"status": "deleted"})


@bp.route("/tavily", methods=["GET"])
def get_tavily():
    """Return the caller's Tavily key state and credit quota."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    key = get_tavily_key(login)
    if not key:
        return jsonify({"has_key": False, "masked_key": "", "status": STATUS_NO_KEY})
    return jsonify({"has_key": True, "masked_key": mask_tavily_key(key), **_tavily_usage(login, key)})


@bp.route("/tavily", methods=["POST"])
def save_tavily():
    """Validate and store the caller's Tavily key."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    payload = request.get_json(silent=True) or {}
    key = str(payload.get("api_key", "")).strip()
    if not is_valid_tavily_key_shape(key):
        return jsonify({"error": "⚠️ " + _("Invalid Tavily API key format")}), 400
    if get_tavily_key(login):
        return jsonify({"error": "⚠️ " + _("You already have a Tavily key. Delete it before adding a new one.")}), 409
    usage = _tavily_usage(login, key)
    if usage["status"] == STATUS_INVALID:
        return jsonify({"error": "⚠️ " + _("Tavily rejected the API key. Please check it and try again.")}), 400
    set_tavily_key(login, key)
    return jsonify({"has_key": True, "masked_key": mask_tavily_key(key), **usage}), 201


@bp.route("/tavily", methods=["DELETE"])
def remove_tavily():
    """Remove the caller's Tavily key."""
    login = session.get("login")
    if not login:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    delete_tavily_key(login)
    return jsonify({"status": STATUS_NO_KEY})
