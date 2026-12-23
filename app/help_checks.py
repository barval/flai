"""Read-only live checks behind the smart-help assistant and failure diagnosis.

Every check is safe to run from a regular chat turn: it only reads settings, module
availability and database state, probes configured services with a short timeout,
and never writes anything. Output is written for a chat user — no secrets, hosts,
ports, filesystem paths or admin-panel instructions.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import requests
from flask_babel import force_locale
from flask_babel import gettext as _

from app.help_topics import (
    HELP_TOPICS,
    TOPIC_GROUP_TITLES,
    get_topic,
    load_reference,
    topic_ids,
)

STATUS_OK, STATUS_WARN, STATUS_FAIL, STATUS_UNKNOWN = "ok", "warn", "fail", "unknown"
PROBE_TIMEOUT_S = 1.0
CACHE_TTL_S = 60.0
DEADLINE_S = 2.0
MAX_FINDINGS = 2
SELF_CHECK_BUDGET_S = 6.0
SELF_CHECK_TOPIC = "all"

_OUTPUT_LIMIT = 4000


@dataclass(frozen=True)
class Finding:
    status: str
    text: str
    advice: str = ""


@dataclass(frozen=True)
class HelpResult:
    topic: str
    title: str
    status: str
    findings: tuple[Finding, ...]
    reference: str


@dataclass(frozen=True)
class CheckContext:
    app: Any
    login: str | None
    lang: str
    deadline: float | None = None
    exclude_task_id: str | None = None

    def time_left(self) -> float | None:
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()


CheckFn = Callable[[CheckContext], list[Finding]]

# Findings are cached per (topic, login-or-empty, task-or-empty) with the active
# language so a language switch or a self-check inside a request cannot return a
# stale-language sentence or another request's queue/lock snapshot.
_CACHE: dict[tuple[str, str, str], tuple[float, str, tuple[Finding, ...]]] = {}
_deadline_var: ContextVar[float | None] = ContextVar("help_check_deadline", default=None)
_incomplete_var: ContextVar[bool] = ContextVar("help_check_incomplete", default=False)


@dataclass(frozen=True)
class _SelfCheckSummary:
    problems: tuple[Finding, ...]
    ok_titles: tuple[str, ...]
    skipped: int


@contextmanager
def _locale_scope(lang: str | None, app: Any = None) -> Iterator[None]:
    """Run gettext under ``lang``, pushing the app context when one was passed."""
    normalized = str(lang or "en").strip() or "en"
    try:
        from flask import has_app_context

        has_ctx = bool(has_app_context())
    except Exception:
        has_ctx = False
    if not has_ctx and app is not None and callable(getattr(app, "app_context", None)):
        entered = None
        try:
            entered = app.app_context()
            entered.__enter__()
        except Exception:
            entered = None
        if entered is not None:
            try:
                with force_locale(normalized):
                    yield
            finally:
                with suppress(Exception):
                    entered.__exit__(None, None, None)
            return
    with force_locale(normalized):
        yield


def _fit(text: str, limit: int = _OUTPUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _setting(ctx: CheckContext, name: str, default: Any = None) -> Any:
    app = ctx.app
    config = getattr(app, "config", None)
    if config is not None:
        try:
            value = config.get(name, None)
        except Exception:
            value = None
        if value is not None:
            return value
        setter = getattr(config, "setting", None)
        if callable(setter):
            try:
                value = setter(name, None)
            except Exception:
                value = None
            if value is not None:
                return value
        return default
    try:
        from app.config import setting

        return setting(name, default)
    except Exception:
        return default


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _module(ctx: CheckContext, name: str) -> Any:
    modules = getattr(ctx.app, "modules", None)
    if isinstance(modules, dict):
        return modules.get(name)
    return None


def _sidecar_is_idled(ctx: CheckContext, name: str) -> bool:
    """True when the idle watcher stopped this optional sidecar on purpose.

    An idle-stopped sidecar is available: its client wakes the container on the
    next request, so a diagnostic must not report it as down just because the
    watcher stopped it to free memory.
    """
    try:
        from app import sidecar_idle

        return bool(sidecar_idle.is_sidecar_idled(name, app=ctx.app))
    except Exception:
        return False


def _can_query_db(ctx: CheckContext) -> bool:
    if ctx.app is None:
        try:
            from flask import has_app_context

            return bool(has_app_context())
        except Exception:
            return False
    return hasattr(ctx.app, "app_context")


def _has_time(ctx: CheckContext) -> bool:
    left = ctx.time_left()
    return left is None or left > 0


def _probe_timeout(ctx: CheckContext) -> float:
    """Seconds left for a probe, capped by PROBE_TIMEOUT_S; 0 means expired."""
    if ctx.deadline is None:
        return PROBE_TIMEOUT_S
    left = ctx.time_left()
    if left is None:
        return PROBE_TIMEOUT_S
    if left <= 0:
        return 0.0
    return min(PROBE_TIMEOUT_S, max(0.05, left))


def _probe_http(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = PROBE_TIMEOUT_S,
) -> bool:
    if not url or timeout <= 0:
        return False
    outcome = {"ok": False}

    def worker() -> None:
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            outcome["ok"] = response.status_code == 200
        except Exception:
            return

    thread = threading.Thread(target=worker, name="flai-help-http-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    return bool(outcome["ok"])


def _probe_internet(ctx: CheckContext) -> bool:
    if not _has_time(ctx):
        return False
    timeout = _probe_timeout(ctx)
    if timeout <= 0:
        return False
    outcome = {"ok": False}

    def worker() -> None:
        try:
            socket.getaddrinfo("example.com", 443, type=socket.SOCK_STREAM)
        except Exception:
            return
        remaining = _probe_timeout(ctx)
        if remaining <= 0:
            return
        try:
            response = requests.head(
                "https://example.com",
                timeout=remaining,
                allow_redirects=True,
                headers={"User-Agent": "FLAI-help-check"},
            )
            outcome["ok"] = response.status_code < 500
        except Exception:
            return

    thread = threading.Thread(target=worker, name="flai-help-internet-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    return bool(outcome["ok"])


def _safe_check(fn: CheckFn) -> CheckFn:
    @functools.wraps(fn)
    def wrapper(ctx: CheckContext) -> list[Finding]:
        try:
            findings = fn(ctx) or []
            result = [item for item in findings if isinstance(item, Finding)]
            if result:
                return result
            return [Finding(STATUS_UNKNOWN, _("The check produced no result."))]
        except Exception:
            return [Finding(STATUS_UNKNOWN, _("The check could not be completed."))]

    return wrapper


def _no_login_finding() -> Finding:
    return Finding(
        STATUS_UNKNOWN,
        _("Account-specific checks were skipped because no account was supplied."),
    )


def _skipped_finding() -> Finding:
    _incomplete_var.set(True)
    return Finding(
        STATUS_UNKNOWN,
        _("The live check was skipped because the time budget ran out."),
    )


def _scalar(row: Any, key: str, index: int = 0, default: int = 0) -> int:
    if not row:
        return default
    try:
        value = row.get(key) if hasattr(row, "get") else row[index]
        return default if value is None else int(value)
    except Exception:
        return default


def _model_config(ctx: CheckContext, module: str) -> dict[str, Any] | None:
    if ctx.app is not None and not _has_real_app(ctx):
        return None
    try:
        from app.model_config import get_model_config

        config = get_model_config(module)
        return dict(config) if isinstance(config, dict) else None
    except Exception:
        return None


def _model_has_name(ctx: CheckContext, module: str) -> bool:
    config = _model_config(ctx, module)
    return bool(config and str(config.get("model_name") or "").strip())


def _writable_dir(path: str) -> bool:
    if not path:
        return False
    try:
        return os.path.isdir(path) and os.access(path, os.W_OK)
    except OSError:
        return False


def _quota_snapshot(login: str) -> dict[str, int] | None:
    try:
        from app.database import get_db

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT COUNT(*) AS n,
                       COALESCE(SUM(CASE WHEN blob_sha256 IS NULL THEN file_size
                                         ELSE COALESCE(stored_bytes, 0) END), 0) AS total
                FROM documents WHERE user_id = %s
                """,
                (login,),
            )
            row = cursor.fetchone()
        if row is None:
            return {"count": 0, "bytes": 0}
        return {
            "count": _scalar(row, "n", 0, 0),
            "bytes": _scalar(row, "total", 1, 0),
        }
    except Exception:
        return None


def _quota_findings(ctx: CheckContext) -> list[Finding]:
    if ctx.login is None:
        return [_no_login_finding()]
    if not _can_query_db(ctx):
        return [Finding(STATUS_UNKNOWN, _("Your document usage could not be read right now."))]
    snapshot = _quota_snapshot(ctx.login)
    if snapshot is None:
        return [Finding(STATUS_UNKNOWN, _("Your document usage could not be read right now."))]
    max_docs = max(1, _as_int(_setting(ctx, "MAX_DOCUMENTS_PER_USER", 1000), 1000))
    max_mb = max(1, _as_int(_setting(ctx, "MAX_DOCUMENTS_STORAGE_MB", 1024), 1024))
    count = snapshot["count"]
    used_mb = int(round(snapshot["bytes"] / (1024 * 1024)))
    if count >= max_docs or snapshot["bytes"] >= max_mb * 1024 * 1024:
        return [
            Finding(
                STATUS_FAIL,
                _(
                    "Your document quota is full: {count} of {max_docs} documents, "
                    "{used_mb} of {max_mb} MB used."
                ).format(count=count, max_docs=max_docs, used_mb=used_mb, max_mb=max_mb),
                _("Delete some documents in the Documents tab to free space."),
            )
        ]
    return [
        Finding(
            STATUS_OK,
            _(
                "Your document storage: {count} of {max_docs} documents, "
                "{used_mb} of {max_mb} MB used."
            ).format(count=count, max_docs=max_docs, used_mb=used_mb, max_mb=max_mb),
        )
    ]


def _tavily_cached_status(ctx: CheckContext, login: str, api_key: str) -> str | None:
    """Read the existing Tavily usage cache without calling Tavily."""
    try:
        from app import tavily_keys

        cache_key = tavily_keys._usage_cache_key(login, api_key)
        client = None
        queue = getattr(ctx.app, "request_queue", None)
        if queue is not None:
            client = getattr(queue, "redis", None)
        if client is None:
            is_stub = ctx.app is not None and not hasattr(ctx.app, "app_context")
            if not is_stub:
                try:
                    from app.api_bridge import get_redis_client

                    client = get_redis_client()
                except Exception:
                    client = None
        if client is None:
            return None
        raw = client.get(cache_key)
        if not raw:
            return None
        payload = json.loads(raw)
        if isinstance(payload, dict):
            status = payload.get("status")
            return str(status) if status else None
    except Exception:
        return None
    return None


# ── Topic checks 1–11 ─────────────────────────────────────────────────────────


@_safe_check
def check_web_search(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _module(ctx, "search") is None:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The search module is not loaded."),
                _("Ask the installation administrator to check the search configuration."),
            )
        )

    key_ok = False
    if not _as_bool(_setting(ctx, "TAVILY_ENABLED", True), True):
        findings.append(
            Finding(STATUS_OK, _("Personal Tavily search keys are disabled on this installation."))
        )
    elif ctx.login is None:
        findings.append(_no_login_finding())
    else:
        try:
            from app import tavily_keys

            key = tavily_keys.get_tavily_key(ctx.login)
            if not key:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _(
                            "No personal Tavily API key is saved for your account; add a free "
                            "key in the profile popup to use Tavily search."
                        ),
                    )
                )
            elif not tavily_keys.is_valid_tavily_key_shape(key):
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("The saved Tavily API key has an unsupported format; replace it in the profile popup."),
                    )
                )
            else:
                status = _tavily_cached_status(ctx, ctx.login, key)
                if status == tavily_keys.STATUS_EXHAUSTED:
                    findings.append(
                        Finding(
                            STATUS_WARN,
                            _("Your personal Tavily API key has no credits left; local search is used."),
                            _(
                                "Wait for the monthly renewal, use local search, or replace the key "
                                "in the profile popup."
                            ),
                        )
                    )
                elif status == tavily_keys.STATUS_INVALID:
                    findings.append(
                        Finding(
                            STATUS_FAIL,
                            _("The saved Tavily API key was rejected; replace it in the profile popup."),
                            _(
                                "Tavily search will not work until the key is replaced; "
                                "local search still works when reachable."
                            ),
                        )
                    )
                else:
                    key_ok = True
                    findings.append(
                        Finding(STATUS_OK, _("A personal Tavily API key is saved for your account."))
                    )
        except Exception:
            findings.append(
                Finding(STATUS_UNKNOWN, _("Your personal Tavily API key could not be checked right now."))
            )

    if not _has_time(ctx):
        findings.append(_skipped_finding())
        return findings

    searx_url = str(_setting(ctx, "SEARXNG_URL", "") or "").strip().rstrip("/")
    if not searx_url:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The local search engine is not configured."),
                _("Ask the installation administrator to configure local search, or add a personal Tavily key in the profile popup."),
            )
        )
    elif _probe_http(f"{searx_url}/healthz", timeout=_probe_timeout(ctx)):
        findings.append(Finding(STATUS_OK, _("The local search engine is reachable.")))
    elif key_ok:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The local search engine is not reachable."),
                _("Web search can still work with your personal Tavily key; otherwise ask the installation administrator to enable local search."),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The local search engine is not reachable."),
                _("Ask the installation administrator to start local search, or add a personal Tavily key in the profile popup."),
            )
        )

    if not _has_time(ctx):
        findings.append(_skipped_finding())
        return findings
    if _probe_internet(ctx):
        findings.append(Finding(STATUS_OK, _("Outbound internet is reachable.")))
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Outbound internet is unreachable from the server."),
                _("Check the server's network connection or contact the installation administrator."),
            )
        )
    return findings


@_safe_check
def check_page_reading(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    enabled = _as_bool(_setting(ctx, "CRAWL_ENABLED", False), False)
    if not enabled:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Page reading and site crawling are disabled on this installation."),
                _("Ask the installation administrator to enable the page reader."),
            )
        )
    else:
        url = str(_setting(ctx, "CRAWLER_URL", "") or "").strip().rstrip("/")
        if not url:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("The page reader address is not configured."),
                    _("Ask the installation administrator to check the page reader configuration."),
                )
            )
        elif _sidecar_is_idled(ctx, "crawler"):
            findings.append(Finding(STATUS_OK, _("The page reader service is reachable.")))
        elif not _has_time(ctx):
            findings.append(_skipped_finding())
            return findings
        else:
            token = str(_setting(ctx, "CRAWL_API_TOKEN", "") or "")
            headers = {"Authorization": f"Bearer {token}"} if token else None
            if _probe_http(f"{url}/health", headers=headers, timeout=_probe_timeout(ctx)):
                findings.append(Finding(STATUS_OK, _("The page reader service is reachable.")))
            else:
                findings.append(
                    Finding(
                        STATUS_FAIL,
                        _("The page reader service is not reachable."),
                        _("Ask the installation administrator to start or check the page reader service."),
                    )
                )

    if not _has_time(ctx):
        findings.append(_skipped_finding())
        return findings
    if _probe_internet(ctx):
        findings.append(Finding(STATUS_OK, _("Outbound internet is reachable.")))
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Outbound internet is unreachable from the server."),
                _("Check the server's network connection or contact the installation administrator."),
            )
        )
    return findings


@_safe_check
def check_net_tools(ctx: CheckContext) -> list[Finding]:
    if not _as_bool(_setting(ctx, "NET_TOOLS_ENABLED", False), False):
        return [
            Finding(
                STATUS_FAIL,
                _("Network diagnostics are disabled on this installation."),
                _("Ask the installation administrator to enable network diagnostics."),
            )
        ]
    findings: list[Finding] = []
    url = str(_setting(ctx, "NETDIAG_URL", "") or "").strip().rstrip("/")
    if not url:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The network diagnostics service is not configured."),
                _("Ask the installation administrator to check the network diagnostics configuration."),
            )
        )
    elif not _has_time(ctx):
        findings.append(_skipped_finding())
    else:
        token = str(_setting(ctx, "NETDIAG_API_TOKEN", "") or "")
        headers = {"Authorization": f"Bearer {token}"} if token else None
        if _probe_http(f"{url}/health", headers=headers, timeout=_probe_timeout(ctx)):
            findings.append(Finding(STATUS_OK, _("The network diagnostics service is reachable.")))
        else:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The network diagnostics service is not reachable."),
                    _("Ask the installation administrator to start or check the network diagnostics service."),
                )
            )

    if ctx.login is None:
        findings.append(_no_login_finding())
    else:
        try:
            from app import netdiag

            allowed = bool(netdiag.user_allowed(ctx.login))
        except Exception:
            allowed = False
        if allowed:
            findings.append(Finding(STATUS_OK, _("Your account has access to network diagnostics.")))
        else:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("Your account does not have access to network diagnostics."),
                    _("Ask the installation administrator to grant network diagnostics access to your account."),
                )
            )
    return findings


@_safe_check
def check_documents_upload(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    documents_path = str(_setting(ctx, "DOCUMENTS_FOLDER", "") or "").strip()
    if not _writable_dir(documents_path):
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The document storage folder is not writable."),
                _("Contact the installation administrator to check the storage folders."),
            )
        )
    upload_path = str(_setting(ctx, "UPLOAD_FOLDER", "") or "").strip()
    if not _writable_dir(upload_path):
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The upload folder is not writable."),
                _("Contact the installation administrator to check the storage folders."),
            )
        )
    limit_mb = max(1, _as_int(_setting(ctx, "MAX_DOCUMENT_SIZE_MB", 50), 50))
    findings.append(
        Finding(
            STATUS_OK,
            _("Maximum document upload size: {limit} MB.").format(limit=limit_mb),
        )
    )
    findings.extend(_quota_findings(ctx))
    return findings


@_safe_check
def check_document_search(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    qdrant_url = str(_setting(ctx, "QDRANT_URL", "") or "").strip().rstrip("/")
    if not qdrant_url:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Document search storage is not configured."),
                _("Ask the installation administrator to configure document search."),
            )
        )
    elif not _has_time(ctx):
        findings.append(_skipped_finding())
    else:
        api_key = str(_setting(ctx, "QDRANT_API_KEY", "") or "")
        headers = {"api-key": api_key} if api_key else None
        if _probe_http(f"{qdrant_url}/collections", headers=headers, timeout=_probe_timeout(ctx)):
            findings.append(Finding(STATUS_OK, _("Document search storage is reachable.")))
        else:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("Document search storage is not reachable."),
                    _("Ask the installation administrator to check the document search service."),
                )
            )

    if _model_has_name(ctx, "embedding"):
        findings.append(Finding(STATUS_OK, _("The embedding model is configured.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The embedding model is not configured."),
                _("Ask the installation administrator to select an embedding model."),
            )
        )

    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Your indexed documents could not be checked right now.")))
    else:
        try:
            from app.database import get_db

            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*) AS n FROM documents WHERE user_id = %s AND index_status = 'indexed'",
                    (ctx.login,),
                )
                count = _scalar(cursor.fetchone(), "n", 0, 0)
            if count > 0:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("You have {count} indexed documents ready for search.").format(count=count),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("You have no indexed documents yet."),
                        _("Upload a document in the Documents tab and wait for it to be indexed."),
                    )
                )
        except Exception:
            findings.append(
                Finding(STATUS_UNKNOWN, _("Your indexed documents could not be checked right now."))
            )
    return findings


@_safe_check
def check_document_ocr(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if shutil.which("pdfinfo") and shutil.which("pdftoppm"):
        findings.append(Finding(STATUS_OK, _("PDF rendering tools for scanned pages are available.")))
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Scanned PDF recognition is missing required PDF rendering tools."),
                _("Ask the installation administrator to check the PDF tools on the server."),
            )
        )
    budget_s = _as_int(_setting(ctx, "OCR_TIME_BUDGET_S", 1800), 1800)
    if budget_s <= 0:
        findings.append(Finding(STATUS_OK, _("Scanned PDF recognition has no time limit.")))
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Scanned PDF recognition time budget: {seconds} seconds.").format(seconds=budget_s),
            )
        )
    if _model_has_name(ctx, "multimodal"):
        findings.append(Finding(STATUS_OK, _("The vision model for scanned pages is configured.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The vision model for scanned pages is not configured."),
                _("Ask the installation administrator to configure a multimodal model."),
            )
        )
    return findings


@_safe_check
def check_document_management(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    max_folders = max(1, _as_int(_setting(ctx, "MAX_DOCUMENTS_PER_USER", 1000), 1000))
    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Your folder usage could not be checked right now.")))
    else:
        try:
            from app.database import get_db

            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*) AS n FROM document_folders WHERE user_id = %s",
                    (ctx.login,),
                )
                count = _scalar(cursor.fetchone(), "n", 0, 0)
            if count >= max_folders:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("You have reached the folder limit: {count} of {max_folders}.").format(
                            count=count, max_folders=max_folders
                        ),
                        _("Delete unused folders in the Documents tab to create more."),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Your folders: {count} of {max_folders} used.").format(
                            count=count, max_folders=max_folders
                        ),
                    )
                )
        except Exception:
            findings.append(Finding(STATUS_UNKNOWN, _("Your folder usage could not be checked right now.")))

    findings.append(
        Finding(
            STATUS_OK,
            _("Document sharing with other accounts is available."),
            _("Open the share dialog on a document card to grant read-only access."),
        )
    )
    try:
        from app.db import DOCUMENT_VERSION_KEEP

        version_count = int(DOCUMENT_VERSION_KEEP)
    except Exception:
        version_count = 10
    findings.append(
        Finding(
            STATUS_OK,
            _("Generated documents keep up to {count} versions that can be restored.").format(
                count=version_count
            ),
        )
    )
    return findings


@_safe_check
def check_file_writing(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    path = str(_setting(ctx, "DOCUMENTS_FOLDER", "") or "").strip()
    if path and os.path.isdir(path):
        try:
            free_gb = shutil.disk_usage(path).free / (1024**3)
            if free_gb < 1.0:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("The document storage is low on free space."),
                        _("Delete some documents in the Documents tab to free space."),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Free space for documents: {gb} GB.").format(gb=int(free_gb)),
                    )
                )
        except Exception:
            findings.append(Finding(STATUS_WARN, _("The document storage folder is not available.")))
    else:
        findings.append(Finding(STATUS_WARN, _("The document storage folder is not available.")))

    findings.extend(_quota_findings(ctx))

    try:
        from app import documents_write

        formats = sorted(documents_write.FORMAT_EXTENSIONS)
        if formats:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Supported document formats: {formats}.").format(formats=", ".join(formats)),
                )
            )
        else:
            findings.append(Finding(STATUS_WARN, _("No document writing formats are available.")))
    except Exception:
        findings.append(Finding(STATUS_WARN, _("Document writing support could not be checked.")))

    missing: list[str] = []
    for label, package in (("DOCX", "docx"), ("XLSX", "openpyxl"), ("PDF", "reportlab")):
        try:
            present = importlib.util.find_spec(package) is not None
        except Exception:
            present = False
        if not present:
            missing.append(label)
    if missing:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Some document renderers are missing: {missing}.").format(
                    missing=", ".join(missing)
                ),
                _("Ask the installation administrator to check the document renderer dependencies."),
            )
        )
    else:
        findings.append(
            Finding(STATUS_OK, _("Document renderers for DOCX, XLSX and PDF are available."))
        )
    findings.append(
        Finding(
            STATUS_OK,
            _("Generated documents support targeted edits by unique text, Markdown heading section, or table row or cell."),
        )
    )
    return findings


@_safe_check
def check_deep_analysis(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _as_bool(_setting(ctx, "RLM_ENABLED", True), True):
        findings.append(Finding(STATUS_OK, _("Deep analysis is enabled.")))
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("Deep analysis is disabled on this installation."),
                _("Ask the installation administrator to enable deep analysis."),
            )
        )
    limit = _as_int(_setting(ctx, "RLM_MAX_CORPUS_CHARS", 50_000_000), 50_000_000)
    if limit > 0:
        findings.append(
            Finding(
                STATUS_OK,
                _("Deep analysis corpus limit: {limit} characters.").format(limit=limit),
            )
        )
    else:
        findings.append(Finding(STATUS_OK, _("Deep analysis has no corpus size limit.")))

    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(
            Finding(STATUS_UNKNOWN, _("Your documents for deep analysis could not be checked right now."))
        )
    else:
        try:
            from app.database import get_db

            with get_db() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT COUNT(*) AS n FROM documents WHERE user_id = %s",
                    (ctx.login,),
                )
                count = _scalar(cursor.fetchone(), "n", 0, 0)
            if count > 0:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("You have {count} documents available for deep analysis.").format(count=count),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("You have no documents available for deep analysis."),
                        _("Upload a document in the Documents tab or attach an image to the message."),
                    )
                )
        except Exception:
            findings.append(
                Finding(
                    STATUS_UNKNOWN,
                    _("Your documents for deep analysis could not be checked right now."),
                )
            )

    if _model_has_name(ctx, "reasoning"):
        findings.append(Finding(STATUS_OK, _("The reasoning model for deep analysis is configured.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The reasoning model for deep analysis is not configured."),
                _("Ask the installation administrator to configure a reasoning model."),
            )
        )
    return findings


@_safe_check
def check_knowledge_graph(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _as_bool(_setting(ctx, "GRAPH_RAG_ENABLED", False), False):
        findings.append(Finding(STATUS_OK, _("Knowledge-graph retrieval is enabled.")))
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Knowledge-graph retrieval is disabled; the graph can still be built and viewed."),
            )
        )

    if ctx.login is None:
        findings.append(_no_login_finding())
        return findings
    if not _can_query_db(ctx):
        findings.append(
            Finding(STATUS_UNKNOWN, _("Knowledge-graph build state could not be read right now."))
        )
        return findings
    try:
        from app.db import kg_status

        status = kg_status(ctx.login) or {}
        nodes = _as_int(status.get("nodes"), 0)
        edges = _as_int(status.get("edges"), 0)
        documents = _as_int(status.get("documents"), 0)
        done = _as_int(status.get("chunks_done"), 0)
        total = _as_int(status.get("chunks_total"), 0)
        ready = bool(status.get("ready"))
        if nodes and ready:
            findings.append(
                Finding(
                    STATUS_OK,
                    _(
                        "The knowledge graph is built: {nodes} entities and {edges} "
                        "relations across {documents} documents."
                    ).format(nodes=nodes, edges=edges, documents=documents),
                )
            )
        elif nodes or done > 0 or total > 0:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("The knowledge graph is still being built: {done} of {total} chunks processed.").format(
                        done=done, total=max(total, done)
                    ),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("No knowledge graph has been built yet."),
                )
            )
    except Exception:
        findings.append(
            Finding(STATUS_UNKNOWN, _("Knowledge-graph build state could not be read right now."))
        )
    return findings


@_safe_check
def check_memory(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Long-term memory storage could not be checked.")))
    else:
        try:
            from app.database import get_db

            with get_db() as conn:
                conn.cursor().execute("SELECT 1")
            findings.append(Finding(STATUS_OK, _("Long-term memory storage is reachable.")))
        except Exception:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("Long-term memory storage is not reachable."),
                    _("Ask the installation administrator to check the database."),
                )
            )

    mode = str(_setting(ctx, "SLM_AUTO_EXTRACT", "auto") or "auto").strip().lower()
    if mode in ("off", "false", "0", "no"):
        findings.append(
            Finding(
                STATUS_OK,
                _("Automatic memory extraction is disabled; explicit remember requests still work."),
            )
        )
    else:
        findings.append(
            Finding(STATUS_OK, _("Automatic memory extraction runs in the background when the model is idle."))
        )

    limit = max(1, _as_int(_setting(ctx, "SLM_RECALL_LIMIT", 7), 7))
    adaptive = _as_bool(_setting(ctx, "SLM_ADAPTIVE_RECALL", False), False)
    if adaptive:
        findings.append(
            Finding(
                STATUS_OK,
                _("Memory recall is adaptive and injects up to {limit} facts per question.").format(
                    limit=limit
                ),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Memory recall injects up to {limit} facts per question.").format(limit=limit),
            )
        )

    embed_url = str(_setting(ctx, "MEMORY_EMBED_URL", "") or "").strip().rstrip("/")
    if not embed_url:
        findings.append(
            Finding(
                STATUS_OK,
                _("The optional semantic memory service is not configured; recall works by keywords."),
            )
        )
    elif not _has_time(ctx):
        findings.append(_skipped_finding())
    elif _probe_http(f"{embed_url}/health", timeout=_probe_timeout(ctx)):
        findings.append(Finding(STATUS_OK, _("The optional semantic memory service is reachable.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The optional semantic memory service is not reachable; recall falls back to keywords."),
                _("Ask the installation administrator to check the semantic memory service."),
            )
        )
    return findings


# ── Shared probes and snapshots for topics 12–31 ─────────────────────────────


def _has_real_app(ctx: CheckContext) -> bool:
    """True for a running FLAI app (not a bare test stub)."""
    app = ctx.app
    return app is not None and hasattr(app, "app_context") and hasattr(app, "modules")


def _service_probe(
    ctx: CheckContext,
    service: str,
    url: str,
    *,
    paths: tuple[str, ...] = ("/health",),
    headers: dict[str, str] | None = None,
    not_configured_status: str = STATUS_WARN,
    sidecar: str | None = None,
) -> Finding:
    if not url or not url.strip():
        return Finding(
            not_configured_status,
            _("{service} is not configured on this installation.").format(service=service),
            _("Ask the installation administrator to configure this service."),
        )
    if sidecar and _sidecar_is_idled(ctx, sidecar):
        return Finding(STATUS_OK, _("{service} is reachable.").format(service=service))
    if not _has_time(ctx):
        return _skipped_finding()
    base = url.strip().rstrip("/")
    for path in paths:
        if _probe_http(f"{base}{path}", headers=headers, timeout=_probe_timeout(ctx)):
            return Finding(STATUS_OK, _("{service} is reachable.").format(service=service))
    return Finding(
        STATUS_FAIL,
        _("{service} is not reachable.").format(service=service),
        _("Ask the installation administrator to start or check this service."),
    )


def _snapshot_from_gpu_info(info: Any) -> dict[str, Any] | None:
    platform = str(getattr(info, "platform", "") or "").strip().lower()
    if not platform:
        return None
    accelerator = str(getattr(info, "accelerator", "") or "").strip().lower()
    if platform == "cpu" and not accelerator:
        accelerator = "none"
    if not accelerator and platform != "cpu":
        accelerator = {"nvidia": "cuda", "amd": "vulkan", "intel": "vulkan"}.get(platform, "")
    return {
        "known": True,
        "platform": platform,
        "accelerator": accelerator,
        "total_vram_mb": int(getattr(info, "total_vram_mb", 0) or 0),
        "available_vram_mb": int(getattr(info, "available_vram_mb", 0) or 0),
    }


def _resource_hardware_snapshot(ctx: CheckContext) -> dict[str, Any] | None:
    """Use the hardware ResourceManager already collected at startup.

    Reading the singleton avoids spawning nvidia-smi/rocm-smi/vulkaninfo during
    a short diagnostic turn. An uninitialised singleton is only asked through
    the getter inside a bounded daemon thread, so a cold probe cannot exceed
    the remaining check budget.
    """
    manager = getattr(ctx.app, "resource_manager", None)
    if manager is None:
        try:
            from app import resource_manager

            manager = getattr(resource_manager, "_resource_manager", None)
            if manager is None:
                getter = getattr(resource_manager, "get_resource_manager", None)
                timeout = _probe_timeout(ctx) if _has_time(ctx) else 0.0
                if callable(getter) and timeout > 0:
                    outcome: dict[str, Any] = {"done": False, "manager": None}

                    def worker() -> None:
                        try:
                            outcome["manager"] = getter()
                        except Exception:
                            outcome["manager"] = None
                        finally:
                            outcome["done"] = True

                    thread = threading.Thread(target=worker, name="flai-help-hardware-read", daemon=True)
                    thread.start()
                    thread.join(timeout)
                    if outcome["done"]:
                        manager = outcome["manager"]
        except Exception:
            manager = None
    hardware = getattr(manager, "hardware", None) if manager is not None else None
    if hardware is None:
        return None
    return _snapshot_from_gpu_info(hardware)


def _platform_probe_bounded(timeout: float) -> dict[str, Any] | None:
    """Run the vendor probe off-thread and stop waiting at ``timeout``."""
    if timeout <= 0:
        return None
    outcome: dict[str, Any] = {"done": False, "snapshot": None}

    def worker() -> None:
        try:
            from app import platform_detect

            info = platform_detect.get_platform_info()
            outcome["snapshot"] = _snapshot_from_gpu_info(info)
        except Exception:
            outcome["snapshot"] = None
        finally:
            outcome["done"] = True

    thread = threading.Thread(target=worker, name="flai-help-platform-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    if not outcome["done"]:
        return None
    snapshot = outcome["snapshot"]
    return snapshot if isinstance(snapshot, dict) else None


def _platform_snapshot(ctx: CheckContext) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "known": False,
        "platform": "",
        "accelerator": "",
        "total_vram_mb": 0,
        "available_vram_mb": 0,
    }
    override = str(_setting(ctx, "FLAI_PLATFORM", "") or "").strip().lower()
    try:
        from app import platform_detect

        platforms = tuple(platform_detect.PLATFORMS)
    except Exception:
        platforms = ("nvidia", "amd", "intel", "cpu")
    hardware = _resource_hardware_snapshot(ctx) if _has_real_app(ctx) else None
    platform = override if override in platforms else ""
    if platform:
        snapshot["known"] = True
        snapshot["platform"] = platform
        if hardware and hardware["platform"] == platform:
            snapshot.update(hardware)
            snapshot["platform"] = platform
        elif platform == "cpu":
            snapshot["accelerator"] = "none"
        else:
            snapshot["accelerator"] = {"nvidia": "cuda", "amd": "vulkan", "intel": "vulkan"}.get(
                platform, ""
            )
        return snapshot
    if hardware:
        return hardware
    if _has_real_app(ctx) and _has_time(ctx):
        probed = _platform_probe_bounded(_probe_timeout(ctx))
        if probed:
            return probed
    return snapshot


def _ram_snapshot() -> tuple[int, int]:
    total = 0
    available = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    available = int(line.split()[1]) // 1024
                if total and available:
                    break
    except Exception:
        return 0, 0
    return total, available


def _processing_keys(queue: Any) -> tuple[str, ...]:
    return (
        str(getattr(queue, "processing_key", "processing_requests") or "processing_requests"),
        str(getattr(queue, "slow_processing_key", "slow_processing_requests") or "slow_processing_requests"),
        str(getattr(queue, "crawl_processing_key", f"{getattr(queue, 'queue_key', 'request_queue')}:crawl:processing")
            or "request_queue:crawl:processing"),
    )


def _task_in_processing(queue: Any, task_id: str | None, keys: tuple[str, ...] | None = None) -> bool:
    if not task_id:
        return False
    redis_client = getattr(queue, "redis", None)
    hexists = getattr(redis_client, "hexists", None)
    if not callable(hexists):
        return False
    try:
        return any(bool(hexists(key, task_id)) for key in (keys or _processing_keys(queue)))
    except Exception:
        return False


def _queue_total_readonly(queue: Any, exclude_task_id: str | None = None) -> int | None:
    """Total waiting and processing tasks using Redis reads only.

    ``RedisRequestQueue.get_user_queue_counts()`` writes a zero counter when
    the queue is empty, so a diagnostic check must sum the same keys itself
    with ``zcard``/``hlen`` and never mutate Redis. ``exclude_task_id`` removes
    the self-check's own request from the count: the tool runs inside a chat
    task while that task sits in the processing hash, and a diagnostic must not
    report the request asking for it as one waiting ahead.
    """
    redis_client = getattr(queue, "redis", None)
    if redis_client is None:
        return None
    queue_key = str(getattr(queue, "queue_key", "request_queue") or "request_queue")
    slow_key = str(getattr(queue, "slow_queue_key", "slow_request_queue") or "slow_request_queue")
    crawl_key = str(getattr(queue, "crawl_queue_key", f"{queue_key}:crawl") or f"{queue_key}:crawl")
    ready_keys = (f"{queue_key}:ready", f"{slow_key}:ready", f"{crawl_key}:ready")
    processing_keys = _processing_keys(queue)
    try:
        total = 0
        for key in ready_keys:
            total += int(redis_client.zcard(key) or 0)
        for key in processing_keys:
            total += int(redis_client.hlen(key) or 0)
        if _task_in_processing(queue, exclude_task_id, processing_keys):
            total = max(0, total - 1)
        return total
    except Exception:
        return None


def _runtime_snapshot(ctx: CheckContext) -> dict[str, Any]:
    result: dict[str, Any] = {"queue_total": None, "gpu_busy": None, "gpu_lock": None}
    app = ctx.app
    if app is None:
        return result
    queue = getattr(app, "request_queue", None)
    own_in_gpu_lane = False
    if queue is not None:
        result["queue_total"] = _queue_total_readonly(queue, ctx.exclude_task_id)
        # The fast and slow lanes process under _gpu_lock. A tool runs inside
        # its own request while that request holds the lock, so the lock is not
        # evidence of another task when this task id owns the lane.
        gpu_keys = _processing_keys(queue)[:2]
        own_in_gpu_lane = _task_in_processing(queue, ctx.exclude_task_id, gpu_keys)
        lock_probe = getattr(queue, "is_gpu_task_active", None)
        if callable(lock_probe):
            try:
                active = bool(lock_probe())
                result["gpu_lock"] = False if (active and own_in_gpu_lane) else active
            except Exception:
                result["gpu_lock"] = None
    if _has_real_app(ctx) and _has_time(ctx):
        try:
            from app.resource_manager import get_resource_manager

            result["gpu_busy"] = bool(get_resource_manager().is_gpu_busy())
        except Exception:
            result["gpu_busy"] = None
    return result


def _llama_swap_running(ctx: CheckContext) -> list[dict[str, str]] | None:
    if not _has_real_app(ctx) or not _has_time(ctx):
        return None
    backend = str(_setting(ctx, "LLAMACP_BACKEND", "llama-swap") or "llama-swap").strip().lower()
    if backend != "llama-swap":
        return None
    url = str(_setting(ctx, "LLAMA_SWAP_URL", "") or "").strip().rstrip("/")
    timeout = _probe_timeout(ctx)
    if not url or timeout <= 0:
        return None
    try:
        response = requests.get(f"{url}/running", timeout=timeout)
        if response.status_code != 200:
            return None
        payload = response.json()
        items = payload.get("running") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        entries: list[dict[str, str]] = []
        for item in items:
            if isinstance(item, dict):
                entries.append(
                    {
                        "model": str(item.get("model") or item.get("name") or ""),
                        "state": str(item.get("state") or ""),
                    }
                )
            elif isinstance(item, str):
                entries.append({"model": item, "state": "ready"})
        return entries
    except Exception:
        return None


def _parse_seconds(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        payload = json.loads(text)
    except Exception:
        return None
    if isinstance(payload, dict):
        for key in ("total", "gen_time", "mm_time", "time", "seconds"):
            number = payload.get(key)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                return float(number)
        parts = [
            float(number)
            for number in payload.values()
            if isinstance(number, (int, float)) and not isinstance(number, bool)
        ]
        return sum(parts) if parts else None
    if isinstance(payload, (int, float)) and not isinstance(payload, bool):
        return float(payload)
    return None


def _last_answer_snapshot(ctx: CheckContext) -> dict[str, Any] | None:
    if not ctx.login or not _can_query_db(ctx) or not _has_time(ctx):
        return None
    try:
        from app.database import get_db

        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT last_session_id FROM user_sessions WHERE user_id = %s",
                (ctx.login,),
            )
            row = cursor.fetchone()
            session_id = row.get("last_session_id") if row else None
            if not session_id:
                return None
            cursor.execute(
                "SELECT response_time, prompt_tokens, completion_tokens, context_tokens "
                "FROM messages WHERE session_id = %s AND role = 'assistant' "
                "ORDER BY id DESC LIMIT 1",
                (session_id,),
            )
            message = cursor.fetchone()
            if not message:
                return None
            cursor.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE session_id = %s",
                (session_id,),
            )
            count = _scalar(cursor.fetchone(), "n", 0, 0)
        return {
            "response_time": _parse_seconds(message.get("response_time")),
            "prompt_tokens": _scalar(message, "prompt_tokens", 0, 0),
            "completion_tokens": _scalar(message, "completion_tokens", 0, 0),
            "context_tokens": _scalar(message, "context_tokens", 0, 0),
            "messages": count,
        }
    except Exception:
        return None


def _offload_state(ctx: CheckContext, role: str, config: dict[str, Any]) -> dict[str, int | None]:
    state: dict[str, int | None] = {"ngl": None, "ncm": None}
    for key, name in (("n_gpu_layers", "ngl"), ("n_cpu_moe", "ncm")):
        value = config.get(key)
        if value is not None:
            with suppress(TypeError, ValueError):
                state[name] = int(value)
    if (state["ngl"] is None or state["ncm"] is None) and _has_real_app(ctx) and _has_time(ctx):
        try:
            from app.resource_manager import get_resource_manager

            computed = get_resource_manager().compute_llamacpp_config(role)
            if state["ngl"] is None and computed.get("n_gpu_layers") is not None:
                state["ngl"] = int(computed["n_gpu_layers"])
            if state["ncm"] is None and computed.get("n_cpu_moe") is not None:
                state["ncm"] = int(computed.get("n_cpu_moe") or 0)
        except Exception:
            pass
    return state


def _placement_snapshot(ctx: CheckContext, role: str) -> dict[str, int | None]:
    placement: dict[str, int | None] = {"measured": None, "expected": None}
    if not _has_real_app(ctx) or not _has_time(ctx):
        return placement
    try:
        from app.resource_manager import get_resource_manager

        manager = get_resource_manager()
        expected = manager.get_vram_needed_mb(role)
        measured = manager.measured_total_mb(role)
        if expected and int(expected) > 0:
            placement["expected"] = int(expected)
        if measured and int(measured) > 0:
            placement["measured"] = int(measured)
    except Exception:
        pass
    return placement


def _whisper_url(ctx: CheckContext) -> str:
    url = str(_setting(ctx, "WHISPER_API_URL", "") or "").strip()
    if url:
        return url
    try:
        from modules.audio import whisper_service_url

        return str(whisper_service_url(_as_bool(_setting(ctx, "WHISPER_GPU", False), False)) or "").strip()
    except Exception:
        return ""


def _safe_model_name(name: str) -> str:
    return str(name or "").rsplit("/", 1)[-1].strip()


def _role_label(role: str) -> str:
    if role == "universal":
        return str(_("universal"))
    if role == "reasoning":
        return str(_("reasoning"))
    if role == "multimodal":
        return str(_("chat/vision"))
    return role


def _upload_quota_findings(ctx: CheckContext) -> list[Finding]:
    default_mb = max(1, _as_int(_setting(ctx, "MAX_UPLOAD_STORAGE_MB", 1024), 1024))
    if ctx.login is None:
        return [
            Finding(
                STATUS_OK,
                _("Upload storage allowance per account: {mb} MB.").format(mb=default_mb),
            )
        ]
    try:
        from app import db as app_db

        limit_bytes = app_db.get_user_storage_limit(ctx.login)
        used_bytes = int(app_db.get_user_storage_usage(ctx.login) or 0)
    except Exception:
        return [Finding(STATUS_UNKNOWN, _("Your upload storage usage could not be checked right now."))]
    if limit_bytes is None and used_bytes == 0 and _has_real_app(ctx):
        try:
            from app.database import get_db

            with get_db() as conn:
                conn.cursor().execute("SELECT 1")
        except Exception:
            return [
                Finding(STATUS_UNKNOWN, _("Your upload storage usage could not be checked right now."))
            ]
    if limit_bytes is None and used_bytes == 0 and not _can_query_db(ctx) and not _has_real_app(ctx):
        return [Finding(STATUS_UNKNOWN, _("Your upload storage usage could not be checked right now."))]
    effective_limit = int(limit_bytes) if limit_bytes else default_mb * 1024 * 1024
    if effective_limit <= 0:
        return [Finding(STATUS_OK, _("Upload storage has no size limit."))]
    used_mb = int(round(max(0, used_bytes) / (1024 * 1024)))
    limit_mb = max(1, int(round(effective_limit / (1024 * 1024))))
    if used_bytes >= effective_limit:
        return [
            Finding(
                STATUS_FAIL,
                _("Your upload storage is full: {used} of {limit} MB used.").format(
                    used=used_mb, limit=limit_mb
                ),
                _("Delete some files or documents in the chat and Documents tab to free space."),
            )
        ]
    if used_mb >= int(limit_mb * 0.9):
        return [
            Finding(
                STATUS_WARN,
                _("Your upload storage is almost full: {used} of {limit} MB used.").format(
                    used=used_mb, limit=limit_mb
                ),
                _("Delete some files or documents in the chat and Documents tab to free space."),
            )
        ]
    return [
        Finding(
            STATUS_OK,
            _("Upload storage: {used} of {limit} MB used.").format(used=used_mb, limit=limit_mb),
        )
    ]


# ── Topic checks 12–31 ───────────────────────────────────────────────────────


@_safe_check
def check_images(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    url = str(_setting(ctx, "SD_WRAPPER_URL", "") or "").strip()
    module = _module(ctx, "image")
    if module is None:
        if not url:
            findings.append(_service_probe(ctx, _("Image generation service"), ""))
        else:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The image generation module is not loaded."),
                    _("Ask the installation administrator to check image generation."),
                )
            )
    else:
        findings.append(_service_probe(ctx, _("Image generation service"), url))
    timeout_s = max(1, _as_int(_setting(ctx, "SD_CPP_TIMEOUT", 900), 900))
    findings.append(
        Finding(
            STATUS_OK,
            _("Image generation timeout: {seconds} seconds.").format(seconds=timeout_s),
        )
    )
    snapshot = _platform_snapshot(ctx)
    cpu_only = snapshot["known"] and snapshot["accelerator"] in ("", "none")
    if cpu_only:
        findings.append(
            Finding(
                STATUS_OK,
                _("On a CPU-only host images are generated at reduced resolution to fit the timeout."),
            )
        )
    elif snapshot["known"] and snapshot["total_vram_mb"]:
        total = snapshot["total_vram_mb"]
        if total < 6000:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("The graphics card has {total} MB, which may be too small for full-resolution image generation.").format(
                        total=total
                    ),
                    _("Expect reduced resolution or a wait; the installation administrator can check the model tier."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Graphics memory available for image generation: {total} MB.").format(total=total),
                )
            )
    else:
        findings.append(
            Finding(STATUS_UNKNOWN, _("Graphics memory for image generation could not be determined right now."))
        )
    return findings


@_safe_check
def check_svg_trace(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    url = str(_setting(ctx, "SVG_TRACE_URL", "") or "").strip()
    enabled = _as_bool(_setting(ctx, "SVG_TRACE_ENABLED", True), True)
    if not enabled:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Image-to-SVG tracing is disabled on this installation."),
                _("Ask the installation administrator to enable image-to-SVG tracing."),
            )
        )
    else:
        findings.append(
            _service_probe(
                ctx,
                _("Image-to-SVG service"),
                url,
                sidecar="svg-trace",
            )
        )
    try:
        from modules import svg_vector

        vector_ok = bool(svg_vector.available())
    except Exception:
        vector_ok = False
    if vector_ok:
        findings.append(Finding(STATUS_OK, _("Photo and logo vector tracing is available.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Photo and logo vector tracing is not available."),
                _("Ask the installation administrator to install the vector tracer."),
            )
        )
    max_tokens = max(1, _as_int(_setting(ctx, "SVG_TRACE_MAX_TOKENS", 12000), 12000))
    findings.append(
        Finding(
            STATUS_OK,
            _("Image-to-SVG tracing uses up to {tokens} tokens per drawing.").format(tokens=max_tokens),
        )
    )
    return findings


@_safe_check
def check_video(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    backend = str(_setting(ctx, "VIDEO_BACKEND", "ltx") or "ltx").strip().lower()
    if backend not in ("ltx", "wan"):
        backend = "ltx"
    if backend == "wan":
        backend_label = _("Wan 2.2")
        url = str(_setting(ctx, "WAN_VIDEO_URL", "") or "").strip()
        timeout_s = max(1, _as_int(_setting(ctx, "WAN_VIDEO_TIMEOUT", 1800), 1800))
        max_seconds = 5
    else:
        backend_label = _("LTX-Video")
        url = str(_setting(ctx, "LTX_VIDEO_WRAPPER_URL", "") or "").strip()
        timeout_s = max(1, _as_int(_setting(ctx, "LTX_VIDEO_TIMEOUT", 600), 600))
        max_seconds = 10
    findings.append(Finding(STATUS_OK, _("Video backend: {backend}.").format(backend=backend_label)))
    findings.append(
        Finding(STATUS_OK, _("The longest clip is about {seconds} seconds.").format(seconds=max_seconds))
    )
    findings.append(
        Finding(
            STATUS_OK,
            _("Video generation timeout: {seconds} seconds.").format(seconds=timeout_s),
        )
    )
    module = _module(ctx, "video")
    if module is None:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The video generation module is not loaded."),
                _("Ask the installation administrator to check video generation."),
            )
        )
    else:
        findings.append(_service_probe(ctx, _("Video generation service"), url))
    snapshot = _platform_snapshot(ctx)
    cuda_gpu = snapshot["known"] and (
        str(snapshot.get("accelerator") or "") == "cuda"
        or str(snapshot.get("platform") or "") == "nvidia"
    )
    cpu_only = snapshot["known"] and not cuda_gpu
    if cpu_only:
        if backend == "wan":
            allow_cpu = _as_bool(_setting(ctx, "WAN_VIDEO_ALLOW_CPU", False), False)
            if not allow_cpu:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Wan video generation is disabled on a CPU-only host."),
                        _("Ask the installation administrator to switch to the LTX backend or wait for a graphics card."),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Wan video generation on the CPU is extremely slow."),
                        _("Expect a very long wait; the installation administrator can switch to the LTX backend."),
                    )
                )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Video generation on the CPU uses a smaller format and takes longer."),
                )
            )
    elif snapshot["known"] and snapshot["total_vram_mb"]:
        total = snapshot["total_vram_mb"]
        if backend == "wan" and total < 12000:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _(
                        "The graphics card has {total} MB; Wan video needs about 15000 MB and may be reduced or refused."
                    ).format(total=total),
                    _("Ask the installation administrator to switch to the LTX backend."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Graphics memory for video generation: {total} MB.").format(total=total),
                )
            )
    else:
        findings.append(
            Finding(STATUS_UNKNOWN, _("Graphics memory for video generation could not be determined right now."))
        )
    return findings


@_safe_check
def check_video_understanding(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    mode = str(_setting(ctx, "VIDEO_UNDERSTAND_MODE", "auto") or "auto").strip().lower()
    if mode not in ("auto", "wemm", "hybrid", "off"):
        mode = "auto"
    findings.append(Finding(STATUS_OK, _("Clip understanding mode: {mode}.").format(mode=mode)))
    wemm_url = str(_setting(ctx, "WEMM_VIDEO_URL", "") or "").strip()
    wemm_enabled = _as_bool(_setting(ctx, "WEMM_VIDEO_ENABLED", True), True)
    wemm_configured = bool(wemm_url) and wemm_enabled
    min_vram = max(0, _as_int(_setting(ctx, "VIDEO_WEMM_MIN_VRAM_MB", 24576), 24576))
    snapshot = _platform_snapshot(ctx)
    total_vram = snapshot["total_vram_mb"]
    ffmpeg = shutil.which("ffmpeg") is not None
    try:
        from app.video_mode import resolve_mode

        effective = resolve_mode(
            mode,
            wemm_configured=wemm_configured,
            total_vram_mb=total_vram,
            min_vram_mb=min_vram,
            ffmpeg=ffmpeg,
        )
    except Exception:
        effective = "text"
    if effective == "wemm":
        findings.append(Finding(STATUS_OK, _("Clips are understood with the WeMM-Video model.")))
    elif effective == "hybrid":
        findings.append(Finding(STATUS_OK, _("Clips are understood from still images and a speech transcript.")))
    elif mode == "off":
        findings.append(
            Finding(
                STATUS_WARN,
                _("Clip understanding is turned off; an attached clip is not analysed."),
                _("Ask the installation administrator to enable clip understanding."),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Clip understanding is not available on this installation."),
                _("Ask the installation administrator to check clip understanding."),
            )
        )
    if not wemm_enabled:
        findings.append(Finding(STATUS_OK, _("The WeMM-Video service is disabled on this installation.")))
    elif not wemm_url:
        findings.append(
            Finding(STATUS_OK, _("The WeMM-Video service is not configured; the hybrid path is used instead."))
        )
    else:
        findings.append(_service_probe(ctx, _("WeMM-Video service"), wemm_url))
    if min_vram > 0:
        if total_vram > 0:
            if total_vram >= min_vram:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("This graphics card ({total} MB) meets the {needed} MB threshold for WeMM-Video.").format(
                            total=total_vram, needed=min_vram
                        ),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _(
                            "This graphics card ({total} MB) is below the {needed} MB threshold for WeMM-Video; the hybrid path is preferred."
                        ).format(total=total_vram, needed=min_vram),
                    )
                )
        else:
            findings.append(
                Finding(STATUS_UNKNOWN, _("The graphics memory for WeMM-Video could not be determined right now."))
            )
    if effective == "hybrid":
        whisper_url = _whisper_url(ctx).replace("/asr", "").rstrip("/")
        if not whisper_url:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("The hybrid clip path needs speech recognition, which is not configured."),
                    _("Ask the installation administrator to check speech recognition."),
                )
            )
        else:
            findings.append(
                _service_probe(
                    ctx,
                    _("Speech recognition"),
                    whisper_url,
                    paths=("/health", ""),
                    sidecar="whisper",
                )
            )
    max_seconds = max(1, _as_int(_setting(ctx, "WEMM_VIDEO_MAX_SECONDS", 120), 120))
    findings.append(
        Finding(
            STATUS_OK,
            _("Clips up to {seconds} seconds can be understood.").format(seconds=max_seconds),
        )
    )
    return findings


@_safe_check
def check_music(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    url = str(_setting(ctx, "MUSIC_URL", "") or "").strip()
    if not url:
        findings.append(_service_probe(ctx, _("Music generation service"), ""))
    else:
        module = _module(ctx, "music")
        if module is None:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The music generation module is not loaded."),
                    _("Ask the installation administrator to check music generation."),
                )
            )
        else:
            findings.append(_service_probe(ctx, _("Music generation service"), url))
    default_s = max(1, _as_int(_setting(ctx, "MUSIC_DEFAULT_DURATION_S", 30), 30))
    max_s = max(default_s, _as_int(_setting(ctx, "MUSIC_MAX_DURATION_S", 600), 600))
    findings.append(
        Finding(
            STATUS_OK,
            _("Music duration: up to {max} seconds, default {default} seconds.").format(
                max=max_s, default=default_s
            ),
        )
    )
    audio_format = str(_setting(ctx, "MUSIC_FORMAT", "mp3") or "mp3").strip().lower() or "mp3"
    findings.append(Finding(STATUS_OK, _("Music file format: {format}.").format(format=audio_format)))
    timeout_s = max(1, _as_int(_setting(ctx, "MUSIC_TIMEOUT_S", 900), 900))
    findings.append(
        Finding(
            STATUS_OK,
            _("Music generation timeout: {seconds} seconds.").format(seconds=timeout_s),
        )
    )
    return findings


@_safe_check
def check_voice(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    whisper_url = _whisper_url(ctx).replace("/asr", "").rstrip("/")
    if not whisper_url:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Speech recognition is not configured."),
                _("Ask the installation administrator to configure speech recognition."),
            )
        )
    else:
        findings.append(
            _service_probe(
                ctx,
                _("Speech recognition"),
                whisper_url,
                paths=("/health", ""),
                sidecar="whisper",
            )
        )
    tts_url = str(_setting(ctx, "KOKORO_URL", "") or "").strip() or str(
        _setting(ctx, "PIPER_URL", "") or ""
    ).strip()
    if not tts_url:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Speech synthesis is not configured."),
                _("Ask the installation administrator to configure speech synthesis."),
            )
        )
    else:
        tts_base = tts_url.replace("/tts", "").rstrip("/")
        findings.append(_service_probe(ctx, _("Speech synthesis"), tts_base, paths=("/health", "")))
    iso_url = str(_setting(ctx, "VOICE_ISOLATION_URL", "") or "").strip()
    iso_enabled = _as_bool(_setting(ctx, "VOICE_ISOLATION_ENABLED", True), True)
    if not iso_url or not iso_enabled:
        findings.append(Finding(STATUS_OK, _("Voice isolation is not configured on this installation.")))
    else:
        findings.append(_service_probe(ctx, _("Voice isolation service"), iso_url))
    iso_minutes = max(1, _as_int(_setting(ctx, "VOICE_ISOLATION_MAX_MINUTES", 30), 30))
    iso_max_s = max(0, _as_int(_setting(ctx, "VOICE_ISOLATION_ACTION_MAX_SECONDS", 300), 300))
    findings.append(
        Finding(
            STATUS_OK,
            _(
                "Voice isolation accepts recordings up to {minutes} minutes (up to {seconds} seconds per request)."
            ).format(minutes=iso_minutes, seconds=iso_max_s),
        )
    )
    stems_url = str(_setting(ctx, "STEM_SEPARATION_URL", "") or "").strip()
    stems_enabled = _as_bool(_setting(ctx, "STEM_SEPARATION_ENABLED", True), True)
    if not stems_url or not stems_enabled:
        findings.append(Finding(STATUS_OK, _("Stem separation is not configured on this installation.")))
    else:
        findings.append(_service_probe(ctx, _("Stem separation service"), stems_url))
    stem_minutes = max(1, _as_int(_setting(ctx, "STEM_MAX_MINUTES", 15), 15))
    findings.append(
        Finding(
            STATUS_OK,
            _("Stem separation accepts tracks up to {minutes} minutes.").format(minutes=stem_minutes),
        )
    )
    size_mb = max(1, _as_int(_setting(ctx, "MAX_AUDIO_SIZE_MB", 15), 15))
    duration_s = max(0, _as_int(_setting(ctx, "MAX_AUDIO_DURATION_SECONDS", 1800), 1800))
    if duration_s > 0:
        findings.append(
            Finding(
                STATUS_OK,
                _("Audio uploads: up to {size} MB and {seconds} seconds.").format(
                    size=size_mb, seconds=duration_s
                ),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Audio uploads: up to {size} MB with no duration limit.").format(size=size_mb),
            )
        )
    return findings


@_safe_check
def check_voice_dialog(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    enabled = _as_bool(_setting(ctx, "VOICE_DIALOG_ENABLED", True), True)
    if not enabled:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The voice dialog is disabled on this installation."),
                _("Ask the installation administrator to enable the voice dialog."),
            )
        )
    else:
        findings.append(Finding(STATUS_OK, _("The voice dialog is enabled.")))
    max_seconds = max(1, _as_int(_setting(ctx, "VOICE_DIALOG_MAX_SECONDS", 30), 30))
    max_tokens = max(1, _as_int(_setting(ctx, "VOICE_DIALOG_MAX_TOKENS", 300), 300))
    findings.append(
        Finding(
            STATUS_OK,
            _("Voice dialog recording limit: {seconds} seconds per phrase; spoken reply limit: {tokens} tokens.").format(
                seconds=max_seconds, tokens=max_tokens
            ),
        )
    )
    return findings


@_safe_check
def check_code_interpreter(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    enabled = _as_bool(_setting(ctx, "CODE_INTERPRETER_ENABLED", False), False)
    url = str(_setting(ctx, "CODE_INTERPRETER_URL", "") or "").strip()
    if not enabled or not url:
        findings.append(
            Finding(
                STATUS_OK,
                _("The code interpreter is not enabled on this installation; the run_python tool is not offered."),
                _("The installation administrator can enable the code interpreter sidecar."),
            )
        )
    else:
        findings.append(
            _service_probe(ctx, _("Code interpreter service"), url, sidecar="code-interpreter")
        )
    daily = max(0, _as_int(_setting(ctx, "CODE_INTERPRETER_DAILY_RUNS", 100), 100))
    if daily > 0:
        findings.append(
            Finding(
                STATUS_OK,
                _("Code interpreter runs per account per day: {runs}.").format(runs=daily),
            )
        )
    else:
        findings.append(Finding(STATUS_OK, _("Code interpreter has no daily run limit.")))
    timeout_s = max(1, _as_int(_setting(ctx, "CODE_INTERPRETER_TIMEOUT_S", 60), 60))
    findings.append(
        Finding(STATUS_OK, _("One code interpreter run is limited to {seconds} seconds.").format(seconds=timeout_s))
    )
    return findings


@_safe_check
def check_docling(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    enabled = _as_bool(_setting(ctx, "DOCLING_ENABLED", False), False)
    url = str(_setting(ctx, "DOCLING_URL", "") or "").strip()
    if not enabled or not url:
        findings.append(
            Finding(
                STATUS_OK,
                _("Docling structured parsing is not enabled; the built-in PDF and DOCX extractor is used."),
                _("The installation administrator can enable the Docling sidecar for complex PDF and DOCX files."),
            )
        )
    else:
        findings.append(_service_probe(ctx, _("Docling service"), url, sidecar="docling"))
    max_mb = max(1, _as_int(_setting(ctx, "DOCLING_MAX_FILE_MB", 100), 100))
    timeout_s = max(1, _as_int(_setting(ctx, "DOCLING_TIMEOUT_S", 300), 300))
    findings.append(
        Finding(
            STATUS_OK,
            _("Docling accepts files up to {mb} MB; one conversion timeout is {seconds} seconds.").format(
                mb=max_mb, seconds=timeout_s
            ),
        )
    )
    return findings


@_safe_check
def check_camera(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    enabled = _as_bool(_setting(ctx, "CAMERA_ENABLED", False), False)
    if not enabled:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Camera access is disabled on this installation."),
                _("Ask the installation administrator to enable cameras."),
            )
        )
    else:
        module = _module(ctx, "cam")
        url = str(_setting(ctx, "CAMERA_API_URL", "") or "").strip()
        api_key = str(_setting(ctx, "CAMERA_API_KEY", "") or "")
        headers = {"X-API-Key": api_key} if api_key else None
        if module is None:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The camera module is not loaded."),
                    _("Ask the installation administrator to check cameras."),
                )
            )
        elif getattr(module, "available", False):
            # The module already passed its availability probe; the camera
            # /health endpoint reads every camera and can take just over the
            # 1 s diagnostic probe cap, so a raw probe here reported a healthy
            # camera service as unavailable.
            findings.append(
                Finding(
                    STATUS_OK,
                    _("{service} is reachable.").format(service=_("Camera service")),
                )
            )
        else:
            findings.append(
                _service_probe(
                    ctx,
                    _("Camera service"),
                    url,
                    paths=("/health", "/api/health"),
                    headers=headers,
                )
            )
    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(
            Finding(STATUS_UNKNOWN, _("Your camera room permissions could not be checked right now."))
        )
    else:
        try:
            from app.userdb import get_user_by_login

            user = get_user_by_login(ctx.login) or {}
            permissions = user.get("camera_permissions")
            if permissions is None:
                allowed: list[Any] = []
            elif isinstance(permissions, str):
                allowed = json.loads(permissions) if permissions.strip() else []
            else:
                allowed = list(permissions)
            if allowed:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("You have access to {count} camera rooms.").format(count=len(allowed)),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Your account has no camera rooms assigned."),
                        _("Ask the installation administrator to grant camera rooms to your account."),
                    )
                )
        except Exception:
            findings.append(
                Finding(STATUS_UNKNOWN, _("Your camera room permissions could not be checked right now."))
            )
    findings.append(
        Finding(
            STATUS_OK,
            _("Camera permissions are checked per account; camera MCP tools are not offered in chat."),
        )
    )
    return findings


@_safe_check
def check_tasks(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _as_bool(_setting(ctx, "TASKS_ENABLED", True), True):
        findings.append(Finding(STATUS_OK, _("Background tasks are enabled.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Background tasks are disabled on this installation."),
                _("Ask the installation administrator to enable background tasks."),
            )
        )
    steps = max(1, _as_int(_setting(ctx, "TASK_MAX_STEPS", 40), 40))
    attempts = max(1, _as_int(_setting(ctx, "TASK_STEP_MAX_ATTEMPTS", 3), 3))
    revisions = max(0, _as_int(_setting(ctx, "TASK_MAX_REVISIONS", 8), 8))
    findings.append(
        Finding(
            STATUS_OK,
            _(
                "Task limits: up to {steps} steps, {attempts} attempts per step and {revisions} plan revisions."
            ).format(steps=steps, attempts=attempts, revisions=revisions),
        )
    )
    quiet = max(0, _as_int(_setting(ctx, "TASK_QUIET_PERIOD_S", 15), 15))
    findings.append(
        Finding(
            STATUS_OK,
            _("Background tasks wait {seconds} seconds after chat activity before starting.").format(
                seconds=quiet
            ),
        )
    )
    depth = str(_setting(ctx, "DEPTH_LEVEL", "norm") or "norm").strip().lower()
    findings.append(Finding(STATUS_OK, _("Task depth level: {level}.").format(level=depth)))
    runtime = _runtime_snapshot(ctx)
    if runtime.get("gpu_busy") or runtime.get("gpu_lock"):
        findings.append(
            Finding(
                STATUS_WARN,
                _("The graphics card is busy with another task; background tasks are waiting."),
                _("Wait for the current task to finish."),
            )
        )
    elif runtime.get("gpu_busy") is False and runtime.get("gpu_lock") is False:
        findings.append(Finding(STATUS_OK, _("The graphics card is currently idle.")))
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("The graphics card state could not be checked right now.")))
    return findings


@_safe_check
def check_scheduler(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _as_bool(_setting(ctx, "SCHEDULER_ENABLED", True), True):
        findings.append(Finding(STATUS_OK, _("Reminders and scheduled actions are enabled.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Reminders and scheduled actions are disabled on this installation."),
                _("Ask the installation administrator to enable the scheduler."),
            )
        )
    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Your scheduled items could not be checked right now.")))
    else:
        try:
            from app.scheduler_store import list_items

            items = list_items(ctx.login)
            if items:
                findings.append(
                    Finding(STATUS_OK, _("You have {count} scheduled items.").format(count=len(items)))
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("You have no scheduled items yet."),
                        _("Create a reminder or a scheduled action in chat."),
                    )
                )
        except Exception:
            findings.append(Finding(STATUS_UNKNOWN, _("Your scheduled items could not be checked right now.")))
    webhook_ok = False
    if ctx.login is not None and _can_query_db(ctx):
        try:
            from app.user_webhooks import get_webhook

            webhook_ok = bool(get_webhook(ctx.login))
        except Exception:
            webhook_ok = False
    if webhook_ok:
        findings.append(Finding(STATUS_OK, _("Your account has a webhook destination for reminders.")))
    elif str(_setting(ctx, "SCHEDULER_WEBHOOK_URL", "") or "").strip():
        findings.append(Finding(STATUS_OK, _("A shared webhook destination is configured for reminders.")))
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("No webhook destination is configured; reminders appear in the chat."),
                _("Add a webhook address in your profile if you want reminders delivered outside FLAI."),
            )
        )
    redis = None
    queue = getattr(ctx.app, "request_queue", None) if ctx.app is not None else None
    if queue is not None:
        redis = getattr(queue, "redis", None)
    failed = 0
    if redis is not None:
        try:
            count_fn = getattr(redis, "llen", None)
            if callable(count_fn):
                failed = int(count_fn("scheduler:webhook:dead_letter") or 0)
        except Exception:
            redis = None
    if redis is None:
        findings.append(
            Finding(STATUS_UNKNOWN, _("Webhook delivery failures could not be checked right now."))
        )
    elif failed > 0:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Some webhook deliveries did not reach their destination."),
                _("Ask the installation administrator to check the webhook destination."),
            )
        )
    else:
        findings.append(Finding(STATUS_OK, _("No failed webhook deliveries are waiting.")))
    floor = max(1, _as_int(_setting(ctx, "SCHEDULER_ACTION_MIN_MINUTES", 5), 5))
    findings.append(
        Finding(
            STATUS_OK,
            _("Scheduled actions repeat no more often than every {minutes} minutes.").format(minutes=floor),
        )
    )
    return findings


@_safe_check
def check_chat_interface(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if any(_model_has_name(ctx, module) for module in ("universal", "multimodal", "reasoning")):
        findings.append(Finding(STATUS_OK, _("A chat model is configured.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("No chat model is configured right now."),
                _("Ask the installation administrator to select a chat model."),
            )
        )
    images = max(1, _as_int(_setting(ctx, "MAX_CHAT_IMAGES", 4), 4))
    audio = max(0, _as_int(_setting(ctx, "MAX_CHAT_AUDIO", 4), 4))
    findings.append(
        Finding(
            STATUS_OK,
            _("Chat attachments: up to {images} images and {audio} audio files per message.").format(
                images=images, audio=audio
            ),
        )
    )
    doc_mb = max(1, _as_int(_setting(ctx, "MAX_DOCUMENT_SIZE_MB", 50), 50))
    img_mb = max(1, _as_int(_setting(ctx, "MAX_IMAGE_SIZE_MB", 15), 15))
    aud_mb = max(1, _as_int(_setting(ctx, "MAX_AUDIO_SIZE_MB", 15), 15))
    findings.append(
        Finding(
            STATUS_OK,
            _("Attachment size limits: documents {doc} MB, images {image} MB, audio {audio} MB.").format(
                doc=doc_mb, image=img_mb, audio=aud_mb
            ),
        )
    )
    lang = str(ctx.lang or "en").strip().lower() or "en"
    findings.append(Finding(STATUS_OK, _("This check is rendered in language: {lang}.").format(lang=lang)))
    findings.append(Finding(STATUS_OK, _("The interface theme is stored in your browser.")))
    return findings


@_safe_check
def check_api(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if _as_bool(_setting(ctx, "API_ENABLED", True), True):
        findings.append(Finding(STATUS_OK, _("The public API is enabled.")))
        limit = str(_setting(ctx, "API_RATE_LIMIT", "120 per minute;5000 per hour") or "").strip()
        if limit:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("API request limit per key owner: {limit}.").format(limit=limit),
                )
            )
        waits = max(1, _as_int(_setting(ctx, "API_MAX_CONCURRENT_WAITS", 64), 64))
        findings.append(
            Finding(
                STATUS_OK,
                _("Up to {count} API requests can wait for an answer at the same time.").format(
                    count=waits
                ),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The public API is disabled on this installation."),
                _("Ask the installation administrator to enable the public API."),
            )
        )
    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Your API keys could not be checked right now.")))
    else:
        try:
            from app.api_tokens import list_api_tokens

            tokens = list_api_tokens(ctx.login)
            active = sum(1 for token in tokens if not token.get("revoked_at"))
            revoked = len(tokens) - active
            if active:
                findings.append(
                    Finding(STATUS_OK, _("You have {count} active API keys.").format(count=active))
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("You have no active API keys."),
                        _("Create an API key in the profile popup to use the public API."),
                    )
                )
            if revoked:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Revoked API keys kept in your account: {count}.").format(count=revoked),
                    )
                )
        except Exception:
            findings.append(Finding(STATUS_UNKNOWN, _("Your API keys could not be checked right now.")))
    return findings


@_safe_check
def check_skills(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    try:
        from app import skills

        discovered = skills.discover_all()
    except Exception:
        return [Finding(STATUS_UNKNOWN, _("Skills could not be checked right now."))]
    bundled = [
        skill
        for skill in discovered
        if getattr(skill, "source", "") == "bundled" and not getattr(skill, "shadowed", False)
    ]
    installed = [
        skill
        for skill in discovered
        if getattr(skill, "source", "") == "installed" and not getattr(skill, "shadowed", False)
    ]
    shadowed = [skill for skill in discovered if getattr(skill, "shadowed", False)]
    findings.append(
        Finding(
            STATUS_OK,
            _("Skills discovered: {bundled} bundled and {installed} installed.").format(
                bundled=len(bundled), installed=len(installed)
            ),
        )
    )
    if shadowed:
        findings.append(
            Finding(
                STATUS_WARN,
                _("{count} installed skills are shadowed by a bundled skill with the same name.").format(
                    count=len(shadowed)
                ),
                _("Ask the installation administrator to rename or remove the duplicate installed skill."),
            )
        )
    disabled: set[str] = set()
    if _can_query_db(ctx):
        try:
            from app.skilldb import disabled_names

            disabled = set(disabled_names())
        except Exception:
            disabled = set()
    if disabled:
        findings.append(
            Finding(
                STATUS_WARN,
                _("{count} skills are disabled by the administrator.").format(count=len(disabled)),
                _("Ask the installation administrator to enable the skills you need."),
            )
        )
    else:
        findings.append(Finding(STATUS_OK, _("No skills are disabled.")))
    if discovered:
        findings.append(Finding(STATUS_OK, _("The skill loader can add skill instructions to a chat turn.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("No skills were discovered on this installation."),
                _("Ask the installation administrator to check the skills folder."),
            )
        )
    return findings


@_safe_check
def check_mcp(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if not _as_bool(_setting(ctx, "MCP_ENABLED", False), False):
        findings.append(
            Finding(
                STATUS_OK,
                _("MCP servers are disabled on this installation."),
                _("Ask the installation administrator to enable MCP servers if you need external tools."),
            )
        )
        return findings
    raw = str(_setting(ctx, "MCP_SERVERS", "") or "")
    try:
        from app.mcp_registry import load_servers

        servers = load_servers(raw)
    except Exception:
        servers = []
    if not servers:
        if raw.strip():
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("The MCP server configuration could not be read."),
                    _("Ask the installation administrator to check the MCP server settings."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("No MCP servers are configured."),
                    _("Ask the installation administrator to configure MCP servers."),
                )
            )
        return findings
    names = ", ".join(server.name for server in servers)
    findings.append(
        Finding(
            STATUS_OK,
            _("Configured MCP servers: {count} ({names}).").format(count=len(servers), names=names),
        )
    )
    scoped = [server.name for server in servers if getattr(server, "user_scoped", False)]
    if scoped:
        findings.append(
            Finding(
                STATUS_OK,
                _("MCP servers not offered in chat because they depend on the user: {names}.").format(
                    names=", ".join(scoped)
                ),
            )
        )
    try:
        from app import mcp_registry

        cache = getattr(mcp_registry, "_cache", {}) or {}
        if cache.get("valid") and cache.get("raw") == raw:
            available = len(cache.get("definitions") or [])
            if available:
                findings.append(
                    Finding(STATUS_OK, _("MCP tools currently available: {count}.").format(count=available))
                )
            elif any(not getattr(server, "user_scoped", False) for server in servers):
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Configured MCP servers did not advertise any tools."),
                        _("Ask the installation administrator to check the MCP servers."),
                    )
                )
            else:
                findings.append(Finding(STATUS_OK, _("No MCP tools are offered to chat.")))
        else:
            findings.append(Finding(STATUS_UNKNOWN, _("MCP server reachability has not been checked yet.")))
    except Exception:
        findings.append(
            Finding(STATUS_UNKNOWN, _("MCP server reachability could not be checked right now."))
        )
    return findings


@_safe_check
def check_models(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    backend = str(_setting(ctx, "LLAMACP_BACKEND", "llama-swap") or "llama-swap").strip().lower()
    findings.append(Finding(STATUS_OK, _("Model backend: {backend}.").format(backend=backend)))
    universal_cfg = _model_config(ctx, "universal") or {}
    universal_name = str(universal_cfg.get("model_name") or "").strip()
    multimodal_cfg = _model_config(ctx, "multimodal") or {}
    multimodal_name = str(multimodal_cfg.get("model_name") or "").strip()
    reasoning_cfg = _model_config(ctx, "reasoning") or {}
    reasoning_name = str(reasoning_cfg.get("model_name") or "").strip()
    configured: list[tuple[str, str]] = []
    if universal_name:
        findings.append(
            Finding(
                STATUS_OK,
                _("Single-model mode is active: one model serves chat, vision and reasoning."),
            )
        )
        configured.append(("universal", universal_name))
    elif multimodal_name or reasoning_name:
        findings.append(
            Finding(STATUS_OK, _("Two-model mode is active: separate chat and reasoning models."))
        )
        if multimodal_name:
            configured.append(("multimodal", multimodal_name))
        if reasoning_name:
            configured.append(("reasoning", reasoning_name))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("The model configuration could not be read right now."),
                _("Ask the installation administrator to check the model selection."),
            )
        )
    for role, name in configured:
        try:
            from app.universal_mode import model_path_for

            path = model_path_for(name) or name
        except Exception:
            path = name
        if not path or not os.path.exists(path):
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The model file for the {role} role is missing.").format(role=role),
                    _("Ask the installation administrator to restore the model file."),
                )
            )
            continue
        if role in ("multimodal", "universal"):
            checked_projector = False
            projector: str | None = None
            try:
                from app.universal_mode import mmproj_for

                projector = mmproj_for(name)
                checked_projector = True
            except Exception:
                pass
            if checked_projector and not projector:
                findings.append(
                    Finding(
                        STATUS_FAIL,
                        _("The vision projector for the {role} model is missing.").format(role=role),
                        _("Ask the installation administrator to restore the vision projector."),
                    )
                )
                continue
        findings.append(
            Finding(
                STATUS_OK,
                _("The model file for the {role} role is present.").format(role=role),
            )
        )
    swap_url = str(_setting(ctx, "LLAMA_SWAP_URL", "http://flai-llamaswap:8080") or "").strip()
    if backend == "llama-swap":
        findings.append(_service_probe(ctx, _("Model server"), swap_url))
    else:
        direct_url = str(_setting(ctx, "LLAMACPP_URL", "") or "").strip()
        findings.append(_service_probe(ctx, _("Model server"), direct_url, paths=("/v1/models",)))
    snapshot = _platform_snapshot(ctx)
    if snapshot["known"] and snapshot["total_vram_mb"] and (universal_name or multimodal_name or reasoning_name):
        role = "universal" if universal_name else ("reasoning" if reasoning_name else "multimodal")
        needed = None
        if _has_real_app(ctx) and _has_time(ctx):
            try:
                from app.resource_manager import get_resource_manager

                needed = int(get_resource_manager().get_vram_needed_mb(role) or 0)
            except Exception:
                needed = None
        if needed:
            if needed > snapshot["total_vram_mb"]:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _(
                            "The selected model needs about {needed} MB, more than the {total} MB on the card; it may run partly on the CPU."
                        ).format(needed=needed, total=snapshot["total_vram_mb"]),
                        _("Ask the installation administrator to lower the context window or choose a smaller model."),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("The selected model fits the card: about {needed} MB of {total} MB.").format(
                            needed=needed, total=snapshot["total_vram_mb"]
                        ),
                    )
                )
        else:
            findings.append(
                Finding(STATUS_UNKNOWN, _("The graphics memory fit of the model could not be calculated right now."))
            )
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("Graphics memory fit could not be checked right now.")))
    return findings


@_safe_check
def check_model_hub(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    if not _has_time(ctx):
        findings.append(_skipped_finding())
    elif _probe_internet(ctx):
        findings.append(Finding(STATUS_OK, _("The model catalog service is reachable from the server.")))
    else:
        findings.append(
            Finding(
                STATUS_FAIL,
                _("The model catalog service is not reachable from the server."),
                _("Ask the installation administrator to check the internet connection of the server."),
            )
        )
    models_dir = str(_setting(ctx, "MODELS_DIR", "") or os.getenv("MODELS_DIR", "/models") or "/models").strip()
    margin_gb = max(0, _as_int(_setting(ctx, "MODEL_HUB_FREE_MARGIN_GB", 4), 4))
    try:
        free_gb = int(shutil.disk_usage(models_dir).free / (1024**3))
        if free_gb <= margin_gb:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("Free disk space for models is {free} GB, below the {margin} GB safety margin.").format(
                        free=free_gb, margin=margin_gb
                    ),
                    _("Ask the installation administrator to free disk space before downloading a model."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Free disk space for models: {free} GB (safety margin {margin} GB).").format(
                        free=free_gb, margin=margin_gb
                    ),
                )
            )
    except Exception:
        findings.append(
            Finding(STATUS_WARN, _("The model storage disk could not be checked right now."))
        )
    max_gb = max(1, _as_int(_setting(ctx, "MODEL_HUB_MAX_FILE_GB", 40), 40))
    findings.append(
        Finding(
            STATUS_OK,
            _("Maximum model file size for download: {gb} GB.").format(gb=max_gb),
        )
    )
    return findings


@_safe_check
def check_settings_monitoring(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    try:
        from app.config import APP_VERSION

        findings.append(
            Finding(STATUS_OK, _("Application version: {version}.").format(version=APP_VERSION))
        )
    except Exception:
        pass
    if not _can_query_db(ctx):
        findings.append(Finding(STATUS_UNKNOWN, _("Settings storage could not be checked right now.")))
    else:
        try:
            from app.settings_store import load_overrides

            overrides = load_overrides()
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Settings storage is readable; {count} saved overrides are active.").format(
                        count=len(overrides)
                    ),
                )
            )
        except Exception:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("Settings storage is not readable."),
                    _("Ask the installation administrator to check the settings storage."),
                )
            )
    queue = getattr(ctx.app, "request_queue", None) if ctx.app is not None else None
    redis = getattr(queue, "redis", None) if queue is not None else None
    if redis is None:
        findings.append(Finding(STATUS_UNKNOWN, _("The service queue could not be checked right now.")))
    else:
        try:
            redis.ping()
            findings.append(Finding(STATUS_OK, _("The service queue is reachable.")))
        except Exception:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("The service queue is not reachable."),
                    _("Ask the installation administrator to check the service queue."),
                )
            )
    if _can_query_db(ctx):
        try:
            from app.database import get_db

            with get_db() as conn:
                conn.cursor().execute("SELECT 1")
            findings.append(Finding(STATUS_OK, _("Database is reachable.")))
        except Exception:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("Database is not reachable."),
                    _("Ask the installation administrator to check the database."),
                )
            )
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("Database health could not be checked right now.")))
    modules = getattr(ctx.app, "modules", None)
    loaded: list[str] = []
    if isinstance(modules, dict):
        for name in ("search", "crawler", "rag", "audio", "tts", "image", "video", "cam", "music", "slm"):
            if modules.get(name) is not None:
                loaded.append(name)
    if loaded:
        findings.append(
            Finding(
                STATUS_OK,
                _("Monitoring sees {count} loaded modules: {names}.").format(
                    count=len(loaded), names=", ".join(loaded)
                ),
            )
        )
    else:
        findings.append(
            Finding(STATUS_WARN, _("No optional modules are loaded for health monitoring."))
        )
    return findings


@_safe_check
def check_users_limits(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(_quota_findings(ctx))
    findings.extend(_upload_quota_findings(ctx))
    budget_min = max(0, _as_int(_setting(ctx, "GPU_BUDGET_MINUTES_PER_DAY", 0), 0))
    if budget_min <= 0:
        findings.append(Finding(STATUS_OK, _("There is no daily limit on graphics-card time.")))
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Daily graphics-card time limit per account: {minutes} minutes.").format(
                    minutes=budget_min
                ),
            )
        )
        queue = getattr(ctx.app, "request_queue", None) if ctx.app is not None else None
        redis = getattr(queue, "redis", None) if queue is not None else None
        if redis is not None and ctx.login is not None:
            try:
                from datetime import date

                from app import gpu_budget

                used_seconds = gpu_budget.used_seconds(redis, ctx.login, date.today().isoformat())
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Graphics-card time used today: {minutes} minutes.").format(
                            minutes=used_seconds // 60
                        ),
                    )
                )
            except Exception:
                pass
    if ctx.login is None:
        findings.append(_no_login_finding())
    elif not _can_query_db(ctx):
        findings.append(
            Finding(STATUS_UNKNOWN, _("Your account permissions could not be checked right now."))
        )
    else:
        try:
            from app.userdb import get_user_by_login

            user = get_user_by_login(ctx.login) or {}
            service_class = _as_int(user.get("service_class"), 2)
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Your request priority class: {value}.").format(value=service_class),
                )
            )
            if user.get("net_tools_enabled"):
                findings.append(
                    Finding(STATUS_OK, _("Your account can use network diagnostics."))
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Your account does not have network diagnostics access."),
                        _("Ask the installation administrator if you need it."),
                    )
                )
            permissions = user.get("camera_permissions")
            if isinstance(permissions, str):
                try:
                    count = len(json.loads(permissions) if permissions.strip() else [])
                except Exception:
                    count = 0
            elif isinstance(permissions, (list, tuple)):
                count = len(permissions)
            else:
                count = 0
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Camera rooms assigned to your account: {count}.").format(count=count),
                )
            )
        except Exception:
            findings.append(
                Finding(STATUS_UNKNOWN, _("Your account permissions could not be checked right now."))
            )
    return findings


@_safe_check
def check_branding_backups(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    branding_dir = str(_setting(ctx, "BRANDING_FOLDER", "") or "").strip()
    if _writable_dir(branding_dir):
        findings.append(Finding(STATUS_OK, _("Branding storage is available.")))
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Branding storage is not available."),
                _("Ask the installation administrator to check the branding storage."),
            )
        )
    if _can_query_db(ctx):
        try:
            from app.db import get_branding_settings

            get_branding_settings()
            findings.append(Finding(STATUS_OK, _("Branding settings are readable.")))
        except Exception:
            findings.append(
                Finding(
                    STATUS_FAIL,
                    _("Branding settings are not readable."),
                    _("Ask the installation administrator to check the branding settings."),
                )
            )
    else:
        findings.append(
            Finding(STATUS_UNKNOWN, _("Branding settings could not be checked right now."))
        )
    backup_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data",
        "db_backups",
    )
    if _writable_dir(backup_dir):
        try:
            count = len([name for name in os.listdir(backup_dir) if name.endswith(".tar.gz")])
        except OSError:
            count = 0
        findings.append(
            Finding(
                STATUS_OK,
                _("Backup storage is available; {count} backup archives are kept.").format(count=count),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_WARN,
                _("Backup storage is not available yet."),
                _("Ask the installation administrator to check backup storage."),
            )
        )
    return findings


@_safe_check
def check_installation(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    try:
        from app.config import APP_VERSION

        findings.append(
            Finding(STATUS_OK, _("Installation version: {version}.").format(version=APP_VERSION))
        )
    except Exception:
        pass
    snapshot = _platform_snapshot(ctx)
    if snapshot["known"]:
        platform = snapshot["platform"]
        accelerator = snapshot["accelerator"]
        if platform == "cpu" or not accelerator or accelerator == "none":
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Hardware platform: CPU-only mode (no graphics accelerator detected)."),
                )
            )
            findings.append(
                Finding(
                    STATUS_OK,
                    _("CPU-only installation: video uses smaller formats and Wan video generation is refused by default."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Hardware platform: {platform} with {accelerator} acceleration.").format(
                        platform=platform, accelerator=accelerator
                    ),
                )
            )
            if platform in ("amd", "intel"):
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("AMD and Intel graphics support is experimental on this installation."),
                        _("Ask the installation administrator to check the platform notes."),
                    )
                )
            if snapshot["total_vram_mb"]:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Detected graphics memory: {mb} MB.").format(mb=snapshot["total_vram_mb"]),
                    )
                )
    else:
        findings.append(
            Finding(STATUS_UNKNOWN, _("The hardware platform could not be detected right now."))
        )
    total_ram, free_ram = _ram_snapshot()
    if total_ram:
        findings.append(
            Finding(
                STATUS_OK,
                _("System memory: {free} MB free of {total} MB.").format(free=free_ram, total=total_ram),
            )
        )
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("System memory could not be read right now.")))
    findings.append(
        Finding(
            STATUS_OK,
            _("The model tier is chosen automatically from the graphics memory and system memory."),
        )
    )
    return findings


@_safe_check
def check_performance(ctx: CheckContext) -> list[Finding]:
    findings: list[Finding] = []
    snapshot = _platform_snapshot(ctx)
    cpu_only = snapshot["known"] and (
        snapshot["platform"] == "cpu" or snapshot["accelerator"] in ("", "none")
    )
    if not snapshot["known"]:
        findings.append(
            Finding(STATUS_UNKNOWN, _("The hardware platform could not be read for the performance check."))
        )
    elif cpu_only:
        findings.append(
            Finding(
                STATUS_WARN,
                _("This installation runs on the CPU only, so answers are much slower than on a graphics card."),
                _(
                    "Start a new chat to shorten the history, or wait for the answer; the installation administrator can add a compatible graphics card."
                ),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_OK,
                _("Answers are generated on the graphics card ({platform}, {accelerator}).").format(
                    platform=snapshot["platform"], accelerator=snapshot["accelerator"] or "gpu"
                ),
            )
        )
    total_vram = snapshot["total_vram_mb"]
    free_vram = snapshot["available_vram_mb"]
    running = _llama_swap_running(ctx)
    model_active = bool(running)
    if not model_active and running is None and _has_real_app(ctx) and _has_time(ctx):
        try:
            from app.resource_manager import get_resource_manager

            model_active = bool(get_resource_manager().is_gpu_busy())
        except Exception:
            model_active = False
    if snapshot["known"] and not cpu_only and total_vram:
        if free_vram and free_vram < 1024 and not model_active:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("Graphics memory is almost full: {free} MB free of {total} MB.").format(
                        free=free_vram, total=total_vram
                    ),
                    _("Wait a moment and try again; the model may need to reload."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Graphics memory: {free} MB free of {total} MB.").format(
                        free=free_vram, total=total_vram
                    ),
                )
            )
    elif snapshot["known"] and not cpu_only:
        findings.append(Finding(STATUS_UNKNOWN, _("Graphics memory could not be read right now.")))
    total_ram, free_ram = _ram_snapshot()
    if total_ram:
        if free_ram and free_ram < 1024:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("System memory is almost full: {free} MB free of {total} MB.").format(
                        free=free_ram, total=total_ram
                    ),
                    _("Wait for other programs on the server to finish; the installation administrator can free memory."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("System memory: {free} MB free of {total} MB.").format(
                        free=free_ram, total=total_ram
                    ),
                )
            )
    runtime = _runtime_snapshot(ctx)
    if runtime.get("gpu_busy") or runtime.get("gpu_lock"):
        findings.append(
            Finding(
                STATUS_WARN,
                _("The graphics card is busy with another task right now."),
                _("Wait for the current task to finish and try again."),
            )
        )
    elif runtime.get("gpu_busy") is False and runtime.get("gpu_lock") is False:
        findings.append(Finding(STATUS_OK, _("The graphics card is not busy with another task.")))
    if runtime.get("queue_total") is not None:
        queued = int(runtime["queue_total"])
        if queued > 0:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("There are {count} requests ahead of yours in the queue.").format(count=queued),
                    _("Wait for the queue to clear; one graphics card handles one task at a time."),
                )
            )
        else:
            findings.append(Finding(STATUS_OK, _("No requests are waiting in the queue.")))
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("The request queue could not be checked right now.")))
    universal_cfg = _model_config(ctx, "universal") or {}
    universal_name = str(universal_cfg.get("model_name") or "").strip()
    multimodal_cfg = _model_config(ctx, "multimodal") or {}
    multimodal_name = str(multimodal_cfg.get("model_name") or "").strip()
    reasoning_cfg = _model_config(ctx, "reasoning") or {}
    reasoning_name = str(reasoning_cfg.get("model_name") or "").strip()
    if universal_name:
        role = "universal"
        selected_cfg = universal_cfg
        model_label = universal_name
        findings.append(
            Finding(
                STATUS_OK,
                _(
                    "Single-model mode is active: one model serves chat, vision and reasoning, so switching roles does not reload weights."
                ),
            )
        )
    elif multimodal_name or reasoning_name:
        role = "reasoning" if reasoning_name else "multimodal"
        selected_cfg = reasoning_cfg if reasoning_name else multimodal_cfg
        model_label = reasoning_name if reasoning_name else multimodal_name
        findings.append(
            Finding(
                STATUS_OK,
                _(
                    "Two-model mode is active: switching between chat and reasoning reloads models and takes extra time."
                ),
            )
        )
        if multimodal_name:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Chat/vision model: {model}.").format(model=_safe_model_name(multimodal_name)),
                )
            )
        if reasoning_name:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Reasoning model: {model}.").format(model=_safe_model_name(reasoning_name)),
                )
            )
    else:
        role = "reasoning"
        selected_cfg = {}
        model_label = ""
        findings.append(
            Finding(
                STATUS_WARN,
                _("The active model configuration could not be read right now."),
                _("Start a new chat or wait for the answer; the installation administrator can check the selected model."),
            )
        )
    role_label = _role_label(role)
    if model_label:
        findings.append(
            Finding(
                STATUS_OK,
                _("Selected model for the {role} role: {model}.").format(
                    role=role_label, model=_safe_model_name(model_label)
                ),
            )
        )
    ctx_size = _as_int(selected_cfg.get("context_length"), 0)
    if ctx_size > 0:
        if ctx_size < 8192:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _(
                        "The context window of the {role} model is small ({tokens} tokens), so long conversations fill it quickly."
                    ).format(role=role_label, tokens=ctx_size),
                    _("Start a new chat when answers slow down or earlier messages are cut off."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("The context window of the {role} model is {tokens} tokens.").format(
                        role=role_label, tokens=ctx_size
                    ),
                )
            )
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("The context window could not be read right now.")))
    offload = _offload_state(ctx, role, selected_cfg)
    ngl = offload["ngl"]
    ncm = offload["ncm"]
    if ngl is None and ncm is None:
        findings.append(Finding(STATUS_UNKNOWN, _("Model offload settings could not be read right now.")))
    else:
        if ngl == 0:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _("Model offload ({role}): 0 GPU layers, so the model runs only on the CPU.").format(
                        role=role_label
                    ),
                    _(
                        "Start a new chat to shorten the prompt, or wait for the slower answer; the installation administrator can reduce the context window or add a graphics card."
                    ),
                )
            )
        elif ngl is not None and ngl > 0:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _(
                        "Model offload ({role}): {layers} layers are on the graphics card and the rest run in system memory."
                    ).format(role=role_label, layers=ngl),
                    _(
                        "Start a new chat to shorten the prompt, or wait for the answer; the installation administrator can tune the context window or model."
                    ),
                )
            )
        elif ngl == -1:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Model offload ({role}): all layers are placed on the graphics card.").format(
                        role=role_label
                    ),
                )
            )
        if ncm and ncm > 0:
            if ngl == -1:
                # All transformer layers on the card with expert layers in
                # system memory is the expected placement for a MoE model that
                # would not otherwise fit (Qwen4 on 16 GB); it is not a fault.
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Model offload ({role}): {layers} expert layers run in system memory.").format(
                            role=role_label, layers=ncm
                        ),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Model offload ({role}): {layers} expert layers run in system memory.").format(
                            role=role_label, layers=ncm
                        ),
                        _(
                            "Start a new chat to shorten the prompt, or wait for the answer; the installation administrator can tune the model offload."
                        ),
                    )
                )
    is_qwen4 = False
    if model_label:
        if "qwen4" in model_label.lower():
            is_qwen4 = True
        elif _has_real_app(ctx) and _has_time(ctx):
            try:
                from app.vram_estimate import is_qwen4_model

                is_qwen4 = bool(is_qwen4_model(model_label))
            except Exception:
                is_qwen4 = False
    if is_qwen4:
        findings.append(
            Finding(
                STATUS_OK,
                _(
                    "This model ({role}) keeps its n-gram table in system memory using a tensor offload rule, while the transformer stays on the graphics card."
                ).format(role=role_label),
            )
        )
    placement = _placement_snapshot(ctx, role)
    measured = placement["measured"]
    expected = placement["expected"]
    if measured and expected:
        if measured < expected * 0.6:
            findings.append(
                Finding(
                    STATUS_WARN,
                    _(
                        "Model placement ({role}): {measured} MB of graphics memory is used while about {expected} MB is expected; part of the weights stayed in system memory."
                    ).format(role=role_label, measured=measured, expected=expected),
                    _(
                        "Start a new chat or wait; the installation administrator can reload the model to restore a faster placement."
                    ),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _(
                        "Model placement ({role}) looks healthy: {measured} MB used of about {expected} MB expected."
                    ).format(role=role_label, measured=measured, expected=expected),
                )
            )
    elif ngl is not None and ngl > 0:
        findings.append(
            Finding(
                STATUS_WARN,
                _(
                    "Model placement ({role}): part of the model is kept in system memory instead of the graphics card."
                ).format(role=role_label),
                _(
                    "Start a new chat to shorten the prompt, or wait for the answer; the installation administrator can tune the model placement."
                ),
            )
        )
    elif ngl == -1:
        findings.append(
            Finding(
                STATUS_OK,
                _("Model placement ({role}): the model fits on the graphics card.").format(
                    role=role_label
                ),
            )
        )
    else:
        findings.append(Finding(STATUS_UNKNOWN, _("Model placement could not be measured right now.")))
    if running is None:
        findings.append(Finding(STATUS_UNKNOWN, _("The model server state could not be read right now.")))
    else:
        ready = [entry for entry in running if entry.get("state") == "ready"]
        loading = [entry for entry in running if entry.get("state") not in ("ready", "")]
        if loading:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("A model is loading right now; the first answer may take longer."),
                )
            )
        if ready:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("{count} model entries are loaded and ready in the model server.").format(
                        count=len(ready)
                    ),
                )
            )
        elif not loading:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("No model is currently loaded; the next answer will load one first."),
                )
            )
    if ctx_size > 0:
        try:
            from app.utils import reasoning_budget_tokens

            budget = int(reasoning_budget_tokens(ctx_size))
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Reasoning budget: up to {tokens} thinking tokens per answer.").format(tokens=budget),
                )
            )
        except Exception:
            pass
    last = _last_answer_snapshot(ctx)
    if last:
        if last.get("response_time") is not None:
            seconds = float(last["response_time"])
            if seconds >= 60:
                findings.append(
                    Finding(
                        STATUS_WARN,
                        _("Your last answer took {seconds} seconds.").format(
                            seconds=int(round(seconds))
                        ),
                        _(
                            "Start a new chat when the history is long, or wait for the model to load; the installation administrator can check the model tier."
                        ),
                    )
                )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Your last answer took {seconds} seconds.").format(
                            seconds=int(round(seconds))
                        ),
                    )
                )
        prompt_tokens = int(last.get("prompt_tokens") or 0)
        completion_tokens = int(last.get("completion_tokens") or 0)
        if prompt_tokens or completion_tokens:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Your last answer used {prompt} input and {completion} output tokens.").format(
                        prompt=prompt_tokens, completion=completion_tokens
                    ),
                )
            )
        if last.get("messages"):
            findings.append(
                Finding(
                    STATUS_OK,
                    _("Your current chat has {count} messages.").format(count=int(last["messages"])),
                )
            )
        context_tokens = int(last.get("context_tokens") or 0)
        if context_tokens > 0:
            if ctx_size > 0:
                if context_tokens >= int(ctx_size * 0.8):
                    findings.append(
                        Finding(
                            STATUS_WARN,
                            _("Your current session context uses {used} of {total} tokens.").format(
                                used=context_tokens, total=ctx_size
                            ),
                            _(
                                "Start a new chat to free context if answers slow down or earlier messages are cut off."
                            ),
                        )
                    )
                else:
                    findings.append(
                        Finding(
                            STATUS_OK,
                            _("Your current session context uses {used} of {total} tokens.").format(
                                used=context_tokens, total=ctx_size
                            ),
                        )
                    )
            else:
                findings.append(
                    Finding(
                        STATUS_OK,
                        _("Your current session context size is {tokens} tokens.").format(
                            tokens=context_tokens
                        ),
                    )
                )
    if snapshot["known"] and cpu_only:
        findings.append(
            Finding(
                STATUS_OK,
                _(
                    "On a CPU-only host a typical chat answer takes about a minute and a reasoning answer about 20 seconds."
                ),
            )
        )
    elif snapshot["known"] and total_vram:
        if total_vram >= 24000:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("On a 24 GB or larger card, generation rates around 100 tokens per second or more are expected."),
                )
            )
        elif total_vram >= 16000:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("On a 16 GB card, generation rates around 70 to 120 tokens per second are expected."),
                )
            )
        elif total_vram >= 12000:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("On a 12 GB card, generation rates around 45 to 90 tokens per second are expected."),
                )
            )
        elif total_vram >= 8000:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("On an 8 GB card, generation rates around 15 to 60 tokens per second are expected."),
                )
            )
        else:
            findings.append(
                Finding(
                    STATUS_OK,
                    _("On a small graphics card, partial CPU offload and lower throughput are expected."),
                )
            )
    elif snapshot["known"] and not cpu_only:
        findings.append(
            Finding(
                STATUS_OK,
                _(
                    "Throughput depends on the graphics card class; typical desktop cards range from about 15 to 120 tokens per second."
                ),
            )
        )
    else:
        findings.append(
            Finding(
                STATUS_UNKNOWN,
                _("Expected throughput for this hardware could not be determined right now."),
            )
        )
    return findings


CHECKS: dict[str, CheckFn] = {
    "web_search": check_web_search,
    "page_reading": check_page_reading,
    "net_tools": check_net_tools,
    "documents_upload": check_documents_upload,
    "document_search": check_document_search,
    "document_ocr": check_document_ocr,
    "document_management": check_document_management,
    "file_writing": check_file_writing,
    "deep_analysis": check_deep_analysis,
    "knowledge_graph": check_knowledge_graph,
    "memory": check_memory,
    "images": check_images,
    "svg_trace": check_svg_trace,
    "video": check_video,
    "video_understanding": check_video_understanding,
    "music": check_music,
    "voice": check_voice,
    "camera": check_camera,
    "tasks": check_tasks,
    "scheduler": check_scheduler,
    "chat_interface": check_chat_interface,
    "api": check_api,
    "skills": check_skills,
    "mcp": check_mcp,
    "models": check_models,
    "model_hub": check_model_hub,
    "settings_monitoring": check_settings_monitoring,
    "users_limits": check_users_limits,
    "branding_backups": check_branding_backups,
    "installation": check_installation,
    "performance": check_performance,
    "voice_dialog": check_voice_dialog,
    "code_interpreter": check_code_interpreter,
    "docling": check_docling,
}


# ── Framework ────────────────────────────────────────────────────────────────


def _aggregate_status(findings: tuple[Finding, ...]) -> str:
    if not findings:
        return STATUS_UNKNOWN
    statuses = {finding.status for finding in findings}
    if STATUS_FAIL in statuses:
        return STATUS_FAIL
    if STATUS_WARN in statuses:
        return STATUS_WARN
    if STATUS_OK in statuses:
        return STATUS_OK
    return STATUS_UNKNOWN


def _cached_findings(
    topic_id: str,
    login: str | None,
    lang: str,
    app: Any,
    exclude_task_id: str | None = None,
) -> tuple[Finding, ...]:
    key = (topic_id, login or "", exclude_task_id or "")
    normalized_lang = str(lang or "en").strip() or "en"
    now = time.monotonic()
    entry = _CACHE.get(key)
    if entry is not None:
        cached_at, cached_lang, findings = entry
        if cached_lang == normalized_lang and (now - cached_at) < CACHE_TTL_S:
            return findings
    fn = CHECKS.get(topic_id)
    if fn is None:
        return ()
    ctx = CheckContext(
        app=app,
        login=login,
        lang=normalized_lang,
        deadline=_deadline_var.get(),
        exclude_task_id=exclude_task_id,
    )
    incomplete = False
    incomplete_token = _incomplete_var.set(False)
    try:
        raw = fn(ctx) or []
        findings = tuple(item for item in raw if isinstance(item, Finding))
        incomplete = bool(_incomplete_var.get())
    except Exception:
        return ()
    finally:
        _incomplete_var.reset(incomplete_token)
    if not (_deadline_var.get() is not None and incomplete):
        _CACHE[key] = (now, normalized_lang, findings)
    return findings


def clear_cache() -> None:
    _CACHE.clear()


def run_check(
    topic_id: str,
    *,
    login: str | None = None,
    lang: str = "en",
    app: Any = None,
    exclude_task_id: str | None = None,
) -> HelpResult:
    topic = get_topic(topic_id)
    if topic is None:
        try:
            with _locale_scope(lang, app):
                title = str(_("Unknown help topic"))
        except Exception:
            title = "Unknown help topic"
        return HelpResult(
            topic=str(topic_id or ""),
            title=title,
            status=STATUS_UNKNOWN,
            findings=(),
            reference="",
        )
    try:
        with _locale_scope(lang, app):
            title = str(_(topic.title))
            findings = _cached_findings(topic.id, login, lang, app, exclude_task_id=exclude_task_id)
            return HelpResult(
                topic=topic.id,
                title=title,
                status=_aggregate_status(findings),
                findings=findings,
                reference=load_reference(topic.id, lang),
            )
    except Exception:
        return HelpResult(
            topic=topic.id,
            title=topic.title,
            status=STATUS_UNKNOWN,
            findings=(),
            reference="",
        )


def _ordered_check_ids() -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for topic in HELP_TOPICS:
        if topic.id in CHECKS and topic.id not in seen:
            ordered.append(topic.id)
            seen.add(topic.id)
    for topic_id in CHECKS:
        if topic_id not in seen:
            ordered.append(topic_id)
            seen.add(topic_id)
    return ordered


def _self_check_summary(
    login: str | None,
    lang: str,
    app: Any,
    *,
    deadline: float | None = None,
    progress: dict[str, Any] | None = None,
    exclude_task_id: str | None = None,
) -> _SelfCheckSummary:
    with _locale_scope(lang, app):
        if deadline is None:
            deadline = time.monotonic() + SELF_CHECK_BUDGET_S
        token = _deadline_var.set(deadline)
        failed: list[Finding] = []
        warned: list[Finding] = []
        ok_titles: list[str] = []
        skipped = 0
        if progress is not None:
            progress["failed"] = failed
            progress["warned"] = warned
            progress["ok_titles"] = ok_titles
        try:
            check_ids = _ordered_check_ids()
            if progress is not None:
                progress["total"] = len(check_ids)
                progress["done"] = 0
            for index, topic_id in enumerate(check_ids):
                if time.monotonic() > deadline:
                    skipped = len(check_ids) - index
                    break
                result = run_check(
                    topic_id,
                    login=login,
                    lang=lang,
                    app=app,
                    exclude_task_id=exclude_task_id,
                )
                if result.status == STATUS_OK:
                    ok_titles.append(result.title)
                for finding in result.findings:
                    if finding.status == STATUS_FAIL:
                        failed.append(finding)
                    elif finding.status == STATUS_WARN:
                        warned.append(finding)
                if progress is not None:
                    progress["done"] = index + 1
        finally:
            _deadline_var.reset(token)
        problems = failed + warned
        if skipped:
            problems.append(
                Finding(
                    STATUS_WARN,
                    _("The report is partial: the time budget ran out before every check finished."),
                )
            )
        return _SelfCheckSummary(
            problems=tuple(problems),
            ok_titles=tuple(ok_titles),
            skipped=skipped,
        )


def _partial_self_check_summary(
    progress: dict[str, Any], lang: str, app: Any
) -> _SelfCheckSummary:
    done = _as_int(progress.get("done", 0), 0)
    total = _as_int(progress.get("total", 0), 0)
    skipped = max(1, total - done) if total else 1
    failed = list(progress.get("failed") or ())
    warned = list(progress.get("warned") or ())
    ok_titles = tuple(str(title) for title in (progress.get("ok_titles") or ()))
    with _locale_scope(lang, app):
        problems = failed + warned + [
            Finding(
                STATUS_WARN,
                _("The report is partial: the time budget ran out before every check finished."),
            )
        ]
    return _SelfCheckSummary(problems=tuple(problems), ok_titles=ok_titles, skipped=skipped)


def _bounded_self_check_summary(
    login: str | None,
    lang: str,
    app: Any,
    exclude_task_id: str | None = None,
) -> _SelfCheckSummary:
    deadline = time.monotonic() + SELF_CHECK_BUDGET_S
    progress: dict[str, Any] = {
        "total": 0,
        "done": 0,
        "failed": [],
        "warned": [],
        "ok_titles": [],
    }
    holder: dict[str, Any] = {}

    def worker() -> None:
        try:
            holder["summary"] = _self_check_summary(
                login,
                lang,
                app,
                deadline=deadline,
                progress=progress,
                exclude_task_id=exclude_task_id,
            )
        except Exception:
            holder["failed"] = True

    thread = threading.Thread(target=worker, name="flai-help-self-check", daemon=True)
    thread.start()
    remaining = deadline - time.monotonic()
    thread.join(remaining if remaining > 0 else 0.0)
    summary = holder.get("summary")
    if not thread.is_alive() and not holder.get("failed") and isinstance(summary, _SelfCheckSummary):
        return summary
    return _partial_self_check_summary(progress, lang, app)


def run_self_check(
    *,
    login: str | None = None,
    lang: str = "en",
    app: Any = None,
    exclude_task_id: str | None = None,
) -> list[Finding]:
    try:
        summary = _bounded_self_check_summary(login, lang, app, exclude_task_id)
    except Exception:
        return []
    with _locale_scope(lang, app):
        ok_findings = [Finding(STATUS_OK, title) for title in summary.ok_titles]
    return list(summary.problems) + ok_findings


def _render_topic_list(lang: str, app: Any = None) -> str:
    with _locale_scope(lang, app):
        lines = [_("Available help topics (pass one of these ids as the topic):")]
        current_group: str | None = None
        for topic in HELP_TOPICS:
            if topic.group != current_group:
                current_group = topic.group
                group_title = TOPIC_GROUP_TITLES.get(topic.group, topic.group)
                lines.append("")
                lines.append(f"{_(group_title)}:")
            lines.append(f"- {topic.id}: {_(topic.title)}")
        lines.append("")
        lines.append(_('Use the topic id "all" for a full self-diagnostic.'))
        return _fit("\n".join(lines).strip())


def render_topic_list(*, lang: str = "en") -> str:
    return _render_topic_list(lang, None)


def _render_self_check(
    login: str | None,
    lang: str,
    app: Any,
    exclude_task_id: str | None = None,
) -> str:
    with _locale_scope(lang, app):
        try:
            summary = _bounded_self_check_summary(login, lang, app, exclude_task_id)
        except Exception:
            return _fit(_("⚠️ The help check could not be completed."))
        lines: list[str] = []
        if summary.problems:
            lines.append(_("Self-diagnostic report"))
            for finding in summary.problems:
                lines.append(f"- {finding.text}")
                if finding.advice:
                    lines.append(f"  → {finding.advice}")
        else:
            lines.append(_("No problems found in the self-check."))
        if summary.ok_titles:
            lines.append(_("Works: {topics}").format(topics=", ".join(summary.ok_titles)))
        return _fit("\n".join(lines))


def help_tool_text(
    topic: str,
    *,
    login: str | None = None,
    lang: str = "en",
    app: Any = None,
    exclude_task_id: str | None = None,
) -> str:
    try:
        normalized = str(topic or "").strip()
        if not normalized:
            return _render_topic_list(lang, app)
        if normalized == SELF_CHECK_TOPIC:
            return _render_self_check(login, lang, app, exclude_task_id)
        topic_obj = get_topic(normalized)
        if topic_obj is None:
            with _locale_scope(lang, app):
                valid = ", ".join(topic_ids())
                message = _("⚠️ Unknown help topic: {topic}. Valid topics: {valid}").format(
                    topic=normalized[:64], valid=valid
                )
                return _fit(message)
        with _locale_scope(lang, app):
            result = run_check(
                normalized,
                login=login,
                lang=lang,
                app=app,
                exclude_task_id=exclude_task_id,
            )
            lines = [f"{result.title} ({result.topic})", _("Status: {status}").format(status=result.status)]
            for finding in result.findings:
                lines.append(f"- {finding.text}")
                if finding.advice:
                    lines.append(f"  → {finding.advice}")
            if result.reference:
                lines.append("")
                lines.append(result.reference)
            return _fit("\n".join(lines))
    except Exception:
        try:
            with _locale_scope(lang, app):
                return _fit(_("⚠️ The help check could not be completed."))
        except Exception:
            return "⚠️ The help check could not be completed."


def diagnose_failure(
    topic: str,
    *,
    login: str | None = None,
    lang: str = "en",
    app: Any = None,
) -> str:
    if not topic or get_topic(topic) is None:
        return ""
    try:
        deadline = time.monotonic() + DEADLINE_S
        holder: dict[str, Any] = {}

        def worker() -> None:
            token = _deadline_var.set(deadline)
            try:
                holder["result"] = run_check(topic, login=login, lang=lang, app=app)
            except Exception:
                holder["failed"] = True
            finally:
                _deadline_var.reset(token)

        thread = threading.Thread(target=worker, name="flai-help-diagnose", daemon=True)
        thread.start()
        remaining = deadline - time.monotonic()
        thread.join(remaining if remaining > 0 else 0.0)
        if thread.is_alive() or holder.get("failed") or "result" not in holder:
            return ""
        result = holder["result"]
        if not isinstance(result, HelpResult):
            return ""
        actionable = [
            finding
            for finding in result.findings
            if finding.status in (STATUS_FAIL, STATUS_WARN)
        ]
        ordered = [finding for finding in actionable if finding.status == STATUS_FAIL] + [
            finding for finding in actionable if finding.status == STATUS_WARN
        ]
        selected = ordered[:MAX_FINDINGS]
        lines: list[str] = []
        for finding in selected:
            text = str(finding.text or "").strip()
            if text:
                lines.append(text)
            advice = str(finding.advice or "").strip()
            if advice:
                lines.append(advice)
        if not lines:
            return ""
        return "🩺 " + "\n".join(lines)
    except Exception:
        return ""


def append_diagnosis(
    error: str,
    topic: str | None,
    *,
    login: str | None = None,
    lang: str = "en",
    app: Any = None,
) -> str:
    if not topic:
        return error
    try:
        block = diagnose_failure(topic, login=login, lang=lang, app=app)
    except Exception:
        return error
    if not block:
        return error
    return f"{error}\n\n{block}"
