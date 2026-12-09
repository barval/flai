# app/routes/admin.py
import json
import logging
import os
import re
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import wraps
from typing import Any

import magic
import requests
from flask import Blueprint, current_app, jsonify, render_template, request, session
from flask_babel import gettext as _

from app import db
from app.database import get_db
from app.model_config import get_model_config
from app.userdb import create_user, delete_user, get_user_by_login, list_users, update_password, update_user
from app.validators import ValidationError, validate_model_config_update, validate_user_input
from app.vram_estimate import (
    TIER_VRAM_GOOD_PCT,
    _classify_model_fit,
    _estimate_model_vram,
    _find_gguf_path,
    _get_actual_vram_mb,
    _get_free_ram_mb,
    _kv_per_token_for_module,
    is_qwen4_model,
    ple_table_mb,
)

# Re-exported for backward compatibility: patched/tested via app.routes.admin.
from app.vram_estimate import _get_total_ram_mb as _get_total_ram_mb

bp = Blueprint("admin", __name__, url_prefix="/admin")
logger = logging.getLogger(__name__)


def get_file_size_bytes(path: str) -> int:
    """Get file size in bytes."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def get_folder_size_bytes(folder_path: str) -> int:
    """Get total size of all files in a folder recursively."""
    total_size = 0
    if not os.path.exists(folder_path):
        return 0
    for dirpath, _dirnames, filenames in os.walk(folder_path):
        for filename in filenames:
            file_path = os.path.join(dirpath, filename)
            try:
                total_size += os.path.getsize(file_path)
            except OSError:
                continue
    return total_size


def _database_sizes() -> tuple[int, int]:
    """Return the PostgreSQL storage of the user and chat tables, in bytes.

    PostgreSQL is one database, so the legacy «User DB» / «Chat DB» labels are
    mapped to the tables that belong to each area. ``to_regclass`` keeps a
    legacy schema without one of the tables from failing the whole panel.
    """
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """
                SELECT
                    COALESCE(pg_total_relation_size(to_regclass('users')), 0)
                    + COALESCE(pg_total_relation_size(to_regclass('user_sessions')), 0)
                    + COALESCE(pg_total_relation_size(to_regclass('user_storage')), 0) AS user_db_size,
                    COALESCE(pg_total_relation_size(to_regclass('chat_sessions')), 0)
                    + COALESCE(pg_total_relation_size(to_regclass('messages')), 0)
                    + COALESCE(pg_total_relation_size(to_regclass('session_visits')), 0) AS chat_db_size
                """
            )
            row = c.fetchone()
            if not row:
                return 0, 0
            return int(row["user_db_size"] or 0), int(row["chat_db_size"] or 0)
    except Exception as e:
        logger.warning(f"Could not measure PostgreSQL table sizes: {e}")
        return 0, 0


def _slm_fact_counts() -> dict[str, int]:
    """Return per-profile active fact counts from the SLM daemon DB.

    The daemon ``memory.db`` lives on a root-owned named volume reachable only
    inside flai-slm, so the counts are fetched with one docker call using a
    GROUP BY query. Returns an empty dict when the daemon is unreachable.
    """
    script = (
        "import sqlite3;"
        "c=sqlite3.connect('file:/root/.superlocalmemory/memory.db?mode=ro',uri=True);"
        "print('\\n'.join('|'.join(map(str,r)) for r in "
        'c.execute("SELECT profile_id, COUNT(*) FROM atomic_facts '
        "WHERE lifecycle='active' GROUP BY profile_id\") or []))"
    )
    try:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "flai-slm",
                "python3",
                "-c",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception as e:
        logger.warning(f"SLM fact count via docker failed: {e}")
        return {}
    if result.returncode != 0:
        logger.warning(f"SLM fact count via docker failed: {result.stderr[:300]}")
        return {}
    counts: dict[str, int] = {}
    for line in result.stdout.splitlines():
        profile, _, count = line.partition("|")
        try:
            counts[profile] = int(count)
        except ValueError:
            continue
    return counts


def admin_required(f):
    """Decorator to require admin privileges."""

    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            return jsonify({"error": _("Forbidden")}), 403
        return f(*args, **kwargs)

    return decorated


@bp.route("/")
@admin_required
def admin_panel():
    """Render admin panel with database sizes."""
    rooms = {}
    if "cam" in current_app.modules and current_app.modules["cam"].available:
        rooms = current_app.modules["cam"].get_all_rooms()

    # Camera rooms from DB (for the Cameras CRUD tab)
    camera_rooms = []
    try:
        from app.cameradb import get_all_camera_rooms

        camera_rooms = get_all_camera_rooms(enabled_only=False)
    except Exception as e:
        logger.warning(f"Failed to load camera rooms for admin panel: {e}")

    # PostgreSQL table sizes for the legacy «User DB» / «Chat DB» labels; the
    # folder sizes below are the real bytes of the uploads/documents trees.
    user_db_size, chat_db_size = _database_sizes()
    uploads_folder = current_app.config.get("UPLOAD_FOLDER", "data/uploads")
    files_db_size = get_folder_size_bytes(uploads_folder)
    documents_folder = current_app.config.get("DOCUMENTS_FOLDER", "data/documents")
    documents_db_size = get_folder_size_bytes(documents_folder)
    dedup_saved_bytes = db.document_blob_savings_bytes()

    # Get chunk configuration from RAG module
    chunk_size = 500
    chunk_overlap = 50
    chunk_strategy = "fixed"
    rag_top_k = 20
    max_top_k = 100
    rag_threshold_default = 0.3
    rag_threshold_reasoning = 0.3
    if "rag" in current_app.modules and current_app.modules["rag"]:
        rag = current_app.modules["rag"]
        chunk_size = rag.chunk_size
        chunk_overlap = rag.chunk_overlap
        chunk_strategy = rag.chunk_strategy
        rag_top_k = rag.top_k

    # Calculate max_top_k: 30% of reasoning model context / chunk_size (in tokens)
    # chunk_size is in characters, need to convert to tokens (TOKEN_CHARS ~3 chars/token)
    reasoning_config = get_model_config("reasoning")
    if reasoning_config:
        ctx_length = reasoning_config.get("context_length", 8192)
        max_context_tokens = int(ctx_length * 0.30)
        token_chars = current_app.config.get("TOKEN_CHARS", 3)
        chunk_size_tokens = chunk_size / token_chars
        max_top_k = max(1, int(max_context_tokens / chunk_size_tokens))

    # Clamp displayed rag_top_k to max allowed
    if rag_top_k > max_top_k:
        rag_top_k = max_top_k

    # Get RAG thresholds from config
    rag_threshold_default = current_app.config.get("RAG_RELEVANCE_THRESHOLD_DEFAULT", 0.3)
    rag_threshold_reasoning = current_app.config.get("RAG_RELEVANCE_THRESHOLD_REASONING", 0.3)

    # Reranker: a CPU cross-encoder chosen in the Models tab like any module.
    # llama_swap_config.reranker_path() owns the file decision (configured model
    # first, legacy path as the fallback).
    rag_rerank_enabled = bool(current_app.config.get("RAG_RERANK_ENABLED", False))
    rag_rerank_candidates = int(current_app.config.get("RAG_RERANK_CANDIDATES", 10))
    rag_rerank_timeout = int(current_app.config.get("RAG_RERANK_TIMEOUT", 10))

    backend_type = current_app.config.get("LLAMACP_BACKEND", "llamacpp")
    llama_swap_url = current_app.config.get("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")

    return render_template(
        "admin.html",
        rooms=rooms,
        camera_rooms=camera_rooms,
        camera_enabled=current_app.config.get("CAMERA_ENABLED", False),
        chat_db_size=chat_db_size,
        user_db_size=user_db_size,
        files_db_size=files_db_size,
        documents_db_size=documents_db_size,
        dedup_saved_bytes=dedup_saved_bytes,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        chunk_strategy=chunk_strategy,
        rag_top_k=rag_top_k,
        max_top_k=max_top_k,
        rag_threshold_default=rag_threshold_default,
        rag_threshold_reasoning=rag_threshold_reasoning,
        rag_rerank_enabled=rag_rerank_enabled,
        rag_rerank_candidates=rag_rerank_candidates,
        rag_rerank_timeout=rag_rerank_timeout,
        backend_type=backend_type,
        llama_swap_url=llama_swap_url,
    )


@bp.route("/api/users", methods=["GET"])
@admin_required
def get_users():
    """Get list of all users with stats.
    Optimized to avoid N+1 queries by using a single JOIN query.
    """
    try:
        users = list_users(exclude_admin=True)
        result = []

        # Build a single optimized query with all stats using JOINs
        with get_db() as conn:
            monthly_requests: dict[str, int] = {}
            storage_limits: dict[str, int] = {}
            c = conn.cursor()
            c.execute(
                "SELECT user_id, COALESCE(SUM(request_count), 0) AS n FROM web_requests "
                "WHERE occurred_at >= date_trunc('month', now()) GROUP BY user_id"
            )
            for row in c.fetchall():
                monthly_requests[row["user_id"]] = int(row["n"])
            c.execute("SELECT user_id, limit_bytes FROM user_storage WHERE limit_bytes IS NOT NULL")
            for row in c.fetchall():
                storage_limits[row["user_id"]] = int(row["limit_bytes"])

            for u in users:
                # Single query with subqueries for all stats - no N+1
                c = conn.cursor()
                c.execute(
                    """
                    SELECT
                        COUNT(DISTINCT cs.id) as sessions,
                        COUNT(m.id) as messages,
                        COALESCE(SUM(m.prompt_tokens), 0) as outgoing_tokens,
                        COALESCE(SUM(m.completion_tokens), 0) as incoming_tokens,
                        (SELECT COUNT(*) FROM documents
                         WHERE user_id = %s) as documents_count,
                        (SELECT COUNT(DISTINCT m2.file_path)
                         FROM messages m2
                         JOIN chat_sessions cs2 ON m2.session_id = cs2.id
                         WHERE cs2.user_id = %s AND m2.file_path IS NOT NULL AND m2.file_path != '') as files_count,
                        (SELECT COUNT(*) FROM api_tokens
                         WHERE login = %s AND revoked_at IS NULL) as api_keys_count,
                        (SELECT COUNT(*) FROM tasks
                         WHERE user_id = %s) as tasks_count,
                        (SELECT COALESCE(SUM(
                            COALESCE((ts.extra->'usage_total'->>'prompt_tokens')::bigint,
                                     (ts.extra->'usage'->>'prompt_tokens')::bigint, 0)
                          + COALESCE((ts.extra->'checkpoint_usage_total'->>'prompt_tokens')::bigint,
                                     (ts.extra->'checkpoint_usage'->>'prompt_tokens')::bigint, 0)
                         ), 0)
                         FROM task_steps ts JOIN tasks t2 ON ts.task_id = t2.id
                         WHERE t2.user_id = %s) as task_outgoing,
                        (SELECT COALESCE(SUM(
                            COALESCE((ts.extra->'usage_total'->>'completion_tokens')::bigint,
                                     (ts.extra->'usage'->>'completion_tokens')::bigint, 0)
                          + COALESCE((ts.extra->'checkpoint_usage_total'->>'completion_tokens')::bigint,
                                     (ts.extra->'checkpoint_usage'->>'completion_tokens')::bigint, 0)
                         ), 0)
                         FROM task_steps ts JOIN tasks t2 ON ts.task_id = t2.id
                         WHERE t2.user_id = %s) as task_incoming,
                        (SELECT COALESCE(SUM(COALESCE((u.usage->>'prompt_tokens')::bigint, 0)), 0)
                         FROM tasks t3
                         CROSS JOIN LATERAL (
                             SELECT t3.step_plan->'plan_meta'->'usage' AS usage
                             UNION ALL
                             SELECT rev.value->'usage'
                             FROM jsonb_each(COALESCE(t3.step_plan->'revision_meta', '{}'::jsonb)) AS rev
                         ) u
                         WHERE t3.user_id = %s) as plan_outgoing,
                        (SELECT COALESCE(SUM(COALESCE((u.usage->>'completion_tokens')::bigint, 0)), 0)
                         FROM tasks t3
                         CROSS JOIN LATERAL (
                             SELECT t3.step_plan->'plan_meta'->'usage' AS usage
                             UNION ALL
                             SELECT rev.value->'usage'
                             FROM jsonb_each(COALESCE(t3.step_plan->'revision_meta', '{}'::jsonb)) AS rev
                         ) u
                         WHERE t3.user_id = %s) as plan_incoming,
                        (SELECT COUNT(DISTINCT document_id) FROM document_shares
                         WHERE owner_login = %s) as shared_documents_count,
                        (SELECT COALESCE(used_bytes, 0)
                         FROM user_storage
                         WHERE user_id = %s) as storage_used
                    FROM chat_sessions cs
                    LEFT JOIN messages m ON cs.id = m.session_id
                    WHERE cs.user_id = %s
                """,
                    (
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                        u["login"],
                    ),
                )
                stats = c.fetchone()

                u_dict = dict(u)
                u_dict["sessions_count"] = stats["sessions"] if stats else 0
                u_dict["tasks_count"] = stats["tasks_count"] if stats else 0
                u_dict["messages_count"] = stats["messages"] if stats else 0
                # Chat + task steps (incl. checkpoints and retries) + planner /
                # plan reviews: the Users tab shows the user's whole LLM spend.
                # The task and plan sums are SQL ``numeric``, which psycopg2 hands
                # back as Decimal — and Flask's JSON encoder writes a Decimal as a
                # STRING, so the browser received "628614" and
                # String.toLocaleString() left it ungrouped. Cast to int here, at
                # the boundary where the payload is built.
                u_dict["outgoing_tokens"] = int(
                    (stats["outgoing_tokens"] or 0)
                    + (stats["task_outgoing"] or 0)
                    + (stats["plan_outgoing"] or 0)
                ) if stats else 0
                u_dict["incoming_tokens"] = int(
                    (stats["incoming_tokens"] or 0)
                    + (stats["task_incoming"] or 0)
                    + (stats["plan_incoming"] or 0)
                ) if stats else 0
                u_dict["files_count"] = stats["files_count"] if stats else 0
                u_dict["documents_count"] = stats["documents_count"] if stats else 0
                u_dict["shared_documents_count"] = stats["shared_documents_count"] if stats else 0
                u_dict["api_keys_count"] = stats["api_keys_count"] if stats else 0
                u_dict["storage_used"] = int(stats.get("storage_used") or 0) if stats else 0
                default_limit_mb = int(current_app.config.get("MAX_UPLOAD_STORAGE_MB", 500))
                custom_limit = storage_limits.get(u["login"])
                u_dict["storage_limit_custom"] = custom_limit is not None
                u_dict["storage_limit_mb"] = (
                    max(1, custom_limit // (1024 * 1024)) if custom_limit else default_limit_mb
                )
                u_dict["storage_limit_default_mb"] = default_limit_mb
                # Outbound internet requests since the first day of this month:
                # every search, page fetch and crawl page, Tavily or not.
                u_dict["web_requests_month"] = monthly_requests.get(u["login"], 0)

                # The raw Tavily key must never reach the admin payload.
                u_dict["has_tavily_key"] = bool(u_dict.pop("tavily_api_key", None))
                u_dict.setdefault("api_keys_count", 0)

                # SLM fact count lives in the daemon memory.db on a
                # root-owned named volume reachable only inside flai-slm;
                # fetch all profiles in one docker call.
                counts = _slm_fact_counts()
                u_dict["slm_facts_count"] = counts.get(u["login"], 0)

                if u_dict["camera_permissions"]:
                    try:
                        u_dict["camera_permissions"] = json.loads(u_dict["camera_permissions"])
                    except json.JSONDecodeError:
                        u_dict["camera_permissions"] = []
                else:
                    u_dict["camera_permissions"] = []
                result.append(u_dict)
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_users: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/users/tavily-usage", methods=["GET"])
@admin_required
def get_users_tavily_usage():
    """Return each user's Tavily credit state for the Users tab.

    Quota lookups go through ``cached_tavily_usage``: an answered lookup is
    reused for the success TTL, and an unreachable endpoint is remembered only
    for the short failure TTL — page reloads must not keep a block alive.
    Key material is never included in the response.
    """
    from app.tavily_keys import STATUS_NO_KEY, cached_tavily_usage

    users = list_users(exclude_admin=True)
    api_url = current_app.config.get("TAVILY_API_URL", "https://api.tavily.com")
    timeout = current_app.config.get("TAVILY_USAGE_TIMEOUT", 8)
    ok_ttl = current_app.config.get("TAVILY_ADMIN_CACHE_TTL", 300)
    fail_ttl = current_app.config.get("TAVILY_NEGATIVE_CACHE_TTL", 60)
    app = current_app._get_current_object()

    # list_users() is a single SELECT *, so the key is already in memory here —
    # one query for every user instead of one query per user.
    pending: dict[str, str] = {}
    result: dict[str, dict] = {}
    for user in users:
        key = user.get("tavily_api_key") or ""
        if not key:
            result[user["login"]] = {"has_key": False, "status": STATUS_NO_KEY, "remaining": None}
        else:
            pending[user["login"]] = key
            result[user["login"]] = {"has_key": True, "status": None, "remaining": None}

    if pending:

        def _fetch(login: str) -> tuple[str, dict]:
            with app.app_context():
                usage = cached_tavily_usage(login, pending[login], api_url, timeout, ok_ttl, fail_ttl)
            return login, usage

        with ThreadPoolExecutor(max_workers=4) as executor:
            for login, usage in executor.map(_fetch, pending):
                result[login].update(usage)

    return jsonify(result)


@bp.route("/api/settings", methods=["GET"])
@admin_required
def get_settings():
    """Schema and current values for the Settings tab (secrets are masked)."""
    from app.settings_registry import SECRET_KEYS, build_schema
    from app.settings_store import comparable, load_overrides, version_defaults

    overrides = load_overrides()
    template = version_defaults()
    groups = build_schema(current_app)
    for group in groups:
        for field in group["fields"]:
            key = field["key"]
            # Where the running value comes from. "default" means neither the
            # panel nor the environment set it, so the code fallback applies —
            # the one case a changed default silently reaches an installation.
            if key in overrides:
                field["source"] = "panel"
            elif os.getenv(key) is not None:
                field["source"] = "env"
            else:
                field["source"] = "default"
            # A secret's template value is a placeholder, not a default: showing
            # "your_secret_key_here" beside a real key would be noise, and an
            # empty one says nothing at all.
            shipped = template.get(key)
            field["version_default"] = None if key in SECRET_KEYS or not shipped else shipped
            field["version_differs"] = bool(
                field["version_default"] is not None and comparable(shipped) != comparable(field.get("value"))
            )
    return jsonify({"groups": groups})


@bp.route("/api/settings/conflicts", methods=["GET"])
@admin_required
def settings_conflicts_api():
    """Where the saved settings and .env disagree, and whose value runs."""
    from app.settings_store import settings_conflicts

    conflicts = settings_conflicts()
    return jsonify({"conflicts": conflicts, "count": len(conflicts)})


@bp.route("/api/settings", methods=["POST"])
@admin_required
def save_settings():
    """Persist submitted settings and apply them without a restart."""
    from app.settings_store import save_values

    body = request.get_json(silent=True) or {}
    values = body.get("values")
    if not isinstance(values, dict) or not values:
        return jsonify({"error": "⚠️ " + _("No settings to save")}), 400

    saved, errors = save_values(current_app, values, session.get("login") or "admin")
    if errors and not saved:
        return jsonify({"error": "⚠️ " + _("Invalid settings"), "fields": errors}), 400
    return jsonify({"status": "ok", "saved": saved, "errors": errors})


@bp.route("/api/mcp/test", methods=["POST"])
@admin_required
def test_mcp_server():
    """Probe one MCP server and list its tools (the MCP tab's Test button).

    The panel tests a candidate before saving it: a server that is down or
    answers the wrong protocol is easier to diagnose here than as a chat turn
    that silently had no tools. The error text stays generic on purpose — a
    transport exception would otherwise carry a host and a port into the page.
    """
    from app.mcp_client import McpClient

    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    url = str(body.get("url") or "").strip()
    token = str(body.get("token") or "")
    if not name or not url:
        return jsonify({"error": "⚠️ " + _("A server needs a name and a URL")}), 400
    timeout = int(current_app.config.get("MCP_TIMEOUT_S", 10) or 10)
    try:
        client = McpClient(url, token=token, timeout=min(max(timeout, 1), 30))
        tools = client.list_tools()
    except Exception:
        current_app.logger.warning(f"MCP test failed for {name}", exc_info=True)
        return jsonify({"error": "⚠️ " + _("The server did not answer")}), 502
    return jsonify(
        {
            "status": "ok",
            "tools": [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)],
        }
    )


@bp.route("/api/settings/reset", methods=["POST"])
@admin_required
def reset_settings():
    """Drop overrides so the .env values apply again."""
    from app.settings_store import reset_keys

    body = request.get_json(silent=True) or {}
    keys = body.get("keys")
    if not isinstance(keys, list) or not keys:
        return jsonify({"error": "⚠️ " + _("No settings to reset")}), 400

    count = reset_keys(current_app, [str(key) for key in keys], session.get("login") or "admin")
    return jsonify({"status": "ok", "reset": count})


@bp.route("/api/settings/audit", methods=["GET"])
@admin_required
def get_settings_audit():
    """Recent settings changes, newest first (secrets are already redacted)."""
    limit = min(max(int(request.args.get("limit", 50)), 1), 200)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT key, old_value, new_value, updated_by, changed_at "
            "FROM settings_audit ORDER BY changed_at DESC LIMIT %s",
            (limit,),
        )
        rows = cursor.fetchall()
    return jsonify(
        [
            {
                "key": row["key"],
                "old_value": row["old_value"],
                "new_value": row["new_value"],
                "updated_by": row["updated_by"],
                "changed_at": row["changed_at"].isoformat(),
            }
            for row in rows
        ]
    )


@bp.route("/api/queue-stats", methods=["GET"])
@admin_required
def queue_stats():
    """Per-type queue wait and run counters from Redis (last 24 hours)."""
    from app.monitoring.system import QUEUE_STATS_PREFIX, queue_stats_rows

    try:
        from app.api_bridge import get_redis_client

        client = get_redis_client()
    except Exception as exc:  # noqa: BLE001 - the table is best effort
        logger.debug(f"Queue stats unavailable: {exc}")
        return jsonify({"rows": []})
    try:
        raw: dict[str, dict[str, str]] = {}
        for key in client.scan_iter(f"{QUEUE_STATS_PREFIX}*"):
            name = key.decode() if isinstance(key, bytes) else str(key)
            values = client.hgetall(key)
            raw[name[len(QUEUE_STATS_PREFIX):]] = {
                (k.decode() if isinstance(k, bytes) else str(k)): (
                    v.decode() if isinstance(v, bytes) else str(v)
                )
                for k, v in values.items()
            }
        return jsonify({"rows": queue_stats_rows(raw)})
    except Exception as exc:  # noqa: BLE001 - a Redis hiccup leaves an empty table
        logger.debug(f"Queue stats read failed: {exc}")
        return jsonify({"rows": []})
    finally:
        with suppress(Exception):
            client.close()


@bp.route("/api/monitoring", methods=["GET"])
@admin_required
def get_monitoring():
    """Series for the Monitoring tab: one user or every non-admin user.

    ``user=all`` means "the same list the Users tab shows" (admin excluded).
    The payload is cached for ``MONITORING_CACHE_TTL`` seconds; Redis is
    optional, and a failure degrades to computing the answer directly.
    """
    from app.monitoring.queries import build_payload
    from app.monitoring.ranges import DEFAULT_RANGE, RANGE_SPECS

    range_key = request.args.get("range", DEFAULT_RANGE)
    if range_key not in RANGE_SPECS:
        return jsonify({"error": _("Invalid period")}), 400

    selectable = [user["login"] for user in list_users(exclude_admin=True)]
    selected = request.args.get("user", "all")
    if selected == "all":
        logins = selectable
    elif selected in selectable:
        logins = [selected]
    else:
        return jsonify({"error": _("Unknown user")}), 400

    redis_client = None
    cache_key = f"admin:monitoring:{selected}:{range_key}"
    try:
        from app.api_bridge import get_redis_client

        redis_client = get_redis_client()
    except Exception as e:
        logger.debug(f"Monitoring cache unavailable: {e}")
        redis_client = None

    try:
        if redis_client is not None:
            try:
                cached = redis_client.get(cache_key)
            except Exception as e:
                logger.debug(f"Monitoring cache read failed: {e}")
                cached = None
            if isinstance(cached, (bytes, str)) and cached:
                return current_app.response_class(cached, mimetype="application/json")

        payload = build_payload(logins, range_key)
        # The selector lists every monitorable account, not only the selected one.
        payload["users"] = [{"login": login} for login in selectable]
        body = json.dumps(payload)

        if redis_client is not None:
            try:
                redis_client.setex(cache_key, current_app.config.get("MONITORING_CACHE_TTL", 60), body)
            except Exception as e:
                logger.debug(f"Monitoring cache write failed: {e}")

        return current_app.response_class(body, mimetype="application/json")
    finally:
        if redis_client is not None:
            with suppress(Exception):
                redis_client.close()


@bp.route("/api/users", methods=["POST"])
@admin_required
def add_user():
    """Create a new user."""
    try:
        data = request.get_json()
        try:
            data = validate_user_input(data)
        except ValidationError as e:
            return jsonify({"error": _("Error") + ": " + str(e)}), 400

        login = data.get("login")
        password = data.get("password")
        name = data.get("name")
        service_class = data.get("service_class", 2)
        is_active = data.get("is_active", True)
        camera_permissions = data.get("camera_permissions")

        if not login or not password or not name:
            return jsonify({"error": _("Missing fields")}), 400
        if get_user_by_login(login):
            return jsonify({"error": _("Login already exists")}), 400

        create_user(
            login=login,
            password=password,
            name=name,
            service_class=service_class,
            is_admin=False,
            camera_permissions=camera_permissions,
        )
        if not is_active:
            update_user(login, is_active=False)
        return jsonify({"status": "ok"})
    except ValidationError:
        raise
    except Exception as e:
        logger.error(f"Error in add_user: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/users/<login>", methods=["PUT"])
@admin_required
def update_user_data(login):
    """Update user data."""
    try:
        data = request.get_json() or {}
        name = data.get("name")
        service_class = data.get("service_class")
        is_active = data.get("is_active")
        camera_permissions = data.get("camera_permissions")
        net_tools_enabled = data.get("net_tools_enabled")

        update_user(
            login=login,
            name=name,
            service_class=service_class,
            is_active=is_active,
            camera_permissions=camera_permissions,
            net_tools_enabled=net_tools_enabled,
        )

        if "storage_limit_mb" in data:
            from app.db import set_user_storage_limit

            raw = data.get("storage_limit_mb")
            if raw in (None, ""):
                set_user_storage_limit(login, None)
                return jsonify({"status": "ok", "storage_limit_mb": None})
            try:
                limit_mb = int(raw)
            except (TypeError, ValueError):
                return jsonify({"error": "⚠️ " + _("Invalid storage limit")}), 400
            if limit_mb < 1 or limit_mb > 100000:
                return jsonify({"error": "⚠️ " + _("Invalid storage limit")}), 400
            set_user_storage_limit(login, limit_mb * 1024 * 1024)
            return jsonify({"status": "ok", "storage_limit_mb": limit_mb})

        return jsonify({"status": "ok"})
    except Exception as e:
        logger.error(f"Error in update_user_data for {login}: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/users/<login>/password", methods=["PUT"])
@admin_required
def change_password(login):
    """Change user password."""
    try:
        data = request.get_json()
        new_password = data.get("new_password")
        if not new_password:
            return jsonify({"error": _("New password not specified")}), 400
        update_password(login, new_password)
        return jsonify({"status": "ok"})
    except Exception as e:
        logger.error(f"Error in change_password for {login}: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/users/<login>", methods=["DELETE"])
@admin_required
def delete_user_account(login):
    """Delete a user account."""
    try:
        delete_user(login)
        return jsonify({"status": "ok"})
    except Exception as e:
        logger.error(f"Error in delete_user_account for {login}: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/stats")
@admin_required
def get_stats():
    """Return current sizes of databases and folders in bytes."""
    try:
        user_db_size, chat_db_size = _database_sizes()
        uploads_folder = current_app.config.get("UPLOAD_FOLDER", "data/uploads")
        files_db_size = get_folder_size_bytes(uploads_folder)
        documents_folder = current_app.config.get("DOCUMENTS_FOLDER", "data/documents")
        documents_db_size = get_folder_size_bytes(documents_folder)

        return jsonify(
            {
                "chat_db_size": chat_db_size,
                "user_db_size": user_db_size,
                "files_db_size": files_db_size,
                "documents_db_size": documents_db_size,
                "dedup_saved_bytes": db.document_blob_savings_bytes(),
            }
        )
    except Exception as e:
        logger.error(f"Error in get_stats: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/hardware")
def get_hardware():
    """Return hardware information for memory estimation.

    GPU info via platform_detect (vendor-agnostic: nvidia/amd/intel/cpu).
    """
    try:
        hw = {
            "gpu_name": None,
            "cuda_detected": False,
            "cuda_version": "",
            "total_vram_mb": 0,
            "available_vram_mb": 0,
            "total_ram_mb": 0,
            "available_ram_mb": 0,
            "cpu_count": 0,
            "cpu_name": "",
            "platform": "cpu",
        }

        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        rm.refresh_runtime()
        rm_hw = rm.get_status()
        hw["total_ram_mb"] = rm_hw.get("total_ram_mb", 0)
        hw["available_ram_mb"] = rm_hw.get("available_ram_mb", 0)
        hw["cpu_count"] = rm_hw.get("cpu_count", 0)
        hw["cpu_name"] = rm_hw.get("cpu_name", "")

        hw["platform"] = rm_hw.get("platform", "cpu")
        hw["gpu_name"] = rm_hw.get("gpu_name")
        hw["cuda_detected"] = rm_hw.get("cuda_detected", False)
        hw["cuda_version"] = rm_hw.get("cuda_version", "")
        hw["total_vram_mb"] = rm_hw.get("total_vram_mb", 0)
        hw["available_vram_mb"] = rm_hw.get("available_vram_mb", 0)
        if hw["gpu_name"]:
            logger.info(
                f"GPU via platform_detect: {hw['gpu_name']} ({hw['platform']}), "
                f"{hw['total_vram_mb']}MB, {hw['available_vram_mb']}MB free"
            )

        return jsonify(hw)
    except Exception as e:
        logger.error(f"Error in get_hardware: {str(e)}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


# Known multimodal (vision) GGUF architectures — mirrors the classification
# already used by the model-info endpoint.
_MULTIMODAL_ARCHS = {
    "vision",
    "vl",
    "llava",
    "minicpmv",
    "mllama",
    "internvl",
    "phi3-vision",
    "qwen2_vl",
    "qwen_vl",
    "qwen2.5_vl",
    "glm4_v",
    "idefics",
    "paligemma",
    "siglip",
    "qwen3vl",
}

# Common distinguished substrings in vision model filenames.
_MULTIMODAL_NAME_HINTS = (
    "-vl",
    "vl-",
    "vision",
    "qwen3v",
    "qwen2_vl",
    "qwen_vl",
    "mmproj",
    "multimodal",
)


def _model_has_vision_hint(model_name: str) -> bool:
    """Check whether a model is vision-capable by filename or GGUF metadata."""
    if not model_name:
        return False
    name_lower = model_name.lower().replace(".gguf", "")

    # 1. Strong filename hints (e.g. Qwen3VL-*, qwen2-vl-*, ...).
    if any(h in name_lower for h in _MULTIMODAL_NAME_HINTS):
        return True

    # 2. GGUF architecture from cache (most reliable — read from the model file).
    try:
        from app.utils import get_gguf_models_cached

        cache = get_gguf_models_cached("/models")
        meta = cache.get(name_lower, {})
        arch = (meta.get("architecture") or "").lower()
        if arch and any(a in arch for a in _MULTIMODAL_ARCHS):
            return True
        # Direct metadata marker some model types expose.
        if meta.get("has_vision"):
            return True
    except Exception:
        pass

    return False


def _validate_multimodal_model(model_name: str) -> tuple[bool, str]:
    """Validate that a model assigned to the multimodal module is vision-capable.

    A plain chat model without mmproj would silently break vision/image-handling
    (the router, chat and image QA all use this module). Presence of an mmproj
    file next to the model is the strongest signal, filename/GGUF-architecture
    hints are the fallback.

    Returns (ok, reason).
    """
    # 1. mmproj file next to the model — authoritative.
    from app.utils import get_mmproj_size_mb

    mmproj_mb = get_mmproj_size_mb(model_name)
    if mmproj_mb > 0:
        return True, ""

    # 2. Filename / GGUF architecture hints.
    if _model_has_vision_hint(model_name):
        return True, ""

    hint = _(
        "Selected model looks like a plain chat model (no vision encoder/mmproj found "
        "next to it). The multimodal module needs a vision model such as Qwen3VL, "
        "Qwen2-VL, LLaVA, MiniCPM-V, etc."
    )
    return False, hint


def _loaded_model_context(loaded_model: dict[str, Any] | None) -> int | None:
    """The context window in a llama-swap `/running` command, if it names one."""
    cmd = str((loaded_model or {}).get("cmd") or "")
    match = re.search(r"--ctx-size\s+(\d+)", cmd)
    return int(match.group(1)) if match else None


def _actual_estimate_applies(loaded_model: dict[str, Any] | None, ctx_size: int) -> bool:
    """Is the loaded model ready *at the context the user is estimating*?

    A model between reloads is still listed in `/running`; its card usage is
    not evidence for the requested window (measured 2026-12-08: saving 65 535
    showed "5% optimal" while the reload was in flight).
    """
    if not loaded_model or loaded_model.get("state") != "ready":
        return False
    loaded_ctx = _loaded_model_context(loaded_model)
    return loaded_ctx is not None and loaded_ctx == ctx_size


@bp.route("/api/model-estimate", methods=["GET"])
def model_vram_estimate():
    """Return VRAM/RAM estimate for a model.

    For loaded models (via llama-swap): returns actual platform VRAM usage.
    For unloaded models: estimates from GGUF metadata + formula.
    """
    model_name = request.args.get("model", "")
    module = request.args.get("module", "multimodal")
    ctx_size = request.args.get("ctx_size", 8192, type=int)
    ngl_param = request.args.get("ngl", type=int)
    cache_type = request.args.get("cache_type", "q4_0")

    if not model_name:
        return jsonify({"error": _('Missing "model" parameter')}), 400

    # 1. Get hardware info
    used_vram, total_vram = _get_actual_vram_mb()
    # psutil is not installed in the web image; both helpers read /proc/meminfo
    # first (measured 2026-12-08: the route answered total_ram=0, so every RAM
    # percentage in the panel was 0).
    total_ram = _get_total_ram_mb()
    available_ram = _get_free_ram_mb()

    # 2. Get or read GGUF metadata
    from app.utils import get_gguf_models_cached

    gguf_cache = get_gguf_models_cached("/models")
    model_key = model_name.replace(".gguf", "")
    cached = gguf_cache.get(model_key, {})

    # Fast path: if we have a measured VRAM for this exact model+ctx, return it
    # immediately — skip expensive GGUF file parsing and filesystem walks.
    try:
        from app.database import get_vram_estimate

        db_est = get_vram_estimate(module, model_name=model_name)
        if (
            db_est
            and db_est.get("measured_vram_mb")
            and db_est.get("context_length") == ctx_size
        ):
            measured_mb = int(db_est["measured_vram_mb"])
            measurement_count = db_est.get("measurement_count") or 0
            measured_ctx = db_est.get("context_length")
            vram_pct = round(measured_mb / total_vram * 100) if total_vram else 0
            # The measured number is a VRAM footprint. Only a Qwen4 model keeps
            # part of itself in RAM (its n-gram table); a plain GPU model keeps
            # nothing there, and the table used to be reported as the whole
            # footprint, so the panel showed "RAM: 13 599 MB (43%)" for a model
            # with no RAM resident.
            has_gpu = total_vram is not None and total_vram > 0
            if not has_gpu:
                ram_mb = measured_mb
            elif is_qwen4_model(model_name, gguf_cache):
                ram_mb = ple_table_mb(model_name)
            else:
                ram_mb = 0
            tier = "good" if measured_mb <= total_vram * TIER_VRAM_GOOD_PCT else "cpu_offload"
            tier_msg = (
                _("✓ Fits in VRAM: {vram} MB / {total} MB").format(vram=measured_mb, total=total_vram)
                if tier == "good"
                else _("⚠ Partial CPU offload needed").format()
            )
            return jsonify(
                {
                    "status": "measured",
                    "vram_mb": measured_mb,
                    "total_vram_mb": total_vram,
                    "vram_percent": vram_pct,
                    "vram_source": "measured",
                    "measured_vram_mb": measured_mb,
                    "measurement_count": measurement_count,
                    "measured_ctx": measured_ctx,
                    "ram_mb": ram_mb,
                    "total_ram_mb": total_ram,
                    "ram_percent": round(ram_mb / total_ram * 100) if total_ram else 0,
                    "has_gpu": has_gpu,
                    "file_size_mb": round(cached.get("file_size_mb", 0), 1) if cached.get("file_size_mb") else None,
                    "block_count": cached.get("block_count"),
                    "expert_count": cached.get("expert_count"),
                    "parameter_count": cached.get("parameter_count"),
                    "ngl": cached.get("block_count"),
                    "context_length": ctx_size,
                    "tier": tier,
                    "can_save": True,
                    "ngl_recommended": cached.get("block_count"),
                    "tier_message": tier_msg,
                    "system_ram_mb": total_ram,
                    "arch_max_ctx": cached.get("context_length"),
                    "details": None,
                }
            )
    except Exception:
        pass

    # If not in cache, try reading from file directly
    file_size_mb = cached.get("file_size_mb")
    block_count = cached.get("block_count")
    expert_count = cached.get("expert_count") or 0
    # Qwen4: the MTP head is a separate file and the last shard is the PLE
    # table, which lives in RAM. The panel must not charge either to VRAM.
    qwen4 = is_qwen4_model(model_name, gguf_cache)
    ple_mb = ple_table_mb(model_name) if qwen4 else 0
    parameter_count = cached.get("parameter_count")

    # Diagnostics: track where file_size came from
    file_size_source = "cache" if file_size_mb else "none"
    actual_file_size_mb = None

    if not file_size_mb or not block_count:
        gguf_path = _find_gguf_path(model_name)
        if gguf_path and os.path.exists(gguf_path):
            actual_file_size_mb = os.path.getsize(gguf_path) / (1024 * 1024)
            if not file_size_mb:
                file_size_mb = actual_file_size_mb
                file_size_source = "file"
            try:
                import gguf

                reader = gguf.GGUFReader(gguf_path)
                arch = None
                for key in reader.fields:
                    if "." in key and not key.startswith("GGUF") and not key.startswith("general"):
                        arch = key.split(".")[0]
                        break
                if arch:
                    bc_key = f"{arch}.block_count"
                    if bc_key in reader.fields:
                        val = reader.fields[bc_key].parts[-1]
                        if hasattr(val, "tolist"):
                            arr = val.tolist()
                            if isinstance(arr, list) and len(arr) == 1:
                                val = arr[0]
                        block_count = int(val) if val is not None else None
                    ec_key = f"{arch}.expert_count"
                    if ec_key in reader.fields:
                        val = reader.fields[ec_key].parts[-1]
                        if hasattr(val, "tolist"):
                            arr = val.tolist()
                            if isinstance(arr, list) and len(arr) == 1:
                                val = arr[0]
                        expert_count = int(val) if val is not None else expert_count
            except Exception:
                pass

    # 3. Determine n_gpu_layers for THIS selected model (not the one currently in DB config)
    #    compute_llamacpp_config() reads the current model from DB, which gives wrong ngl
    #    when the user is estimating a different model in the dropdown.
    if ngl_param is not None:
        ngl = ngl_param
    elif file_size_mb and block_count and total_vram and total_vram > 0:
        reserve = 2000  # 2GB safety margin (matches compute_llamacpp_config)
        available_for_model = max(0, total_vram - reserve)
        needed = file_size_mb * 1.2  # weights + overhead multiplier
        if cached.get("supports_mtp", False) and not qwen4:
            needed *= 1.15
        ngl = block_count if needed <= available_for_model else max(1, int(block_count * available_for_model / needed))
    else:
        ngl = block_count or 32

    if qwen4 and block_count:
        # The runtime keeps every Qwen4 transformer layer on the card; the
        # generic file-size heuristic would trim one or two.
        ngl = block_count
    ratio = min(1.0, ngl / block_count) if block_count and block_count > 0 else 1.0
    logger.info(
        f"model-estimate: model={model_name}, file={file_size_mb:.0f}MB "
        f"(source={file_size_source}), "
        f"blocks={block_count}, ngl={ngl}, ratio={ratio:.2f}"
    )

    # 4. Check if model is currently loaded in llama-swap
    loaded_model = None
    try:
        swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
        resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=5)
        if resp.status_code == 200:
            running = resp.json().get("running", [])
            for m in running:
                # Match the model file, not the module: the universal slot may be
                # running a different model than the one selected in the dropdown.
                if model_name.replace(".gguf", "") in str(m.get("cmd") or "") or model_name in str(
                    m.get("name") or ""
                ):
                    loaded_model = m
                    break
    except Exception:
        pass

    # 5. Build response
    # Compute tier classification (3-tier VRAM/RAM fit)
    tier_info = _classify_model_fit(
        model_name=model_name,
        context_length=ctx_size,
        file_size_mb=file_size_mb,
        block_count=block_count,
        module=module,
    )
    actual_ready = _actual_estimate_applies(loaded_model, ctx_size)
    if actual_ready and used_vram is not None and total_vram is not None:
        # Actual VRAM usage for the context the user is looking at. A model that
        # is still reloading (or is running a different window) is not evidence
        # for the requested one: measured 2026-12-08, saving 65 535 showed
        # "5% optimal" while the model was between reloads.
        response = {
            "status": "actual",
            "vram_mb": used_vram,
            "total_vram_mb": total_vram,
            "vram_percent": round(used_vram / total_vram * 100) if total_vram > 0 else 0,
            "vram_source": "actual",
            "total_ram_mb": total_ram,
            "available_ram_mb": available_ram,
            "model": loaded_model.get("name", module),
            "has_gpu": True,
            "file_size_mb": round(file_size_mb, 1) if file_size_mb else None,
            "block_count": block_count,
            "expert_count": expert_count,
            "parameter_count": parameter_count,
            "ngl": ngl,
            "tier": tier_info["tier"],
            "can_save": tier_info["can_save"],
            "ngl_recommended": tier_info["ngl_recommended"],
            "tier_message": tier_info["message"],
            "system_ram_mb": tier_info["system_ram_mb"],
            "arch_max_ctx": tier_info["arch_max_ctx"],
        }
    elif file_size_mb and block_count:
        # Estimate
        from app.utils import get_mmproj_size_mb

        est = _estimate_model_vram(
            file_size_mb=file_size_mb,
            block_count=block_count,
            ngl=ngl,
            expert_count=0 if qwen4 else expert_count,
            ctx_size=max(ctx_size, 1),
            cache_type=cache_type,
            supports_mtp=bool(cached.get("supports_mtp", False)) and not qwen4,
            mmproj_size_mb=(
                get_mmproj_size_mb(model_name) if module in ("multimodal", "universal") else 0
            ),
            kv_per_token=_kv_per_token_for_module(module, cache_type, model_name),
        )
        has_gpu = total_vram is not None and total_vram > 0
        vram_pct = round(est["total_mb"] / total_vram * 100) if has_gpu and total_vram > 0 else 0
        # On a GPU host only the PLE table is resident in RAM; on CPU the whole
        # estimate is. Either way the table is part of the RAM figure.
        ram_estimate_mb = (int(est["total_mb"]) + ple_mb) if not has_gpu else ple_mb
        ram_pct = round(ram_estimate_mb / total_ram * 100) if total_ram > 0 else 0

        # Check for measured VRAM data in model_vram_estimates
        measured_vram_mb = None
        measurement_count = 0
        measured_ctx = None
        try:
            from app.database import get_vram_estimate

            db_est = get_vram_estimate(module, model_name=model_name)
            # A measurement belongs to one window: a row taken at 40 000 is not
            # evidence for a 65 535 estimate (same rule as the fast path).
            if db_est and db_est.get("context_length") == ctx_size:
                measured_vram_mb = db_est.get("measured_vram_mb")
                measurement_count = db_est.get("measurement_count") or 0
                measured_ctx = db_est.get("context_length")
        except Exception:
            pass

        # Save computed estimate to DB for future reference
        try:
            from app.database import upsert_vram_estimate

            upsert_vram_estimate(
                module=module,
                model_name=model_name,
                context_length=ctx_size,
                n_gpu_layers=ngl,
                estimated_mb=round(est["total_mb"]),
            )
        except Exception:
            pass

        response = {
            "status": "measured" if measured_vram_mb else "estimate",
            "vram_mb": round(est["total_mb"]),
            "total_vram_mb": total_vram or 0,
            "vram_percent": vram_pct,
            "vram_source": "measured" if measured_vram_mb else "estimate",
            "measured_vram_mb": measured_vram_mb,
            "measurement_count": measurement_count,
            "measured_ctx": measured_ctx,
            "ram_mb": ram_estimate_mb,
            "total_ram_mb": total_ram,
            "ram_percent": ram_pct,
            "has_gpu": has_gpu,
            "file_size_mb": round(file_size_mb, 1),
            "file_size_source": file_size_source,
            "actual_file_size_mb": round(actual_file_size_mb, 1) if actual_file_size_mb else None,
            "block_count": block_count,
            "expert_count": expert_count,
            "parameter_count": parameter_count,
            "ngl": ngl,
            "context_length": ctx_size,
            "tier": tier_info["tier"],
            "can_save": tier_info["can_save"],
            "ngl_recommended": tier_info["ngl_recommended"],
            "tier_message": tier_info["message"],
            "system_ram_mb": tier_info["system_ram_mb"],
            "arch_max_ctx": tier_info["arch_max_ctx"],
            "details": {
                "model_vram_mb": round(est["model_vram_mb"]),
                "kv_cache_mb": round(est["kv_cache_mb"]),
                "compute_mb": est["compute_mb"],
                "moe_factor": est["moe_factor"],
            },
        }
    else:
        # Not enough data
        has_gpu = total_vram is not None and total_vram > 0
        response = {
            "status": "nodata",
            "vram_mb": 0,
            "total_vram_mb": total_vram or 0,
            "vram_source": "nodata",
            "has_gpu": has_gpu,
            "file_size_mb": round(file_size_mb, 1) if file_size_mb else None,
            "block_count": block_count,
            "expert_count": expert_count,
            "parameter_count": parameter_count,
            "tier": tier_info["tier"],
            "can_save": tier_info["can_save"],
            "ngl_recommended": tier_info["ngl_recommended"],
            "tier_message": tier_info["message"],
            "system_ram_mb": tier_info["system_ram_mb"],
            "arch_max_ctx": tier_info["arch_max_ctx"],
        }

    return jsonify(response)


# ==================== ENDPOINTS FOR MODEL MANAGEMENT ====================


@bp.route("/api/llamacpp/check", methods=["GET"])
@admin_required
def llamacpp_check():
    """Check if llama-server is reachable at given URL via /v1/models."""
    service_url = request.args.get("url")
    if not service_url:
        return jsonify({"available": False, "error": _("Missing url")}), 400
    try:
        response = requests.get(f"{service_url.rstrip('/')}/v1/models", timeout=5)
        if response.status_code == 200:
            return jsonify({"available": True})
        else:
            return jsonify({"available": False, "error": _("HTTP error {status}").format(status=response.status_code)})
    except Exception as e:
        return jsonify({"available": False, "error": str(e)})


@bp.route("/api/llamacpp/models", methods=["GET"])
def llamacpp_models():
    """Return list of available models - either from llama-server or from models directory.

    Note: This endpoint is intentionally public as it only lists available model files.
    """
    service_url = request.args.get("url")
    backend_type = request.args.get("backend", "llamacpp")
    list_type = request.args.get("list_type", "all")

    # If using llama-swap, get models from there instead
    if backend_type == "llama-swap" or (service_url and "llamaswap" in service_url):
        service_url = "http://flai-llamaswap:8080"

    from app.model_hub import classify_model_type

    gguf_cache: dict = {}
    try:
        from app.utils import get_gguf_models_cached

        gguf_cache = get_gguf_models_cached("/models") or {}
    except Exception as e:
        current_app.logger.warning(f"Error loading GGUF metadata cache: {e}")

    def _classify(name: str) -> str:
        """Local model type for the admin dropdown: from the GGUF metadata cache
        architecture when available, falling back to the file name heuristics."""
        base = os.path.basename(name)
        if base.endswith(".gguf"):
            base = base[: -len(".gguf")]
        meta = gguf_cache.get(base)
        if meta and meta.get("architecture"):
            return classify_model_type(base, [str(meta["architecture"])], str(meta.get("name") or ""))
        return classify_model_type(base)

    # If listing actual GGUF files from models directory
    if list_type == "gguf_files":
        import os

        models_dir = "/models"
        gguf_files = []
        seen_bases = set()
        try:
            for _root, _dirs, files in os.walk(models_dir):
                for f in files:
                    if f.endswith(".gguf"):
                        # Skip mmproj files - these are auxiliary files for multimodal models
                        if "mmproj" in f.lower():
                            continue
                        # Get display name - just the filename, not the full path
                        display_name = f
                        if display_name not in seen_bases:
                            gguf_files.append({"id": display_name, "type": _classify(display_name)})
                            seen_bases.add(display_name)
        except Exception as e:
            current_app.logger.warning(f"Error reading models directory: {e}")
        return jsonify(gguf_files)

    if not service_url:
        return jsonify({"error": _('Missing "url" parameter')}), 400
    try:
        resp = requests.get(f"{service_url.rstrip('/')}/v1/models", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            # OpenAI format: {"data": [{"id": "model1", ...}, ...]}
            all_items = [m["id"] for m in data.get("data", [])]
            # For llama-swap: include all model IDs (chat, embedding, etc.)
            # For direct llama-server: filter for .gguf files
            if backend_type == "llama-swap":
                models = all_items  # All model IDs are valid
            else:
                exclude_keys = {
                    "embedding",
                    "multimodal",
                    "reasoning",
                    "chatgguf",
                    "embeddinggguf",
                    "multimodalgguf",
                    "reasoninggguf",
                }
                models = [
                    m
                    for m in all_items
                    if m.lower() not in exclude_keys and (".gguf" in m.lower() or any(c.isdigit() for c in m))
                ]
            return jsonify([{"id": m, "type": _classify(m)} for m in models])
        else:
            return jsonify({"error": _("llama-server returned {status}").format(status=resp.status_code)}), 500
    except Exception as e:
        current_app.logger.error(f"Error fetching llama.cpp models from {service_url}: {e}")
        return jsonify({"error": _("Error") + ": " + str(e)}), 500


@bp.route("/api/refresh-gguf-cache", methods=["POST"])
@admin_required
def refresh_gguf_cache():
    """Force re-scan of GGUF models directory and refresh metadata cache."""
    import app.utils as utils_module
    from app.utils import sync_gguf_models_cache

    utils_module._gguf_models_cache = None
    result = sync_gguf_models_cache("/models")
    # The universal-model list also depends on projector files, which the GGUF
    # cache does not describe; a refresh must not keep serving the old list.
    utils_module._invalidate_universal_candidates()
    logger.info(f"GGUF cache refreshed: {len(result)} models found")
    return jsonify({"status": "ok", "model_count": len(result)})


@bp.route("/api/llamacpp/model/<path:name>", methods=["GET"])
def llamacpp_model_info(name):
    """Return information about a specific model from llama-server.
    For llama-swap: returns basic info based on model type.
    For direct llama-server: reads context length from GGUF metadata.
    """
    service_url = request.args.get("url")
    backend = request.args.get("backend", "llamacpp")
    use_gguf = request.args.get("gguf", "true").lower() == "true"

    # Use llama-swap URL if configured
    if backend == "llama-swap" or "llamaswap" in (service_url or ""):
        service_url = "http://flai-llamaswap:8080"

    # A bare model name that exists on disk is a GGUF just as much as one with
    # the extension: the universal-model card stores the file stem, and sending
    # it down the llama-swap path answered 400 for a model that is not loaded
    # yet. The card must describe a model the same way the other cards do, so
    # resolve the file and keep one code path.
    if use_gguf and not name.endswith(".gguf"):
        from app.database import _find_gguf_file

        resolved = _find_gguf_file(name, "/models")
        if resolved:
            name = resolved.rsplit("/", 1)[-1]

    # For GGUF files - use cached metadata first (instant), fallback to reading
    if name.endswith(".gguf"):
        import os
        import re

        models_dir = "/models"

        # Try cached metadata first (instant)
        from app.utils import get_gguf_models_cached

        gguf_cache = get_gguf_models_cached(models_dir)

        model_key = name.replace(".gguf", "")
        cached = gguf_cache.get(model_key, {})

        # If not in cache, try to find and read the file
        gguf_path = os.path.join(models_dir, name)
        if not os.path.exists(gguf_path):
            # Try to find in subdirectories - the file might be in a subfolder
            base_name = name.replace(".gguf", "")
            for root, _dirs, files in os.walk(models_dir):
                for f in files:
                    if f.endswith(".gguf") and f.replace(".gguf", "") == base_name:
                        gguf_path = os.path.join(root, f)
                        break
                if os.path.exists(gguf_path):
                    break

        default_ctx = "32768"
        file_size_mb = 0

        # Get file size
        if os.path.exists(gguf_path):
            file_size_mb = os.path.getsize(gguf_path) // (1024 * 1024)

        # Try to get context from llama-swap.yaml config
        try:
            config_path = "/config/llama-swap.yaml"
            if os.path.exists(config_path):
                with open(config_path) as f:
                    config_content = f.read()
                    # Find model in config and extract --ctx-size
                    model_match = re.search(rf'{re.escape(name)}["\']?\s*--ctx-size\s+(\d+)', config_content)
                    if model_match:
                        default_ctx = model_match.group(1)
        except Exception as e:
            logger.warning(f"Could not read llama-swap config: {e}")

        # Use cached metadata if available (skip slow file reading)
        if cached:
            # Check model type by name FIRST (more reliable)
            model_type = "multimodal"
            display_arch = "Multimodal"
            name_lower = name.lower()

            # Check by name patterns
            if any(a in name_lower for a in ["embed", "bge", "gte", "e5", "bert", "embedding"]):
                model_type = "embedding"
                display_arch = "Embedding"
            elif any(a in name_lower for a in ["vl", "vision", "mmproj", "qwen3v", "qwen2_vl", "multimodal"]):
                model_type = "multimodal"
                display_arch = "Vision"
            elif any(a in name_lower for a in ["gpt-oss", "mxfp4", "qwq", "r1", "reasoning", "deepseek", "think"]):
                model_type = "reasoning"
                display_arch = "Reasoning"
            # fallback to cached value if not detected by name
            elif cached.get("embedding_length") and not cached.get("context_length"):
                model_type = "embedding"
                display_arch = "Embedding"

            from app.utils import estimate_parameters_from_filename, extract_quantization

            return jsonify(
                {
                    "architecture": display_arch,
                    "model_type": model_type,
                    "parameters": estimate_parameters_from_filename(name),
                    "quantization": extract_quantization(name),
                    "context_length": cached.get("context_length") or default_ctx,
                    "file_size_mb": cached.get("file_size_mb") or file_size_mb,
                    "embedding_length": cached.get("embedding_length"),
                    "context_source": "cache",
                    "model_path": name,
                    "gguf_architecture": cached.get("architecture"),
                    "parameter_count": cached.get("parameter_count"),
                    "block_count": cached.get("block_count"),
                    "expert_count": cached.get("expert_count"),
                    "head_count": cached.get("head_count"),
                    "head_count_kv": cached.get("head_count_kv"),
                    "key_length": cached.get("key_length"),
                    "value_length": cached.get("value_length"),
                    "supports_mtp": cached.get("supports_mtp", False),
                }
            )

        if os.path.exists(gguf_path):
            from app.utils import estimate_parameters_from_filename, extract_quantization

            # Determine model type from name
            is_embedding = "embed" in name.lower() or "bge" in name.lower()
            is_vision = "vl" in name.lower() or "qwen3v" in name.lower()

            # Try to read GGUF metadata for better classification
            gguf_meta = {}
            try:
                import gguf

                reader = gguf.GGUFReader(gguf_path)

                # Determine architecture from field key prefixes
                arch = None
                for key in reader.fields:
                    # Architecture-specific keys: <arch>.<something>
                    if "." in key and not key.startswith("GGUF") and not key.startswith("general"):
                        parts = key.split(".")
                        if len(parts) >= 2:
                            potential_arch = parts[0]
                            # Skip if it's not a known model architecture prefix
                            if potential_arch not in ("gguf", "clip", "tokenizer", "llava"):
                                arch = potential_arch
                                break

                # Check for vision-related keys
                has_vision = False
                for key in reader.fields:
                    if key.startswith("clip.vision") or key.startswith("mmproj"):
                        has_vision = True
                        break
                    if key.startswith("llava."):
                        has_vision = True
                        break

                gguf_meta = {"architecture": arch, "has_vision": has_vision}
                if arch:
                    bc_key = f"{arch}.block_count"
                    if bc_key in reader.fields:
                        val = reader.fields[bc_key].parts[-1]
                        if hasattr(val, "tolist"):
                            arr = val.tolist()
                            if isinstance(arr, list) and len(arr) == 1:
                                val = arr[0]
                        gguf_meta["block_count"] = int(val) if val is not None else None
                    ec_key = f"{arch}.expert_count"
                    if ec_key in reader.fields:
                        val = reader.fields[ec_key].parts[-1]
                        if hasattr(val, "tolist"):
                            arr = val.tolist()
                            if isinstance(arr, list) and len(arr) == 1:
                                val = arr[0]
                        gguf_meta["expert_count"] = int(val) if val is not None else None
                    # MTP: {arch}.nextn_predict_layers > 0
                    mtp_key = f"{arch}.nextn_predict_layers"
                    if mtp_key in reader.fields:
                        val = reader.fields[mtp_key].parts[-1]
                        if hasattr(val, "tolist"):
                            arr = val.tolist()
                            if isinstance(arr, list) and len(arr) == 1:
                                val = arr[0]
                        gguf_meta["supports_mtp"] = int(val) > 0 if val is not None else False
            except Exception as e:
                logger.debug(f"Could not parse GGUF metadata: {e}")

            # Classify based on metadata
            arch = (gguf_meta.get("architecture") or name).lower()

            # Known architecture types
            embedding_archs = {"bert", "nomic-bert", "bge", "gte", "e5", "stella", "jina", "snowflake", "nemo"}
            multimodal_archs = {
                "vision",
                "vl",
                "llava",
                "minicpmv",
                "mllama",
                "internvl",
                "phi3-vision",
                "qwen2_vl",
                "qwen_vl",
                "qwen2.5_vl",
                "glm4_v",
                "idefics",
                "paligemma",
                "siglip",
                "qwen3vl",
            }

            model_type = "multimodal"
            display_arch = "LLM"

            if any(a in arch for a in embedding_archs) or is_embedding or "bert" in arch:
                model_type = "embedding"
                display_arch = "Embedding"
            elif any(a in arch for a in multimodal_archs) or is_vision or gguf_meta.get("has_vision"):
                model_type = "multimodal"
                display_arch = "Vision"
            else:
                # Check for reasoning models by name
                name_lower = name.lower()
                # Extended reasoning patterns
                reasoning_patterns = [
                    "qwq",
                    "deepseek-r1",
                    "reasoning",
                    "thinking",
                    "open-thoughts",
                    "r1",
                    "train",
                    "gpt-oss",
                    "mxfp4",
                    "moe",
                    "reasoner",
                    "o1",
                    "o3",
                    "deepseek",
                ]
                if any(h in name_lower for h in reasoning_patterns):
                    model_type = "reasoning"
                    display_arch = "Reasoning"
                else:
                    display_arch = "Multimodal"

            # Override with base name check for specific cases
            name_lower = name.lower()
            if "gpt-oss" in name_lower:
                model_type = "reasoning"
                display_arch = "Reasoning"

            return jsonify(
                {
                    "architecture": display_arch,
                    "model_type": model_type,
                    "parameters": estimate_parameters_from_filename(name),
                    "quantization": extract_quantization(name),
                    "context_length": cached.get("context_length") or default_ctx,
                    "file_size_mb": cached.get("file_size_mb") or file_size_mb,
                    "embedding_length": cached.get("embedding_length")
                    or ("1024" if model_type == "embedding" else None),
                    "context_source": "cache" if cached else "gguf_file",
                    "model_path": name,
                    "gguf_architecture": gguf_meta.get("architecture"),
                    "parameter_count": cached.get("parameter_count"),
                    "block_count": cached.get("block_count") or gguf_meta.get("block_count"),
                    "expert_count": cached.get("expert_count") or gguf_meta.get("expert_count"),
                    "head_count": cached.get("head_count"),
                    "head_count_kv": cached.get("head_count_kv"),
                    "key_length": cached.get("key_length"),
                    "value_length": cached.get("value_length"),
                    "supports_mtp": cached.get("supports_mtp", False) or gguf_meta.get("supports_mtp", False),
                }
            )

    if not service_url:
        return jsonify({"error": _('Missing "url" parameter')}), 400

    # For llama-swap functional IDs, return basic info
    if backend == "llama-swap" or "llamaswap" in (service_url or ""):
        is_embedding = name in ["embedding", "bge-m3"]
        is_vision = name in ["multimodal", "vision"]

        model_info = {
            "architecture": "llama-swap model" if not is_vision else "vision model",
            "parameters": "N/A",
            "quantization": "N/A",
            "context_length": "32768" if not is_embedding else "8192",
            "embedding_length": "1024" if is_embedding else None,
            "context_source": "llama-swap",
        }
        return jsonify(model_info)

    try:
        resp = requests.get(f"{service_url.rstrip('/')}/v1/models", timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            model_data = None
            for m in data.get("data", []):
                if m.get("id") == name:
                    model_data = m
                    break

            from app.utils import extract_quantization

            quantization = extract_quantization(name)

            is_embedding = "embed" in name.lower() or "bge" in name.lower()
            is_vision = "vl" in name.lower() or "vision" in name.lower()

            known_models = {
                "Qwen3-4B-Instruct-2507-Q4_K_M": {"arch": "qwen3", "params": "~4B", "ctx": 32768, "emb": 2560},
                "gemma-4-26B-A4B-it-MXFP4_MOE": {"arch": "gemma", "params": "~26B (MoE)", "ctx": 32768, "emb": 4608},
                "gpt-oss-20b-Q4_K_M": {"arch": "gpt-oss", "params": "~20B", "ctx": 32768, "emb": 5120},
                "Qwen3.6-35B-A3B-UD-Q2_K_XL": {"arch": "qwen3", "params": "~35B (MoE)", "ctx": 262144, "emb": 2048},
                "Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002": {"arch": "qwen4exp", "params": "~35B (MoE)", "ctx": 262144, "emb": 2048},
                "Qwen3VL-8B-Instruct-Q4_K_M": {"arch": "qwen3-vl", "params": "~8B", "ctx": 32768, "emb": 4096},
                "bge-m3-Q8_0": {"arch": "bge", "params": "~567M", "ctx": 8192, "emb": 1024},
            }

            known = known_models.get(name, {})

            if not known.get("arch"):
                name_lower = name.lower()
                if "qwen3" in name_lower and "vl" in name_lower:
                    arch = "qwen3-vl"
                elif "qwen3" in name_lower:
                    arch = "qwen3"
                elif "qwen2.5" in name_lower or "qwen2" in name_lower:
                    arch = "qwen2.5"
                elif "gemma" in name_lower:
                    arch = "gemma"
                elif "gpt-oss" in name_lower:
                    arch = "gpt-oss"
                elif "bge" in name_lower:
                    arch = "bge"
                elif "llama" in name_lower:
                    arch = "llama"
                elif "mistral" in name_lower:
                    arch = "mistral"
                else:
                    arch = "N/A"
            else:
                arch = known["arch"]

            if known.get("params"):
                params = known["params"]
            else:
                params = "N/A"
                for hint, label in [
                    ("70b", "~70B"),
                    ("32b", "~32B"),
                    ("27b", "~27B"),
                    ("20b", "~20B"),
                    ("26b", "~26B (MoE)"),
                    ("a4b", "~26B (MoE)"),
                    ("14b", "~14B"),
                    ("12b", "~12B"),
                    ("9b", "~9B"),
                    ("8b", "~8B"),
                    ("7b", "~7B"),
                    ("4b", "~4B"),
                    ("3b", "~3B"),
                    ("1b", "~1B"),
                ]:
                    if hint in name.lower():
                        params = label
                        break

            ctx_length = None
            emb_length = None
            ctx_source = "unknown"
            emb_source = "unknown"

            if use_gguf:
                gguf_info = _get_gguf_metadata(name, service_url)
                if gguf_info.get("context_length"):
                    ctx_length = gguf_info["context_length"]
                    ctx_source = "gguf"
                if gguf_info.get("embedding_length"):
                    emb_length = gguf_info["embedding_length"]
                    emb_source = "gguf"

            if not ctx_length:
                if known.get("ctx"):
                    ctx_length = known["ctx"]
                    ctx_source = "known"
                else:
                    ctx_length = "N/A"
                    ctx_source = "none"

            if not emb_length:
                if known.get("emb"):
                    emb_length = known["emb"]
                    emb_source = "known"
                else:
                    emb_length = "N/A"
                    emb_source = "none"

            status = "unknown"
            if model_data:
                status = model_data.get("status", {}).get("value", "unknown")

            return jsonify(
                {
                    "id": name,
                    "architecture": arch,
                    "parameters": params,
                    "quantization": quantization,
                    "context_length": ctx_length,
                    "embedding_length": emb_length,
                    "context_source": ctx_source,
                    "embedding_source": emb_source,
                    "status": status,
                    "type": "embedding" if is_embedding else ("vision" if is_vision else "text"),
                    "block_count": gguf_info.get("block_count"),
                    "file_size_mb": gguf_info.get("file_size_mb"),
                }
            )
        else:
            return jsonify({"error": _("llama-server returned {status}").format(status=resp.status_code)}), 500
    except Exception as e:
        current_app.logger.error(f"Error fetching llama.cpp model info for {name}: {e}")
        return jsonify({"error": _("Error") + ": " + str(e)}), 500


def _get_gguf_metadata(model_name: str, service_url: str) -> dict:
    """Get cached GGUF metadata for a model.

    Args:
        model_name: Name of the model file
        service_url: URL of llama.cpp service (unused, kept for compatibility)

    Returns:
        Dict with context_length, embedding_length, etc.
    """
    info = {}

    try:
        from app.utils import get_gguf_models_cached

        models_dir = "/models"
        gguf_cache = get_gguf_models_cached(models_dir)

        model_key = model_name
        if model_key.endswith(".gguf"):
            model_key = model_key[:-5]

        if model_key in gguf_cache:
            cached = gguf_cache[model_key]
            if cached.get("context_length"):
                info["context_length"] = cached["context_length"]
            if cached.get("embedding_length"):
                info["embedding_length"] = cached["embedding_length"]
            if cached.get("architecture"):
                info["architecture"] = cached["architecture"]
            if cached.get("block_count"):
                info["block_count"] = cached["block_count"]
            if cached.get("file_size_mb"):
                info["file_size_mb"] = cached["file_size_mb"]
            if cached.get("parameter_count"):
                info["parameter_count"] = cached["parameter_count"]
            if cached.get("size_label"):
                info["parameters"] = cached["size_label"]
            current_app.logger.debug(f"GGUF metadata from cache: {info}")
        else:
            current_app.logger.debug(f"Model not in GGUF cache: {model_key}")

    except ImportError:
        current_app.logger.debug("gguf library not installed")
    except Exception as e:
        current_app.logger.warning(f"Error reading GGUF metadata: {e}")

    return info


@bp.route("/api/model_configs", methods=["GET"])
def get_model_configs():
    """Return all model configurations from the database."""
    from app.model_config import reload_all_model_configs

    configs = reload_all_model_configs()
    return jsonify(configs)


@bp.route("/api/model_configs/<module>", methods=["PUT"])
@admin_required
def update_model_config(module):
    """Update configuration for a specific module."""
    from app.database import get_db
    from app.model_config import get_model_config, invalidate_model_config_cache

    data = request.get_json()
    try:
        updates = validate_model_config_update(data, module)
    except ValidationError as e:
        return jsonify({"error": _("Error") + ": " + str(e)}), 400

    # ── Server-side VRAM/RAM/ctx validation (defense in depth) ──
    new_model_name = updates.get("model_name")
    new_ctx = updates.get("context_length")
    # Validate whenever the model OR its context window changes: a ctx-only
    # bump used to skip the check, letting OOM-ing configs (esp. on CPU) through.
    existing_cfg: dict = {}
    old_ctx: int | None = None
    if module not in ("embedding", "reranker") and (new_model_name is not None or new_ctx is not None):
        existing_cfg = get_model_config(module) or {}
        old_ctx = existing_cfg.get("context_length")
        # Tier classification blocks "impossible" models (file + KV > 70% RAM)
        # Check runs against the current model when only the context changes.
        check_model_name = new_model_name or existing_cfg.get("model_name")
        if new_ctx is None:
            new_ctx = existing_cfg.get("context_length", 8192)
        if check_model_name:
            tier_info = _classify_model_fit(
                model_name=check_model_name,
                context_length=int(new_ctx),
                module=module,
            )
            if not tier_info["can_save"]:
                return jsonify(
                    {
                        "error": tier_info["message"],
                        "tier": tier_info["tier"],
                        "details": tier_info,
                    }
                ), 400

    # ── Multimodality requirement ──
    # The multimodal module must run a vision model: a plain chat model without
    # mmproj would break router/vision/image handling silently. Reject it here
    # server-side (defense in depth; the UI also blocks it client-side).
    if new_model_name and module == "multimodal":
        ok_multimodal, reason = _validate_multimodal_model(new_model_name)
        if not ok_multimodal:
            return jsonify({"error": reason}), 400

    old_model = None
    if module == "embedding":
        old_config = get_model_config("embedding")
        old_model = old_config.get("model_name") if old_config else None
        current_app.logger.info(f"Embedding old_model from config: '{old_model}'")
    elif new_model_name is not None:
        # Previous admin-chosen model — the rollback target if the new model
        # fails its dry-load. READS BEFORE the UPDATE below.
        old_model = existing_cfg.get("model_name")
        current_app.logger.info(f"{module} old_model from config: '{old_model}'")

    with get_db() as conn:
        c = conn.cursor()
        set_clause = ", ".join([f"{k} = %s" for k in updates])
        values = list(updates.values()) + [module]
        c.execute(
            f"""
            UPDATE model_configs
            SET {set_clause}, updated_at = CURRENT_TIMESTAMP
            WHERE module = %s
        """,
            values,
        )
        conn.commit()

    # Invalidate cache for updated module
    invalidate_model_config_cache(module)

    result = {"status": "ok"}
    if module == "embedding":
        new_model = updates.get("model_name")
        current_app.logger.info(f"Embedding new_model: '{new_model}', old_model: '{old_model}'")
        # Only trigger reindex if the model actually CHANGED
        if new_model and old_model is not None and new_model != old_model:
            current_app.logger.info(
                f"Embedding model changed from '{old_model}' to '{new_model}', starting reindex all"
            )
            current_app.request_queue.add_reindex_all_task(lang=session.get("language", "ru"))
            result["model_name"] = new_model
            result["reindex_triggered"] = True
        elif new_model == old_model:
            current_app.logger.info(f"Embedding model '{new_model}' saved but unchanged — skipping reindex")
            result["model_name"] = new_model
            result["reindex_triggered"] = False
        else:
            result["model_name"] = new_model or old_model
            result["reindex_triggered"] = False
            current_app.logger.info(f"Embedding model save: new='{new_model}', old='{old_model}' — no reindex")
    else:
        result["model_name"] = updates.get("model_name")

    if module == "reasoning":
        reasoning_config = get_model_config("reasoning")
        if reasoning_config:
            ctx_length = reasoning_config.get("context_length", 8192)
            chunk_config = get_model_config("chunks")
            chunk_size = chunk_config.get("chunk_size", 500) if chunk_config else 500
            token_chars = current_app.config.get("TOKEN_CHARS", 3)
            max_context_tokens = int(ctx_length * 0.30)
            chunk_size_tokens = chunk_size / token_chars
            result["max_top_k"] = max(1, int(max_context_tokens / chunk_size_tokens))

    backend_type = current_app.config.get("LLAMACP_BACKEND")
    if backend_type == "llama-swap":
        try:
            from app.llama_swap_config import LlamaSwapConfigGenerator, generate_and_write

            if generate_and_write(current_app):
                generator = LlamaSwapConfigGenerator(current_app)
                generator.signal_reload()
                current_app.logger.info(f"llama-swap config regenerated after updating {module}")
                result["llama_swap_updated"] = True
            else:
                current_app.logger.warning(f"Failed to regenerate llama-swap config for {module}")
        except Exception as e:
            current_app.logger.warning(f"Error updating llama-swap config: {e}")

    # ── Schedule background dry-load + admin-model rollback on failure ──
    # A ctx-only change dry-loads the current model at the new context and
    # rolls back the context (not the model) if it can't load.
    if module not in ("embedding", "reranker") and (new_model_name or new_ctx):
        model_to_load = new_model_name or existing_cfg.get("model_name")
        if model_to_load:
            try:
                from app.tasks.dry_load import schedule_dry_load

                schedule_dry_load(
                    current_app,
                    module,
                    model_to_load,
                    rollback_ctx=old_ctx if (new_ctx is not None and new_model_name is None) else None,
                    rollback_model=old_model if new_model_name is not None else None,
                )
                result["dry_load_scheduled"] = True
            except Exception as e:
                current_app.logger.warning(f"Failed to schedule dry_load: {e}")

    return jsonify(result)


@bp.route("/api/models/universal", methods=["GET"])
@admin_required
def get_universal_model():
    """Current mode and the models that can serve as the universal model."""
    from app.universal_mode import active_model_name, available_models, universal_row

    try:
        options = available_models()
    except Exception as exc:  # noqa: BLE001 — an unreadable models dir must not break the tab
        current_app.logger.warning(f"universal: cannot list models: {exc}")
        options = []
    row = universal_row() or {}
    params = {
        key: row.get(key)
        for key in ("context_length", "temperature", "top_p", "timeout", "repeat_penalty")
    }
    return jsonify({"model": active_model_name() or "", "options": options, "params": params})


@bp.route("/api/models/universal", methods=["POST"])
@admin_required
def set_universal_model():
    """Switch between one universal model and the multimodal+reasoning pair.

    This is the whole switch: no deployment flag, no compose file. The chosen
    model must carry a vision projector — without it the router, image chat and
    the camera path would silently lose their vision — and the context window is
    fitted to the card the same way the seed does it.
    """
    from app.database import _autofit_context, _gpu_total_vram_mb, _read_gguf_meta, _total_ram_mb, get_db
    from app.model_config import invalidate_model_config_cache
    from app.universal_mode import available_models, set_model

    data = request.get_json(silent=True) or {}
    name = str(data.get("model") or "").strip()
    if name.endswith(".gguf"):
        name = name[: -len(".gguf")]

    knobs: dict[str, float | int] = {}
    for key in ("temperature", "top_p", "repeat_penalty"):
        value = data.get(key)
        if value is not None:
            knobs[key] = float(value)
    for key in ("context_length", "timeout"):
        value = data.get(key)
        if value is not None:
            knobs[key] = int(value)

    if name:
        if name not in {item["name"] for item in available_models()}:
            return jsonify({"error": _("This model has no vision projector (mmproj), so it cannot answer images.")}), 400

        set_model(name)
        invalidate_model_config_cache()

        from app.resource_manager import get_resource_manager

        is_cpu = not get_resource_manager().hardware.cuda_detected
        vram_mb = 0 if is_cpu else _gpu_total_vram_mb()
        if is_cpu:
            goal = 8192
        elif vram_mb >= 24000:
            goal = 32768
        elif vram_mb >= 16000:
            goal = 24576
        else:
            goal = 16384
        ctx = int(knobs.get("context_length") or 0) or _autofit_context(
            "universal", name, goal, vram_mb, _total_ram_mb(), _read_gguf_meta(name)
        )
        columns = {"context_length": ctx, **knobs}
        assignments = ", ".join(f"{column} = %s" for column in columns)
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                f"UPDATE model_configs SET {assignments}, updated_at = CURRENT_TIMESTAMP WHERE module = 'universal'",
                tuple(columns.values()),
            )
            conn.commit()
        current_app.logger.info(f"universal mode enabled: {name} at ctx {ctx}")
    else:
        set_model(None)
        current_app.logger.info("universal mode disabled: multimodal + reasoning pair")

    for module in ("universal", "multimodal", "reasoning"):
        invalidate_model_config_cache(module)

    if current_app.config.get("LLAMACP_BACKEND") == "llama-swap":
        try:
            from app.llama_swap_config import LlamaSwapConfigGenerator, generate_and_write

            if generate_and_write(current_app):
                LlamaSwapConfigGenerator(current_app).signal_reload()
        except Exception as exc:  # noqa: BLE001 — a reload failure is reported, not fatal
            current_app.logger.warning(f"universal: config reload failed: {exc}")

    return jsonify({"status": "ok", "model": name, "mode": "universal" if name else "pair"})


@bp.route("/api/admin/reindex-all", methods=["POST"])
@admin_required
def api_admin_reindex_all():
    """Manually trigger reindex of all documents."""
    current_app.logger.info(f"Reindex API called, is_admin={session.get('is_admin')}")
    try:
        if not hasattr(current_app, "request_queue") or not current_app.request_queue:
            return jsonify({"ok": False, "error": _("Request queue not available")}), 500
        lang = request.json.get("lang", "ru") if request.is_json else "ru"
        current_app.request_queue.add_reindex_all_task(lang=lang)
        current_app.logger.info("Manual reindex all documents triggered via admin")
        return jsonify({"ok": True, "message": _("Reindex started")})
    except Exception as e:
        current_app.logger.error(f"Error triggering reindex: {e}")
        return jsonify({"ok": False, "error": _("Error") + ": " + str(e)}), 500


@bp.route("/api/admin/chunks", methods=["PUT"])
@admin_required
def api_save_chunks_config():
    """Save chunk configuration and trigger reindex if changed."""
    try:
        from app.database import get_db

        data = request.get_json()
        new_chunk_size = data.get("chunk_size", 500)
        new_chunk_overlap = data.get("chunk_overlap", 50)
        new_chunk_strategy = data.get("chunk_strategy", "fixed")
        new_rag_top_k = data.get("rag_top_k", 20)
        new_threshold_default = data.get("rag_threshold_default", 0.3)
        new_threshold_reasoning = data.get("rag_threshold_reasoning", 0.3)

        # Clamp rag_top_k to max allowed by reasoning model context
        reasoning_config = get_model_config("reasoning")
        if reasoning_config:
            ctx_length = reasoning_config.get("context_length", 8192)
            max_context_tokens = int(ctx_length * 0.30)
            token_chars = current_app.config.get("TOKEN_CHARS", 3)
            chunk_size_tokens = new_chunk_size / token_chars
            max_top_k = max(1, int(max_context_tokens / chunk_size_tokens))
            if new_rag_top_k > max_top_k:
                new_rag_top_k = max_top_k

        # Get original config
        rag = current_app.modules.get("rag")
        if not rag:
            return jsonify({"ok": False, "error": _("RAG module unavailable")}), 500

        old_chunk_size = rag.chunk_size
        old_chunk_overlap = rag.chunk_overlap
        old_chunk_strategy = rag.chunk_strategy
        old_rag_top_k = rag.top_k

        # Get old thresholds from config
        old_threshold_default = current_app.config.get("RAG_RELEVANCE_THRESHOLD_DEFAULT", 0.3)
        old_threshold_reasoning = current_app.config.get("RAG_RELEVANCE_THRESHOLD_REASONING", 0.3)

        # Check if anything changed
        config_changed = (
            new_chunk_size != old_chunk_size
            or new_chunk_overlap != old_chunk_overlap
            or new_chunk_strategy != old_chunk_strategy
            or new_rag_top_k != old_rag_top_k
            or new_threshold_default != old_threshold_default
            or new_threshold_reasoning != old_threshold_reasoning
        )

        if config_changed:
            # Save chunk config to config table
            with get_db() as conn:
                c = conn.cursor()
                # Add top_k column if not exists
                c.execute("""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                                      WHERE table_name = 'model_configs' AND column_name = 'top_k') THEN
                            ALTER TABLE model_configs ADD COLUMN top_k INTEGER;
                        END IF;
                        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                                      WHERE table_name = 'model_configs' AND column_name = 'rag_threshold_default') THEN
                            ALTER TABLE model_configs ADD COLUMN rag_threshold_default FLOAT DEFAULT 0.3;
                        END IF;
                        IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                                      WHERE table_name = 'model_configs' AND column_name = 'rag_threshold_reasoning') THEN
                            ALTER TABLE model_configs ADD COLUMN rag_threshold_reasoning FLOAT DEFAULT 0.2;
                        END IF;
                    END
                    $$
                """)
                c.execute(
                    """
                    INSERT INTO model_configs (module, chunk_size, chunk_overlap, chunk_strategy, top_k, rag_threshold_default, rag_threshold_reasoning, updated_at)
                    VALUES ('chunks', %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (module) DO UPDATE SET
                        chunk_size = EXCLUDED.chunk_size,
                        chunk_overlap = EXCLUDED.chunk_overlap,
                        chunk_strategy = EXCLUDED.chunk_strategy,
                        top_k = EXCLUDED.top_k,
                        rag_threshold_default = EXCLUDED.rag_threshold_default,
                        rag_threshold_reasoning = EXCLUDED.rag_threshold_reasoning,
                        updated_at = CURRENT_TIMESTAMP
                """,
                    (
                        new_chunk_size,
                        new_chunk_overlap,
                        new_chunk_strategy,
                        new_rag_top_k,
                        new_threshold_default,
                        new_threshold_reasoning,
                    ),
                )
                conn.commit()

            # Update RAG module values
            rag.chunk_size = new_chunk_size
            rag.chunk_overlap = new_chunk_overlap
            rag.chunk_strategy = new_chunk_strategy
            rag.top_k = new_rag_top_k

            # Update thresholds in app config
            current_app.config["RAG_RELEVANCE_THRESHOLD_DEFAULT"] = new_threshold_default
            current_app.config["RAG_RELEVANCE_THRESHOLD_REASONING"] = new_threshold_reasoning

            current_app.logger.info(
                f"Chunk config changed: size={old_chunk_size}->{new_chunk_size}, overlap={old_chunk_overlap}->{new_chunk_overlap}, strategy={old_chunk_strategy}->{new_chunk_strategy}, top_k={old_rag_top_k}->{new_rag_top_k}, threshold_default={old_threshold_default}->{new_threshold_default}, threshold_reasoning={old_threshold_reasoning}->{new_threshold_reasoning}"
            )

            # Trigger reindex only if chunking params changed
            reindex_triggered = False
            if (
                (new_chunk_size != old_chunk_size or new_chunk_strategy != old_chunk_strategy)
                and hasattr(current_app, "request_queue")
                and current_app.request_queue
            ):
                current_app.request_queue.add_reindex_all_task(lang=session.get("language", "ru"))
                current_app.logger.info("Reindex triggered due to chunk config change")
                reindex_triggered = True

            return jsonify({"ok": True, "reindex_triggered": reindex_triggered, "rag_top_k": new_rag_top_k})
        else:
            current_app.logger.info("Chunk config unchanged")
            return jsonify({"ok": True, "reindex_triggered": False, "rag_top_k": new_rag_top_k})
    except Exception as e:
        current_app.logger.error(f"Error saving chunks config: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


# ==================== ENDPOINTS FOR CAMERA MANAGEMENT ====================


def _reload_camera_rooms():
    """Reload CamModule rooms from DB."""
    if "cam" in current_app.modules:
        current_app.modules["cam"].reload_rooms()


@bp.route("/api/cameras", methods=["GET"])
@admin_required
def get_cameras():
    """Return all camera rooms from DB."""
    try:
        from app.cameradb import get_all_camera_rooms

        rooms = get_all_camera_rooms(enabled_only=False)
        return jsonify(rooms)
    except Exception as e:
        logger.error(f"Error in get_cameras: {e}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/cameras/<code>/toggle", methods=["PUT"])
@admin_required
def toggle_camera(code):
    """Toggle camera enabled/disabled status."""
    try:
        from app.cameradb import toggle_camera_enabled

        data = request.get_json(force=True)
        enabled = bool(data.get("enabled", True))
        toggle_camera_enabled(code, enabled)
        _reload_camera_rooms()
        return jsonify({"status": "ok", "code": code, "enabled": enabled})
    except Exception as e:
        logger.error(f"Error toggling camera {code}: {e}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/cameras/sync", methods=["POST"])
@admin_required
def sync_cameras():
    """Sync camera list from room-snapshot-api.

    Upserts cameras (preserving enabled status) and removes stale entries.
    """
    try:
        from app.cameradb import delete_cameras_not_in, populate_from_camera_api
        from app.mixins import _ambient_lang

        camera_api_url = current_app.config.get("CAMERA_API_URL", "http://flai-room-snapshot-api:5000")
        timeout = current_app.config.get("CAMERA_API_TIMEOUT", 15)
        cam = current_app.modules.get("cam") if hasattr(current_app, "modules") else None
        # v1.3 rejects an unauthenticated /rooms with 401, so the key and the
        # language must ride along — otherwise Sync imports nothing.
        headers = cam.api_headers(lang=_ambient_lang()) if cam is not None else {}

        codes = populate_from_camera_api(camera_api_url, timeout, headers=headers)
        if codes:
            delete_cameras_not_in(codes)
        _reload_camera_rooms()

        rooms = []
        if codes:
            from app.cameradb import get_all_camera_rooms

            rooms = get_all_camera_rooms(enabled_only=False)

        return jsonify({"status": "ok", "count": len(codes), "rooms": rooms})
    except Exception as e:
        logger.error(f"Error in sync_cameras: {e}", exc_info=True)
        return jsonify({"error": _("Internal server error")}), 500


@bp.route("/api/cameras/<code>/proxy", methods=["GET"])
@admin_required
def proxy_camera_snapshot(code):
    """Proxy one snapshot for the preview cell, honouring the service cache.

    The room-snapshot-api answers with an ``ETag``; forwarding ``If-None-Match``
    lets the browser revalidate a thumbnail in one round trip instead of waiting
    for ffmpeg to capture the same frame again.
    """
    from flask import Response

    cam = current_app.modules.get("cam") if hasattr(current_app, "modules") else None
    if cam is None:
        return jsonify({"error": _("Camera integration is not available")}), 503

    lang = request.args.get("lang") or "ru"
    # ``full=1`` asks for the camera's native frame: the modal must not show the
    # 384 px thumbnail scaled up. Row previews keep CAMERA_SNAPSHOT_WIDTH.
    if request.args.get("full") == "1":
        width = None
    else:
        width = request.args.get("width", type=int) or current_app.config.get("CAMERA_SNAPSHOT_WIDTH", 384)
    etag = request.headers.get("If-None-Match", "")
    result = cam.fetch_snapshot(code, lang=lang, width=width, etag=etag)
    if result["status"] == 304:
        response = Response(status=304)
        if result["etag"]:
            response.headers["ETag"] = result["etag"]
        response.headers["Cache-Control"] = "private, max-age=5"
        return response
    if result["status"] != 200:
        return jsonify({"error": _("Camera unavailable")}), 503
    response = Response(result["content"], mimetype=result["content_type"])
    if result["etag"]:
        response.headers["ETag"] = result["etag"]
    response.headers["Cache-Control"] = "private, max-age=5"
    return response


@bp.route("/api/cameras/previews", methods=["GET"])
@admin_required
def camera_previews():
    """Capture every enabled camera in parallel and return the thumbnails.

    The admin table used to open one request per row, which the browser
    serialised through its per-host connection limit while ffmpeg ran
    sequentially on the other side. The service captures concurrently, so one
    fan-out here turns "Update" into a single round trip.
    """
    import base64

    cam = current_app.modules.get("cam") if hasattr(current_app, "modules") else None
    if cam is None:
        return jsonify({"error": _("Camera integration is not available")}), 503

    from app.cameradb import get_all_camera_rooms

    rooms = [room for room in get_all_camera_rooms(enabled_only=True)]
    codes = [str(room["code"]) for room in rooms if room.get("code")]
    lang = request.args.get("lang") or "ru"
    width = request.args.get("width", type=int) or current_app.config.get("CAMERA_SNAPSHOT_WIDTH", 384)

    shots = cam.snapshot_many(codes, lang=lang, width=width)
    previews: dict[str, dict] = {}
    for code, shot in shots.items():
        if shot["status"] == 200 and shot["content"]:
            previews[code] = {
                "ok": True,
                "etag": shot["etag"],
                "content_type": shot["content_type"],
                "image": base64.b64encode(shot["content"]).decode("ascii"),
            }
        else:
            previews[code] = {"ok": False, "etag": "", "content_type": "", "image": ""}
    return jsonify({"rooms": len(codes), "previews": previews})


@bp.route("/api/cameras/mcp", methods=["GET"])
@admin_required
def camera_mcp_status():
    """MCP server availability and tool list (agent-mode seam)."""
    from modules.cam_mcp import CamMCPClient

    client = CamMCPClient(
        current_app.config.get("CAMERA_MCP_URL", ""),
        api_key=current_app.config.get("CAMERA_API_KEY", ""),
    )
    return jsonify(client.status())


# ── Branding (Personalization tab) ──────────────────────────────

BRANDING_LOGO_MAX_BYTES = 2 * 1024 * 1024  # 2 MB upload cap before validation
BRANDING_LOGO_RESIZE_PX = 128  # covers the 40px header and the 72px about dialog on retina
BRANDING_NAME_MAX_CHARS = 40  # per language
BRANDING_MIME_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
BRANDING_ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _branding_dir() -> str:
    """Resolve (and create) the branding storage folder under data/."""
    folder: str = os.path.join(current_app.config.get("BRANDING_FOLDER", "data/branding"))
    os.makedirs(folder, exist_ok=True)
    real = os.path.realpath(folder)
    os.makedirs(real, exist_ok=True)
    return real


def _branding_logo_url(branding: dict) -> str | None:
    """Public URL of the custom logo, or None when the built-in one is used."""
    rel_path = branding.get("logo_path")
    if not rel_path:
        return None
    folder = _branding_dir()
    full = os.path.realpath(os.path.join(folder, rel_path))
    if not full.startswith(folder + os.sep) or not os.path.isfile(full):
        return None
    # Cache-buster: browsers must pick up a replaced file immediately.
    from datetime import datetime

    stamp = branding.get("logo_updated_at") or branding.get("updated_at") or ""
    version = ""
    if isinstance(stamp, datetime):
        version = str(int(stamp.timestamp()))
    elif stamp:
        version = re.sub(r"[^0-9]", "", str(stamp))[:10]
    return f"/admin/api/branding/logo{('?v=' + version) if version else ''}"


@bp.route("/api/branding/logo", methods=["GET"])
def branding_logo():
    """Serve the custom logo file.

    Deliberately public: the logo is a header element rendered on the login
    screen and for every non-admin user, not admin data. The file itself is
    realpath-contained and server-generated; upload/delete stay admin-only.
    """
    branding = db.get_branding_settings()
    rel_path = branding.get("logo_path")
    if not rel_path:
        return jsonify({"error": _("No custom logo uploaded")}), 404
    folder = _branding_dir()
    full = os.path.realpath(os.path.join(folder, rel_path))
    if not full.startswith(folder + os.sep) or not os.path.isfile(full):
        return jsonify({"error": _("No custom logo uploaded")}), 404
    from flask import send_file

    return send_file(full, mimetype="image/png")


@bp.route("/api/branding", methods=["GET"])
@admin_required
def api_get_branding():
    """Current branding state for the Personalization tab."""
    branding = db.get_branding_settings()
    return jsonify(
        {
            "has_logo": bool(branding.get("logo_path")),
            "logo_url": _branding_logo_url(branding),
            "site_name_ru": branding.get("site_name_ru") or "",
            "site_name_en": branding.get("site_name_en") or "",
        }
    )


@bp.route("/api/branding/logo", methods=["POST"])
@admin_required
def api_upload_branding_logo():
    """Upload and normalize a custom logo (auto-scaled, converted to PNG)."""
    if "logo" not in request.files:
        return jsonify({"error": _("No logo file uploaded")}), 400
    upload = request.files["logo"]
    if not upload or not upload.filename:
        return jsonify({"error": _("No logo file uploaded")}), 400

    data = upload.read()
    if not data:
        return jsonify({"error": _("Uploaded file is empty")}), 400
    if len(data) > BRANDING_LOGO_MAX_BYTES:
        return jsonify({"error": _("Logo is too large (max 2 MB)")}), 413

    detected = magic.from_buffer(data[:2048], mime=True)
    if detected not in BRANDING_MIME_TYPES:
        return jsonify({"error": _("Unsupported logo format (PNG, JPEG or WebP)")}), 400
    ext = os.path.splitext(upload.filename or "")[1].lower()
    if ext not in BRANDING_ALLOWED_EXTENSIONS:
        return jsonify({"error": _("Unsupported logo format (PNG, JPEG or WebP)")}), 400

    try:
        from io import BytesIO

        from PIL import Image

        img = Image.open(BytesIO(data))
        img.load()
        if img.width < 16 or img.height < 16:
            return jsonify({"error": _("Logo is too small (minimum 16x16)")}), 400
        # Convert to PNG with alpha preserved; scale down to the longest side cap.
        if img.mode not in ("RGBA", "LA"):
            img = img.convert("RGBA")
        long_side = max(img.size)
        if long_side > BRANDING_LOGO_RESIZE_PX:
            scale = BRANDING_LOGO_RESIZE_PX / long_side
            img = img.resize(
                (max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                Image.LANCZOS,
            )
        buf = BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
    except Exception as e:
        logger.warning(f"Branding logo processing failed: {e}")
        return jsonify({"error": _("Invalid image file")}), 400

    folder = _branding_dir()
    rel_name = f"logo-{uuid.uuid4().hex}.png"
    full_path = os.path.join(folder, rel_name)
    with open(full_path, "wb") as f:
        f.write(png_bytes)

    db.set_branding_logo(rel_name)
    branding = db.get_branding_settings()
    return jsonify({"ok": True, "logo_url": _branding_logo_url(branding), "bytes": len(png_bytes)})


@bp.route("/api/branding/logo", methods=["DELETE"])
@admin_required
def api_delete_branding_logo():
    """Delete the custom logo; the built-in FLAI logo is rendered again."""
    branding = db.get_branding_settings()
    rel_path = branding.get("logo_path")
    if rel_path:
        folder = _branding_dir()
        full = os.path.realpath(os.path.join(folder, rel_path))
        if full.startswith(folder + os.sep) and os.path.isfile(full):
            try:
                os.remove(full)
            except OSError as e:
                logger.warning(f"Failed to remove branding logo {full}: {e}")
    db.set_branding_logo(None)
    return jsonify({"ok": True})


@bp.route("/api/branding/names", methods=["POST"])
@admin_required
def api_set_branding_names():
    """Save the localized site names, each language on its own.

    A translation is not a prerequisite for using the product: an admin who works
    in one language leaves the other empty, and that language renders nothing.
    Only an empty pair means "use the built-in brand".
    """
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"error": _("Request body must be a JSON object")}), 400
    ru = str(payload.get("site_name_ru") or "").strip()
    en = str(payload.get("site_name_en") or "").strip()
    if not ru and not en:
        # Deliberate reset to defaults.
        db.set_branding_site_names("", "")
        return jsonify({"ok": True, "site_name_ru": "", "site_name_en": ""})
    if len(ru) > BRANDING_NAME_MAX_CHARS or len(en) > BRANDING_NAME_MAX_CHARS:
        return jsonify({"error": _("Site name is too long (max 40 characters per language)")}), 400
    db.set_branding_site_names(ru, en)
    return jsonify({"ok": True, "site_name_ru": ru, "site_name_en": en})


# ── Skills (v13.5) ────────────────────────────────────────────────────────────
#
# Two zones: ``skills/`` ships with the project and is tracked, ``data/skills`` is
# written here and is not. A bundled skill is read-only in the panel because a save
# would dirty the working tree; an installed one is fully editable.

SKILL_MAX_BYTES = 64 * 1024
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _skills_offered() -> set[str]:
    """The tools the chat catalogue currently advertises."""
    try:
        from app.tools import get_tool_definitions

        return {d["function"]["name"] for d in get_tool_definitions("en")}
    except Exception as e:  # noqa: BLE001 - the marks are advisory
        logger.warning(f"skill tool catalogue could not be built: {e}")
        return set()


def _panel_language() -> str:
    """The language the admin panel is rendered in, for a label that is prose."""
    from flask_babel import get_locale

    return getattr(get_locale(), "language", None) or "en"


def _skill_payload(
    skill: Any, enabled: bool, offered: set[str], lang: str | None = None
) -> dict[str, Any]:
    from dataclasses import asdict
    from pathlib import Path

    from app.skills import SKILL_FILE, classify_allowed_tools

    folder = Path(skill.installed_path or skill.path).parent
    body = ""
    with suppress(OSError):
        body = (folder / SKILL_FILE).read_text(encoding="utf-8")
    description_ru, body_ru = skill.variants.get("ru", ("", ""))

    language = lang or _panel_language()
    return {
        "name": skill.name,
        # The list is read by a person in their own language; the file may ship a
        # translated description that the panel was ignoring.
        "description": skill.for_lang(language)[0],
        "description_en": skill.description,
        "source": skill.source,
        "path": skill.path,
        "enabled": enabled,
        "shadowed": skill.shadowed,
        "body": body,
        "description_ru": description_ru,
        "body_ru": body_ru,
        "allowed_tools": [asdict(mark) for mark in classify_allowed_tools(skill.allowed_tools, offered)],
    }


def _skill_name_error(name: str) -> str | None:
    if not name:
        empty_name: str = _("The skill name is empty")
        return empty_name
    if not _SKILL_NAME_RE.match(name):
        invalid_name: str = _("A skill name uses lowercase letters, digits, - and _ only (max 64 characters)")
        return invalid_name
    return None


def _bundled_names() -> set[str]:
    from app import skills

    return {skill.name for skill in skills.discover(skills.BUNDLED_ROOT)}


def _write_skill(name: str, text: str, description_ru: str, body_ru: str) -> tuple[Any, int]:
    """Validate and store one skill. Returns (payload, status)."""
    from app import skills

    error = _skill_name_error(name)
    if error:
        return jsonify({"error": "⚠️ " + error}), 400

    try:
        parsed = skills.parse_skill_text(text)
    except skills.SkillError as exc:
        return jsonify({"error": "⚠️ " + _("The skill could not be read: {reason}").format(reason=str(exc))}), 400
    if parsed.name != name:
        return jsonify({"error": "⚠️ " + _("The name in the file does not match the skill name")}), 400

    marks = skills.classify_allowed_tools(parsed.allowed_tools, _skills_offered())
    typos = [mark for mark in marks if mark.status == "typo"]
    if typos:
        detail = ", ".join(f"{mark.name} → {mark.suggestion}" for mark in typos)
        return jsonify({"error": "⚠️ " + _("Unknown tool in allowed-tools: {detail}").format(detail=detail)}), 400

    if name in _bundled_names():
        return (
            jsonify({"error": "⚠️ " + _("A bundled skill owns this name; rename the skill instead")}),
            409,
        )

    root = skills.INSTALLED_ROOT
    root.mkdir(parents=True, exist_ok=True)
    target = (root / name).resolve()
    if target.parent != root.resolve():
        return jsonify({"error": "⚠️ " + _("The skill name leaves the skills folder")}), 400
    target.mkdir(parents=True, exist_ok=True)
    (target / skills.SKILL_FILE).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")

    variant_path = target / "SKILL.ru.md"
    if description_ru.strip() and body_ru.strip():
        # The variant needs its own frontmatter: a body-only file is logged and
        # ignored by the scanner, so the name comes from the English document.
        variant = f"---\nname: {name}\ndescription: {description_ru.strip()}\n---\n{body_ru.strip()}\n"
        variant_path.write_text(variant, encoding="utf-8")
    elif variant_path.exists():
        # An emptied translation means "no Russian version", not "keep the old one".
        variant_path.unlink()

    skills.reset_cache()
    stored = next((s for s in skills.discover_all() if s.name == name), parsed)
    warnings = [
        _("Not available here: {name}").format(name=mark.name) for mark in marks if mark.status in ("unavailable", "foreign")
    ]
    return (
        jsonify(
            {
                "ok": True,
                "skill": _skill_payload(stored, _enabled_flags().get(name, True), _skills_offered()),
                "warnings": warnings,
            }
        ),
        200,
    )


def _enabled_flags() -> dict[str, bool]:
    try:
        from app import skilldb

        return skilldb.enabled_map()
    except Exception as e:  # noqa: BLE001 - an unreadable flag table means "all enabled"
        logger.warning(f"skill settings could not be read: {e}")
        return {}


@bp.route("/api/skills", methods=["GET"])
@admin_required
def skills_list():
    """Every skill the panel may show, bundled and installed."""
    from app import skills

    offered = _skills_offered()
    flags = _enabled_flags()
    payload = [_skill_payload(skill, flags.get(skill.name, True), offered) for skill in skills.discover_all()]
    return jsonify({"skills": payload})


@bp.route("/api/skills/save", methods=["POST"])
@admin_required
def skills_save():
    data = request.get_json(silent=True) or {}
    return _write_skill(
        str(data.get("name", "")).strip(),
        str(data.get("body_en", "")),
        str(data.get("description_ru", "")),
        str(data.get("body_ru", "")),
    )


@bp.route("/api/skills/upload", methods=["POST"])
@admin_required
def skills_upload():
    upload = request.files.get("file")
    if upload is None:
        return jsonify({"error": "⚠️ " + _("No file was uploaded")}), 400
    raw = upload.read(SKILL_MAX_BYTES + 1)
    if len(raw) > SKILL_MAX_BYTES:
        return jsonify({"error": "⚠️ " + _("The skill file is too large")}), 400
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return jsonify({"error": "⚠️ " + _("The skill file is not UTF-8 text")}), 400

    from app import skills

    try:
        parsed = skills.parse_skill_text(text)
    except skills.SkillError as exc:
        return jsonify({"error": "⚠️ " + _("The skill could not be read: {reason}").format(reason=str(exc))}), 400
    return _write_skill(parsed.name, text, "", "")


@bp.route("/api/skills/toggle", methods=["POST"])
@admin_required
def skills_toggle():
    from app import skilldb, skills

    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if name not in {skill.name for skill in skills.discover_all()}:
        return jsonify({"error": "⚠️ " + _("Unknown skill: {name}").format(name=name)}), 404
    skilldb.set_enabled(name, bool(data.get("enabled", True)))
    return jsonify({"ok": True, "name": name, "enabled": bool(data.get("enabled", True))})


@bp.route("/api/skills/<name>", methods=["DELETE"])
@admin_required
def skills_delete(name: str):
    import shutil

    from app import skills

    error = _skill_name_error(name)
    if error:
        return jsonify({"error": "⚠️ " + error}), 400
    if name in _bundled_names():
        return jsonify({"error": "⚠️ " + _("A bundled skill lives in the project and cannot be deleted")}), 409
    target = (skills.INSTALLED_ROOT / name).resolve()
    if target.parent != skills.INSTALLED_ROOT.resolve() or not target.is_dir():
        return jsonify({"error": "⚠️ " + _("Unknown skill: {name}").format(name=name)}), 404
    shutil.rmtree(target)
    skills.reset_cache()
    return jsonify({"ok": True})


@bp.route("/api/net-audit", methods=["GET"])
@admin_required
def net_audit():
    """The last network calls: who ran what, for the Monitoring tab and the CLI.

    Twenty-four hours of Redis, best effort — the point is answering "what happened
    yesterday", not keeping a permanent record.
    """
    from app import netdiag

    limit = request.args.get("limit", type=int) or 50
    return jsonify({"calls": netdiag.recent_calls(limit=max(1, min(limit, 200)))})
