# app/routes/sessions.py
from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import gettext as _

from app import db
from app.database import get_db
from app.monitoring.archive import archive_messages
from app.utils import cancel_session_requests, get_current_time_in_timezone_for_db, validate_session_ownership

bp = Blueprint("sessions", __name__, url_prefix="/api")


def _delete_session_facts_from_slm(session_id: str, user_id: str) -> None:
    """Delete SLM facts that were extracted from messages in this session.

    Since SLM daemon does not store session_id in atomic_facts,
    we match facts against user message contents from the session.
    A fact is considered session-derived if its content matches
    (or is a substring of) a user message from the session.
    """
    try:
        slm = current_app.modules.get("slm")  # type: ignore[attr-defined]
        if not slm or not slm.available:
            return

        # Get user messages from the session being deleted
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """SELECT content FROM messages
                   WHERE session_id = %s AND role = 'user'
                   ORDER BY id ASC""",
                (session_id,),
            )
            user_msgs = [row["content"] for row in c.fetchall()]

        if not user_msgs:
            return

        # Extract text from JSON user messages
        session_texts: set[str] = set()
        for raw in user_msgs:
            if not raw:
                continue
            if raw.startswith("[") or raw.startswith("{"):
                from app.db import _extract_text_content

                text = _extract_text_content(raw)
            else:
                text = raw
            if text and len(text) >= 5:
                session_texts.add(text.strip()[:200])

        if not session_texts:
            return

        # Get all facts for this user and find matches
        facts = slm.list_facts(limit=100, profile=user_id)
        if not facts:
            return

        facts_to_delete: list[str] = []
        for fact in facts:
            fact_content = (fact.get("content") or fact.get("text") or "").strip()
            if not fact_content or len(fact_content) < 5:
                continue
            for msg_text in session_texts:
                # Exact match or fact is a substring of a user message
                if fact_content == msg_text or fact_content in msg_text:
                    fid = fact.get("fact_id") or fact.get("id")
                    if fid:
                        facts_to_delete.append(fid)
                    break

        for fid in facts_to_delete:
            slm.delete_fact(fid, profile=user_id)

        if facts_to_delete:
            current_app.logger.info(f"Deleted {len(facts_to_delete)} session-specific facts from SLM for {user_id}")
    except Exception as e:
        current_app.logger.warning(f"Failed to delete session facts from SLM: {e}")


@bp.route("/sessions", methods=["GET"])
def api_get_sessions():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    query = request.args.get("q", "").strip()
    folder_id = request.args.get("folder_id", "").strip() or None
    return jsonify(db.get_user_sessions(session["login"], query=query, folder_id=folder_id))


@bp.route("/session-folders", methods=["GET"])
def api_get_session_folders():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    return jsonify(db.get_session_folders(session["login"]))


@bp.route("/session-folders", methods=["POST"])
def api_create_session_folder():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"error": _("Folder name is required")}), 400
    if len(name) > 80:
        return jsonify({"error": _("Folder name is too long")}), 400
    folder = db.create_session_folder(session["login"], name)
    if not folder:
        return jsonify({"error": _("A folder with this name already exists")}), 400
    return jsonify(folder), 201


@bp.route("/session-folders/<folder_id>", methods=["DELETE"])
def api_delete_session_folder(folder_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    if not db.delete_session_folder(session["login"], folder_id):
        return jsonify({"error": _("Folder not found")}), 404
    return jsonify({"status": "ok"})


@bp.route("/sessions/<session_id>/folder", methods=["POST"])
def api_set_session_folder(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    data = request.get_json(silent=True) or {}
    if "folder_id" not in data:
        return jsonify({"error": _("Missing folder_id")}), 400
    folder_id = data.get("folder_id") or None
    if not db.set_session_folder(session_id, session["login"], folder_id):
        return jsonify({"error": _("Session not found or access denied")}), 404
    return jsonify({"status": "ok", "folder_id": folder_id})


@bp.route("/sessions/<session_id>/pin", methods=["POST"])
def api_set_session_pinned(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    data = request.get_json(silent=True) or {}
    if not db.set_session_pinned(session_id, session["login"], bool(data.get("pinned"))):
        return jsonify({"error": _("Session not found or access denied")}), 404
    return jsonify({"status": "ok", "pinned": bool(data.get("pinned"))})


@bp.route("/sessions/<session_id>/branch", methods=["POST"])
def api_select_session_branch(session_id):
    """Make one stored variant visible; its newest descendant becomes the active leaf."""
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    if not validate_session_ownership(session_id, session["login"]):
        return jsonify({"error": _("Session not found or access denied")}), 404
    data = request.get_json(silent=True) or {}
    try:
        message_id = int(data.get("message_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "⚠️ " + _("Missing message_id")}), 400
    leaf = db.resolve_branch_leaf(session_id, message_id)
    if leaf is None:
        return jsonify({"error": "⚠️ " + _("Message not found")}), 404
    db.clear_session_summary(session_id)
    return jsonify({"status": "ok", "active_leaf_id": leaf})


@bp.route("/sessions/<session_id>/switch", methods=["POST"])
def api_switch_session(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    user_id = session["login"]

    if not validate_session_ownership(session_id, user_id):
        current_app.logger.warning(f"User {user_id} attempted to access session {session_id}")
        return jsonify({"error": _("Session not found or access denied")}), 404

    prev_session = session.get("current_session")
    if prev_session and prev_session != session_id:
        db.update_session_visit(user_id, prev_session)

    session["current_session"] = session_id
    db.set_last_session(user_id, session_id)
    db.update_session_visit(user_id, session_id)
    return jsonify({"status": "ok"})


@bp.route("/sessions/<session_id>/model-info", methods=["GET"])
def api_get_session_model(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    if not validate_session_ownership(session_id, session["login"]):
        current_app.logger.warning(f"User {session['login']} attempted to access session {session_id}")
        return jsonify({"error": _("Session not found")}), 404

    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT model_name FROM chat_sessions WHERE id = %s", (session_id,))
        row = c.fetchone()
        return jsonify({"model_name": row["model_name"] if row else "auto"})


@bp.route("/sessions/new", methods=["POST"])
def api_new_session():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    lang = session.get("language", "ru")
    prev_session = session.get("current_session")
    session_id = db.create_session(session["login"], lang=lang)
    if prev_session and prev_session != session_id:
        db.update_session_visit(session["login"], prev_session)
    session["current_session"] = session_id
    db.set_last_session(session["login"], session_id)
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT title FROM chat_sessions WHERE id = %s", (session_id,))
        title = c.fetchone()["title"]
    return jsonify({"id": session_id, "title": title})


@bp.route("/sessions/<session_id>/update-title", methods=["POST"])
def api_update_session_title(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    if not validate_session_ownership(session_id, session["login"]):
        current_app.logger.warning(f"User {session['login']} attempted to update session {session_id}")
        return jsonify({"error": _("Session not found")}), 404

    data = request.get_json()
    new_title = data.get("title", _("New session"))
    current_time = get_current_time_in_timezone_for_db()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            UPDATE chat_sessions
            SET title = %s, updated_at = %s
            WHERE id = %s AND user_id = %s
        """,
            (new_title, current_time, session_id, session["login"]),
        )
    return jsonify({"status": "ok", "title": new_title})


@bp.route("/sessions/<session_id>/delete", methods=["POST"])
def api_delete_session(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    if not validate_session_ownership(session_id, session["login"]):
        current_app.logger.warning(f"User {session['login']} attempted to delete session {session_id}")
        return jsonify({"error": _("Session not found or access denied")}), 404

    # Cancel the chat's own queued/in-flight requests first: a running one keeps
    # the GPU and the queue slot, and would write its answer into the session
    # that is being removed (best effort — never blocks the delete).
    cancel_session_requests(session_id)

    success = db.delete_session_and_messages(
        session_id, session["login"], upload_folder=current_app.config["UPLOAD_FOLDER"]
    )
    if not success:
        return jsonify({"error": _("Permission denied or session not found")}), 403
    if session.get("current_session") == session_id:
        session.pop("current_session", None)

    # Delete SLM facts derived from this session's messages
    _delete_session_facts_from_slm(session_id, session["login"])

    return jsonify({"status": "ok"})


@bp.route("/sessions/<session_id>/visit", methods=["POST"])
def api_update_session_visit(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    if not validate_session_ownership(session_id, session["login"]):
        return jsonify({"error": _("Session not found")}), 404

    db.update_session_visit(session["login"], session_id)
    return jsonify({"status": "ok"})


@bp.route("/clear_history", methods=["POST"])
def clear_history():
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    session_id = session.get("current_session")
    if not session_id:
        return jsonify({"error": _("No active session")}), 400

    if not validate_session_ownership(session_id, session["login"]):
        current_app.logger.warning(f"User {session['login']} attempted to clear history of session {session_id}")
        return jsonify({"error": _("Session not found")}), 404

    with get_db() as conn:
        c = conn.cursor()
        archive_messages(c, session_id)
        c.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
        current_time = get_current_time_in_timezone_for_db()
        c.execute(
            "UPDATE chat_sessions SET title = %s, updated_at = %s WHERE id = %s",
            (_("New session"), current_time, session_id),
        )

    # Delete SLM facts derived from this session's messages
    _delete_session_facts_from_slm(session_id, session["login"])

    # If user has no remaining messages, clean up SLM database
    from app.db import _cleanup_slm_if_empty

    _cleanup_slm_if_empty(session["login"])

    return jsonify({"status": "ok"})
