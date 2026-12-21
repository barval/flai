# app/db.py
# Database functions - PostgreSQL only
import contextlib
import json
import logging
import os
import re
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

_BRANCH_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar("flai_message_branch", default=None)


def set_message_branch_context(
    parent_id: int | None,
    *,
    activate: bool = False,
    session_id: str | None = None,
    skip_memory_extract: bool = False,
) -> Any:
    """Start a request-scoped chain: saved messages become children of the active leaf."""
    return _BRANCH_CONTEXT.set(
        {
            "parent_id": parent_id,
            "activate": activate,
            "session_id": session_id,
            "skip_memory_extract": skip_memory_extract,
        }
    )


def reset_message_branch_context(token: Any) -> None:
    _BRANCH_CONTEXT.reset(token)


def current_message_branch_context() -> dict[str, Any] | None:
    return _BRANCH_CONTEXT.get()

from flask import current_app
from flask_babel import gettext as _
from psycopg2.extras import execute_values

from app.database import get_db
from app.monitoring.archive import archive_documents, archive_messages, archive_session


def get_current_time_for_db():
    """Return the current time in DB format, taking timezone into account."""
    from .utils import get_current_time_in_timezone_for_db

    return get_current_time_in_timezone_for_db()


def get_user_storage_usage(user_id: str) -> int:
    """Everything this user's documents occupy on disk, in bytes.

    Two parts: the files themselves (``user_storage.used_bytes``, charged as they
    are written) and the stored version bodies. Versions are bounded to the last
    ten per document but were invisible to the quota until v13.8, so the number the
    admin saw was smaller than the volume held. They are summed on read instead of
    charged on write: a version is pruned by retention, and a delta counter would
    have to credit every prune and every cascade delete correctly.
    """
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT used_bytes FROM user_storage WHERE user_id = %s", (user_id,))
            row = c.fetchone()
            used = row["used_bytes"] if row else 0
            c.execute(
                """
                SELECT COALESCE(SUM(
                    COALESCE(octet_length(v.content), 0)
                    + COALESCE(octet_length(v.rows::text), 0)
                    + COALESCE(octet_length(v.sheets::text), 0)
                ), 0) AS version_bytes
                FROM document_versions v
                JOIN documents d ON d.id = v.document_id
                WHERE d.user_id = %s
                """,
                (user_id,),
            )
            version_row = c.fetchone()
            return int(used) + int(version_row["version_bytes"] if version_row else 0)
    except Exception:
        return 0


def get_user_storage_limit(user_id: str) -> int | None:
    """Per-user upload limit in bytes; ``None`` means the global default applies."""
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT limit_bytes FROM user_storage WHERE user_id = %s", (user_id,))
            row = c.fetchone()
            return int(row["limit_bytes"]) if row and row.get("limit_bytes") else None
    except Exception:
        return None


def set_user_storage_limit(user_id: str, limit_bytes: int | None) -> None:
    """Store a per-user upload limit; ``None`` clears the override.

    Creates the quota row when the user has not uploaded anything yet, and never
    touches ``used_bytes`` — the limit and the usage are independent.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO user_storage (user_id, used_bytes, limit_bytes)
            VALUES (%s, 0, %s)
            ON CONFLICT (user_id) DO UPDATE SET limit_bytes = EXCLUDED.limit_bytes
        """,
            (user_id, limit_bytes),
        )


def update_user_storage(user_id: str, delta_bytes: int) -> None:
    """Update user's storage counter. delta_bytes can be positive (upload) or negative (delete)."""
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """
                INSERT INTO user_storage (user_id, used_bytes)
                VALUES (%s, GREATEST(0, %s))
                ON CONFLICT(user_id) DO UPDATE SET used_bytes = GREATEST(0, user_storage.used_bytes + %s)
            """,
                (user_id, delta_bytes if delta_bytes > 0 else 0, delta_bytes),
            )
    except Exception as e:
        import logging

        logging.getLogger(__name__).warning(f"Failed to update user storage: {e}")


def _message_snippet(text: str, query: str, radius: int = 80) -> str:
    """A short window around the first match of the query in a message."""
    import re as _regex

    clean = _regex.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    needle = str(query or "").strip()
    if not needle:
        return clean[: radius * 2] + ("…" if len(clean) > radius * 2 else "")
    lowered = clean.casefold()
    found = needle.casefold()
    index = lowered.find(found)
    if index < 0:
        for token in _regex.findall(r"\w+", needle):
            if len(token) < 3:
                continue
            candidate = token.casefold()
            index = lowered.find(candidate)
            if index >= 0:
                found = candidate
                break
    if index < 0:
        return clean[: radius * 2] + ("…" if len(clean) > radius * 2 else "")
    start = max(0, index - radius)
    end = min(len(clean), index + len(found) + radius)
    snippet = ("…" if start > 0 else "") + clean[start:end] + ("…" if end < len(clean) else "")
    return snippet[:300]


def _session_search_matches(
    session_id: str, query: str, limit: int = 5
) -> tuple[list[dict[str, Any]], int]:
    """Message-level matches behind a session search result, newest first."""
    needle = str(query or "").strip()
    if not needle:
        return [], 0
    like = f"%{needle}%"
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT id, role, content, COUNT(*) OVER() AS total_matches
            FROM messages
            WHERE session_id = %s
              AND role IN ('user', 'assistant')
              AND (
                  to_tsvector('simple', left(coalesce(content, ''), 20000))
                      @@ plainto_tsquery('simple', %s)
                  OR content ILIKE %s
              )
            ORDER BY timestamp DESC, id DESC
            LIMIT %s
            """,
            (session_id, needle, like, limit),
        )
        rows = c.fetchall()
    matches: list[dict[str, Any]] = []
    total = int(rows[0]["total_matches"]) if rows else 0
    for row in rows:
        raw = str(row.get("content") or "")
        try:
            text = _extract_text_content(raw)
        except Exception:
            text = raw
        if not text.strip():
            continue
        matches.append({
            "message_id": row["id"],
            "role": row["role"],
            "snippet": _message_snippet(text, needle),
        })
    return matches, total


def get_user_sessions(
    user_id: str,
    query: str = "",
    group_id: str | None = None,
) -> list[dict[str, Any]]:
    """Get all sessions for a user, optionally filtered by text and group.

    The text filter searches the title and the user-visible message text with
    PostgreSQL full-text search plus a substring fallback; it never calls a
    model. ``group_id="__ungrouped__"`` selects sessions outside every group.
    """
    with get_db() as conn:
        c = conn.cursor()
        filter_sql = ""
        params: list[Any] = [user_id, user_id]
        query = (query or "").strip()
        if query:
            like = f"%{query}%"
            filter_sql += """
            AND (
                cs.title ILIKE %s
                OR EXISTS (
                    SELECT 1 FROM messages m
                    WHERE m.session_id = cs.id
                      AND m.role IN ('user', 'assistant')
                      AND (
                          to_tsvector('simple', left(coalesce(m.content, ''), 20000))
                              @@ plainto_tsquery('simple', %s)
                          OR m.content ILIKE %s
                      )
                )
            )"""
            params.extend([like, query, like])
        if group_id == "__ungrouped__":
            filter_sql += " AND cs.group_id IS NULL"
        elif group_id:
            filter_sql += " AND cs.group_id = %s"
            params.append(group_id)
        c.execute(
            f"""
        SELECT
            cs.id,
            cs.title,
            cs.model_name,
            cs.scheduler_kind,
            cs.group_id,
            cs.pinned,
            cs.created_at,
            cs.updated_at,
            COALESCE(MAX(sv.last_visit), '1970-01-01 00:00:00') as last_visit,
            (SELECT COUNT(*) FROM messages
             WHERE session_id = cs.id AND role = 'assistant'
             AND timestamp > COALESCE(MAX(sv.last_visit), '1970-01-01 00:00:00')) as unread_count,
            (SELECT COUNT(*) FROM messages WHERE session_id = cs.id) as message_count,
            (SELECT COALESCE(SUM(prompt_tokens), 0) FROM messages WHERE session_id = cs.id) as total_prompt_tokens,
            (SELECT COALESCE(SUM(completion_tokens), 0) FROM messages WHERE session_id = cs.id) as total_completion_tokens
        FROM chat_sessions cs
        LEFT JOIN session_visits sv ON cs.id = sv.session_id AND sv.user_id = %s
        WHERE cs.user_id = %s{filter_sql}
        GROUP BY cs.id, cs.title, cs.model_name, cs.scheduler_kind, cs.group_id, cs.pinned, cs.created_at, cs.updated_at
        ORDER BY cs.pinned DESC, cs.updated_at DESC
        """,
            tuple(params),
        )

        sessions = []
        for row in c.fetchall():
            session_dict = dict(row)
            session_dict["has_unread"] = session_dict["unread_count"] > 0
            # Format timestamps as ISO
            for key in ("created_at", "updated_at", "last_visit"):
                if session_dict.get(key):
                    dt = session_dict[key]
                    if hasattr(dt, "isoformat"):
                        if current_app.config.get("TIMEZONE") and dt.tzinfo is None:
                            dt = current_app.config["TIMEZONE"].localize(dt)
                        session_dict[key] = dt.isoformat()
            if query:
                matches, match_count = _session_search_matches(str(session_dict["id"]), query)
                session_dict["matches"] = matches
                session_dict["match_count"] = match_count
            sessions.append(session_dict)
        return sessions


def get_session_groups(user_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT id, name, created_at FROM session_groups
            WHERE user_id = %s ORDER BY lower(name) ASC
            """,
            (user_id,),
        )
        return [dict(row) for row in c.fetchall()]


def create_session_group(user_id: str, name: str) -> dict[str, Any] | None:
    group_id = str(uuid.uuid4())
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                "INSERT INTO session_groups (id, user_id, name) VALUES (%s, %s, %s)",
                (group_id, user_id, name),
            )
            c.execute("SELECT id, name, created_at FROM session_groups WHERE id = %s", (group_id,))
            row = c.fetchone()
            return dict(row) if row else None
    except Exception:
        return None


def delete_session_group(user_id: str, group_id: str) -> bool:
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "UPDATE chat_sessions SET group_id = NULL WHERE user_id = %s AND group_id = %s",
            (user_id, group_id),
        )
        c.execute("DELETE FROM session_groups WHERE id = %s AND user_id = %s", (group_id, user_id))
        return bool(c.rowcount)


def set_session_group(session_id: str, user_id: str, group_id: str | None) -> bool:
    with get_db() as conn:
        c = conn.cursor()
        if group_id:
            c.execute("SELECT 1 FROM session_groups WHERE id = %s AND user_id = %s", (group_id, user_id))
            if not c.fetchone():
                return False
        c.execute(
            "UPDATE chat_sessions SET group_id = %s WHERE id = %s AND user_id = %s",
            (group_id, session_id, user_id),
        )
        return bool(c.rowcount)


def set_session_pinned(session_id: str, user_id: str, pinned: bool) -> bool:
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "UPDATE chat_sessions SET pinned = %s WHERE id = %s AND user_id = %s",
            (bool(pinned), session_id, user_id),
        )
        return bool(c.rowcount)


def _strip_content_attachment_payload(content: str | None, row_file_path: str | None) -> str | None:
    """Remove base64 payloads from the attachment parts of a message content JSON.

    A part with its own ``file_path`` (saved to disk) is stripped in place. A
    pathless part reuses the row-level ``file_path`` when it is the *first*
    attachment part — legacy rows stored the primary attachment both in the row
    columns and inside the content JSON without a part-level path. Parts that
    end up without any path keep their base64 (they are the only source).
    """
    if not content or not row_file_path:
        return content
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        return content
    if not isinstance(parsed, list):
        return content
    first_attachment_seen = False
    for item in parsed:
        if not isinstance(item, dict) or "file_data" not in item:
            continue
        if not first_attachment_seen:
            first_attachment_seen = True
            if not item.get("file_path"):
                item["file_path"] = row_file_path
        if item.get("file_path"):
            item["file_data"] = None
    return json.dumps(parsed, ensure_ascii=False)


def _fill_primary_attachment_meta(msg: dict[str, Any]) -> dict[str, Any]:
    """Copy the type and name of the primary attachment out of the content JSON.

    A row whose only attachment is a clip or a document stored its path in
    ``file_path`` but left ``file_type``/``file_name`` empty — the type and name
    lived only in the content part. The chat builds its primary attachment from
    the row columns, so such a message drew a nameless "file" chip instead of
    the video player (measured 2026-12-14). Rows written from now on carry the
    columns themselves; this keeps the older ones readable.
    """
    content = msg.get("content")
    path = msg.get("file_path")
    if (msg.get("file_type") and msg.get("file_name")) or not content or not path:
        return msg
    try:
        parts = json.loads(content)
    except (TypeError, ValueError):
        return msg
    if not isinstance(parts, list):
        return msg
    for part in parts:
        if not isinstance(part, dict) or part.get("file_path") != path:
            continue
        if not msg.get("file_type"):
            msg["file_type"] = part.get("file_type") or ""
        if not msg.get("file_name"):
            msg["file_name"] = part.get("file_name") or ""
        break
    return msg


def _session_path_ids(cursor: Any, session_id: str) -> tuple[list[int], int | None]:
    """The visible path of a session (root → active leaf) and its leaf id."""
    cursor.execute(
        "SELECT id, parent_id FROM messages WHERE session_id = %s ORDER BY timestamp ASC, id ASC",
        (session_id,),
    )
    rows = [dict(row) for row in cursor.fetchall()]
    if not rows:
        return [], None
    by_id: dict[int, dict[str, Any]] = {int(row["id"]): row for row in rows}
    if len(rows) > 1 and all(row.get("parent_id") is None for row in rows):
        # Legacy database without a parent chain: keep the historical linear order.
        ids = [int(row["id"]) for row in rows]
        return ids, ids[-1]
    cursor.execute("SELECT active_leaf_id FROM chat_sessions WHERE id = %s", (session_id,))
    session_row = cursor.fetchone()
    leaf_value = session_row["active_leaf_id"] if session_row else None
    leaf = int(leaf_value) if leaf_value is not None else None
    if leaf is None or leaf not in by_id:
        leaf = int(rows[-1]["id"])
    path: list[int] = []
    seen: set[int] = set()
    current: int | None = leaf
    while current is not None and current in by_id and current not in seen:
        seen.add(current)
        path.append(current)
        parent = by_id[current].get("parent_id")
        current = int(parent) if parent is not None else None
    path.reverse()
    return path, leaf


def _is_branchable(row: dict[str, Any]) -> bool:
    if row.get("role") != "assistant":
        return True
    if str(row.get("model_name") or "") in ("system", "whisper"):
        return False
    return not bool(row.get("scheduler_kind"))


def get_session_messages(
    session_id: str, since: str | None = None, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Get the active-branch messages of a session with pagination."""
    with get_db() as conn:
        c = conn.cursor()
        path_ids, _leaf = _session_path_ids(c, session_id)
        if not path_ids:
            return []
        params: list[Any] = [session_id, path_ids]
        since_sql = ""
        if since:
            if "T" in since:
                since = since.replace("T", " ")[:19]
            since_sql = " AND timestamp > %s"
            params.append(since)
        params.extend([limit, offset])
        c.execute(
            f"""
            SELECT id, parent_id, role, content, file_type, file_name, file_path,
                   CASE WHEN file_path IS NOT NULL THEN NULL ELSE file_data END AS file_data,
                   timestamp, model_name, response_time, mm_time, gen_time,
                   mm_model, gen_model, response_style, completion_tokens, model_type, prompt_tokens,
                   context_tokens, scheduler_item_id, scheduler_kind
            FROM messages
            WHERE session_id = %s AND id = ANY(%s::int[]){since_sql}
            ORDER BY timestamp ASC, id ASC
            LIMIT %s OFFSET %s
            """,
            tuple(params),
        )
        messages = []
        for row in c.fetchall():
            msg_dict = dict(row)
            if msg_dict.get("response_time"):
                try:
                    msg_dict["response_time"] = json.loads(msg_dict["response_time"])
                except Exception as e:
                    current_app.logger.debug(
                        f"Failed to parse response_time JSON for message {msg_dict.get('id')}: {e}"
                    )
            if msg_dict.get("timestamp"):
                dt = msg_dict["timestamp"]
                if hasattr(dt, "isoformat"):
                    if current_app.config.get("TIMEZONE") and dt.tzinfo is None:
                        dt = current_app.config["TIMEZONE"].localize(dt)
                    msg_dict["timestamp"] = dt.isoformat()
            # Strip base64 file_data from content JSON, substituting the row
            # file_path for legacy first attachment parts that lack a path of
            # their own (old chat images). See _strip_content_attachment_payload.
            msg_dict["content"] = _strip_content_attachment_payload(msg_dict.get("content"), msg_dict.get("file_path"))
            _fill_primary_attachment_meta(msg_dict)
            messages.append(msg_dict)

        # Read file sizes from disk for messages with file_path
        upload_folder = current_app.config.get("UPLOAD_FOLDER", "data/uploads")
        for msg in messages:
            fp = msg.get("file_path")
            if fp:
                full = os.path.join(upload_folder, fp) if not os.path.isabs(fp) else fp
                try:
                    msg["file_size"] = os.path.getsize(full)
                except OSError:
                    msg["file_size"] = 0
            else:
                msg["file_size"] = 0

        return messages


def get_session_branch_view(
    session_id: str, since: str | None = None, limit: int = 100, offset: int = 0
) -> dict[str, Any]:
    """Active-branch messages enriched with sibling metadata for the variant switcher."""
    with get_db() as conn:
        c = conn.cursor()
        path_ids, active_leaf = _session_path_ids(c, session_id)
        if not path_ids:
            return {"messages": [], "active_leaf_id": None}
        c.execute(
            "SELECT id, parent_id, role, model_name, scheduler_kind"
            " FROM messages WHERE session_id = %s ORDER BY id ASC",
            (session_id,),
        )
        meta_rows = [dict(row) for row in c.fetchall()]
    messages = get_session_messages(session_id, since=since, limit=limit, offset=offset)
    groups: dict[tuple[Any, Any], list[int]] = {}
    meta_by_id: dict[int, dict[str, Any]] = {}
    for row in meta_rows:
        meta_by_id[int(row["id"])] = row
        if _is_branchable(row):
            key = (row.get("parent_id"), row.get("role"))
            groups.setdefault(key, []).append(int(row["id"]))
    for msg in messages:
        meta = meta_by_id.get(int(msg["id"]))
        if meta is None or not _is_branchable(meta):
            continue
        key = (meta.get("parent_id"), meta.get("role"))
        siblings = groups.get(key) or [int(msg["id"])]
        msg["branch_index"] = siblings.index(int(msg["id"])) + 1
        msg["branch_count"] = len(siblings)
        msg["sibling_ids"] = siblings
    return {"messages": messages, "active_leaf_id": active_leaf}


def get_branch_info_for_message(session_id: str, message_id: int) -> dict[str, Any] | None:
    """Sibling metadata for one saved message (used by the live result header)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, parent_id, role, model_name, scheduler_kind"
            " FROM messages WHERE session_id = %s ORDER BY id ASC",
            (session_id,),
        )
        rows = [dict(row) for row in c.fetchall()]
    target = next((row for row in rows if int(row["id"]) == int(message_id)), None)
    if target is None:
        return None
    if not _is_branchable(target):
        return None
    siblings = [
        int(row["id"])
        for row in rows
        if _is_branchable(row)
        and row.get("parent_id") == target.get("parent_id")
        and row.get("role") == target.get("role")
    ]
    return {
        "parent_id": target.get("parent_id"),
        "branch_index": siblings.index(int(message_id)) + 1,
        "branch_count": len(siblings),
        "sibling_ids": siblings,
    }


def get_message_raw(session_id: str, message_id: int) -> dict[str, Any] | None:
    """One raw stored message (no base64 stripping, no JSON decoding)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT * FROM messages WHERE id = %s AND session_id = %s",
            (message_id, session_id),
        )
        row = c.fetchone()
        return dict(row) if row else None


def message_has_children(session_id: str, message_id: int) -> bool:
    """True when a later message continues from this one on its session branch."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT 1 FROM messages WHERE session_id = %s AND parent_id = %s LIMIT 1",
            (session_id, message_id),
        )
        return c.fetchone() is not None


def _plan_branch_switch(
    rows: list[dict[str, Any]], active_leaf: int | None, message_id: int
) -> tuple[str, int, int] | None:
    """Decide which tree change selects *message_id* as the visible variant.

    Returns ``("reparent", tail_root, active_leaf)`` when the selected variant
    has no descendants of its own and the active conversation continues after
    a sibling variant: the first tail message is moved under the selected
    variant so flipping through regeneration variants keeps the later messages
    visible. Returns ``("activate", leaf, leaf)`` when the variant's own
    descendant chain becomes active (the previous branch behavior).
    """
    by_id = {int(row["id"]): row for row in rows}
    if message_id not in by_id:
        return None
    order = {int(row["id"]): index for index, row in enumerate(rows)}
    children: dict[int, list[int]] = {}
    for row in rows:
        parent = row.get("parent_id")
        if parent is not None:
            children.setdefault(int(parent), []).append(int(row["id"]))

    if children.get(message_id):
        subtree: set[int] = set()
        stack = [message_id]
        while stack:
            node = stack.pop()
            if node in subtree:
                continue
            subtree.add(node)
            stack.extend(children.get(node, []))
        leaves = [node for node in subtree if not children.get(node)]
        leaf = max(leaves, key=lambda node: order[node])
        return ("activate", leaf, leaf)

    target = by_id[message_id]
    if active_leaf is not None and active_leaf in by_id:
        path: list[int] = []
        seen: set[int] = set()
        current: int | None = active_leaf
        while current is not None and current in by_id and current not in seen:
            seen.add(current)
            path.append(current)
            parent = by_id[current].get("parent_id")
            current = int(parent) if parent is not None else None
        path.reverse()
        for index, node_id in enumerate(path[:-1]):
            if node_id == message_id:
                continue
            sibling = by_id[node_id]
            if (
                sibling.get("parent_id") == target.get("parent_id")
                and sibling.get("role") == target.get("role")
                and _is_branchable(sibling)
                and _is_branchable(target)
            ):
                tail_root = path[index + 1]
                return ("reparent", tail_root, active_leaf)

    return ("activate", message_id, message_id)


def resolve_branch_leaf(session_id: str, message_id: int) -> int | None:
    """Make *message_id*'s variant visible; return the resulting active leaf."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, parent_id, role, model_name, scheduler_kind"
            " FROM messages WHERE session_id = %s ORDER BY timestamp ASC, id ASC",
            (session_id,),
        )
        rows = [dict(row) for row in c.fetchall()]
        if not rows:
            return None
        target_id = int(message_id)
        if target_id not in {int(row["id"]) for row in rows}:
            return None
        c.execute("SELECT active_leaf_id FROM chat_sessions WHERE id = %s", (session_id,))
        session_row = c.fetchone()
        raw_leaf = session_row["active_leaf_id"] if session_row else None
        active_leaf = int(raw_leaf) if raw_leaf is not None else None
        plan = _plan_branch_switch(rows, active_leaf, target_id)
        if plan is None:
            return None
        action, value, leaf = plan
        if action == "reparent":
            c.execute(
                "UPDATE messages SET parent_id = %s WHERE id = %s AND session_id = %s",
                (target_id, value, session_id),
            )
            return leaf
        c.execute("UPDATE chat_sessions SET active_leaf_id = %s WHERE id = %s", (value, session_id))
        return leaf


def clear_session_summary(session_id: str) -> None:
    """Invalidate the rolling summary after a branch edit/regeneration/switch."""
    with get_db() as conn:
        conn.cursor().execute(
            "UPDATE chat_sessions SET summary = NULL, summary_upto_id = NULL WHERE id = %s",
            (session_id,),
        )


def create_session(user_id, title=None, lang="ru"):
    """Create new session with translated title."""
    session_id = str(uuid.uuid4())
    current_time = get_current_time_for_db()
    if title is None:
        from flask import current_app
        from flask_babel import force_locale

        with current_app.app_context(), force_locale(lang):
            title = _("New session")
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        INSERT INTO chat_sessions (id, user_id, title, model_name, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
            (session_id, user_id, title, "auto", current_time, current_time),
        )
        c.execute(
            """
        INSERT INTO session_visits (user_id, session_id, last_visit)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, session_id) DO UPDATE SET last_visit = %s
        """,
            (user_id, session_id, current_time, current_time),
        )
    return session_id


def update_session_title(session_id, first_message, file_name=None):
    """Update session title based on first message."""
    if first_message and first_message.strip():
        title = first_message[:40] + ("..." if len(first_message) > 40 else "")
    elif file_name:
        title = file_name[:40] + ("..." if len(file_name) > 40 else "")
    else:
        title = _("New session")
    current_time = get_current_time_for_db()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        UPDATE chat_sessions
        SET title = %s, updated_at = %s
        WHERE id = %s
        """,
            (title, current_time, session_id),
        )
    return title


def _publish_message_event(session_id, message_id, role, user_id=None):
    """Publish a message_new event via SSE (best-effort, no-op if publisher unavailable).

    Includes the full message data to avoid a separate 50-message fetch on the client.
    file_data is NULLed when file_path exists (same as get_session_messages).
    """
    try:
        from .events import get_events_publisher

        publisher = get_events_publisher()
        if publisher is None:
            return
        if user_id is None:
            with get_db() as conn:
                c = conn.cursor()
                c.execute("SELECT user_id FROM chat_sessions WHERE id = %s", (session_id,))
                row = c.fetchone()
                if not row:
                    return
                user_id = row["user_id"]
        if user_id:
            # Fetch full message data for inline delivery
            msg_data = None
            with get_db() as conn:
                c = conn.cursor()
                c.execute(
                    """
                    SELECT id, parent_id, role, content, file_type, file_name, file_path,
                           CASE WHEN file_path IS NOT NULL THEN NULL ELSE file_data END AS file_data,
                           timestamp, model_name, response_time, mm_time, gen_time,
                           mm_model, gen_model, response_style, completion_tokens, model_type, prompt_tokens,
                           context_tokens, scheduler_item_id, scheduler_kind
                    FROM messages WHERE id = %s AND session_id = %s
                    """,
                    (message_id, session_id),
                )
                row = c.fetchone()
                if row:
                    msg_data = dict(row)
                    # Serialize timestamp and response_time
                    if msg_data.get("timestamp"):
                        dt = msg_data["timestamp"]
                        if hasattr(dt, "isoformat"):
                            msg_data["timestamp"] = dt.isoformat()
                    if msg_data.get("response_time"):
                        with contextlib.suppress(Exception):
                            msg_data["response_time"] = json.loads(msg_data["response_time"])
                    msg_data["content"] = _strip_content_attachment_payload(
                        msg_data.get("content"), msg_data.get("file_path")
                    )
                    _fill_primary_attachment_meta(msg_data)
                    # The live chip shows the size only when the event carries it;
                    # the history loader computed it from disk, the event did not.
                    if msg_data.get("file_path"):
                        full = os.path.join(
                            current_app.config.get("UPLOAD_FOLDER", "data/uploads"),
                            msg_data["file_path"],
                        )
                        with contextlib.suppress(OSError):
                            msg_data["file_size"] = os.path.getsize(full)

            publisher.publish(
                user_id,
                "message_new",
                {
                    "message_id": message_id,
                    "session_id": session_id,
                    "role": role,
                    "message": msg_data,
                },
            )
    except Exception:
        pass


_UNSET_BRANCH_PARENT = object()


def save_message(
    session_id,
    role,
    content,
    file_data=None,
    file_type=None,
    file_name=None,
    file_path=None,
    model_name=None,
    response_time=None,
    mm_time=None,
    gen_time=None,
    mm_model=None,
    gen_model=None,
    user_id=None,
    response_style=None,
    completion_tokens=None,
    model_type=None,
    prompt_tokens=None,
    context_tokens=None,
    scheduler_item_id=None,
    scheduler_kind=None,
    parent_id: Any = _UNSET_BRANCH_PARENT,
    activate=None,
):
    """Save a message to the database.

    If *user_id* is provided, publishes a ``message_new`` SSE event. A message
    is placed under its branch parent (explicit, request-scoped, or the session's
    active leaf) and advances ``chat_sessions.active_leaf_id`` when it is a child
    of the current leaf or the caller explicitly activates the branch. Passing an
    explicit ``parent_id=None`` makes a root message (a sibling of the first
    message in the session).
    """
    if response_style is None:
        response_style = "neutral"
    branch_ctx = current_message_branch_context()
    if parent_id is _UNSET_BRANCH_PARENT:
        if branch_ctx is not None and branch_ctx.get("parent_id") is not None:
            parent_id = int(branch_ctx["parent_id"])
        if activate is None and branch_ctx is not None and branch_ctx.get("activate"):
            activate = True
    with get_db() as conn:
        c = conn.cursor()
        current_time = get_current_time_for_db()
        if parent_id is _UNSET_BRANCH_PARENT:
            c.execute("SELECT active_leaf_id FROM chat_sessions WHERE id = %s", (session_id,))
            session_row = c.fetchone()
            active_leaf = session_row["active_leaf_id"] if session_row else None
            if active_leaf is not None:
                c.execute(
                    "SELECT 1 FROM messages WHERE id = %s AND session_id = %s",
                    (active_leaf, session_id),
                )
                if not c.fetchone():
                    active_leaf = None
            if active_leaf is None:
                c.execute(
                    "SELECT id FROM messages WHERE session_id = %s ORDER BY timestamp DESC, id DESC LIMIT 1",
                    (session_id,),
                )
                latest = c.fetchone()
                active_leaf = latest["id"] if latest else None
            parent_id = active_leaf
        if file_data and not file_path:
            from .utils import save_uploaded_file

            file_path = save_uploaded_file(
                file_data=file_data,
                filename=file_name,
                session_id=session_id,
                upload_folder=current_app.config["UPLOAD_FOLDER"],
            )
        if response_time and isinstance(response_time, dict):
            response_time = json.dumps(response_time, ensure_ascii=False)
        elif response_time is not None and not isinstance(response_time, str):
            response_time = str(response_time)
        c.execute(
            """
        INSERT INTO messages (
            session_id, parent_id, role, content, file_data, file_type, file_name, file_path,
            model_name, timestamp, response_time, mm_time, gen_time,
            mm_model, gen_model, response_style, completion_tokens, model_type, prompt_tokens,
            context_tokens, scheduler_item_id, scheduler_kind
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
            (
                session_id,
                parent_id,
                role,
                content,
                file_data,
                file_type,
                file_name,
                file_path,
                model_name,
                current_time,
                response_time,
                mm_time,
                gen_time,
                mm_model,
                gen_model,
                response_style,
                completion_tokens,
                model_type,
                prompt_tokens,
                context_tokens,
                scheduler_item_id,
                scheduler_kind,
            ),
        )
        # PostgreSQL: lastrowid is always 0 — the real id comes from RETURNING.
        message_id = c.fetchone()["id"]
        c.execute("SELECT active_leaf_id FROM chat_sessions WHERE id = %s", (session_id,))
        session_row = c.fetchone()
        current_active = session_row["active_leaf_id"] if session_row else None
        should_activate = activate is True or (
            activate is None and (current_active is None or current_active == parent_id)
        )
        if should_activate:
            c.execute(
                """
            UPDATE chat_sessions
            SET updated_at = %s, active_leaf_id = %s
            WHERE id = %s
            """,
                (current_time, message_id, session_id),
            )
        else:
            c.execute(
                """
            UPDATE chat_sessions
            SET updated_at = %s
            WHERE id = %s
            """,
                (current_time, session_id),
            )
    if branch_ctx is not None and branch_ctx.get("session_id") in (None, "", session_id):
        branch_ctx["parent_id"] = message_id
    _publish_message_event(session_id, message_id, role, user_id)
    return message_id


def get_last_session(user_id):
    """Get user's last session."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT last_session_id FROM user_sessions WHERE user_id = %s", (user_id,))
        row = c.fetchone()
        return row["last_session_id"] if row else None


def set_last_session(user_id, session_id):
    """Set user's last session."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        INSERT INTO user_sessions (user_id, last_session_id)
        VALUES (%s, %s)
        ON CONFLICT (user_id) DO UPDATE SET last_session_id = %s
        """,
            (user_id, session_id, session_id),
        )


def delete_session_and_messages(session_id, user_id, upload_folder=None, archive=True):
    """Delete a session, its messages, and associated files from disk.
    Also updates user_storage quota by subtracting file sizes.

    File sources are both the messages.file_path column AND file_path fields
    inside the content JSON (extra multi-attachment chat images are stored
    there — the column only holds the first image).

    Unless *archive* is false, the session and its messages are first copied to
    the monitoring archive so deleting a chat does not erase its history.
    """
    total_deleted_bytes = 0
    deleted_rel_paths: set[str] = set()

    def _remove_file(rel_path: str) -> None:
        nonlocal total_deleted_bytes
        if not rel_path or rel_path in deleted_rel_paths:
            return
        deleted_rel_paths.add(rel_path)
        full_path = os.path.join(upload_folder, rel_path) if upload_folder and not os.path.isabs(rel_path) else rel_path
        if os.path.exists(full_path):
            try:
                total_deleted_bytes += os.path.getsize(full_path)
                os.remove(full_path)
            except Exception as e:
                import logging

                logging.getLogger(__name__).warning(f"Failed to delete file {full_path}: {e}")

    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT user_id FROM chat_sessions WHERE id = %s", (session_id,))
        row = c.fetchone()
        if not row or row["user_id"] != user_id:
            return False
        c.execute("SELECT file_path, content FROM messages WHERE session_id = %s", (session_id,))
        rows = c.fetchall()
        for row in rows:
            _remove_file(row["file_path"])
            content = row["content"]
            if not content:
                continue
            try:
                parsed = json.loads(content)
            except Exception:
                continue
            if not isinstance(parsed, list):
                continue
            for item in parsed:
                if isinstance(item, dict) and item.get("file_path"):
                    _remove_file(item["file_path"])

        if archive:
            archive_session(c, session_id)
            archive_messages(c, session_id)

        c.execute("DELETE FROM messages WHERE session_id = %s", (session_id,))
        c.execute("DELETE FROM chat_sessions WHERE id = %s", (session_id,))
        c.execute("SELECT COUNT(*) as cnt FROM chat_sessions WHERE user_id = %s", (user_id,))
        count = c.fetchone()["cnt"]
        if count == 0:
            c.execute("DELETE FROM user_sessions WHERE user_id = %s", (user_id,))
        else:
            c.execute("SELECT last_session_id FROM user_sessions WHERE user_id = %s", (user_id,))
            row = c.fetchone()
            if row and row["last_session_id"] == session_id:
                c.execute(
                    "SELECT id FROM chat_sessions WHERE user_id = %s ORDER BY updated_at DESC LIMIT 1", (user_id,)
                )
                new_last = c.fetchone()
                if new_last:
                    c.execute(
                        "UPDATE user_sessions SET last_session_id = %s WHERE user_id = %s", (new_last["id"], user_id)
                    )
                else:
                    c.execute("DELETE FROM user_sessions WHERE user_id = %s", (user_id,))
        c.execute("DELETE FROM session_visits WHERE session_id = %s", (session_id,))

    # Update storage quota (subtract deleted file sizes)
    if total_deleted_bytes > 0:
        update_user_storage(user_id, -total_deleted_bytes)

    # If user has no remaining messages, clean up SLM database
    _cleanup_slm_if_empty(user_id)

    return True


def _cleanup_slm_if_empty(user_id: str) -> None:
    """Legacy helper: memory lives in PostgreSQL now, so no per-user SLM file remains."""
    return None


def update_session_visit(user_id, session_id):
    """Update session last visit timestamp."""
    current_time = get_current_time_for_db()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        INSERT INTO session_visits (user_id, session_id, last_visit)
        VALUES (%s, %s, %s)
        ON CONFLICT (user_id, session_id) DO UPDATE SET last_visit = %s
        """,
            (user_id, session_id, current_time, current_time),
        )


# Index status constants
INDEX_STATUS_PENDING = "pending"
INDEX_STATUS_INDEXING = "indexing"
INDEX_STATUS_INDEXED = "indexed"
INDEX_STATUS_FAILED = "failed"
# A document the assistant wrote: stored and readable, but out of RAG and the graph
# until its owner ticks the box on its card.
INDEX_STATUS_NOT_INDEXED = "not_indexed"
# Appended to after it was indexed: the vectors still exist and are out of date.
INDEX_STATUS_STALE = "stale"


def _localize_document_dates(documents):
    """Add processing time and timezone-aware timestamps to document rows."""
    tz = current_app.config.get("TIMEZONE")
    now = datetime.now(tz).replace(tzinfo=None) if tz else datetime.now(UTC).replace(tzinfo=None)
    for doc in documents:
        indexed_dt = None
        indexing_started_dt = None
        uploaded_dt = None
        if doc.get("uploaded_at"):
            dt = doc["uploaded_at"]
            if isinstance(dt, datetime):
                uploaded_dt = dt.replace(tzinfo=None) if dt.tzinfo else dt
            else:
                with contextlib.suppress(Exception):
                    uploaded_dt = datetime.strptime(str(doc["uploaded_at"])[:19], "%Y-%m-%d %H:%M:%S")
        if doc.get("indexed_at"):
            dt = doc["indexed_at"]
            if isinstance(dt, datetime):
                indexed_dt = dt.replace(tzinfo=None) if dt.tzinfo else dt
            else:
                with contextlib.suppress(Exception):
                    indexed_dt = datetime.strptime(str(doc["indexed_at"])[:19], "%Y-%m-%d %H:%M:%S")
        if doc.get("indexing_started_at"):
            dt = doc["indexing_started_at"]
            if isinstance(dt, datetime):
                indexing_started_dt = dt.replace(tzinfo=None) if dt.tzinfo else dt
            else:
                with contextlib.suppress(Exception):
                    indexing_started_dt = datetime.strptime(
                        str(doc["indexing_started_at"])[:19], "%Y-%m-%d %H:%M:%S"
                    )
        processing_time = None
        status = doc.get("index_status")
        if status == INDEX_STATUS_INDEXED and indexed_dt and indexing_started_dt:
            delta = indexed_dt - indexing_started_dt
            processing_time = delta.total_seconds()
        elif status == INDEX_STATUS_INDEXING and indexing_started_dt:
            delta = now - indexing_started_dt
            processing_time = delta.total_seconds()
        # NOTE: For indexed documents without indexing_started_at, we don't fall back
        # to uploaded_dt because the difference (indexed_at - uploaded_at) can be days/weeks
        # and does not represent actual processing time.
        if processing_time is not None and processing_time < 0:
            processing_time = abs(processing_time)
        doc["processing_time"] = processing_time
        if uploaded_dt:
            if tz:
                uploaded_dt = tz.localize(uploaded_dt)
            doc["uploaded_at"] = uploaded_dt.isoformat()
        if indexed_dt:
            if tz:
                indexed_dt = tz.localize(indexed_dt)
            doc["indexed_at"] = indexed_dt.isoformat()
        if indexing_started_dt:
            if tz:
                indexing_started_dt = tz.localize(indexing_started_dt)
            doc["indexing_started_at"] = indexing_started_dt.isoformat()
    return documents


def get_user_documents(user_id, include_shared=False, with_share_counts=False):
    """Get all documents for a user, including index status, processing time and embedding model.

    With ``include_shared`` the documents other users shared with this one are
    appended, each carrying ``shared_by`` (the owner's login); their file paths
    and index rows stay the owner's, and the caller only ever reads them.

    With ``with_share_counts`` every owned document carries ``shared_with`` (the
    logins it is open to) and ``shared_count``, so the panel can mark it. The
    extra query is opt-in: most callers only need the documents themselves.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT id, filename, file_size, file_ext, file_path, uploaded_at,
               index_status, indexed_at, indexing_started_at, embedding_model, description_model,
               folder_id, source
        FROM documents
        WHERE user_id = %s
        ORDER BY uploaded_at DESC
        """,
            (user_id,),
        )
        documents = [dict(row) for row in c.fetchall()]
        for doc in documents:
            doc["shared_by"] = None
            doc["shared_with"] = []
            doc["shared_count"] = 0
        if with_share_counts and documents:
            c.execute(
                "SELECT document_id, array_agg(shared_with ORDER BY shared_with) AS shared_with "
                "FROM document_shares WHERE owner_login = %s GROUP BY document_id",
                (user_id,),
            )
            open_to = {row["document_id"]: list(row["shared_with"] or []) for row in c.fetchall()}
            for doc in documents:
                readers = open_to.get(doc["id"]) or []
                doc["shared_with"] = readers
                doc["shared_count"] = len(readers)
        if include_shared:
            c.execute(
                """
            SELECT d.id, d.filename, d.file_size, d.file_ext, d.file_path, d.uploaded_at,
                   d.index_status, d.indexed_at, d.indexing_started_at, d.embedding_model,
                   d.description_model, d.folder_id, d.source, s.owner_login AS shared_by
            FROM document_shares s
            JOIN documents d ON d.id = s.document_id
            WHERE s.shared_with = %s
            ORDER BY d.uploaded_at DESC
            """,
                (user_id,),
            )
            shared_rows = [dict(row) for row in c.fetchall()]
            for doc in shared_rows:
                # The folder belongs to the owner and means nothing to the
                # recipient, who would silently lose the document from the panel.
                doc["folder_id"] = None
            documents.extend(shared_rows)
            documents.sort(key=lambda doc: str(doc.get("uploaded_at") or ""), reverse=True)
        return _localize_document_dates(documents)


def share_document(document_id, owner_login, shared_with):
    """Give ``shared_with`` read access to one of ``owner_login``'s documents."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "INSERT INTO document_shares (document_id, owner_login, shared_with) VALUES (%s, %s, %s) "
            "ON CONFLICT (document_id, shared_with) DO NOTHING",
            (document_id, owner_login, shared_with),
        )


def unshare_document(document_id, shared_with):
    """Revoke one reader's access; returns True when a share was removed."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "DELETE FROM document_shares WHERE document_id = %s AND shared_with = %s",
            (document_id, shared_with),
        )
        return bool(c.rowcount)


def get_document_shares(document_id):
    """Every reader a document is shared with, oldest first."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT shared_with, created_at FROM document_shares WHERE document_id = %s ORDER BY created_at",
            (document_id,),
        )
        return [dict(row) for row in c.fetchall()]


def get_shared_document(document_id, viewer_login):
    """A document shared with ``viewer_login`` (owner's fields plus ``shared_by``)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT d.id, d.user_id, d.filename, d.file_size, d.file_ext, d.file_path, d.index_status,
               d.indexed_at, d.uploaded_at, d.embedding_model, d.folder_id, d.blob_sha256,
               d.stored_bytes, d.source, s.owner_login AS shared_by
        FROM document_shares s
        JOIN documents d ON d.id = s.document_id
        WHERE s.document_id = %s AND s.shared_with = %s
        """,
            (document_id, viewer_login),
        )
        row = c.fetchone()
        return dict(row) if row else None


def get_readable_document(document_id, viewer_login):
    """A document the viewer may read: their own, or one shared with them."""
    doc = get_document(document_id, viewer_login)
    if doc:
        return doc
    return get_shared_document(document_id, viewer_login)


def get_shared_document_ids(viewer_login):
    """Map of document id -> owner login for everything shared with the viewer."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT document_id, owner_login FROM document_shares WHERE shared_with = %s",
            (viewer_login,),
        )
        return {row["document_id"]: row["owner_login"] for row in c.fetchall()}


def retain_document_blob(sha256, file_path, size_bytes, mime=None):
    """Register one more reference to a content blob.

    Returns True when this call created the blob (the caller must write the
    file); False means an identical document already exists and the bytes are
    already on disk.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT sha256 FROM document_blobs WHERE sha256 = %s", (sha256,))
        if c.fetchone():
            c.execute("UPDATE document_blobs SET refcount = refcount + 1 WHERE sha256 = %s", (sha256,))
            return False
        c.execute(
            "INSERT INTO document_blobs (sha256, file_path, size_bytes, mime, refcount) VALUES (%s, %s, %s, %s, 1)",
            (sha256, file_path, size_bytes, mime),
        )
        return True


def release_document_blob(sha256):
    """Drop one reference to a content blob.

    Returns ``(removed, file_path)``: the file may be unlinked only when the last
    reference is gone, because every other document pointing at it is somebody
    else's own document, not a share.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT refcount, file_path FROM document_blobs WHERE sha256 = %s", (sha256,))
        row = c.fetchone()
        if not row:
            return False, None
        if row["refcount"] > 1:
            c.execute("UPDATE document_blobs SET refcount = refcount - 1 WHERE sha256 = %s", (sha256,))
            return False, row["file_path"]
        c.execute("DELETE FROM document_blobs WHERE sha256 = %s", (sha256,))
        return True, row["file_path"]


def find_indexed_document_by_blob(blob_sha256, exclude_doc_id):
    """Return an indexed document with the same content hash, if there is one.

    Its vectors can be copied instead of embedding the same chunks again; the
    document is the source, not a share — nothing of it becomes visible to the
    caller, only the vectors derived from bytes the caller uploaded anyway.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, user_id, filename, embedding_model FROM documents "
            "WHERE blob_sha256 = %s AND id <> %s AND index_status = %s "
            "ORDER BY indexed_at DESC NULLS LAST LIMIT 1",
            (blob_sha256, exclude_doc_id, INDEX_STATUS_INDEXED),
        )
        row = c.fetchone()
        return dict(row) if row else None


def document_blob_savings_bytes():
    """Bytes not stored because identical content was reused."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COALESCE(SUM(size_bytes * (refcount - 1)), 0) AS saved FROM document_blobs")
        row = c.fetchone()
        return int((row["saved"] if row else 0) or 0)


def remove_recognized_companion(file_path: str) -> None:
    """Remove the text a document's picture or scan was described into.

    ``queue`` writes ``<stem>.recognized_text`` beside the file and indexes it as
    the readable half of an image or a scanned PDF. Deleting only the main file
    left the companion on disk (measured 2026-12-10: two of them survived a mega
    sweep's document deletion), so every delete path removes both.
    """
    companion = os.path.splitext(file_path)[0] + ".recognized_text"
    if companion != file_path and os.path.exists(companion):
        with contextlib.suppress(Exception):
            os.remove(companion)


def delete_document_resources(doc, login, refresh_stats=True):
    """Delete one document: index entry, blob reference, file and DB row.

    The single deletion path for every caller (web route, folder delete, API):
    the file is unlinked only when this was the last document using it.
    ``refresh_stats=False`` lets a caller deleting many documents rebuild the
    BM25 statistics once instead of after every one.
    """
    rag = current_app.modules.get("rag")
    if rag and rag.available:
        try:
            rag.delete_document(doc["id"], login, refresh_stats=refresh_stats)
        except Exception as e:
            current_app.logger.error(f"Failed to delete document from index: {e}")
    documents_folder = current_app.config["DOCUMENTS_FOLDER"]
    blob_sha256 = doc.get("blob_sha256")
    if blob_sha256:
        # Content-addressed: drop this user's reference; the bytes stay while
        # another document still points at them.
        removed, _relative = release_document_blob(blob_sha256)
        file_path = os.path.join(documents_folder, doc.get("file_path") or "")
        if removed:
            real_file_path = os.path.realpath(file_path)
            real_documents_folder = os.path.realpath(documents_folder)
            if real_file_path.startswith(real_documents_folder + os.sep) and os.path.exists(file_path):
                with contextlib.suppress(Exception):
                    os.remove(file_path)
            remove_recognized_companion(file_path)
    else:
        # Legacy row, stored before content addressing: the file is this
        # document's own.
        file_path = os.path.join(documents_folder, doc.get("file_path") or "")
        real_file_path = os.path.realpath(file_path)
        real_documents_folder = os.path.realpath(documents_folder)
        if real_file_path.startswith(real_documents_folder + os.sep) and os.path.exists(file_path):
            with contextlib.suppress(Exception):
                os.remove(file_path)
            remove_recognized_companion(file_path)
    delete_document(doc["id"], login)


def save_document(user_id, doc_id, filename, file_size, file_ext, file_path, folder_id=None,
                  blob_sha256=None, stored_bytes=None, source="upload"):
    """Save document metadata to database.

    ``stored_bytes`` is what this upload added to the disk: the file size when it
    created a new blob, 0 when an identical document already existed. The quota
    is charged on it, so a user pays for the bytes they actually store.
    """
    current_time = get_current_time_for_db()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        INSERT INTO documents (id, user_id, filename, file_size, file_ext, file_path, uploaded_at, folder_id,
                               blob_sha256, stored_bytes, source)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
            (
                doc_id,
                user_id,
                filename,
                file_size,
                file_ext,
                file_path,
                current_time,
                folder_id,
                blob_sha256,
                stored_bytes if stored_bytes is not None else file_size,
                source,
            ),
        )


def update_document_size(doc_id, file_size):
    """Record a document's new size after an append."""
    with get_db() as conn:
        conn.cursor().execute("UPDATE documents SET file_size = %s WHERE id = %s", (file_size, doc_id))


# How many states of one generated document are kept. A version is the body a rendered file
# was drawn from; ten is enough to undo a mistake and small enough to stay invisible.
DOCUMENT_VERSION_KEEP = 10


def add_document_version(document_id, version, fmt, content="", rows=None, sheets=None, note=""):
    """Record one state of a generated document, dropping what falls past the retention."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO document_versions (id, document_id, version, format, content, rows, sheets, note)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
            """,
            (
                str(uuid.uuid4()),
                document_id,
                version,
                fmt,
                content,
                json.dumps(rows, ensure_ascii=False) if rows is not None else None,
                json.dumps(sheets, ensure_ascii=False) if sheets is not None else None,
                note,
            ),
        )
        c.execute(
            "DELETE FROM document_versions WHERE document_id = %s AND version <= %s",
            (document_id, version - DOCUMENT_VERSION_KEEP),
        )


def next_document_version(document_id) -> int:
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_version"
            " FROM document_versions WHERE document_id = %s",
            (document_id,),
        )
        row = c.fetchone()
        return int(row["next_version"]) if row else 1


def get_document_versions(document_id) -> list[dict]:
    """Stored versions of a generated document, newest first.

    ``bytes`` is the size of the stored body: the panel shows it, and the quota
    sums the same columns so the number stays explainable.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT version, format, note, created_at,
                   COALESCE(octet_length(content), 0)
                   + COALESCE(octet_length(rows::text), 0)
                   + COALESCE(octet_length(sheets::text), 0) AS bytes
            FROM document_versions
            WHERE document_id = %s
            ORDER BY version DESC
            """,
            (document_id,),
        )
        return [dict(row) for row in c.fetchall()]


def get_document_version(document_id, version) -> dict | None:
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT * FROM document_versions WHERE document_id = %s AND version = %s",
            (document_id, version),
        )
        row = c.fetchone()
        return dict(row) if row else None


def update_document_index_status(doc_id, index_status, indexed_at=None, indexing_started_at=None, embedding_model=None):
    """Update document index status."""
    current_time = get_current_time_for_db()
    with get_db() as conn:
        c = conn.cursor()
        if index_status == INDEX_STATUS_INDEXED and indexed_at is None:
            indexed_at = current_time
        if embedding_model:
            if indexing_started_at is not None:
                c.execute(
                    """
                UPDATE documents
                SET index_status = %s, indexed_at = %s, indexing_started_at = %s, embedding_model = %s
                WHERE id = %s
                """,
                    (index_status, indexed_at, indexing_started_at, embedding_model, doc_id),
                )
            else:
                c.execute(
                    """
                UPDATE documents
                SET index_status = %s, indexed_at = %s, embedding_model = %s
                WHERE id = %s
                """,
                    (index_status, indexed_at, embedding_model, doc_id),
                )
        else:
            if indexing_started_at is not None:
                c.execute(
                    """
                UPDATE documents
                SET index_status = %s, indexed_at = %s, indexing_started_at = %s
                WHERE id = %s
                """,
                    (index_status, indexed_at, indexing_started_at, doc_id),
                )
            else:
                c.execute(
                    """
                UPDATE documents
                SET index_status = %s, indexed_at = %s
                WHERE id = %s
                """,
                    (index_status, indexed_at, doc_id),
                )


def get_document(doc_id, user_id):
    """Get document metadata by ID and user."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT id, user_id, filename, file_size, file_ext, file_path, index_status, indexed_at, uploaded_at,
               embedding_model, blob_sha256, stored_bytes, source
        FROM documents
        WHERE id = %s AND user_id = %s
        """,
            (doc_id, user_id),
        )
        row = c.fetchone()
        return dict(row) if row else None


def save_folder(user_id, folder_id, name):
    """Insert a new document folder (single-level, owned by the user)."""
    current_time = get_current_time_for_db()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        INSERT INTO document_folders (id, user_id, name, created_at)
        VALUES (%s, %s, %s, %s)
        """,
            (folder_id, user_id, name, current_time),
        )


def get_user_document_names(user_id, limit=5):
    """Count the user's documents and return the newest few file names.

    Feeds the router's library hint: a cheap two-column read (no processing
    metadata), so the classifier knows a document search is possible before it
    decides between reasoning and documents.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) AS total FROM documents WHERE user_id = %s", (user_id,))
        total = int(c.fetchone()["total"] or 0)
        if not total or limit <= 0:
            return total, []
        c.execute(
            """
        SELECT filename
        FROM documents
        WHERE user_id = %s
        ORDER BY uploaded_at DESC
        LIMIT %s
        """,
            (user_id, limit),
        )
        return total, [row["filename"] for row in c.fetchall()]


def get_user_folders(user_id):
    """List the user's folders (oldest first)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT id, name, created_at
        FROM document_folders
        WHERE user_id = %s
        ORDER BY created_at ASC, name ASC
        """,
            (user_id,),
        )
        return [dict(row) for row in c.fetchall()]


def get_folder(folder_id, user_id):
    """Get a folder that belongs to the user, or None."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT id, name
        FROM document_folders
        WHERE id = %s AND user_id = %s
        """,
            (folder_id, user_id),
        )
        row = c.fetchone()
        return dict(row) if row else None


def rename_folder(folder_id, user_id, name):
    """Rename a folder owned by the user. Returns True when renamed."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        UPDATE document_folders
        SET name = %s
        WHERE id = %s AND user_id = %s
        """,
            (name, folder_id, user_id),
        )
        return bool(c.rowcount)


def delete_folder(folder_id, user_id):
    """Delete a folder row (documents are removed by the caller). Returns True when deleted."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        DELETE FROM document_folders
        WHERE id = %s AND user_id = %s
        """,
            (folder_id, user_id),
        )
        return bool(c.rowcount)


def get_folder_documents(user_id, folder_id):
    """List the documents inside a folder (metadata only)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        SELECT id, filename, file_size, file_path, blob_sha256
        FROM documents
        WHERE user_id = %s AND folder_id = %s
        """,
            (user_id, folder_id),
        )
        return [dict(row) for row in c.fetchall()]


def set_document_folder(doc_id, user_id, folder_id):
    """Move a document into a folder (None moves it to the root). Returns True when moved."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
        UPDATE documents
        SET folder_id = %s
        WHERE id = %s AND user_id = %s
        """,
            (folder_id, doc_id, user_id),
        )
        return bool(c.rowcount)


def delete_document(doc_id, user_id):
    """Delete document metadata from database and update storage quota.

    The document is archived first, so its history survives the deletion.
    """
    file_size = 0
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT file_size FROM documents WHERE id = %s AND user_id = %s", (doc_id, user_id))
        row = c.fetchone()
        if row:
            file_size = row["file_size"] or 0
        archive_documents(c, user_id, [doc_id])
        c.execute("DELETE FROM document_shares WHERE document_id = %s", (doc_id,))
        c.execute("DELETE FROM documents WHERE id = %s AND user_id = %s", (doc_id, user_id))
        _delete_kg_rows(c, doc_id, user_id)

    if file_size > 0:
        update_user_storage(user_id, -file_size)


def _extract_text_content(content: str) -> str:
    """Extract only text from JSON content, stripping file_data and markers."""
    if not content:
        return content
    if not (content.startswith("[") or content.startswith("{")):
        stripped = content.strip()
        stripped = re.sub(r"^\[-(?:IMAGE|VIDEO|REASONING|RAG|CAMERA|IMAGE-EDIT)-\]\s*", "", stripped)
        return stripped
    try:
        parsed = json.loads(content)
        if isinstance(parsed, list):
            texts = []
            for item in parsed:
                if isinstance(item, dict) and item.get("type") == "text":
                    texts.append(item.get("text", ""))
            joined = " ".join(t for t in texts if t).strip()
            return joined if joined else ""
        if isinstance(parsed, dict):
            if "text" in parsed and "prefix" in parsed:
                return parsed["text"]  # type: ignore[no-any-return]
            if "file_data" in parsed:
                parsed["file_data"] = "[IMAGE DATA]"
                return json.dumps(parsed, ensure_ascii=False)
            return json.dumps(parsed, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        pass
    return content.strip()


def _has_marker(content: str) -> bool:
    """Check if raw content contains a generation marker before any stripping."""
    if not content:
        return False
    markers = ["[-VIDEO-]", "[-IMAGE-]", "[-REASONING-]", "[-RAG-]", "[-CAMERA-]", "[-IMAGE-EDIT-]"]
    return any(content.strip().startswith(m) for m in markers)


def get_session_recent_history(session_id, limit=6, exclude_message_id=None):
    """Return the NEWEST messages of a session (raw, text not extracted).

    Same generation-marker pair filter as :func:`get_session_text_history`
    (applied to the tail) so the router never copies old markers into new
    responses. ``limit`` bounds the number of returned messages.
    """
    if not session_id:
        return []
    with get_db() as conn:
        path_ids, _leaf = _session_path_ids(conn.cursor(), session_id)
    if not path_ids:
        return []
    offset = max(0, len(path_ids) - 200)
    messages = get_session_messages(session_id, limit=200, offset=offset)
    rows = [
        {
            "id": row.get("id"),
            "role": row.get("role"),
            "content": row.get("content"),
            "model_type": row.get("model_type"),
        }
        for row in messages
    ]
    if exclude_message_id is not None:
        rows = [m for m in rows if m.get("id") != exclude_message_id]
    filtered = []
    skip_next = False
    for i, msg in enumerate(rows):
        if skip_next:
            skip_next = False
            continue
        if i + 1 < len(rows) and rows[i + 1]["role"] == "assistant" and _has_marker(rows[i + 1].get("content", "")):
            skip_next = True
            continue
        filtered.append(msg)
    return filtered[-limit:]


#: Fenced HTML documents in a stored answer. A generated page is tens of
#: thousands of characters the model does not need to read again on the next
#: turn; the note that replaces it keeps the fact that the answer exists and
#: how big it was.
_HTML_FENCE_RE = re.compile(r"```html[ \t]*\r?\n?(.*?)```", re.DOTALL | re.IGNORECASE)
_SVG_FENCE_RE = re.compile(r"```svg[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)

# A drawing larger than this is not re-read by a follow-up: a person asking for
# a change names what to change, and the markup itself is on screen. Measured
# 2026-12-10: a traced photo was stored as 343 698 characters, more than the
# whole 65 535-token window can hold.
SVG_HISTORY_FOLD_CHARS = 20_000

_HTML_NOTE = {
    "ru": "[HTML-документ: {count} символов — не повторяется]",
    "en": "[HTML document: {count} characters — not repeated]",
}
_SVG_NOTE = {
    "ru": "[SVG-рисунок: {count} символов — показан в чате, в историю не повторяется]",
    "en": "[SVG drawing: {count} characters — shown in the chat, not repeated in history]",
}
_TRUNCATION_NOTE = {
    "ru": "[обрезано: {count} символов]",
    "en": "[truncated: {count} characters]",
}


def collapse_svg_blocks(text: str, lang: str = "ru", min_chars: int = 0) -> str:
    """Replace each fenced ```svg drawing with a size note.

    A drawing is a picture the chat already shows; feeding its markup back as
    evidence spends the window on something the model cannot usefully read. The
    stored message keeps it in full, only the copy that enters history is folded.
    """
    if not text:
        return text
    template = _SVG_NOTE.get(lang, _SVG_NOTE["en"])

    def _replace(match: re.Match[str]) -> str:
        body = match.group(1)
        if len(body) < min_chars:
            return match.group(0)
        return template.format(count=len(body))

    return _SVG_FENCE_RE.sub(_replace, text)


def collapse_html_blocks(text: str, lang: str = "ru") -> str:
    """Replace every fenced ```html document with a size note.

    Measured 2026-12-07: a 43 604-character generated page cost 21 803 real
    tokens of a 24 576-token window, so a one-line follow-up could not be sent
    at all. The page stays intact in the stored message; only the copy that
    enters the model's history is folded.
    """
    if not text:
        return text
    template = _HTML_NOTE.get(lang, _HTML_NOTE["en"])

    def _replace(match: re.Match[str]) -> str:
        return template.format(count=len(match.group(1)))

    return _HTML_FENCE_RE.sub(_replace, text)


def truncate_to_tokens(text: str, max_tokens: int, model_type: str = "multimodal", lang: str = "ru") -> str:
    """Cut ``text`` to fit ``max_tokens`` and say how much was left out.

    Used for the one message that is larger than the whole history budget:
    history is trimmed by whole messages, and refusing the request instead
    told the user to "simplify" a 114-character question (measured
    2026-12-07).
    """
    from .utils import estimate_tokens

    if max_tokens <= 0 or estimate_tokens(text, model_type, lang) <= max_tokens:
        return text
    template = _TRUNCATION_NOTE.get(lang, _TRUNCATION_NOTE["en"])
    # Reserve the note itself, then binary-search the longest prefix that fits.
    note = template.format(count=len(text))
    limit = max(1, max_tokens - estimate_tokens(note, model_type, lang) - 8)
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_tokens(text[:middle], model_type, lang) <= limit:
            low = middle
        else:
            high = middle - 1
    return text[:low] + "\n" + template.format(count=len(text) - low)


def get_session_text_history(
    session_id, max_tokens=None, max_messages=None, return_meta=False, model_type="multimodal", lang="ru"
):
    """Get session messages for context building (text only).
    Filters out pairs of user+assistant messages where the assistant
    responded with a generation marker ([-VIDEO-], [-IMAGE-], etc.)
    to prevent the router from copying old markers into new responses.

    When ``return_meta`` is True, returns ``(messages, meta)`` where meta
    holds ``dropped_count`` (messages trimmed from the front by the token
    budget), ``oldest_kept_id`` (id of the oldest retained message, None if
    the history is empty) and ``total_count`` (fetched messages after the
    generation-marker filter).

    HTML documents in older answers are folded to a size note (a fenced HTML
    block in the person's own message is never folded — it is an instruction),
    and a single message larger than the whole budget is truncated, so one
    generated page cannot make the next short question fail. SVG drawings are
    folded the same way: every older one, and the newest above
    SVG_HISTORY_FOLD_CHARS. ``model_type``
    and ``lang`` select the token coefficient the caller's prompt will use —
    measuring with a different one is how a 14 739-token history became a
    24 046-token prompt.
    """
    limit = max_messages or 200
    messages = get_session_messages(session_id, limit=limit)

    # A system notice (a failed search, an expired task) answered nothing. Fed to
    # the model as an assistant turn it reads as a reply, and a measured session
    # showed the model copying the notice verbatim into its next answer.
    messages = [message for message in messages if str(message.get("model_type") or "") != "system"]

    # Filter out user+assistant pairs where assistant replied with a marker
    filtered = []
    skip_next = False
    for i, msg in enumerate(messages):
        if skip_next:
            skip_next = False
            continue
        if (
            i + 1 < len(messages)
            and messages[i + 1]["role"] == "assistant"
            and _has_marker(messages[i + 1].get("content", ""))
        ):
            skip_next = True
            continue
        filtered.append(msg)

    messages = filtered

    # From here on the caller sees text, not the stored JSON envelope, so a
    # message is measured and folded exactly as the prompt will contain it.
    messages = [{**message, "content": _extract_text_content(message.get("content", ""))} for message in messages]

    if messages:
        # The newest answer is the one a follow-up may need verbatim; every
        # older generated page is history, not evidence. Only assistant turns
        # are folded: a ```html snippet in the person's own message is their
        # instruction, and a measured request lost its import map that way.
        # A drawing is folded in every older answer and in the newest one once
        # it is too large to be re-read (SVG_HISTORY_FOLD_CHARS).
        last_answer = max((i for i, message in enumerate(messages) if message.get("role") == "assistant"), default=-1)
        for index, message in enumerate(messages):
            if message.get("role") != "assistant":
                continue
            content = message["content"]
            if index == last_answer:
                message["content"] = collapse_svg_blocks(content, lang, SVG_HISTORY_FOLD_CHARS)
            else:
                message["content"] = collapse_html_blocks(collapse_svg_blocks(content, lang), lang)
    else:
        last_answer = -1

    if max_tokens is not None:
        from .utils import estimate_tokens

        # One message can be larger than the whole budget on its own. Fold its
        # generated blocks first (the size stays visible), then truncate
        # anything else.
        candidates = []
        if messages:
            candidates.append(len(messages) - 1)
        if last_answer >= 0 and last_answer != len(messages) - 1:
            candidates.append(last_answer)
        for index in candidates:
            message = messages[index]
            if estimate_tokens(message["content"], model_type, lang) <= max_tokens:
                continue
            if message.get("role") == "assistant":
                message["content"] = collapse_html_blocks(collapse_svg_blocks(message["content"], lang), lang)
            if estimate_tokens(message["content"], model_type, lang) > max_tokens:
                message["content"] = truncate_to_tokens(message["content"], max_tokens, model_type, lang)

        result = []
        total = 0
        for msg in reversed(messages):
            text_content = msg["content"]
            tokens = estimate_tokens(text_content, model_type, lang)
            if total + tokens > max_tokens:
                break
            result.append({**msg, "content": text_content})
            total += tokens
        kept = list(reversed(result))
        # The cut is made from the front, so the oldest kept message can be an
        # answer whose question was dropped — the model then reads a reply to
        # nothing. Drop such orphan answers (and any duplicate roles after them).
        while kept and kept[0]["role"] != "user":
            kept.pop(0)
    else:
        kept = messages

    if not return_meta:
        return kept

    meta = {
        "dropped_count": max(0, len(messages) - len(kept)),
        "oldest_kept_id": kept[0]["id"] if kept else None,
        "total_count": len(messages),
    }
    return kept, meta


def get_session_summary(session_id):
    """Return the rolling session summary (summary + summary_upto_id) or None."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT summary, summary_upto_id FROM chat_sessions WHERE id = %s", (session_id,))
        row = c.fetchone()
        if not row or not row["summary"]:
            return None
        return {"summary": row["summary"], "summary_upto_id": row["summary_upto_id"]}


def update_session_summary(session_id, summary, summary_upto_id):
    """Store the rolling session summary and the message id it covers up to."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            UPDATE chat_sessions
            SET summary = %s, summary_upto_id = %s, updated_at = %s
            WHERE id = %s
            """,
            (summary, summary_upto_id, get_current_time_for_db(), session_id),
        )


# ── Branding settings (admin "Personalization" tab) ─────────────


def _branding_now() -> str:
    """Current DB timestamp; falls back to naive now() outside an app context."""
    try:
        from app.utils import get_current_time_in_timezone_for_db

        return get_current_time_in_timezone_for_db()
    except RuntimeError:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_BRANDING_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_BRANDING_CACHE_TTL_S = 60.0


def invalidate_branding_cache() -> None:
    """Drop the cached branding row (writes, and a fresh database init)."""
    _BRANDING_CACHE["at"] = 0.0
    _BRANDING_CACHE["data"] = None


def get_branding_settings() -> dict:
    """Return the singleton branding row (always exists after init_db).

    The row is read by the context processor on every rendered page, where it
    changes only when an admin saves the Personalization tab — those writes
    invalidate the cache themselves, so a short TTL is only the safety net for
    a second worker process.
    """
    import time

    now = time.monotonic()
    cached = _BRANDING_CACHE["data"]
    if cached is not None and now - _BRANDING_CACHE["at"] < _BRANDING_CACHE_TTL_S:
        return dict(cached)
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT logo_path, logo_updated_at, site_name_ru, site_name_en, updated_at FROM branding_settings WHERE id = 1"
        )
        row = c.fetchone()
        if not row:
            data = {
                "logo_path": None,
                "logo_updated_at": None,
                "site_name_ru": "",
                "site_name_en": "",
                "updated_at": None,
            }
        else:
            data = {
                "logo_path": row["logo_path"],
                "logo_updated_at": row["logo_updated_at"],
                "site_name_ru": row["site_name_ru"] or "",
                "site_name_en": row["site_name_en"] or "",
                "updated_at": row["updated_at"],
            }
    _BRANDING_CACHE["at"] = now
    _BRANDING_CACHE["data"] = data
    return dict(data)


def set_branding_logo(file_path: str | None) -> None:
    """Store (or clear with None) the custom logo path; updates the timestamp."""
    now = _branding_now()
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "UPDATE branding_settings SET logo_path = %s, logo_updated_at = %s, updated_at = %s WHERE id = 1",
            (file_path, now if file_path else None, now),
        )
    invalidate_branding_cache()


def set_branding_site_names(site_name_ru: str, site_name_en: str) -> None:
    """Store both localized site names; empty values mean 'use the default brand name'."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "UPDATE branding_settings SET site_name_ru = %s, site_name_en = %s, updated_at = %s WHERE id = 1",
            (site_name_ru, site_name_en, _branding_now()),
        )
    invalidate_branding_cache()


# ── Knowledge graph (v13.2) ────────────────────────────────────────────
# The graph is derived data: entities, the chunks that mention them, typed
# relations between them, and a document layer built from chunk centroids.
# Every row is user-scoped; documents shared with another account are reached
# through the same scopes the vector search uses.


def merge_kg_nodes_sql(cursor, user_id: str, keeper_id: str, victim_id: str) -> None:
    """Move everything a duplicate node owns onto the keeper, then delete it.

    Two rows can hold the same key at different moments: a prefix merge renames
    a short node onto a name another row already carries, and re-pointing edges
    with a plain UPDATE collides with the unique edge key. Both cases need the
    same arithmetic, so it lives here instead of being repeated in the CLI.
    """
    cursor.execute(
        "INSERT INTO kg_occurrences (node_id, user_id, doc_id, chunk_index, mention_text)"
        " SELECT %s, user_id, doc_id, chunk_index, mention_text FROM kg_occurrences"
        " WHERE node_id = %s ON CONFLICT DO NOTHING",
        (keeper_id, victim_id),
    )
    cursor.execute("DELETE FROM kg_occurrences WHERE node_id = %s", (victim_id,))
    for column in ("src_id", "dst_id"):
        other = "dst_id" if column == "src_id" else "src_id"
        cursor.execute(
            f"INSERT INTO kg_edges (user_id, src_id, dst_id, predicate, weight, doc_id, chunk_index, evidence)"
            f" SELECT user_id, %s, {other}, predicate, weight, doc_id, chunk_index, evidence"
            f" FROM kg_edges WHERE {column} = %s"
            f" ON CONFLICT (user_id, src_id, dst_id, predicate)"
            f" DO UPDATE SET weight = kg_edges.weight + EXCLUDED.weight",
            (keeper_id, victim_id),
        )
        cursor.execute(f"DELETE FROM kg_edges WHERE {column} = %s", (victim_id,))
    cursor.execute("DELETE FROM kg_edges WHERE user_id = %s AND src_id = dst_id", (user_id,))
    cursor.execute(
        "DELETE FROM kg_edges a USING kg_edges b WHERE a.user_id = %s AND b.user_id = a.user_id"
        " AND a.src_id = b.src_id AND a.dst_id = b.dst_id AND a.predicate = b.predicate AND a.id < b.id",
        (user_id,),
    )
    cursor.execute(
        "UPDATE kg_nodes SET lemmas = (SELECT array_agg(DISTINCT value) FROM unnest(lemmas ||"
        " (SELECT lemmas FROM kg_nodes WHERE id = %s)) AS value) WHERE id = %s",
        (victim_id, keeper_id),
    )
    cursor.execute("DELETE FROM kg_nodes WHERE id = %s", (victim_id,))


def merge_kg_nodes(user_id: str, keeper_id: str, victim_id: str) -> None:
    """Same as :func:`merge_kg_nodes_sql`, on its own connection."""
    if str(keeper_id) == str(victim_id):
        return
    with get_db() as conn:
        merge_kg_nodes_sql(conn.cursor(), user_id, keeper_id, victim_id)


def upsert_kg_node(user_id, kind, name, normalized, lemmas, description="", source_kind="document"):
    """Insert or merge an entity, returning its id.

    A node is identified by its normalised name and its kind, so a company
    written with its legal form and the same company without it land on one
    node instead of two.
    """
    with get_db() as conn:
        c = conn.cursor()
        # A short personal name and the same name with a patronymic are one
        # person: an exact key split them. A name that is a word-prefix of a
        # known one (at least two words) is the same entity, and the longer
        # form wins.
        if len(str(normalized).split()) >= 2:
            c.execute(
                """
                SELECT id, name, normalized, lemmas FROM kg_nodes
                WHERE user_id = %s AND kind = %s
                  AND (normalized LIKE %s OR %s LIKE normalized || ' %%')
                ORDER BY length(normalized) DESC LIMIT 1
                """,
                (user_id, kind, f"{normalized} %", normalized),
            )
            existing = c.fetchone()
            if existing:
                longer = (
                    (normalized, name, list(lemmas or []))
                    if len(str(normalized)) >= len(existing["normalized"])
                    else (existing["normalized"], existing["name"], list(existing["lemmas"] or []))
                )
                # Renaming the short node onto the long name collides when the
                # long name already has a row — which it does as soon as another
                # chunk mentioned the same person in full.
                keeper_id = existing["id"]
                if longer[0] != existing["normalized"]:
                    c.execute(
                        "SELECT id FROM kg_nodes WHERE user_id = %s AND kind = %s AND normalized = %s AND id <> %s",
                        (user_id, kind, longer[0], existing["id"]),
                    )
                    holder = c.fetchone()
                    if holder:
                        merge_kg_nodes_sql(c, user_id, holder["id"], existing["id"])
                        keeper_id = holder["id"]
                merged_lemmas = sorted(set(longer[2]) | set(lemmas or []))
                c.execute(
                    "UPDATE kg_nodes SET name = %s, normalized = %s, lemmas = %s,"
                    " description = CASE WHEN %s <> '' THEN %s ELSE description END WHERE id = %s",
                    (longer[1], longer[0], merged_lemmas, description, description, keeper_id),
                )
                return str(keeper_id)
        c.execute(
            """
            INSERT INTO kg_nodes (user_id, kind, name, normalized, lemmas, description, source_kind)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, normalized, kind) DO UPDATE
            SET lemmas = ARRAY(SELECT DISTINCT unnest(kg_nodes.lemmas || EXCLUDED.lemmas)),
                description = CASE WHEN EXCLUDED.description <> '' THEN EXCLUDED.description
                                   ELSE kg_nodes.description END
            RETURNING id
            """,
            (user_id, kind, name, normalized, list(lemmas or []), description, source_kind),
        )
        return str(c.fetchone()["id"])


def add_kg_occurrence(node_id, user_id, doc_id, chunk_index, mention_text=""):
    """Record that a node is mentioned in one chunk (idempotent)."""
    with get_db() as conn:
        conn.cursor().execute(
            """
            INSERT INTO kg_occurrences (node_id, user_id, doc_id, chunk_index, mention_text)
            VALUES (%s::uuid, %s, %s, %s, %s)
            ON CONFLICT (node_id, doc_id, chunk_index) DO NOTHING
            """,
            (node_id, user_id, doc_id, chunk_index, mention_text),
        )


def add_kg_cooccurrences(user_id, rows):
    """Insert many co-occurrence edges in one transaction (rows: src, dst, doc_id, chunk)."""
    if not rows:
        return
    with get_db() as conn:
        conn.cursor().executemany(
            """
            INSERT INTO kg_edges (user_id, src_id, dst_id, predicate, weight, doc_id, chunk_index, evidence, source_kind)
            VALUES (%s, %s::uuid, %s::uuid, 'co-occurs', 1, %s, %s, '', 'document')
            ON CONFLICT (user_id, src_id, dst_id, predicate) DO NOTHING
            """,
            [(user_id, src, dst, doc, chunk) for src, dst, doc, chunk in rows],
        )


def add_kg_cooccurrence(user_id, src_id, dst_id, doc_id, chunk_index):
    """Link two entities that were mentioned in the same chunk.

    Unlike a model-proposed relation this is structural evidence, so it carries
    the minimum weight and never accumulates: re-extracting the same chunk must
    not make a co-occurrence look stronger than a stated relation. ``ON CONFLICT
    DO NOTHING`` is what keeps a rebuild idempotent.
    """
    with get_db() as conn:
        conn.cursor().execute(
            """
            INSERT INTO kg_edges (user_id, src_id, dst_id, predicate, weight, doc_id, chunk_index, evidence, source_kind)
            VALUES (%s, %s::uuid, %s::uuid, 'co-occurs', 1, %s, %s, '', 'document')
            ON CONFLICT (user_id, src_id, dst_id, predicate) DO NOTHING
            """,
            (user_id, src_id, dst_id, doc_id, chunk_index),
        )


def upsert_kg_edge(user_id, src_id, dst_id, predicate, doc_id, chunk_index, evidence="", source_kind="document"):
    """Insert a relation, or raise the weight of the identical one."""
    with get_db() as conn:
        conn.cursor().execute(
            """
            INSERT INTO kg_edges (user_id, src_id, dst_id, predicate, doc_id, chunk_index, evidence, source_kind)
            VALUES (%s, %s::uuid, %s::uuid, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, src_id, dst_id, predicate)
            DO UPDATE SET weight = kg_edges.weight + 1
            """,
            (user_id, src_id, dst_id, predicate, doc_id, chunk_index, evidence, source_kind),
        )


def find_kg_node_ids(user_id, lemmas, doc_ids=None, limit=8):
    """Nodes whose lemmas overlap the given ones, rarest match first.

    ``doc_ids`` restricts the answer to nodes mentioned inside those documents,
    which is how a share recipient and a request naming specific documents stay
    inside their scope.
    """
    if not lemmas:
        return []
    params = [list(lemmas), user_id, list(lemmas)]
    scope_sql = ""
    if doc_ids is not None:
        scope_sql = (
            " AND EXISTS (SELECT 1 FROM kg_occurrences o"
            " WHERE o.node_id = n.id AND o.user_id = n.user_id AND o.doc_id = ANY(%s::text[]))"
        )
        params.append(list(doc_ids))
    params.append(limit)
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            f"""
            SELECT n.id,
                   cardinality(ARRAY(SELECT unnest(n.lemmas) INTERSECT SELECT unnest(%s::text[]))) AS matched
            FROM kg_nodes n
            WHERE n.user_id = %s AND n.lemmas && %s::text[]{scope_sql}
            ORDER BY matched DESC, n.name
            LIMIT %s
            """,
            tuple(params),
        )
        return [(str(row["id"]), int(row["matched"])) for row in c.fetchall()]


def get_kg_node_ids_for_chunks(user_id, refs):
    """Nodes mentioned in the given ``(doc_id, chunk_index)`` pairs."""
    if not refs:
        return []
    doc_ids = sorted({doc_id for doc_id, _ in refs})
    wanted = set(refs)
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT node_id, doc_id, chunk_index FROM kg_occurrences"
            " WHERE user_id = %s AND doc_id = ANY(%s::text[])",
            (user_id, doc_ids),
        )
        found = []
        for row in c.fetchall():
            if (row["doc_id"], row["chunk_index"]) in wanted:
                node_id = str(row["node_id"])
                if node_id not in found:
                    found.append(node_id)
        return found


def get_kg_edges(user_id, node_ids, hops=2, doc_ids=None):
    """Breadth-first edges around ``node_ids``, scoped to ``doc_ids``.

    Each returned edge carries the distance at which it was reached, so the
    caller can weigh a direct relation above a two-hop one.
    """
    if not node_ids or hops < 1:
        return []
    visited = {str(node_id) for node_id in node_ids}
    frontier = list(visited)
    edges = []
    seen_ids = set()
    with get_db() as conn:
        c = conn.cursor()
        for distance in range(1, hops + 1):
            if not frontier:
                break
            params = [user_id, frontier, frontier]
            scope_sql = ""
            if doc_ids is not None:
                scope_sql = " AND doc_id = ANY(%s::text[])"
                params.append(list(doc_ids))
            c.execute(
                f"""
                SELECT id, src_id, dst_id, predicate, weight, doc_id, chunk_index, evidence
                FROM kg_edges
                WHERE user_id = %s AND (src_id = ANY(%s::uuid[]) OR dst_id = ANY(%s::uuid[])){scope_sql}
                """,
                tuple(params),
            )
            next_frontier = []
            for row in c.fetchall():
                if row["id"] in seen_ids:
                    continue
                seen_ids.add(row["id"])
                edges.append(
                    {
                        "id": row["id"],
                        "src_id": str(row["src_id"]),
                        "dst_id": str(row["dst_id"]),
                        "predicate": row["predicate"],
                        "weight": int(row["weight"]),
                        "doc_id": row["doc_id"],
                        "chunk_index": row["chunk_index"],
                        "evidence": row["evidence"],
                        "distance": distance,
                    }
                )
                for endpoint in (str(row["src_id"]), str(row["dst_id"])):
                    if endpoint not in visited:
                        visited.add(endpoint)
                        next_frontier.append(endpoint)
            frontier = next_frontier
    return edges


def _delete_kg_rows(cursor, doc_id, user_id):
    """Remove every graph row derived from one document, then orphan nodes.

    Shared by ``delete_kg_document`` and ``delete_document`` so the cascade
    runs inside the caller's transaction when there is one.
    """
    cursor.execute("DELETE FROM kg_occurrences WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
    cursor.execute("DELETE FROM kg_edges WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
    cursor.execute("DELETE FROM kg_doc_vectors WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
    cursor.execute("DELETE FROM kg_build_state WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
    cursor.execute(
        "DELETE FROM kg_doc_edges WHERE user_id = %s AND (src_doc_id = %s OR dst_doc_id = %s)",
        (user_id, doc_id, doc_id),
    )
    cursor.execute(
        "DELETE FROM kg_nodes n WHERE n.user_id = %s"
        " AND NOT EXISTS (SELECT 1 FROM kg_occurrences o WHERE o.node_id = n.id)",
        (user_id,),
    )


def delete_kg_document(doc_id, user_id):
    """Drop every graph row derived from one document, then orphan nodes."""
    with get_db() as conn:
        _delete_kg_rows(conn.cursor(), doc_id, user_id)


def get_kg_build_state(doc_id, user_id):
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM kg_build_state WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
        row = c.fetchone()
        return dict(row) if row else None


def set_kg_build_state(doc_id, user_id, status, chunks_total=0, chunks_done=0, model="", error=""):
    with get_db() as conn:
        conn.cursor().execute(
            """
            INSERT INTO kg_build_state (doc_id, user_id, status, chunks_total, chunks_done, model, error, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (doc_id) DO UPDATE
            SET status = EXCLUDED.status, chunks_total = EXCLUDED.chunks_total,
                chunks_done = EXCLUDED.chunks_done, model = EXCLUDED.model,
                error = EXCLUDED.error, updated_at = CURRENT_TIMESTAMP
            """,
            (doc_id, user_id, status, chunks_total, chunks_done, model, error),
        )


def add_kg_extract_stats(doc_id, user_id, entities, relations_found, relations_kept):
    """Accumulate what one chunk's extraction produced and what survived."""
    with get_db() as conn:
        conn.cursor().execute(
            "UPDATE kg_build_state SET entities_found = entities_found + %s,"
            " relations_found = relations_found + %s, relations_kept = relations_kept + %s"
            " WHERE doc_id = %s AND user_id = %s",
            (int(entities), int(relations_found), int(relations_kept), doc_id, user_id),
        )


def kg_extraction_stats(user_id):
    """Aggregate extraction counters and graph shape for one account."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT coalesce(sum(entities_found), 0) AS entities,"
            " coalesce(sum(relations_found), 0) AS found,"
            " coalesce(sum(relations_kept), 0) AS kept,"
            " coalesce(sum(chunks_done), 0) AS chunks"
            " FROM kg_build_state WHERE user_id = %s",
            (user_id,),
        )
        totals = dict(c.fetchone())
        c.execute(
            "SELECT count(*) AS nodes,"
            " (SELECT count(*) FROM kg_nodes n2 WHERE n2.user_id = %s AND NOT EXISTS"
            "  (SELECT 1 FROM kg_edges e WHERE e.user_id = %s AND (e.src_id = n2.id OR e.dst_id = n2.id))) AS isolated"
            " FROM kg_nodes WHERE user_id = %s",
            (user_id, user_id, user_id),
        )
        shape = dict(c.fetchone())
        c.execute("SELECT count(*) AS edges FROM kg_edges WHERE user_id = %s", (user_id,))
        edges = int(c.fetchone()["edges"])
        c.execute(
            "SELECT predicate, count(*) AS n FROM kg_edges WHERE user_id = %s"
            " GROUP BY predicate ORDER BY n DESC LIMIT 8",
            (user_id,),
        )
        predicates = [(row["predicate"], int(row["n"])) for row in c.fetchall()]
    totals.update(shape)
    totals["edges"] = edges
    totals["predicates"] = predicates
    return totals


def kg_status(user_id):
    """Counters the UI and the CLI print."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT
                (SELECT count(*) FROM kg_build_state WHERE user_id = %s) AS documents,
                (SELECT coalesce(sum(chunks_total), 0) FROM kg_build_state WHERE user_id = %s) AS chunks_total,
                (SELECT coalesce(sum(chunks_done), 0) FROM kg_build_state WHERE user_id = %s) AS chunks_done,
                (SELECT count(*) FROM kg_nodes WHERE user_id = %s) AS nodes,
                (SELECT count(*) FROM kg_edges WHERE user_id = %s) AS edges
            """,
            (user_id,) * 5,
        )
        row = dict(c.fetchone())
    row["ready"] = bool(row["nodes"] and row["chunks_done"] >= row["chunks_total"] > 0)
    return row


def replace_kg_doc_edges(user_id, edges):
    """Swap the whole document layer of one account for ``edges``."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM kg_doc_edges WHERE user_id = %s", (user_id,))
        if edges:
            c.executemany(
                "INSERT INTO kg_doc_edges (user_id, src_doc_id, dst_doc_id, score) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                [(user_id, src, dst, float(score)) for src, dst, score in edges],
            )
    return len(edges)


def get_kg_doc_edges(user_id, doc_id):
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT dst_doc_id, score FROM kg_doc_edges WHERE user_id = %s AND src_doc_id = %s"
            " ORDER BY score DESC",
            (user_id, doc_id),
        )
        return [(row["dst_doc_id"], float(row["score"])) for row in c.fetchall()]


def get_rag_chunk(user_id, doc_id, chunk_index):
    """One indexed chunk of a document, or ``None`` when it does not exist."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT text FROM rag_chunks WHERE user_id = %s AND doc_id = %s AND chunk_index = %s",
            (user_id, doc_id, chunk_index),
        )
        row = c.fetchone()
        return row["text"] if row else None


def get_rag_chunk_window(user_id, doc_id, chunk_index, chars=200):
    """The chunk plus a slice of its neighbours, for relation context."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT chunk_index, text FROM rag_chunks WHERE user_id = %s AND doc_id = %s"
            " AND chunk_index BETWEEN %s AND %s ORDER BY chunk_index",
            (user_id, doc_id, int(chunk_index) - 1, int(chunk_index) + 1),
        )
        rows = {int(row["chunk_index"]): row["text"] or "" for row in c.fetchall()}
    return (
        rows.get(int(chunk_index)) or "",
        (rows.get(int(chunk_index) - 1) or "")[-chars:],
        (rows.get(int(chunk_index) + 1) or "")[:chars],
    )


def get_rag_chunks(user_id, refs):
    """Chunk texts and file names for many ``(doc_id, chunk_index)`` at once.

    The graph stage reads the chunks behind a dozen edges; one connection per
    chunk was a dozen short-lived connections inside a single search.
    """
    if not refs:
        return {}
    wanted = {(str(doc_id), int(index)) for doc_id, index in refs}
    doc_ids = sorted({doc_id for doc_id, _ in wanted})
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT doc_id, chunk_index, text, filename FROM rag_chunks"
            " WHERE user_id = %s AND doc_id = ANY(%s::text[])",
            (user_id, doc_ids),
        )
        return {
            (row["doc_id"], int(row["chunk_index"])): (row["text"], row["filename"] or "")
            for row in c.fetchall()
            if (row["doc_id"], int(row["chunk_index"])) in wanted
        }


def count_rag_chunks(user_id, doc_id):
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT count(*) AS n FROM rag_chunks WHERE user_id = %s AND doc_id = %s", (user_id, doc_id))
        return int(c.fetchone()["n"])


def get_kg_node_names(user_id, node_ids):
    """Display names of graph nodes, keyed by id."""
    if not node_ids:
        return {}
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, name FROM kg_nodes WHERE user_id = %s AND id = ANY(%s::uuid[])",
            (user_id, [str(node_id) for node_id in node_ids]),
        )
        return {str(row["id"]): row["name"] for row in c.fetchall()}


def get_document_filenames(user_id, doc_ids):
    """File names of documents, keyed by id (used to cite graph evidence)."""
    if not doc_ids:
        return {}
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT id, filename FROM documents WHERE user_id = %s AND id = ANY(%s::text[])", (user_id, list(doc_ids)))
        return {row["id"]: row["filename"] for row in c.fetchall()}


def get_kg_graph(user_id, doc_id="", kind="", limit=400, doc_ids=None):
    """Nodes and the edges among them, for the graph view."""
    limit = max(1, int(limit))
    params: list = [user_id]
    filters = ""
    if kind:
        filters += " AND n.kind = %s"
        params.append(kind)
    if doc_id:
        filters += (
            " AND EXISTS (SELECT 1 FROM kg_occurrences o"
            " WHERE o.node_id = n.id AND o.user_id = n.user_id AND o.doc_id = %s)"
        )
        params.append(doc_id)
    elif doc_ids is not None:
        filters += (
            " AND EXISTS (SELECT 1 FROM kg_occurrences o"
            " WHERE o.node_id = n.id AND o.user_id = n.user_id AND o.doc_id = ANY(%s::text[]))"
        )
        params.append(list(doc_ids))
    params.append(limit)
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            f"""
            SELECT n.id, n.name, n.kind, n.description,
                   (SELECT count(*) FROM kg_occurrences o WHERE o.node_id = n.id) AS mentions
            FROM kg_nodes n
            WHERE n.user_id = %s{filters}
            ORDER BY mentions DESC, n.name
            LIMIT %s
            """,
            tuple(params),
        )
        nodes = [
            {
                "id": str(row["id"]),
                "label": row["name"],
                "kind": row["kind"],
                "description": row["description"] or "",
                "mentions": int(row["mentions"] or 0),
            }
            for row in c.fetchall()
        ]
        if not nodes:
            return {"nodes": [], "edges": []}
        ids = [node["id"] for node in nodes]
        # Nodes are capped by the caller; edges need a cap of their own or a
        # dense account returns tens of thousands of links in one response.
        c.execute(
            "SELECT src_id, dst_id, predicate, weight, doc_id FROM kg_edges"
            " WHERE user_id = %s AND src_id = ANY(%s::uuid[]) AND dst_id = ANY(%s::uuid[])"
            " ORDER BY weight DESC LIMIT %s",
            (user_id, ids, ids, max(1, limit * 4)),
        )
        edges = [
            {
                "source": str(row["src_id"]),
                "target": str(row["dst_id"]),
                "predicate": row["predicate"],
                "weight": int(row["weight"] or 1),
                "doc_id": row["doc_id"],
            }
            for row in c.fetchall()
        ]
    return {"nodes": nodes, "edges": edges}


def store_rag_chunks(
    user_id: str,
    doc_id: str,
    filename: str,
    chunks: list[str],
    refresh: bool = True,
    indices: list[int] | None = None,
    lemma_source: tuple[str, str] | None = None,
) -> None:
    """Mirror a document's chunks for the lexical half, in one statement.

    ``execute_values`` joins the rows into one ``INSERT`` (psycopg2's
    ``executemany`` still sends one statement per row), so a document costs one
    statement per 500-row page instead of one per chunk.

    ``refresh=False`` skips the statistics rebuild: a caller that stores many
    documents in a row rebuilds once at the end instead of paying a full pass
    over the corpus per document.

    ``lemma_source`` names a mirrored document whose chunks hold the same text
    (the embedding-reuse copy): their lemmas are reused by chunk index instead
    of running the analyzer again.
    """
    from app.lemmatizer import lemmas as lemmatize

    order = indices if indices is not None else list(range(len(chunks)))
    with get_db() as conn:
        cursor = conn.cursor()
        reused: dict[int, list[str]] = {}
        if lemma_source is not None:
            cursor.execute(
                "SELECT chunk_index, lemmas FROM rag_chunks"
                " WHERE user_id = %s AND doc_id = %s AND lemmas IS NOT NULL",
                lemma_source,
            )
            reused = {int(row["chunk_index"]): list(row["lemmas"]) for row in cursor.fetchall()}
        rows = []
        for index, chunk in zip(order, chunks, strict=False):
            lemmas = reused.get(int(index))
            rows.append(
                (user_id, doc_id, int(index), filename, chunk, lemmas if lemmas is not None else lemmatize(chunk))
            )
        cached = refresh and _lexical_stats_present(cursor, user_id)
        old_counts = _term_counts_for_document(cursor, user_id, doc_id) if cached else {}
        cursor.execute("DELETE FROM rag_chunks WHERE user_id = %s AND doc_id = %s", (user_id, doc_id))
        if rows:
            execute_values(
                cursor,
                "INSERT INTO rag_chunks (user_id, doc_id, chunk_index, filename, text, lemmas)"
                " VALUES %s ON CONFLICT DO NOTHING",
                rows,
                page_size=500,
            )
        if refresh:
            if cached:
                new_counts = _term_counts_for_document(cursor, user_id, doc_id)
                _refresh_lexical_totals(cursor, user_id)
                _apply_rag_term_delta(cursor, user_id, old_counts, new_counts)
            else:
                _rebuild_lexical_stats(cursor, user_id)


def delete_rag_chunks(user_id: str, doc_id: str, refresh: bool = True) -> None:
    """Remove one document's mirrored chunks and refresh the statistics."""
    with get_db() as conn:
        cursor = conn.cursor()
        cached = refresh and _lexical_stats_present(cursor, user_id)
        old_counts = _term_counts_for_document(cursor, user_id, doc_id) if cached else {}
        cursor.execute("DELETE FROM rag_chunks WHERE user_id = %s AND doc_id = %s", (user_id, doc_id))
        if refresh:
            if cached:
                _refresh_lexical_totals(cursor, user_id)
                _apply_rag_term_delta(cursor, user_id, old_counts, {})
            else:
                _rebuild_lexical_stats(cursor, user_id)


def _lexical_stats_present(cursor, user_id: str) -> bool:
    cursor.execute("SELECT 1 FROM rag_stats WHERE user_id = %s", (user_id,))
    return cursor.fetchone() is not None


def _term_counts_for_document(cursor, user_id: str, doc_id: str) -> dict[str, int]:
    cursor.execute(
        """
        SELECT term, count(*) AS n
        FROM rag_chunks rc, unnest(rc.lemmas) AS term
        WHERE rc.user_id = %s AND rc.doc_id = %s AND rc.lemmas IS NOT NULL
        GROUP BY term
        """,
        (user_id, doc_id),
    )
    return {str(row["term"]): int(row["n"]) for row in cursor.fetchall()}


def _refresh_lexical_totals(cursor, user_id: str) -> None:
    """Refresh n_chunks/avgdl exactly as the live count does (no unnest)."""
    cursor.execute(
        """
        INSERT INTO rag_stats (user_id, n_chunks, avgdl)
        SELECT %s, count(*), coalesce(avg(cardinality(lemmas)), 0)
        FROM rag_chunks WHERE user_id = %s AND lemmas IS NOT NULL
        ON CONFLICT (user_id) DO UPDATE
        SET n_chunks = EXCLUDED.n_chunks, avgdl = EXCLUDED.avgdl, updated_at = now()
        """,
        (user_id, user_id),
    )


def _apply_rag_term_delta(
    cursor, user_id: str, old_counts: dict[str, int], new_counts: dict[str, int]
) -> None:
    """Apply only the changed term frequencies instead of regrouping the corpus."""
    delta: dict[str, int] = {}
    for term in old_counts.keys() | new_counts.keys():
        change = new_counts.get(term, 0) - old_counts.get(term, 0)
        if change:
            delta[term] = change
    if not delta:
        return
    positive = [(user_id, term, change) for term, change in delta.items() if change > 0]
    negative = [(term, change) for term, change in delta.items() if change < 0]
    negative_terms = [term for term, _change in negative]
    negative_changes = [change for _term, change in negative]
    if positive:
        execute_values(
            cursor,
            "INSERT INTO rag_term_df (user_id, term, df) VALUES %s"
            " ON CONFLICT (user_id, term) DO UPDATE SET df = rag_term_df.df + EXCLUDED.df",
            positive,
            page_size=500,
        )
    if negative_terms:
        cursor.execute(
            """
            UPDATE rag_term_df AS t
            SET df = t.df + v.delta
            FROM unnest(%s::text[], %s::integer[]) AS v(term, delta)
            WHERE t.user_id = %s AND t.term = v.term
            """,
            (negative_terms, negative_changes, user_id),
        )
        cursor.execute("DELETE FROM rag_term_df WHERE user_id = %s AND df <= 0", (user_id,))


def _rebuild_lexical_stats(cursor, user_id: str) -> None:
    """Rewrite one user's BM25 statistics through ``cursor``."""
    _refresh_lexical_totals(cursor, user_id)
    cursor.execute("DELETE FROM rag_term_df WHERE user_id = %s", (user_id,))
    cursor.execute(
        """
        INSERT INTO rag_term_df (user_id, term, df)
        SELECT %s, term, count(*)
        FROM rag_chunks rc, unnest(rc.lemmas) AS term
        WHERE rc.user_id = %s AND rc.lemmas IS NOT NULL
        GROUP BY term
        """,
        (user_id, user_id),
    )


def rebuild_lexical_stats(user_id: str, conn: Any | None = None) -> None:
    """Recompute the BM25 corpus statistics of one user.

    Pass ``conn`` to stay inside the caller's transaction (the chunk write that
    just happened is not visible to another connection yet).
    """
    if conn is not None:
        _rebuild_lexical_stats(conn.cursor(), user_id)
        return
    with get_db() as own:
        _rebuild_lexical_stats(own.cursor(), user_id)


def read_lexical_stats(
    user_id: str, terms: list[str], conn: Any | None = None
) -> dict[str, Any] | None:
    """The cached BM25 statistics, or ``None`` when the user has no row.

    Two primary-key lookups replace the per-query scan of ``rag_chunks``; the
    caller falls back to counting live when this returns ``None``. Pass ``conn``
    to read inside the caller's transaction, so the numbers and the rows they
    score come from the same snapshot.
    """

    def _read(cursor) -> dict[str, Any] | None:
        cursor.execute("SELECT n_chunks, avgdl FROM rag_stats WHERE user_id = %s", (user_id,))
        row = cursor.fetchone()
        if not row:
            return None
        df: dict[str, int] = {}
        if terms:
            cursor.execute(
                "SELECT term, df FROM rag_term_df WHERE user_id = %s AND term = ANY(%s)",
                (user_id, list(terms)),
            )
            df = {item["term"]: int(item["df"]) for item in cursor.fetchall()}
        return {"n_chunks": int(row["n_chunks"]), "avgdl": float(row["avgdl"]), "df": df}

    if conn is not None:
        return _read(conn.cursor())
    with get_db() as own:
        return _read(own.cursor())


def get_kg_counts(user_id, doc_ids=None):
    """Total nodes and edges in scope, not just the ones a page returns."""
    params: list = [user_id]
    scope_sql = ""
    if doc_ids is not None:
        scope_sql = (
            " AND EXISTS (SELECT 1 FROM kg_occurrences o"
            " WHERE o.node_id = n.id AND o.user_id = n.user_id AND o.doc_id = ANY(%s::text[]))"
        )
        params.append(list(doc_ids))
    with get_db() as conn:
        c = conn.cursor()
        c.execute(f"SELECT count(*) AS n FROM kg_nodes n WHERE n.user_id = %s{scope_sql}", tuple(params))
        nodes = int(c.fetchone()["n"])
        c.execute("SELECT count(*) AS n FROM kg_edges WHERE user_id = %s", (user_id,))
        edges = int(c.fetchone()["n"])
    return {"nodes": nodes, "edges": edges}


def get_kg_document_graph(user_id, limit=400, doc_ids=None):
    """The document layer: indexed documents and their similarity edges."""
    limit = max(1, int(limit))
    params: list = [user_id]
    scope_sql = ""
    if doc_ids is not None:
        scope_sql = " AND id = ANY(%s::text[])"
        params.append(list(doc_ids))
    params.append(limit)
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, filename FROM documents WHERE user_id = %s AND index_status = 'indexed'"
            f"{scope_sql} ORDER BY filename LIMIT %s",
            tuple(params),
        )
        nodes = [
            {"id": row["id"], "label": row["filename"], "kind": "document", "description": "", "mentions": 0}
            for row in c.fetchall()
        ]
        if not nodes:
            return {"nodes": [], "edges": []}
        ids = [node["id"] for node in nodes]
        c.execute(
            "SELECT src_doc_id, dst_doc_id, score FROM kg_doc_edges"
            " WHERE user_id = %s AND src_doc_id = ANY(%s::text[]) AND dst_doc_id = ANY(%s::text[])",
            (user_id, ids, ids),
        )
        edges = [
            {
                "source": row["src_doc_id"],
                "target": row["dst_doc_id"],
                "predicate": "similar",
                "weight": round(float(row["score"]), 3),
                "doc_id": row["src_doc_id"],
            }
            for row in c.fetchall()
        ]
    return {"nodes": nodes, "edges": edges}


def save_push_subscription(user_id: str, endpoint: str, p256dh: str, auth: str) -> None:
    """Store or refresh one browser push subscription for an account."""
    with get_db() as conn:
        conn.cursor().execute(
            """
            INSERT INTO push_subscriptions (id, user_id, endpoint, p256dh, auth)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (endpoint) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                p256dh = EXCLUDED.p256dh,
                auth = EXCLUDED.auth,
                created_at = now()
            """,
            (str(uuid.uuid4()), user_id, endpoint, p256dh, auth),
        )


def delete_push_subscription(user_id: str, endpoint: str) -> bool:
    """Remove a subscription only when it belongs to the calling account."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "DELETE FROM push_subscriptions WHERE user_id = %s AND endpoint = %s",
            (user_id, endpoint),
        )
        return bool(c.rowcount)


def delete_push_subscription_by_endpoint(endpoint: str) -> bool:
    """Drop an expired endpoint reported by the push service."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM push_subscriptions WHERE endpoint = %s", (endpoint,))
        return bool(c.rowcount)


def list_push_subscriptions(user_id: str) -> list[dict[str, Any]]:
    """All push subscriptions of an account, oldest first."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT id, user_id, endpoint, p256dh, auth, created_at"
            " FROM push_subscriptions WHERE user_id = %s ORDER BY created_at ASC",
            (user_id,),
        )
        return [dict(row) for row in c.fetchall()]
