# app/__init__.py
import gzip
import logging
import mimetypes
import os
import re
import sys
from datetime import UTC
from logging import Formatter
from pathlib import Path
from typing import Any, cast

from flasgger import Swagger
from flask import Flask, abort, g, jsonify, redirect, request, send_file, session, url_for
from flask.sessions import SecureCookieSessionInterface, SessionMixin
from flask_babel import Babel, gettext
from flask_babel import get_locale as current_locale
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect

from .app_types import FlaiApp, ModuleMap
from .config import load_config
from .database import init_db
from .events import init_events_publisher
from .queue import RedisRequestQueue
from .resource_manager import get_resource_manager
from .userdb import get_user_by_login, init_user_db

babel = Babel()
csrf = CSRFProtect()
limiter = Limiter(key_func=get_remote_address)


class _FlaiSessionInterface(SecureCookieSessionInterface):
    """Secure-cookie sessions whose liveness poll does not slide the expiry.

    Flask refreshes a permanent session on every request when
    SESSION_REFRESH_EACH_REQUEST is true. The chat polls /api/session every
    minute to detect expiry; counting that poll as activity kept an open tab
    alive forever and hid the eight-hour idle timeout.
    """

    def should_set_cookie(self, app: Flask, session: SessionMixin) -> bool:
        if request.endpoint == "messages.session_state" and not session.modified:
            return False
        return super().should_set_cookie(app, session)

# Absolute on purpose: flasgger resolves a relative template_file against
# app.root_path (the `app/` package), not the project root.
API_V1_SPEC_PATH = Path(__file__).resolve().parent.parent / "docs" / "openapi-v1.yaml"


def get_locale():
    """Select the API owner's language or the browser/session language."""
    api_user = getattr(g, "api_user", None)
    if api_user and api_user.get("language") in ("ru", "en"):
        return api_user["language"]
    if "language" in session:
        return session["language"]
    return request.accept_languages.best_match(["ru", "en"]) or "ru"


def register_babel(app):
    """Register Babel locale selector after app is initialized."""
    babel.init_app(app, locale_selector=get_locale)


def _is_test_process() -> bool:
    """True when the app is being built by the test suite.

    conftest sets ``TESTING`` *after* ``create_app()`` returns, so the flag is
    not readable here — and the warm-up must not run at all under pytest: each
    created app would start a thread that waits up to 90 s for a llama-swap the
    tests never run, and the suite builds hundreds of apps.
    """
    return "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _is_cli_process() -> bool:
    """True when the app was loaded by a `flask` CLI command (docker exec ...).

    CLI processes create their own app instance but must NOT start queue
    worker threads: with daemon=False threads the CLI process would hang
    forever after the command completes, silently become a second queue
    consumer alongside the web server, and steal tasks (their logs go to
    the lost docker-exec stdout — tasks were "processed" invisibly).
    """
    return os.path.basename(sys.argv[0]) == "flask"


def create_app() -> FlaiApp:
    app: FlaiApp = cast(FlaiApp, Flask(__name__))
    app.session_interface = _FlaiSessionInterface()
    # Load configuration (.env is the default; the database may override it later)
    load_config(app)
    from app.settings_registry import remember_defaults

    remember_defaults(app)

    # Trust proxies for proper HTTPS detection behind nginx
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1, x_for=1)

    # Security headers for all responses
    @app.after_request
    def set_security_headers(response):
        """Add security headers to all responses."""
        # The HTML preview endpoint sets its own relaxed CSP (generated pages
        # need CDN imports; the blob: approach inherited this strict policy
        # and rendered blank screens). Skip it here so the per-route header
        # survives.
        if response.headers.get("X-Own-CSP") == "1":
            response.headers.pop("X-Own-CSP", None)
            return response
        # Content Security Policy - restrict resource loading
        # Allow media from self, blob:, and data: (for audio/video recordings)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob: data:; frame-ancestors 'none';"
        )
        # Prevent MIME type sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Prevent clickjacking
        response.headers["X-Frame-Options"] = "DENY"
        # XSS protection (legacy, but still useful for older browsers)
        response.headers["X-XSS-Protection"] = "1; mode=block"
        # Referrer policy
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # Permissions policy (formerly Feature-Policy)
        # Allow microphone and camera for voice messages and TTS
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(self), camera=(self)"
        return response

    @app.after_request
    def compress_text_responses(response):
        """Gzip static assets and HTML pages for clients that accept it.

        The static JS/CSS tree is ~1 MB uncompressed and the default Docker
        install has no reverse proxy; browsers revalidate with ETag, so only a
        cold load pays the compression. Streaming responses (SSE, media) are
        never touched because only ``static`` and ``text/html`` are eligible.
        """
        if response.status_code != 200:
            return response
        if request.endpoint != "static" and response.mimetype != "text/html":
            return response
        if "gzip" not in (request.headers.get("Accept-Encoding") or "").lower():
            return response
        if response.headers.get("Content-Encoding") or request.headers.get("Range"):
            return response
        mimetype = response.mimetype or ""
        if not (mimetype.startswith("text/") or mimetype in ("application/javascript", "application/json")):
            return response
        response.direct_passthrough = False
        data = response.get_data()
        if len(data) < 512:
            return response
        compressed = gzip.compress(data, compresslevel=6)
        if len(compressed) >= len(data):
            return response
        response.set_data(compressed)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(compressed))
        response.headers.add("Vary", "Accept-Encoding")
        return response

    @app.after_request
    def mark_api_session_expired(response):
        """Give every 401 under /api/ the expiry flag the chat client reads.

        Routes answer 401 with their own JSON; the chat should treat all of
        them as an expired session (one redirect, one saved draft) instead of
        showing a plain error message and leaving the user on a dead page.
        """
        if response.status_code == 401 and request.path.startswith("/api/") and response.is_json:
            data = response.get_json(silent=True)
            if isinstance(data, dict) and "session_expired" not in data:
                data["session_expired"] = True
                response.set_data(app.json.dumps(data))
                response.mimetype = "application/json"
        return response

    # Explicit Babel configuration with absolute path
    translations_path = os.path.join(app.root_path, "..", "translations")
    app.config["BABEL_TRANSLATION_DIRECTORIES"] = translations_path
    app.config["BABEL_DEFAULT_LOCALE"] = "ru"

    # Setup logging
    log_level_str = os.getenv("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_str, logging.INFO)
    log_format = os.getenv("LOG_FORMAT", "text").lower()

    initialized_format = "TEXT"
    console_handler = logging.StreamHandler()
    if log_format == "json":
        # JSON structured logging for ELK, Splunk, etc.
        try:
            from pythonjsonlogger import jsonlogger

            json_formatter = jsonlogger.JsonFormatter(
                fmt="%(asctime)s %(name)s %(levelname)s %(message)s %(pathname)s %(lineno)d",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            console_handler.setFormatter(json_formatter)
            initialized_format = "JSON"
        except ImportError:
            # Fallback to text if python-json-logger not installed
            formatter = Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
            console_handler.setFormatter(formatter)
            initialized_format = "TEXT (json not available)"
    else:
        # Standard text logging
        formatter = Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        console_handler.setFormatter(formatter)

    # Configure the root logger so that all modules inherit the level.
    logging.root.setLevel(log_level)
    logging.root.handlers = [console_handler]
    # Flask's own default handler stays on ``app.logger`` and would emit every
    # app-level record a second time through the root logger (measured: every
    # line appeared twice). Route app.logger through the root handler only.
    app.logger.handlers.clear()
    app.logger.propagate = True
    app.logger.info(f"Logging initialized with {initialized_format} format, level: {log_level_str}")

    # A truncated .mo (an interrupted pybabel compile writes in place) used to make
    # every English page answer 500; the guard moves it aside so the interface
    # falls back to English text instead of failing.
    from app.translation_guard import check_catalogs

    check_catalogs(translations_path)

    # Initialize Babel with the app
    register_babel(app)
    app.jinja_env.add_extension("jinja2.ext.i18n")  # for _() in templates
    app.jinja_env.globals["_"] = gettext

    # Site branding (admin Personalization tab): logo + localized site name.
    # Resolved per request; DB failures degrade to the built-in brand silently.
    @app.context_processor
    def _inject_branding() -> dict:
        lang = str(current_locale() or "ru")
        ru_name = en_name = ""
        try:
            from app import db as app_db

            branding = app_db.get_branding_settings()
            logo_rel = branding.get("logo_path")
            logo_url = None
            if logo_rel:
                logo_file = os.path.realpath(os.path.join(app.config.get("BRANDING_FOLDER", "data/branding"), logo_rel))
                branding_dir = os.path.realpath(app.config.get("BRANDING_FOLDER", "data/branding"))
                if logo_file.startswith(branding_dir + os.sep) and os.path.isfile(logo_file):
                    from datetime import datetime

                    stamp = branding.get("logo_updated_at") or branding.get("updated_at") or ""
                    version = (
                        str(int(stamp.timestamp()))
                        if isinstance(stamp, datetime)
                        else re.sub(r"[^0-9]", "", str(stamp))[:10]
                    )
                    logo_url = f"/admin/api/branding/logo?v={version}" if version else "/admin/api/branding/logo"
            ru_name = branding.get("site_name_ru") or ""
            en_name = branding.get("site_name_en") or ""
            name = ru_name if lang == "ru" else en_name
        except Exception as e:
            app.logger.warning(f"Branding lookup failed, using defaults: {e}")
            logo_url = None
            name = ""
            ru_name = en_name = ""
        # Only an empty pair means "the built-in brand": a language the admin left
        # blank stays blank, because a translation is not a prerequisite.
        if not ru_name and not en_name:
            name = gettext("FLAI")
        return {"branding_logo_url": logo_url, "branding_site_name": name}

    # Initialize CSRF protection
    csrf.init_app(app)
    app.config["CSRF_COOKIE_SAMESITE"] = "Lax"
    app.config["WTF_CSRF_FORM_URL"] = False
    app.config["WTF_I18N_ENABLED"] = False

    # Initialize rate limiting
    limiter.init_app(app)

    # Initialize chat DB
    init_db()

    # Settings saved in the admin panel win over .env from now on.
    try:
        from app.settings_store import apply_overrides

        apply_overrides(app)
    except Exception as exc:  # noqa: BLE001 — the app must start even without the settings table
        app.logger.warning(f"Settings overrides were not applied: {exc}")

    # Generate llama-swap config if using llama-swap backend
    backend_type = app.config.get("LLAMACP_BACKEND", "llamacpp")
    if backend_type == "llama-swap":
        try:
            from app.llama_swap_config import generate_and_write

            generate_and_write(app)
            app.logger.info("llama-swap config generated")
        except Exception as e:
            app.logger.warning(f"Could not generate llama-swap config: {e}")

    # Load RAG thresholds from DB if available
    from app.model_config import get_model_config

    chunks_cfg = get_model_config("chunks")
    if chunks_cfg:
        threshold_default = chunks_cfg.get("rag_threshold_default", 0.3)
        threshold_reasoning = chunks_cfg.get("rag_threshold_reasoning", 0.2)
        app.config["RAG_RELEVANCE_THRESHOLD_DEFAULT"] = threshold_default
        app.config["RAG_RELEVANCE_THRESHOLD_REASONING"] = threshold_reasoning
        app.logger.info(f"Loaded RAG thresholds from DB: default={threshold_default}, reasoning={threshold_reasoning}")

    # Detect hardware and initialize Resource Manager
    rm = get_resource_manager()
    app.logger.info(f"Hardware: {rm.get_status()}")

    # Pre-load GGUF models metadata for fast admin panel access
    app.logger.info("Starting GGUF metadata preload...")
    try:
        from app.utils import init_gguf_cache_db, sync_gguf_models_cache

        init_gguf_cache_db()
        gguf_models = sync_gguf_models_cache("/models")
        app.logger.info(f"Preloaded GGUF metadata for {len(gguf_models)} models")
    except Exception as e:
        app.logger.warning(f"Could not preload GGUF metadata: {e}")

    # Initialize user DB
    init_user_db()

    # Initialize modules (lazy imports to avoid circular dependency)
    modules: dict[str, Any] = {}

    from modules.base import BaseModule

    modules["base"] = BaseModule(app)

    from modules.multimodal import MultimodalModule

    modules["multimodal"] = MultimodalModule(app)

    from modules.rlm import RlmModule

    modules["rlm"] = RlmModule(app)

    from modules.crawler import CrawlerModule

    modules["crawler"] = CrawlerModule(app)

    if app.config.get("SD_WRAPPER_URL"):
        from modules.sd_cpp import SdCppModule

        modules["image"] = SdCppModule(app)
        modules["image"].set_multimodal_module(modules["multimodal"])
        app.logger.info("Image generation module enabled (sd-wrapper)")
    else:
        app.logger.info("Image generation module disabled (SD_WRAPPER_URL not set)")

    if app.config.get("LTX_VIDEO_WRAPPER_URL"):
        from modules.video import VideoModule

        modules["video"] = VideoModule(app)
        modules["video"].set_multimodal_module(modules["multimodal"])
        app.logger.info("Video generation module enabled (ltx-wrapper)")
    else:
        app.logger.info("Video generation module disabled (LTX_VIDEO_WRAPPER_URL not set)")

    if app.config.get("MUSIC_ENABLED"):
        from modules.music import MusicModule

        modules["music"] = MusicModule(app)
        app.logger.info(f"Music generation module enabled ({app.config.get('MUSIC_URL')})")
    else:
        app.logger.info("Music generation module disabled (MUSIC_URL not set)")

    if app.config.get("CAMERA_ENABLED"):
        from modules.cam import CamModule

        modules["cam"] = CamModule(app)
        app.logger.info("Camera module enabled")

        # Regenerate name_forms with pymorphy3 (one-time migration from old suffix-based forms)
        try:
            from app.cameradb import migrate_name_forms

            migrated = migrate_name_forms()
            if migrated:
                modules["cam"].reload_rooms()
                app.logger.info(f"Migrated {migrated} camera room name_forms to pymorphy3")
        except Exception as e:
            app.logger.warning(f"Camera name_forms migration skipped: {e}")
    else:
        app.logger.info("Camera module disabled (CAMERA_ENABLED=False)")

    if app.config.get("QDRANT_URL"):
        from modules.rag import RagModule

        modules["rag"] = RagModule(app)
        app.logger.info("RAG module enabled with Qdrant")
    else:
        app.logger.info("RAG module disabled (QDRANT_URL not set)")

    from modules.audio import AudioModule

    modules["audio"] = AudioModule(app)

    from modules.slm import SlmModule

    modules["slm"] = SlmModule(app)
    if modules["slm"].available:
        if modules["slm"].embedder and modules["slm"].embedder.configured:
            app.logger.info("Long-term memory enabled (PostgreSQL + embedding sidecar)")
        else:
            app.logger.info("Long-term memory enabled (PostgreSQL, lexical recall)")
    else:
        app.logger.warning("Long-term memory module configured but not available")

    from modules.tts import TTSModule

    if app.config.get("KOKORO_URL") or app.config.get("PIPER_URL"):
        modules["tts"] = TTSModule(app)
        app.logger.info("TTS module enabled")
    else:
        app.logger.info("TTS module disabled (no TTS URL set)")

    if app.config.get("SEARXNG_URL"):
        from modules.search import SearchModule

        modules["search"] = SearchModule(app)
        if modules["search"].available:
            app.logger.info("Web search module enabled (SearXNG)")
        else:
            app.logger.warning("Web search module configured but SearXNG not available")
    else:
        app.logger.info("Web search module disabled (SEARXNG_URL not set)")

    # The dict is built incrementally with exact keys; the cast is the one seam
    # between that dynamic construction and the TypedDict, and
    # tests/test_module_map.py keeps the two lists equal.
    app.modules = cast(ModuleMap, modules)

    # Background memory merge: queue merge task during idle time. Importing raw
    # history is now an explicit CLI action (`import-history-to-slm`), never an
    # automatic side effect of starting the web app.

    # Background SLM merge: queue merge task during idle time
    app._last_task_time = 0  # Allow merge on first idle check after startup
    if modules.get("slm") and modules["slm"].available:
        _start_slm_merge_watcher(app)

    # Watchdog: detect llama-swap crash loops and mark modules unhealthy
    if app.config.get("LLAMACP_BACKEND") == "llama-swap":
        try:
            from app.tasks.health_monitor import start_watchdog

            start_watchdog(app)
        except Exception as e:
            app.logger.warning(f"Could not start watchdog: {e}")

    # Monitoring: hourly storage snapshots (history survives deletions)
    if not _is_cli_process():
        try:
            from app.monitoring.snapshots import start_snapshotter
            from app.monitoring.system import start_system_sampler

            start_snapshotter(app)
            # Host load (CPU/RAM/GPU/VRAM) once a minute for the Monitoring tab.
            start_system_sampler(app)
        except Exception as e:
            app.logger.warning(f"Could not start monitoring snapshotter: {e}")

    # Initialize Redis queue (workers only in server processes, never in CLI)
    app.request_queue = RedisRequestQueue(app, start_workers=not _is_cli_process())

    # Idle unload for the optional CPU sidecars (svg-trace, Whisper, crawler):
    # optional per-sidecar timeout, disabled in CLI and test processes.
    if not _is_cli_process() and not _is_test_process():
        try:
            from app.sidecar_idle import start_sidecar_idle_watcher

            start_sidecar_idle_watcher(app)
        except Exception as e:  # noqa: BLE001 — the watcher is an optimisation
            app.logger.warning(f"Could not start sidecar idle watcher: {e}")

    # Background Tasks executor: one daemon thread, server processes only
    if app.config.get("TASKS_ENABLED") and not _is_cli_process():
        try:
            from app.tasks.executor import get_task_executor

            get_task_executor(app).start()
        except Exception as e:
            app.logger.warning(f"Could not start tasks executor: {e}")

    # Scheduled reminders and actions: one daemon thread with a Redis lease, so two
    # workers cannot deliver the same item twice.
    if not _is_cli_process() and not _is_test_process():
        try:
            from datetime import UTC, datetime

            from app import scheduler, scheduler_runs

            scheduler.rename_action_chats(app)
            scheduler_runs.recover_after_restart(datetime.now(UTC))
            scheduler.start(app)
        except Exception as e:
            app.logger.warning(f"Could not start the scheduler: {e}")

    # Warm the chat model before the first message. It goes through
    # ensure_vram_for() like a user request does: llama-swap's own preload hook
    # started the model outside that gate and could leave its weights in RAM.
    if not _is_cli_process() and not _is_test_process():
        try:
            from app.warmup import schedule_chat_model_warmup

            schedule_chat_model_warmup(app)
        except Exception as e:
            app.logger.warning(f"Could not schedule the chat model warm-up: {e}")

    # Initialize events publisher (Redis pub/sub for SSE)
    init_events_publisher(app)

    # Register blueprints (new modular structure)
    from .routes import (
        admin,
        api_keys,
        api_v1,
        auth,
        backups,
        chat,
        documents,
        events,
        messages,
        model_hub,
        queue,
        rlm,
        sessions,
        tasks,
        tts,
        uploads,
        voice,
    )
    from .routes import (
        scheduler as scheduler_routes,
    )

    app.register_blueprint(auth.bp)
    app.register_blueprint(chat.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(queue.bp)
    csrf.exempt(queue.api_sd_preview)
    csrf.exempt(queue.api_sd_step)
    app.register_blueprint(tts.bp)
    app.register_blueprint(voice.bp)
    app.register_blueprint(messages.bp)
    app.register_blueprint(sessions.bp)
    app.register_blueprint(documents.bp)
    app.register_blueprint(backups.bp)
    app.register_blueprint(events.bp)
    app.register_blueprint(rlm.bp)
    app.register_blueprint(model_hub.bp)
    app.register_blueprint(tasks.bp)
    app.register_blueprint(scheduler_routes.bp)
    csrf.exempt(api_v1.bp)
    app.register_blueprint(api_v1.bp)
    app.register_blueprint(uploads.bp)
    app.register_blueprint(api_keys.bp)

    # Interactive API documentation: Swagger UI over the hand-written spec in
    # docs/openapi-v1.yaml. flasgger bundles the UI assets, so the page works
    # offline, and both endpoints are deliberately public — a spec is not data.
    Swagger(
        app,
        template_file=str(API_V1_SPEC_PATH),
        config={
            "openapi": "3.0.3",
            "title": "FLAI API",
            "specs": [
                {
                    "endpoint": "flai_v1",
                    "route": "/v1/openapi.json",
                    # The spec is maintained by hand; never scan view docstrings.
                    "rule_filter": lambda rule: False,
                    "model_filter": lambda tag: False,
                }
            ],
            "specs_route": "/v1/docs",
            "oauth_redirect": "/v1/docs/oauth2-redirect.html",
        },
        merge=True,
    )

    # Debug API endpoints (only when DEBUG_API_ENABLED=true)
    if app.config.get("DEBUG_API_ENABLED"):
        from .routes import debug

        # Exempt debug blueprint from CSRF
        csrf.exempt(debug.bp)
        app.register_blueprint(debug.bp)
        app.logger.info("Debug API enabled")

    # Register CLI commands
    from . import cli

    app.cli.add_command(cli.set_admin_password)
    app.cli.add_command(cli.cleanup_uploads)
    app.cli.add_command(cli.migrate_messages_format)
    app.cli.add_command(cli.import_history_to_slm)
    app.cli.add_command(cli.cleanup_slm)
    app.cli.add_command(cli.reset_slm_checkpoint)
    app.cli.add_command(cli.backfill_attachment_paths)
    app.cli.add_command(cli.backfill_document_blobs)
    app.cli.add_command(cli.rag_eval)
    app.cli.add_command(cli.graph_cooccurrence)
    app.cli.add_command(cli.doctor)
    app.cli.add_command(cli.rag_eval_generate)
    app.cli.add_command(cli.rag_eval_judge)
    app.cli.add_command(cli.rag_backfill_chunks)
    app.cli.add_command(cli.rag_lemmatize_chunks)
    app.cli.add_command(cli.rag_stats_rebuild)
    app.cli.add_command(cli.vram_probe)
    app.cli.add_command(cli.vram_plan)
    app.cli.add_command(cli.memory_report)
    app.cli.add_command(cli.memory_purge)
    app.cli.add_command(cli.memory_profile)
    app.cli.add_command(cli.memory_extract_backfill)
    app.cli.add_command(cli.memory_triples_backfill)
    app.cli.add_command(cli.memory_migrate_slm)
    app.cli.add_command(cli.memory_eval)
    app.cli.add_command(cli.kernel_eval)
    app.cli.add_command(cli.rag_reindex)
    app.cli.add_command(cli.graph_build)
    app.cli.add_command(cli.graph_status)
    app.cli.add_command(cli.graph_merge_entities)
    app.cli.add_command(cli.graph_stats)
    app.cli.add_command(cli.net_audit)

    from .routes.graph import bp as graph_bp

    app.register_blueprint(graph_bp)

    # Additional camera routes
    if "cam" in modules:
        from modules.cam import CamAPI

        CamAPI.register_routes(app, modules["cam"])

    # Ensure UPLOAD_FOLDER is an absolute path
    if not os.path.isabs(app.config["UPLOAD_FOLDER"]):
        app.config["UPLOAD_FOLDER"] = os.path.abspath(app.config["UPLOAD_FOLDER"])
    app.logger.info(f"Upload folder: {app.config['UPLOAD_FOLDER']}")

    # Ensure DOCUMENTS_FOLDER is an absolute path
    if not os.path.isabs(app.config["DOCUMENTS_FOLDER"]):
        app.config["DOCUMENTS_FOLDER"] = os.path.abspath(app.config["DOCUMENTS_FOLDER"])
    app.logger.info(f"Documents folder: {app.config['DOCUMENTS_FOLDER']}")

    # File serving endpoint
    @app.route("/api/files/<path:filename>")
    def serve_upload(filename):
        """Serve uploaded files after checking user permissions."""
        if "login" not in session:
            abort(401)

        # Security: prevent path traversal attacks
        # Reject any filename containing path traversal sequences
        if ".." in filename or filename.startswith("/") or filename.startswith("\\"):
            app.logger.warning(f"Path traversal attempt blocked: {filename}")
            abort(403)

        # Security: ensure filename is within upload folder
        upload_folder = app.config["UPLOAD_FOLDER"]
        safe_path = os.path.normpath(os.path.join(upload_folder, filename))
        if not safe_path.startswith(os.path.abspath(upload_folder) + os.sep):
            app.logger.warning(f"Path traversal attempt blocked: {filename}")
            abort(403)

        # Check if file belongs to a session accessible by the user
        # filename format: session_id/unique_filename
        parts = filename.split("/")
        if len(parts) != 2:
            app.logger.warning(f"Invalid filename format: {filename}")
            abort(400)
        session_id = parts[0]
        # Verify that the session belongs to the current user. Task media
        # (camera snapshots, generated images) live under the TASK id folder —
        # the tasks table is the second ownership source (same owner check).
        from .database import get_db

        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT user_id FROM chat_sessions WHERE id = %s", (session_id,))
            row = c.fetchone()
            if not row or row["user_id"] != session["login"]:
                c.execute("SELECT user_id FROM tasks WHERE id = %s", (session_id,))
                task_row = c.fetchone()
                if not task_row or task_row["user_id"] != session["login"]:
                    app.logger.warning(f"User {session['login']} tried to access session {session_id}")
                    abort(403)
        # Send file
        try:
            if not os.path.exists(safe_path):
                app.logger.error(f"File not found: {safe_path}")
                abort(404)
            # Detect mimetype from filename
            mimetype, _ = mimetypes.guess_type(safe_path)
            if not mimetype:
                # Fallback based on extension
                ext = os.path.splitext(safe_path)[1].lower()
                if ext in [".webm", ".wav", ".mp3", ".ogg", ".m4a", ".aac"]:
                    mimetype = "audio/webm"
                elif ext in [".jpg", ".jpeg", ".png", ".gif", ".webp"]:
                    mimetype = "image/jpeg"
                else:
                    mimetype = "application/octet-stream"
            # Files are stored under a UUID, but the chat shows a readable name
            # (music-2026-12-02_12-23-41.mp3). A plain click uses the anchor's
            # `download` attribute, while the browser's "Save link as..." reads
            # this header and offered the UUID (measured 2026-12-02). The name
            # travels here and only ever affects the header, never the path.
            download_name = re.sub(r'[\r\n"\\/]', "", (request.args.get("download") or ""))[:120]
            # A path fragment in the name is not a path here — it only lands in
            # the header — but ".." has no business in a file name.
            download_name = re.sub(r"\.{2,}", ".", download_name).lstrip(".")
            app.logger.info(f"Serving file: {safe_path} (mimetype: {mimetype})")
            return send_file(
                safe_path,
                mimetype=mimetype,
                as_attachment=bool(download_name),
                download_name=download_name or None,
            )
        except Exception as e:
            app.logger.error(f"Error serving file {safe_path}: {e}")
            abort(404)

    # Global error handlers for API routes
    @app.errorhandler(400)
    def bad_request(error):
        """Handle 400 errors — CSRF failures return session_expired for API."""
        if request.path.startswith("/api/"):
            return jsonify(
                {"error": gettext("Session expired. Please refresh the page."), "session_expired": True}
            ), 400
        return error

    @app.errorhandler(401)
    def unauthorized(error):
        """Handle 401 errors — redirect to login for HTML, JSON for API."""
        if request.path.startswith("/api/"):
            return jsonify({"error": gettext("Authentication required."), "session_expired": True}), 401
        return redirect(url_for("auth.login")) if not request.is_json else error

    @app.errorhandler(403)
    def forbidden(error):
        """Handle 403 errors — session expired or forbidden access."""
        if request.path.startswith("/api/"):
            return jsonify(
                {"error": gettext("Session expired. Please refresh the page."), "session_expired": True}
            ), 403
        return error

    @app.errorhandler(500)
    def internal_error(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": gettext("Internal server error")}), 500
        return error

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": gettext("Not found")}), 404
        return error

    @app.errorhandler(413)
    def payload_too_large(error):
        """A body over MAX_CONTENT_LENGTH_MB, in the shape the caller reads.

        The chat used to get Flask's HTML page here and reported a generic
        "invalid server response" instead of the size it had exceeded. The
        parts are legally allowed to sum past the old 75 MB body: a 50 MB
        document and a 50 MB clip in one message (measured 2026-12-14).
        """
        from .routes.api_v1 import api_error

        limit_mb = app.config.get("MAX_CONTENT_LENGTH_MB", 128)
        message = gettext("The request is larger than {max} MB; attach smaller files.").format(max=limit_mb)
        if request.path.startswith("/v1"):
            return api_error(413, "invalid_request_error", "request_too_large", message)
        if request.path.startswith("/api/"):
            return jsonify({"error": f"⚠️ {message}"}), 413
        return error

    # Comprehensive health check endpoint
    @app.route("/health")
    def health_check():
        """Comprehensive health check for all services."""
        from datetime import datetime, timezone

        import requests

        from .database import get_db

        status = {
            "status": "ok",
            "timestamp": datetime.now(UTC).isoformat(),
            "services": {
                "web": "ok",
                "database": "unknown",
                "redis": "unknown",
                "llamacpp": "unknown",
                "slm": "unknown",
            },
        }
        http_status = 200

        # A media sidecar stops answering /health for the length of its own
        # render (SD ~30 s, LTX minutes). It is busy, not down: reporting it as
        # an error logged an ERROR every 30 s for the whole render (measured
        # 2026-12-13) and would drown a real outage in the same noise.
        gpu_busy = False
        try:
            from .resource_manager import get_resource_manager

            manager = get_resource_manager()
            gpu_busy = bool(manager and manager.is_gpu_busy())
        except Exception:
            gpu_busy = False

        def _sidecar_down(name: str, exc: Exception) -> None:
            if gpu_busy:
                status["services"][name] = "busy"
                app.logger.debug(f"Health check - {name} busy during a GPU task: {exc}")
            else:
                status["services"][name] = "error"
                app.logger.error(f"Health check - {name} error: {exc}")

        # Check database
        try:
            with get_db() as conn:
                c = conn.cursor()
                c.execute("SELECT 1")
            status["services"]["database"] = "ok"
        except Exception as e:
            status["services"]["database"] = "error"
            app.logger.error(f"Health check - Database error: {e}")
            http_status = 503

        # Long-term memory now lives in PostgreSQL (the database check above
        # covers its write path); the optional embedding sidecar is reported
        # separately so a missing sidecar never marks the web service unhealthy.
        slm_module = app.modules.get("slm") if hasattr(app, "modules") else None
        status["services"]["slm"] = "ok" if slm_module and getattr(slm_module, "available", False) else "disabled"
        embedder = getattr(slm_module, "embedder", None) if slm_module else None
        if embedder is not None and getattr(embedder, "configured", False):
            status["services"]["memory_embed"] = "ok" if getattr(embedder, "available", False) else "unreachable"

        # Check Redis
        try:
            app.request_queue.redis.ping()
            status["services"]["redis"] = "ok"
        except Exception as e:
            status["services"]["redis"] = "error"
            app.logger.error(f"Health check - Redis error: {e}")
            http_status = 503

        # Check LLM backend (llama-server or llama-swap)
        try:
            backend_type = app.config.get("LLAMACP_BACKEND", "llamacpp")
            if backend_type == "llama-swap":
                service_url = app.config.get("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
                response = requests.get(f"{service_url.rstrip('/')}/health", timeout=5)
                if response.status_code == 200:
                    status["services"]["llamacpp"] = "ok"
                else:
                    status["services"]["llamacpp"] = "error"
                    http_status = 503
            else:
                service_url = app.config.get("LLAMACPP_URL")
                if not service_url:
                    from app.model_config import get_model_config

                    llamacpp_config = get_model_config("multimodal")
                    if llamacpp_config:
                        service_url = llamacpp_config.get("service_url")
                if not service_url:
                    service_url = "http://flai-llamacpp:8033"
                response = requests.get(f"{service_url.rstrip('/')}/v1/models", timeout=5)
                if response.status_code == 200:
                    status["services"]["llamacpp"] = "ok"
                else:
                    status["services"]["llamacpp"] = "error"
                    http_status = 503
        except Exception as e:
            status["services"]["llamacpp"] = "error"
            app.logger.error(f"Health check - LLM backend error: {e}")
            http_status = 503

        # Check sd-wrapper (image generation/editing)
        sd_url = app.config.get("SD_WRAPPER_URL")
        if sd_url:
            try:
                response = requests.get(f"{sd_url.rstrip('/')}/health", timeout=5)
                status["services"]["sd_wrapper"] = "ok" if response.status_code == 200 else "error"
            except Exception as e:
                _sidecar_down("sd_wrapper", e)

        # Check ltx-wrapper (video generation)
        ltx_video_url = app.config.get("LTX_VIDEO_WRAPPER_URL")
        if ltx_video_url:
            try:
                response = requests.get(f"{ltx_video_url.rstrip('/')}/health", timeout=5)
                status["services"]["ltx_video"] = "ok" if response.status_code == 200 else "error"
            except Exception as e:
                _sidecar_down("ltx_video", e)

        # Check the music sidecar (ACE-Step 1.5)
        music_url = app.config.get("MUSIC_URL")
        if music_url:
            try:
                response = requests.get(f"{music_url.rstrip('/')}/health", timeout=5)
                status["services"]["music"] = "ok" if response.status_code == 200 else "error"
            except Exception as e:
                _sidecar_down("music", e)

        # Check Whisper ASR
        whisper_url = app.config.get("WHISPER_API_URL")
        if whisper_url:
            try:
                base_url = whisper_url.replace("/asr", "").rstrip("/")
                response = requests.get(f"{base_url}/docs", timeout=5)
                status["services"]["whisper"] = "ok" if response.status_code == 200 else "error"
            except Exception as e:
                _sidecar_down("whisper", e)

        # Check Qdrant (RAG)
        qdrant_url = app.config.get("QDRANT_URL")
        qdrant_api_key = app.config.get("QDRANT_API_KEY")
        if qdrant_url:
            try:
                headers = {}
                if qdrant_api_key:
                    headers["api-key"] = qdrant_api_key
                response = requests.get(f"{qdrant_url.rstrip('/')}/collections", headers=headers, timeout=5)
                status["services"]["qdrant"] = "ok" if response.status_code == 200 else "error"
            except Exception:
                status["services"]["qdrant"] = "error"

        # Determine overall status
        services_ok = sum(1 for v in status["services"].values() if v == "ok")
        services_total = len(status["services"])
        if services_ok == services_total:
            status["status"] = "ok"
        elif services_ok > 0:
            status["status"] = "degraded"
        else:
            status["status"] = "error"

        return jsonify(status), http_status

    # Prometheus metrics endpoint
    @app.route("/metrics")
    def metrics():
        """Prometheus-compatible metrics endpoint."""
        import time

        # Collect metrics
        metrics_output = []

        # System metrics
        metrics_output.append("# HELP flai_web_info Web service information")
        metrics_output.append("# TYPE flai_web_info gauge")
        version = app.config["APP_VERSION"]
        metrics_output.append(f'flai_web_info{{version="{version}"}} 1')

        # Open file descriptors of the serving worker: a descriptor leak grows
        # this gauge between requests without changing any service status.
        metrics_output.append("")
        metrics_output.append("# HELP flai_open_fds Open file descriptors in the web worker process")
        metrics_output.append("# TYPE flai_open_fds gauge")
        try:
            fd_count = len(os.listdir("/proc/self/fd"))
        except OSError:
            fd_count = -1
        metrics_output.append(f"flai_open_fds {fd_count}")

        # Queue metrics
        try:
            queue_length = app.request_queue._ready_len(app.request_queue.queue_key)
            processing_count = app.request_queue.redis.hlen(app.request_queue.processing_key)

            metrics_output.append("")
            metrics_output.append("# HELP flai_queue_length Current queue length")
            metrics_output.append("# TYPE flai_queue_length gauge")
            metrics_output.append(f"flai_queue_length {queue_length}")

            metrics_output.append("")
            metrics_output.append("# HELP flai_queue_processing Number of tasks being processed")
            metrics_output.append("# TYPE flai_queue_processing gauge")
            metrics_output.append(f"flai_queue_processing {processing_count}")
        except Exception as e:
            app.logger.error(f"Metrics - Queue error: {e}")

        # Database metrics
        try:
            # PostgreSQL: cannot easily determine size from app container
            db_size = 0
            metrics_output.append("")
            metrics_output.append("# HELP flai_database_size_bytes Database size (0 for PostgreSQL)")
            metrics_output.append("# TYPE flai_database_size_bytes gauge")
            metrics_output.append(f"flai_database_size_bytes {db_size}")
        except Exception as e:
            app.logger.error(f"Metrics - Database error: {e}")

        # Request metrics (in-memory counter)
        if not hasattr(app, "_request_counter"):
            app._request_counter = 0
        app._request_counter += 1

        metrics_output.append("")
        metrics_output.append("# HELP flai_requests_total Total number of requests")
        metrics_output.append("# TYPE flai_requests_total counter")
        metrics_output.append(f"flai_requests_total {app._request_counter}")

        # Uptime metric
        if not hasattr(app, "_start_time"):
            app._start_time = time.time()
        uptime = time.time() - app._start_time

        metrics_output.append("")
        metrics_output.append("# HELP flai_uptime_seconds Service uptime in seconds")
        metrics_output.append("# TYPE flai_uptime_seconds counter")
        metrics_output.append(f"flai_uptime_seconds {uptime:.0f}")

        from app import metrics_store

        metrics_output.append("")
        metrics_output.extend(metrics_store.render_prometheus())

        return "\n".join(metrics_output) + "\n", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/manifest.webmanifest")
    def web_manifest():
        """Serve the installable PWA manifest from the origin root."""
        response = app.send_static_file("manifest.webmanifest")
        response.mimetype = "application/manifest+json"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.route("/sw.js")
    def service_worker():
        """Serve the service worker at the root so its scope covers the chat."""
        response = app.send_static_file("sw.js")
        response.mimetype = "application/javascript"
        response.headers["Service-Worker-Allowed"] = "/"
        response.headers["Cache-Control"] = "no-cache"
        return response

    return app


def _start_slm_merge_watcher(app: FlaiApp) -> None:
    """Start a background thread that queues SLM merge during idle time."""
    import threading
    import time

    # Abortable wait instead of time.sleep, so the thread can be stopped
    # instead of running for the whole lifetime of the process.
    stop = threading.Event()
    app._slm_watcher_stop = stop

    def _watcher() -> None:
        with app.app_context():
            while not stop.is_set():
                if stop.wait(60):  # Check every minute
                    return
                try:
                    slm = app.modules.get("slm")
                    if not slm or not getattr(slm, "available", False):
                        continue
                    if not hasattr(app, "_last_task_time"):
                        continue
                    if (time.time() - app._last_task_time) < 300:  # 5 min idle threshold
                        continue

                    # Skip if merge was already queued recently
                    last_queued = getattr(app, "_merge_last_queued", 0)
                    if (time.time() - last_queued) < 300:
                        continue

                    # Queue merge task for all users
                    from app.userdb import get_all_user_ids

                    user_ids = get_all_user_ids()

                    # Skip if there are already pending merge tasks in the queue
                    # (prevents flooding the queue with redundant tasks)
                    bg_queue_len = app.request_queue._ready_len(app.request_queue.background_queue_key)
                    if bg_queue_len and bg_queue_len > len(user_ids):
                        app.logger.debug(f"SLM merge watcher: background queue has {bg_queue_len} tasks, skipping")
                        continue

                    for user_id in user_ids:
                        task_id = str(__import__("uuid").uuid4())
                        merge_task = {
                            "id": task_id,
                            "user_id": user_id,
                            "session_id": "system",
                            "type": "fact_merge_task",
                            "data": {"user_id": user_id},
                            "user_class": 0,
                            "lang": "ru",
                            "timestamp": time.time(),
                        }
                        serialized = app.request_queue._serialize(merge_task)
                        app.request_queue._enqueue_ready(app.request_queue.background_queue_key, serialized, user_class=0)
                    app._merge_last_queued = time.time()
                    app.logger.info(f"Queued SLM merge for {len(user_ids)} users")
                except Exception as e:
                    app.logger.warning(f"SLM merge watcher error: {e}")

    thread = threading.Thread(target=_watcher, daemon=True, name="slm-merge-watcher")
    app._slm_watcher_thread = thread
    thread.start()
    app.logger.info("SLM merge watcher started")


def stop_slm_merge_watcher(app: FlaiApp, timeout: float = 5) -> bool:
    """Stop the SLM merge watcher of ``app``.  True when it is no longer running."""
    import threading

    thread = getattr(app, "_slm_watcher_thread", None)
    if not isinstance(thread, threading.Thread):
        return False
    stop = getattr(app, "_slm_watcher_stop", None)
    if isinstance(stop, threading.Event):
        stop.set()
    thread.join(timeout=timeout)
    return not thread.is_alive()
