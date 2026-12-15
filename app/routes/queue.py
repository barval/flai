# app/routes/queue.py
from typing import Any

import flask
from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import gettext as _

bp = Blueprint("queue", __name__, url_prefix="/api/queue")


@bp.route("/voice/cancel", methods=["POST"])
def cancel_voice():
    """Stop this user's running voice isolation, wherever it sits.

    The chat stop button cancels the request it knows; a voice task is queued by
    the tool, so the caller has no id. The flag is the same one the workers
    poll, and the task then tells the sidecar to kill its child.
    """
    login = session.get("user_id") or session.get("login")
    if not login:
        return jsonify({"error": _("Not authenticated")}), 401
    queue = current_app.request_queue
    try:
        raw_ids = queue.redis.smembers(f"{queue.user_requests_key}:{login}") or set()
    except Exception:  # noqa: BLE001 - a Redis hiccup must not 500 the stop button
        return jsonify({"ok": False, "cancelled": []}), 503
    keys = (
        queue.queue_key,
        queue.slow_queue_key,
        queue.background_queue_key,
        queue.crawl_queue_key,
        queue.processing_key,
        queue.slow_processing_key,
        queue.background_processing_key,
        queue.crawl_processing_key,
    )
    cancelled = []
    for raw in raw_ids:
        task_id = raw.decode() if isinstance(raw, bytes) else str(raw)
        for key in keys:
            payload = queue.redis.hget(key, task_id)
            if payload and '"voice_isolate"' in str(payload):
                queue.redis.setex(f"task:cancel:{task_id}", 3600, "1")
                cancelled.append(task_id)
                break
    return jsonify({"ok": True, "cancelled": cancelled})


@bp.route("/internal/sd_preview", methods=["POST"])
def api_sd_preview():
    """Internal endpoint for sd-wrapper to publish image preview via SSE.

    sd-wrapper calls this endpoint when a new preview frame is available during generation.
    The preview is published to the user's SSE stream as an 'image_preview' event.
    """
    data = request.get_json(force=True)
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    user_id = data.get("user_id")
    session_id = data.get("session_id")
    task_id = data.get("task_id")
    image_b64 = data.get("image_b64")
    step = data.get("step")
    total = data.get("total")

    if not user_id or not image_b64:
        return jsonify({"error": "Missing user_id or image_b64"}), 400

    from app.events import get_events_publisher

    publisher = get_events_publisher()
    if publisher is None:
        return jsonify({"error": "Events publisher unavailable"}), 503

    publisher.publish(
        user_id,
        "image_preview",
        {
            "task_id": task_id,
            "session_id": session_id,
            "image_b64": image_b64,
            "step": step,
            "total": total,
        },
    )
    return jsonify({"status": "ok"})


@bp.route("/internal/sd_step", methods=["POST"])
def api_sd_step():
    """Internal endpoint for sd-wrapper to publish image generation/editing step progress via SSE."""
    data = request.get_json(force=True)
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    user_id = data.get("user_id")
    session_id = data.get("session_id")
    task_id = data.get("task_id")
    step = data.get("step")
    total = data.get("total")

    if not user_id or step is None or total is None:
        return jsonify({"error": "Missing user_id, step, or total"}), 400

    from app.events import get_events_publisher

    publisher = get_events_publisher()
    if publisher is None:
        return jsonify({"error": "Events publisher unavailable"}), 503

    percent = round(step / total * 100) if total > 0 else 0

    publisher.publish(
        user_id,
        "image_step",
        {
            "task_id": task_id,
            "session_id": session_id,
            "step": step,
            "total": total,
            "percent": percent,
        },
    )

    # Persist progress for restore after reconnect
    if task_id:
        try:
            import redis as redis_lib

            r = redis_lib.from_url(current_app.config["REDIS_URL"], decode_responses=True)
            try:
                key = f"task_progress:{task_id}"
                pipe = r.pipeline()
                pipe.hset(
                    key,
                    mapping={
                        "type": "image_step",
                        "step": str(step),
                        "total": str(total),
                        "percent": str(percent),
                        "timestamp": str(__import__("time").time()),
                    },
                )
                pipe.expire(key, 1800)
                pipe.execute()
            finally:
                r.close()
        except Exception:
            pass

    return jsonify({"status": "ok"})


@bp.route("/progress/<task_id>", methods=["GET"])
def api_task_progress(task_id: str) -> flask.Response | tuple[flask.Response, int]:
    """Return latest persisted progress state for a task (for restore after reconnect)."""
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    import redis as redis_lib

    r = redis_lib.from_url(current_app.config["REDIS_URL"], decode_responses=True)
    try:
        data = r.hgetall(f"task_progress:{task_id}")
    finally:
        r.close()
    if not data:
        return jsonify({"progress": None})

    progress: dict[str, Any] = {"type": data.get("type", "task_progress")}
    if data.get("stage"):
        progress["stage"] = data["stage"]
    if data.get("count"):
        progress["count"] = int(data["count"])
    if data.get("step"):
        progress["step"] = int(data["step"])
        progress["total"] = int(data.get("total", 0))
        progress["percent"] = int(data.get("percent", 0))
    return jsonify({"progress": progress})


@bp.route("/status", methods=["GET"])
def api_queue_status():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    user_id = session["login"]
    lang = session.get("language", "ru")
    status = current_app.request_queue.get_user_requests_status(user_id, lang=lang)
    queue_length = current_app.request_queue._ready_len(current_app.request_queue.queue_key)
    # The chat polls this endpoint for its status icons and used to poll
    # /api/queue/counts beside it just for the header counter. The same two
    # numbers travel here, so one request serves both.
    user_queued, total_queued = current_app.request_queue.get_user_queue_counts(user_id)
    status["counts"] = {"user_queued": user_queued, "total_queued": total_queued}
    status["system"] = {
        "total_queued": queue_length,
        "current_load": "high" if queue_length > 10 else "normal",
        "avg_response_time": 5,
    }
    return jsonify(status)


@bp.route("/counts", methods=["GET"])
def api_queue_counts():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    user_id = session["login"]
    user_queued, total_queued = current_app.request_queue.get_user_queue_counts(user_id)
    return jsonify({"user_queued": user_queued, "total_queued": total_queued})


@bp.route("/result/<request_id>", methods=["GET"])
def api_check_result(request_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    # Check if the result exists — request_id is a UUID known only to the
    # client that submitted the request, so possession of the ID implies ownership.
    result = current_app.request_queue.check_result(request_id)
    if result and result.get("status") in ("completed", "error"):
        return jsonify(result)

    return jsonify({"status": "pending"})
