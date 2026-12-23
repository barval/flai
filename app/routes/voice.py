# app/routes/voice.py
import base64
import json
import threading
import uuid

from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import force_locale
from flask_babel import gettext as _

from app import db, limiter
from app.database import get_db
from app.voice_dialog import VOICE_DIALOG_TYPE

bp = Blueprint("voice", __name__, url_prefix="/api/voice")

# The voice dialog is turn-based and shares one Whisper sidecar with ordinary
# messages. Serializing the synchronous transcription here keeps two dialog
# turns from fighting over the CPU while the chat task waits in the shared queue.
_STT_LOCK = threading.Lock()


def _web_voice_rate_limit() -> str:
    return str(current_app.config.get("WEB_SEND_RATE_LIMIT", "30 per minute;600 per hour"))


def _resolve_session(user_id: str) -> str:
    """Resolve the caller's chat session, mirroring /api/send_message."""
    session_id = session.get("current_session")
    body_session_id = request.form.get("session_id") if request.form else None
    if body_session_id:
        try:
            uuid.UUID(body_session_id, version=4)
            with get_db() as conn:
                c = conn.cursor()
                c.execute(
                    "SELECT id FROM chat_sessions WHERE id = %s AND user_id = %s",
                    (body_session_id, user_id),
                )
                if c.fetchone():
                    session_id = body_session_id
                    session["current_session"] = session_id
        except (ValueError, Exception):
            pass

    if session_id:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                "SELECT id FROM chat_sessions WHERE id = %s AND user_id = %s",
                (session_id, user_id),
            )
            if not c.fetchone():
                c.execute(
                    "SELECT id FROM chat_sessions WHERE user_id = %s ORDER BY updated_at DESC LIMIT 1",
                    (user_id,),
                )
                latest = c.fetchone()
                if latest:
                    session_id = latest["id"]
                    session["current_session"] = session_id

    if not session_id:
        session_id = db.create_session(user_id, lang=session.get("language", "ru"))
        session["current_session"] = session_id
    return str(session_id)


@bp.route("/dialog/turn", methods=["POST"])
@limiter.limit(_web_voice_rate_limit, key_func=lambda: session.get("login") or request.remote_addr)  # type: ignore[arg-type, return-value]
def dialog_turn():
    if not current_app.config.get("VOICE_DIALOG_ENABLED", True):
        return jsonify({"error": "⚠️ " + _("Voice dialog is disabled")}), 404
    if "login" not in session:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401

    user_id = session["login"]
    lang = session.get("language", "ru")
    audio_file = request.files.get("audio")
    if audio_file is None:
        return jsonify({"error": "⚠️ " + _("No audio received")}), 400

    audio_bytes = audio_file.read()
    max_mb = int(current_app.config.get("MAX_VOICE_SIZE_MB", 15) or 15)
    if not audio_bytes:
        return jsonify({"error": "⚠️ " + _("No audio received")}), 400
    if len(audio_bytes) > max_mb * 1024 * 1024:
        with force_locale(lang):
            error_text = _("Audio file is too large (max {max} MB)").format(max=max_mb)
        return jsonify({"error": "⚠️ " + error_text}), 413

    audio_module = current_app.modules.get("audio")
    if not audio_module:
        with force_locale(lang):
            error_text = _("Audio service unavailable")
        return jsonify({"error": "⚠️ " + error_text}), 503

    audio_name = str(audio_file.filename or "voice.webm")
    audio_type = str(audio_file.mimetype or "audio/webm")

    max_seconds = int(current_app.config.get("VOICE_DIALOG_MAX_SECONDS", 30) or 30)
    if max_seconds > 0:
        try:
            from app.media_probe import media_duration_seconds

            duration = media_duration_seconds(audio_bytes, audio_name)
        except Exception:  # noqa: BLE001 - the probe is best-effort
            duration = None
        if duration is not None and duration > max_seconds + 1:
            with force_locale(lang):
                error_text = _(
                    "The recording is {seconds} seconds long; the limit is {limit} seconds."
                ).format(seconds=round(duration), limit=max_seconds)
            return jsonify({"error": "⚠️ " + error_text}), 400

    encoded = base64.b64encode(audio_bytes).decode("utf-8")
    try:
        with _STT_LOCK:
            transcript = audio_module.transcribe(encoded, audio_type, audio_name, lang=lang)
    except Exception:  # noqa: BLE001 - keep service errors localized and quiet
        current_app.logger.exception("voice dialog transcription failed")
        transcript = None
    transcript = str(transcript or "").strip()
    if not transcript:
        with force_locale(lang):
            error_text = _("Failed to recognize speech")
        return jsonify({"error": "⚠️ " + error_text}), 422

    session_id = _resolve_session(user_id)
    user_content = json.dumps({"prefix": "🎙 ", "text": transcript}, ensure_ascii=False)
    user_message_id = db.save_message(session_id, "user", user_content, activate=True)
    db.update_session_visit(user_id, session_id)
    session_title = None
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) AS cnt FROM messages WHERE session_id = %s", (session_id,))
        row = c.fetchone()
        if row and row["cnt"] == 1:
            session_title = db.update_session_title(session_id, transcript)

    requested_gender = str(request.form.get("voice_gender") or "").strip().lower()
    if requested_gender not in ("male", "female"):
        requested_gender = str(session.get("voice_gender") or "male").strip().lower()
    if requested_gender not in ("male", "female"):
        requested_gender = "male"

    request_data = {
        "type": VOICE_DIALOG_TYPE,
        "text": transcript,
        "current_message_id": user_message_id,
        "answer_parent_id": user_message_id,
        "preview": transcript[:50],
        "response_style": session.get("response_style", "neutral"),
        "voice_gender": requested_gender,
        "stream": True,
    }
    request_id, position_info = current_app.request_queue.add_request(
        user_id,
        session_id,
        request_data,
        session.get("service_class", 2),
        lang=lang,
    )
    return jsonify(
        {
            "status": "queued",
            "request_id": request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
            "transcript": transcript,
            "user_message_id": user_message_id,
            "session_id": session_id,
            "session_title": session_title,
            "title_updated": bool(session_title),
        }
    )


@bp.route("/dialog/cancel", methods=["POST"])
def dialog_cancel():
    if "login" not in session:
        return jsonify({"error": "⚠️ " + _("Not authorized")}), 401
    data = request.get_json(silent=True) or {}
    task_id = str(data.get("task_id") or "").strip()
    if not task_id:
        return jsonify({"error": "⚠️ " + _("Task not found")}), 404
    user_id = session["login"]
    queue = current_app.request_queue
    try:
        owns_task = bool(queue.redis.sismember(f"{queue.user_requests_key}:{user_id}", task_id))
    except Exception:  # noqa: BLE001 - Redis hiccup must not 500
        return jsonify({"ok": False, "cancelled": False}), 503
    if not owns_task:
        return jsonify({"error": "⚠️ " + _("Task not found")}), 404
    cancelled = queue.cancel_task(task_id)
    return jsonify({"status": "ok" if cancelled else "not_found", "cancelled": cancelled})
