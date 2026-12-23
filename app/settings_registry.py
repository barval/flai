# app/settings_registry.py
"""Which environment variables the admin panel may override.

The registry is the single source of truth: the API builds its schema from it,
validation follows it, and a test fails when a new environment variable is
neither listed here nor declared bootstrap-only. Adding a parameter is one line.

Precedence is ``database > environment > built-in default``: an installation
that never touched the panel behaves exactly like before.
"""

from __future__ import annotations

from typing import Any

# Keys that must keep coming from .env: needed before the database is reachable,
# define process behaviour, or point at mounted volumes.
BOOTSTRAP_KEYS = {
    "SECRET_KEY",
    "DATABASE_URL",
    "REDIS_URL",
    "UPLOAD_FOLDER",
    "DOCUMENTS_FOLDER",
    "BRANDING_FOLDER",
    # Generated once on first use and stored beside the other data paths, not editable in the panel.
    "WEB_PUSH_VAPID_FILE",
    "HTTPS_ENABLED",
    "FLAI_PLATFORM",
    "DEBUG_JS",
    "DEBUG_TRANSLATIONS",
    # Paths of mounted volumes, the port the llama-swap config is generated for,
    # and process logging: all fixed before the panel could reach them.
    "MODELS_DIR",
    "LTX_MODELS_DIR",
    "LLAMA_SWAP_CONFIG_DIR",
    "LLAMA_SWAP_CONFIG_FILE",
    "LLAMA_SWAP_START_PORT",
    "LOG_LEVEL",
    "LOG_FORMAT",
    "LTX_VIDEO_RAM_LIMIT_MB",
    "WAN_VIDEO_RAM_LIMIT_MB",
    # Read by the sd container's wrapper, not by this app: compose passes it as
    # the container's environment, so changing it needs a container recreate.
    "WAN_OFFLOAD_BELOW_VRAM_MB",
    # Read by a sidecar container or compose rather than the web app; changing
    # one needs the container recreated (compose passes the .env value).
    "CRAWL4AI_API_TOKEN",
    "LLAMA_SWAP_IMAGE",
    "KOKORO_G2P_IDLE_TIMEOUT",
    "KOKORO_WARMUP_G2P",
    "KOKORO_WORKER_IDLE_TIMEOUT",
}

# Environment name → app.config key, when they differ.
ENV_TO_CONFIG = {"TIMEZONE": "TIMEZONE_STR"}

# Never returned to the browser; only a mask and a "replace" action.
SECRET_KEYS = {
    "CAMERA_API_KEY",
    "QDRANT_API_KEY",
    "HUGGINGFACE_TOKEN",
    "CRAWL_API_TOKEN",
    "NETDIAG_API_TOKEN",
    "DOCLING_API_TOKEN",
    "CODE_INTERPRETER_API_TOKEN",
    "SCHEDULER_WEBHOOK_SECRET",
}

# Group id → (label, keys). The order here is the order in the panel.
GROUPS: dict[str, tuple[str, list[str]]] = {
    "search": (
        "Search and crawl",
        [
            "TAVILY_ENABLED",
            "TAVILY_API_URL",
            "TAVILY_TIMEOUT",
            "TAVILY_USAGE_TIMEOUT",
            "TAVILY_MAX_RESULTS",
            "TAVILY_SEARCH_DEPTH",
            "TAVILY_ADMIN_CACHE_TTL",
            "TAVILY_NEGATIVE_CACHE_TTL",
            "SEARXNG_URL",
            "SEARXNG_TIMEOUT",
            "SEARXNG_MAX_RESULTS",
            "SEARXNG_MAX_RESULTS_CHARS",
            "CRAWL_ENABLED",
            "CRAWLER_URL",
            "CRAWL_API_TOKEN",
            "CRAWL_MAX_PAGES",
            "CRAWL_MAX_DEPTH",
            "CRAWL_TIMEOUT_S",
            "CRAWL_PAGE_TIMEOUT_S",
            "CRAWL_MAX_PAGE_CHARS",
            "CRAWL_MAX_TOTAL_CHARS",
            "CRAWL_CONCURRENCY",
            "CRAWLER_IDLE_TIMEOUT_S",
            "RAG_MAX_RESULTS_CHARS",
        ],
    ),
    "network": (
        "Network diagnostics",
        [
            "NET_TOOLS_ENABLED",
            "NETDIAG_URL",
            "NETDIAG_API_TOKEN",
        ],
    ),
    "code_interpreter": (
        "Code interpreter",
        [
            "CODE_INTERPRETER_ENABLED",
            "CODE_INTERPRETER_URL",
            "CODE_INTERPRETER_API_TOKEN",
            "CODE_INTERPRETER_TIMEOUT_S",
            "CODE_INTERPRETER_DAILY_RUNS",
        ],
    ),
    "documents": (
        "Documents and RAG",
        [
            "QDRANT_URL",
            "QDRANT_API_KEY",
            "RAG_CHUNK_SIZE",
            "RAG_CHUNK_OVERLAP",
            "RAG_CHUNK_STRATEGY",
            "RAG_TOP_K",
            "RAG_CONTEXT_PERCENT",
            "RAG_HYBRID_ENABLED",
            "RAG_HYBRID_CANDIDATES",
            "RAG_RRF_K",
            "RAG_RERANK_ENABLED",
            "RAG_RERANK_CANDIDATES",
            "RAG_RERANK_TIMEOUT",
            "OCR_TIME_BUDGET_S",
            "DOCLING_ENABLED",
            "DOCLING_URL",
            "DOCLING_API_TOKEN",
            "DOCLING_TIMEOUT_S",
            "DOCLING_MAX_FILE_MB",
            "INDEX_DAILY_LIMIT",
            "OCR_DAILY_PAGES",
            "MAX_DOCUMENT_SIZE_MB",
            "MAX_DOCUMENTS_PER_USER",
            "MAX_DOCUMENTS_STORAGE_MB",
            "MAX_UPLOAD_STORAGE_MB",
            "MAX_EXTENSION_LENGTH",
            "MAX_CONTENT_LENGTH_MB",
        ],
    ),
    "music": (
        "Music generation",
        [
            "MUSIC_URL",
            "MUSIC_TIMEOUT_S",
            "MUSIC_MODEL",
            "MUSIC_LM_MODEL",
            "MUSIC_DEFAULT_DURATION_S",
            "MUSIC_MAX_DURATION_S",
            "MUSIC_FORMAT",
            "MUSIC_TAKES",
        ],
    ),
    "tasks": (
        "Tasks",
        [
            "TASKS_ENABLED",
            "TASK_TOTAL_BUDGET_S",
            "TASK_MAX_STEPS",
            "TASK_MAX_REVISIONS",
            "TASK_REPLAN_EVERY_N",
            "TASK_STEP_MAX_ATTEMPTS",
            "TASK_STEP_MAX_REPAIRS",
            "TASK_STEP_REDO_MAX",
            "TASK_QUIET_PERIOD_S",
            "TASK_POLL_INTERVAL_S",
            "TASK_SUBTASK_POLL_CYCLES",
            "TASK_SUBTASK_ALIVE_UNKNOWN_MAX",
            "TASK_CONTINUITY_ENABLED",
            "TASK_CONTINUITY_MAX_CHARS",
            "TASK_VRAM_WAIT_S",
            "DEPTH_LEVEL",
            "DEPTH_VERIFY",
        ],
    ),
    "scheduler": (
        "Scheduler",
        [
            "SCHEDULER_ENABLED",
            "SCHEDULER_MISSED_REMINDER",
            "SCHEDULER_MISSED_ACTION",
            "SCHEDULER_CATCHUP_MAX",
            "SCHEDULER_ACTION_LEAD_MIN",
            "SCHEDULER_ADAPTIVE_LEAD",
            "SCHEDULER_LEAD_MARGIN_S",
            "SCHEDULER_LEAD_MAX_MIN",
            "SCHEDULER_MAX_LATENESS_MIN",
            "SCHEDULER_ACTION_MIN_MINUTES",
            "SCHEDULER_RUN_ROUNDS",
            "SCHEDULER_RUN_TIMEOUT_S",
            "SCHEDULER_GRACE_MIN",
            "SCHEDULER_WEBHOOK_URL",
            "SCHEDULER_WEBHOOK_SECRET",
        ],
    ),
    "mcp": (
        "MCP",
        [
            "MCP_ENABLED",
            "MCP_TIMEOUT_S",
            "MCP_SERVERS",
        ],
    ),
    "models": (
        "Models and context",
        [
            "LLAMACP_BACKEND",
            "LLAMA_SWAP_URL",
            "LLAMACPP_URL",
            "CONTEXT_HISTORY_PERCENT",
            "CONTEXT_SAFETY_MARGIN",
            "TEMPLATE_OVERHEAD_TOKENS",
            "TOKEN_CHARS",
            "IMAGE_TOKENS_PER_IMAGE",
            "MEDIA_CONTEXT_CHARS",
            "ROUTER_CONTEXT_MESSAGES",
            "ROUTER_CONTEXT_MSG_CHARS",
            "ROUTER_SLM_FACTS",
            "KERNEL_ENABLED",
            "KERNEL_CONSTRAINED",
            "KERNEL_STRICT_SCHEMA",
            "SERVICE_RETRY_ATTEMPTS",
            "SERVICE_RETRY_DELAY",
            "VRAM_WAIT_TIMEOUT_S",
            "VRAM_CO_RESIDENCY",
            "VRAM_HEADROOM_MB",
            "VRAM_FIT_PERCENT",
            "RAM_RESERVE_MB",
            "CPU_RAM_RESERVE_MB",
            "CPU_REASONING_TTL",
            "LTX_VIDEO_VRAM_MB",
        ],
    ),
    "media": (
        "Media generation",
        [
            "SD_WRAPPER_URL",
            "SD_MODEL_TYPE",
            "SD_EDIT_MODEL_TYPE",
            "SD_CPP_TIMEOUT",
            "SD_CPP_DEFAULT_WIDTH",
            "SD_CPP_DEFAULT_HEIGHT",
            "SD_CPP_DEFAULT_STEPS",
            "SD_CPP_DEFAULT_CFG_SCALE",
            "VIDEO_BACKEND",
            "LTX_VIDEO_WRAPPER_URL",
            "LTX_VIDEO_MODEL",
            "LTX_VIDEO_TIMEOUT",
            "WAN_VIDEO_URL",
            "WAN_VIDEO_MODEL",
            "WAN_VIDEO_TIMEOUT",
            "WAN_VIDEO_STEPS",
            "WAN_VIDEO_CFG_SCALE",
            "WAN_VIDEO_FLOW_SHIFT",
            "WAN_VIDEO_ALLOW_CPU",
            "LTX_VIDEO_CPU_TIME_BUDGET_S",
            "WAN_VIDEO_CPU_TIME_BUDGET_S",
            "MEDIA_STILL_MAX_SECONDS",
            "MEDIA_MUX_TIMEOUT_S",
            "MAX_IMAGE_SIZE",
            "MAX_IMAGE_SIZE_MB",
            "MAX_IMAGE_SIZE_MULTI",
            "MAX_IMAGE_WIDTH",
            "MAX_IMAGE_HEIGHT",
            "MAX_CHAT_IMAGES",
            "MAX_CHAT_AUDIO",
            "MAX_SOUNDTRACK_SIZE_MB",
            "MAX_AUDIO_SIZE_MB",
            "MAX_AUDIO_DURATION_SECONDS",
            "MAX_VOICE_SIZE_MB",
        ],
    ),
    "video_understanding": (
        "Video understanding",
        [
            "WEMM_VIDEO_ENABLED",
            "WEMM_VIDEO_URL",
            "WEMM_VIDEO_TIMEOUT_S",
            "WEMM_VIDEO_MAX_SECONDS",
            "WEMM_VIDEO_MAX_FRAMES",
            "WEMM_VIDEO_FPS",
            "WEMM_VIDEO_CONTEXT",
            "WEMM_VIDEO_THREADS",
            "WEMM_VIDEO_VRAM_MB",
            "WEMM_VIDEO_HEALTH_TTL_S",
            "VIDEO_UNDERSTAND_MODE",
            "VIDEO_WEMM_MIN_VRAM_MB",
            "VIDEO_FRAMES_COUNT",
            "VIDEO_UPLOAD_TARGET_MB",
            "VIDEO_UPLOAD_MAX_WIDTH",
            "VIDEO_UPLOAD_MAX_SECONDS",
            "VIDEO_TRANSCRIPT_MAX_SECONDS",
            "MAX_CHUNKED_UPLOAD_MB",
        ],
    ),
    "rlm": (
        "Deep analysis",
        [
            "RLM_ENABLED",
            "RLM_ACTOR_MODEL",
            "RLM_MAX_STEPS",
            "RLM_TASK_TIMEOUT",
            "RLM_CODE_TIMEOUT",
            "RLM_OBS_TRUNC",
            "RLM_SUB_MAX_TOKENS",
            "RLM_WEB_MAX_FETCHES",
            "RLM_MAX_CORPUS_CHARS",
        ],
    ),
    "graph": (
        "Knowledge graph",
        [
            "GRAPH_RAG_ENABLED",
            "GRAPH_AUTO_EXTRACT",
            "GRAPH_EXTRACT_MODEL",
            "GRAPH_HOPS",
            "GRAPH_MAX_SEEDS",
            "GRAPH_MAX_EDGES",
            "GRAPH_SHARE",
            "GRAPH_SECTION_TOKENS",
            "GRAPH_MAX_NODES",
            "GRAPH_DOC_SIMILARITY",
            "GRAPH_DOC_NEIGHBOURS",
        ],
    ),
    "voice": (
        "Voice",
        [
            "PIPER_URL",
            "PIPER_TIMEOUT",
            "KOKORO_URL",
            "KOKORO_TIMEOUT",
            "WHISPER_API_URL",
            "WHISPER_API_TIMEOUT",
            "WHISPER_GPU",
            "WHISPER_VRAM_MB",
            "WHISPER_IDLE_TIMEOUT_S",
            "VOICE_ISOLATION_ENABLED",
            "VOICE_ISOLATION_URL",
            "VOICE_ISOLATION_TIMEOUT_S",
            "VOICE_ISOLATION_MAX_MB",
            "VOICE_ISOLATION_MAX_MINUTES",
            "VOICE_ISOLATION_ACTION_MAX_SECONDS",
            "VOICE_ISOLATION_HEALTH_TTL_S",
            "STEM_SEPARATION_URL",
            "STEM_SEPARATION_ENABLED",
            "STEM_MAX_MINUTES",
            "STEM_SEPARATION_TIMEOUT_S",
            "SVG_TRACE_URL",
            "SVG_TRACE_ENABLED",
            "SVG_TRACE_TIMEOUT_S",
            "SVG_TRACE_MAX_TOKENS",
            "SVG_TRACE_DEADLINE_S",
            "SVG_TRACE_HEALTH_TTL_S",
            "SVG_TRACE_IDLE_TIMEOUT_S",
            "VOICE_ISOLATION_VRAM_MB",
            "VOICE_ISOLATION_CHUNK_SECONDS",
            "VOICE_ISOLATION_OVERLAP_SECONDS",
            "VOICE_ISOLATION_FORMAT",
            "VOICE_ISOLATION_DAILY_MINUTES",
            "VOICE_DIALOG_ENABLED",
            "VOICE_DIALOG_HISTORY_MESSAGES",
            "VOICE_DIALOG_HISTORY_MSG_CHARS",
            "VOICE_DIALOG_MAX_TOKENS",
            "VOICE_DIALOG_MAX_SECONDS",
        ],
    ),
    "memory": (
        "Memory and history",
        [
            "MEMORY_EMBED_URL",
            "MEMORY_EMBED_TIMEOUT_S",
            "SLM_RECALL_LIMIT",
            "SLM_SIMILARITY_THRESHOLD",
            "SLM_MIN_CONFIDENCE_FOR_DECAY",
            "SLM_AUTO_EXTRACT",
            "SLM_MIN_RECALL_SCORE",
            "SLM_ADAPTIVE_RECALL",
            "SLM_ADAPTIVE_FLOOR",
            "SLM_ADAPTIVE_RATIO",
            "SLM_ADAPTIVE_CONTRAST",
            "SLM_ADAPTIVE_MAX_FACTS",
            "MEMORY_EXTRACT_QUIET_S",
            "SLM_TEMPORAL_DECAY_DAYS",
            "MERGE_CONTEXT_SIZE",
            "MERGE_FACT_MAX_CHARS",
            "MERGE_MAX_FACTS",
            "MERGE_MAX_FIT_FACTS",
            "SESSION_SUMMARY_MAX_CHARS",
            "SESSION_SUMMARY_MAX_FETCH",
            "SESSION_SUMMARY_MIN_MESSAGES",
            "HISTORY_SEARCH_LIMIT",
            "HISTORY_MAX_RESULTS_CHARS",
            "HISTORY_MAX_MESSAGE_CHARS",
            "MAX_HISTORY_MESSAGES",
            "MESSAGES_DEFAULT_LIMIT",
            "MESSAGES_MAX_LIMIT",
        ],
    ),
    "api": (
        "API",
        [
            "API_ENABLED",
            "API_RATE_LIMIT",
            "WEB_SEND_RATE_LIMIT",
            "LOGIN_RATE_LIMIT",
            "API_MAX_CONCURRENT_WAITS",
            "API_SYNC_MAX_WAIT",
            "API_CORS_ORIGINS",
            "REDIS_RESULT_TTL",
        ],
    ),
    "cameras": (
        "Cameras",
        [
            "CAMERA_ENABLED",
            "CAMERA_API_URL",
            "CAMERA_API_KEY",
            "CAMERA_MCP_URL",
            "CAMERA_API_TIMEOUT",
            "CAMERA_CHECK_INTERVAL",
            "CAMERA_SNAPSHOT_WIDTH",
            "CAMERA_PREVIEW_WORKERS",
            "CAMERA_ALL_ROOMS_MAX",
            "CAMERA_ANALYSIS_WIDTH",
        ],
    ),
    "service": (
        "Service",
        [
            "TIMEZONE",
            "HUGGINGFACE_TOKEN",
            "MODEL_HUB_MAX_FILE_GB",
            "MODEL_HUB_FREE_MARGIN_GB",
            "MODEL_HUB_SEARCH_LIMIT",
            "MODEL_HUB_TIMEOUT_S",
            "QUEUE_MAX_WAIT_TIME",
            "GPU_BUDGET_MINUTES_PER_DAY",
        ],
    ),
    "debug": (
        "Debug",
        [
            "DEBUG_API_ENABLED",
            "DEBUG_TOKEN_ESTIMATION",
        ],
    ),
}


def config_key(key: str) -> str:
    """The app.config key that holds this setting."""
    return ENV_TO_CONFIG.get(key, key)


def movable_keys() -> list[str]:
    """Every key the panel may override, in display order."""
    keys: list[str] = []
    for _group, (_label, group_keys) in GROUPS.items():
        keys.extend(group_keys)
    return keys


def _kind_of(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    return "str"


# Groups that carry a real editor in their own tab: the generic settings list
# would show a JSON string where the panel has a server table.
DEDICATED_GROUPS = {"mcp"}


def build_schema(app) -> list[dict]:
    """Grouped schema for the panel: label, key, type, current value, default."""
    groups: list[dict] = []
    for group_id, (label, keys) in GROUPS.items():
        # Labelled here, not in the browser: the admin page dictionary carries
        # only the labels that existed when it was built, so a newer group stayed
        # English and read as missing.
        try:
            from flask_babel import gettext as _translate

            label = _translate(label) or label
        except Exception:  # noqa: BLE001 — a label is not worth a failed page
            pass
        fields = []
        for key in keys:
            value = app.config.get(config_key(key))
            if not isinstance(value, (str, int, float, bool)) and value is not None:
                value = str(value)
            fields.append(
                {
                    "key": key,
                    "kind": _kind_of(value),
                    # A closed set is a choice, not a spelling test: the panel draws a
                    # selector for these instead of a text box. The same tuple the
                    # save-time validator enforces, so the two cannot disagree.
                    "choices": list(_ENUMS.get(key, ())),
                    "description": DESCRIPTIONS.get(key, ""),
                    "secret": key in SECRET_KEYS,
                    "value": None if key in SECRET_KEYS else value,
                    "has_value": bool(value) if key in SECRET_KEYS else True,
                    "default": None if key in SECRET_KEYS else _default_of(key, app),
                }
            )
        groups.append({"id": group_id, "label": label, "fields": fields, "dedicated": group_id in DEDICATED_GROUPS})
    return groups


_DEFAULTS: dict[str, Any] = {}


def remember_defaults(app) -> None:
    """Capture the .env/default values once, before any override is applied."""
    for key in movable_keys():
        _DEFAULTS[key] = app.config.get(config_key(key))


def _default_of(key: str, app) -> Any:
    return _DEFAULTS.get(key, app.config.get(key))


def default_for(key: str) -> Any:
    """The .env/built-in value captured at startup (used by the reset action)."""
    return _DEFAULTS.get(key)


def coerce(key: str, raw: Any, current_kind: str) -> tuple[Any, str | None]:
    """Validate and convert one submitted value; returns (value, error message)."""
    if key not in movable_keys():
        return None, "Unknown setting"
    if current_kind == "bool":
        if isinstance(raw, bool):
            return raw, None
        text = str(raw).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True, None
        if text in ("0", "false", "no", "off"):
            return False, None
        return None, "Expected true or false"
    if current_kind == "int":
        try:
            return int(str(raw).strip()), None
        except (TypeError, ValueError):
            return None, "Expected a whole number"
    if current_kind == "float":
        try:
            return float(str(raw).strip().replace(",", ".")), None
        except (TypeError, ValueError):
            return None, "Expected a number"
    if key == "MCP_SERVERS":
        return _validate_servers(raw)
    if key in _ENUMS:
        text = str(raw).strip().lower()
        if text not in _ENUMS[key]:
            return None, "Expected one of: " + ", ".join(_ENUMS[key])
        return text, None
    return str(raw), None


_ENUMS: dict[str, tuple[str, ...]] = {
    "SCHEDULER_MISSED_REMINDER": ("all", "last", "none"),
    "SCHEDULER_MISSED_ACTION": ("all", "last", "none"),
    "DEPTH_LEVEL": ("min", "norm", "max"),
    "DEPTH_VERIFY": ("off", "final", "each"),
    "VRAM_CO_RESIDENCY": ("auto", "off"),
    "MUSIC_FORMAT": ("wav", "mp3", "flac", "opus", "aac"),
}


def _validate_servers(raw: Any) -> tuple[Any, str | None]:
    """A JSON array of MCP servers, validated by the loader that will read it.

    The panel writes the same value the environment holds, so the loader's own
    rules (a name, a url, no name that collides with the namespace separator)
    are the validation — a second parser here would drift.
    """
    import json

    from app.mcp_registry import load_servers

    text = str(raw).strip()
    if not text:
        return "", None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None, "Expected a JSON array of servers"
    if not isinstance(parsed, list):
        return None, "Expected a JSON array of servers"
    servers = load_servers(text)
    if len(servers) != len(parsed):
        return None, "Every server needs a name and a url; a name may not contain __"
    return json.dumps(parsed, ensure_ascii=False), None


DESCRIPTIONS: dict[str, str] = {
    "VIDEO_UNDERSTAND_MODE": "How a clip is understood: auto, wemm or frames",
    "VIDEO_WEMM_MIN_VRAM_MB": "Card memory from which auto prefers the WeMM sidecar (MB)",
    "VIDEO_FRAMES_COUNT": "Stills taken from a clip on the frames path",
    "VIDEO_UPLOAD_TARGET_MB": "An uploaded clip heavier than this is re-encoded (MB)",
    "VIDEO_UPLOAD_MAX_WIDTH": "An uploaded clip wider than this is re-encoded (pixels)",
    "VIDEO_UPLOAD_MAX_SECONDS": "An uploaded clip is cut at this length (seconds)",
    "VIDEO_TRANSCRIPT_MAX_SECONDS": "How much of a clip's soundtrack is transcribed (seconds)",
    "MAX_CHUNKED_UPLOAD_MB": "Largest clip accepted through the chunked upload (MB)",
    "TAVILY_ENABLED": "Use the per-user Tavily key before the local search engine",
    "TAVILY_API_URL": "Tavily API base URL",
    "TAVILY_TIMEOUT": "Tavily search request timeout (seconds)",
    "TAVILY_USAGE_TIMEOUT": "Timeout for the Tavily quota lookup (seconds)",
    "TAVILY_MAX_RESULTS": "Maximum results requested from Tavily",
    "TAVILY_SEARCH_DEPTH": "Tavily depth: basic, advanced, fast or ultra-fast",
    "TAVILY_ADMIN_CACHE_TTL": "How long an answered quota lookup is reused (seconds)",
    "TAVILY_NEGATIVE_CACHE_TTL": "How long an unreachable quota endpoint is remembered (seconds)",
    "SEARXNG_URL": "Local SearXNG base URL",
    "SEARXNG_TIMEOUT": "SearXNG request timeout (seconds)",
    "SEARXNG_MAX_RESULTS": "Maximum results requested from SearXNG",
    "SEARXNG_MAX_RESULTS_CHARS": "Characters of search context passed to the model",
    "CRAWL_ENABLED": "Enable the Crawl4AI page reader and site crawler",
    "CRAWLER_URL": "Crawl4AI service URL",
    "CRAWL_API_TOKEN": "Bearer token for the Crawl4AI service",
    "CRAWL_MAX_PAGES": "Maximum pages per crawl",
    "CRAWL_MAX_DEPTH": "Maximum link depth per crawl",
    "CRAWL_TIMEOUT_S": "Whole-crawl wall-clock limit (seconds)",
    "CRAWL_PAGE_TIMEOUT_S": "Single page fetch timeout (seconds)",
    "CRAWL_MAX_PAGE_CHARS": "Characters kept per crawled page",
    "CRAWL_MAX_TOTAL_CHARS": "Characters kept across the whole crawl",
    "NET_TOOLS_ENABLED": "Offer the network diagnostics tools to users who were granted them",
    "NETDIAG_URL": "Network diagnostics service URL",
    "NETDIAG_API_TOKEN": "Bearer token for the network diagnostics service",
    "DOCLING_ENABLED": "Use the Docling sidecar for structured PDF and DOCX extraction",
    "DOCLING_URL": "Docling sidecar URL; empty disables structured extraction",
    "DOCLING_API_TOKEN": "Bearer token for the Docling sidecar",
    "DOCLING_TIMEOUT_S": "One Docling conversion timeout (seconds)",
    "DOCLING_MAX_FILE_MB": "Largest file the Docling sidecar accepts (MB)",
    "CODE_INTERPRETER_ENABLED": "Offer the run_python tool in chat",
    "CODE_INTERPRETER_URL": "Code interpreter sidecar URL; empty disables it",
    "CODE_INTERPRETER_API_TOKEN": "Bearer token for the code interpreter sidecar",
    "CODE_INTERPRETER_TIMEOUT_S": "One Python run timeout (seconds)",
    "CODE_INTERPRETER_DAILY_RUNS": "Python runs one account may execute per day (0 = unlimited)",
    "CRAWL_CONCURRENCY": "Parallel crawl requests",
    "CRAWLER_IDLE_TIMEOUT_S": "Stop the Crawl4AI container after this many idle seconds (0 = never)",
    "RAG_MAX_RESULTS_CHARS": "Characters of document context passed to the model",
    "QDRANT_URL": "Qdrant vector database URL",
    "QDRANT_API_KEY": "Qdrant API key (optional)",
    "RAG_CHUNK_SIZE": "Characters per indexed chunk",
    "RAG_CHUNK_OVERLAP": "Characters shared by neighbouring chunks",
    "RAG_CHUNK_STRATEGY": "Chunking strategy: fixed or recursive",
    "RAG_HYBRID_ENABLED": "Merge dense vector and full-text retrieval with reciprocal rank fusion",
    "RAG_HYBRID_CANDIDATES": "Candidates each retriever returns before fusion",
    "RAG_RRF_K": "Reciprocal rank fusion constant",
    "RAG_RERANK_ENABLED": "Reorder the top candidates with the CPU cross-encoder",
    "RAG_RERANK_CANDIDATES": "How many top candidates the reranker reorders",
    "RAG_RERANK_TIMEOUT": "Reranker request timeout (seconds)",
    "RAG_TOP_K": "Chunks retrieved per document query",
    "RAG_CONTEXT_PERCENT": "Manual cap on the documents' share of the window (0 = derived from the window and the corpus)",
    "OCR_TIME_BUDGET_S": "Time budget for scanned-PDF OCR (seconds, 0 = unlimited)",
    "INDEX_DAILY_LIMIT": "Documents one account may index per day (0 = unlimited)",
    "OCR_DAILY_PAGES": "Scanned pages one account may run through vision OCR per day (0 = unlimited)",
    "MAX_DOCUMENT_SIZE_MB": "Largest document a user may upload (MB)",
    "MAX_DOCUMENTS_PER_USER": "Documents per user, also the folder limit",
    "MAX_DOCUMENTS_STORAGE_MB": "Total document storage per user (MB)",
    "MAX_UPLOAD_STORAGE_MB": "Default upload limit per user (MB), overridable in Users",
    "MAX_EXTENSION_LENGTH": "Longest accepted file extension",
    "MAX_CONTENT_LENGTH_MB": "Largest accepted HTTP request body (MB)",
    "MUSIC_URL": "Address of the music sidecar (empty disables music)",
    "MUSIC_TIMEOUT_S": "Time budget for one song (seconds)",
    "MUSIC_MODEL": "DiT model the sidecar renders with",
    "MUSIC_LM_MODEL": "Language model that plans the song",
    "MUSIC_DEFAULT_DURATION_S": "Song length when the lyrics do not decide it (seconds)",
    "MUSIC_MAX_DURATION_S": "Longest accepted song (seconds)",
    "MUSIC_FORMAT": "Output format: wav, mp3, flac, opus or aac",
    "MUSIC_TAKES": "Render two takes and keep the one with the better lyric recall (2 = on)",
    "VOICE_ISOLATION_ENABLED": "Clean a recording on request",
    "VOICE_ISOLATION_URL": "Address of the voice-isolation sidecar (empty disables it)",
    "VOICE_ISOLATION_TIMEOUT_S": "Time budget for one isolated file (seconds)",
    "VOICE_ISOLATION_MAX_MB": "Largest file the sidecar accepts (MB)",
    "VOICE_ISOLATION_MAX_MINUTES": "Hard ceiling of the sidecar (minutes)",
    "VOICE_ISOLATION_ACTION_MAX_SECONDS": "Longest recording the isolate action accepts (seconds)",
    "VOICE_ISOLATION_HEALTH_TTL_S": "How long an availability answer is trusted (seconds)",
    "VOICE_ISOLATION_VRAM_MB": "VRAM the isolation call reserves (MB); 0 derives it from the render chunk",
    "VOICE_ISOLATION_CHUNK_SECONDS": "Render chunk for isolation in seconds (0 = checkpoint default of 8 s)",
    "VOICE_ISOLATION_OVERLAP_SECONDS": "Chunk crossfade for isolation in seconds (0 = checkpoint default of 2 s)",
    "STEM_SEPARATION_URL": "Demucs sidecar URL; empty disables stem separation",
    "STEM_SEPARATION_ENABLED": "Offer the separate_stems tool (1/0)",
    "STEM_MAX_MINUTES": "Longest recording the separator accepts (minutes)",
    "STEM_SEPARATION_TIMEOUT_S": "How long one separation may take (seconds)",
    "SVG_TRACE_URL": "Unlimited-SVG sidecar URL; empty disables image tracing",
    "SVG_TRACE_ENABLED": "Offer the image_to_svg tool (1/0)",
    "SVG_TRACE_TIMEOUT_S": "How long one image trace may take (seconds)",
    "SVG_TRACE_MAX_TOKENS": "Token ceiling for one traced SVG",
    "SVG_TRACE_DEADLINE_S": "Wall-clock limit for one trace; a photo stops here",
    "SVG_TRACE_HEALTH_TTL_S": "How long an SVG tracer availability answer is trusted (seconds)",
    "SVG_TRACE_IDLE_TIMEOUT_S": "Stop the SVG tracing container after this many idle seconds (0 = never)",
    "VOICE_ISOLATION_FORMAT": "Format of the cleaned file: mp3 or wav",
    "VOICE_ISOLATION_DAILY_MINUTES": "Daily recording minutes one account may clean (0 disables the ceiling)",
    "VOICE_DIALOG_ENABLED": "Enable the voice dialog in the web chat",
    "VOICE_DIALOG_HISTORY_MESSAGES": "Recent session messages included in the compact voice prompt (0 = none)",
    "VOICE_DIALOG_HISTORY_MSG_CHARS": "Per-message character cap for the bounded voice history",
    "VOICE_DIALOG_MAX_TOKENS": "Approximate answer token budget for one spoken reply",
    "VOICE_DIALOG_MAX_SECONDS": "Client-side recording cap for one voice-dialog turn (seconds)",
    "TASKS_ENABLED": "Enable background tasks",
    "TASK_TOTAL_BUDGET_S": "Pure execution budget per task (seconds)",
    "TASK_MAX_STEPS": "Hard ceiling on the plan length",
    "TASK_MAX_REVISIONS": "Accepted plan rewrites per task",
    "TASK_REPLAN_EVERY_N": "Passing media steps between plan reviews",
    "TASK_STEP_MAX_ATTEMPTS": "Attempts per step, verification included",
    "TASK_STEP_MAX_REPAIRS": "Local edits after each generation attempt",
    "TASK_STEP_REDO_MAX": "Redo passes for a rejected step",
    "TASK_QUIET_PERIOD_S": "Chat-free window before a step may run (seconds)",
    "TASK_POLL_INTERVAL_S": "Executor cycle interval (seconds)",
    "TASK_SUBTASK_POLL_CYCLES": "Executor cycles between media subtask checks",
    "TASK_SUBTASK_ALIVE_UNKNOWN_MAX": "How long an unknown subtask state is tolerated",
    "TASK_CONTINUITY_ENABLED": "Build a visual continuity sheet for image series",
    "TASK_CONTINUITY_MAX_CHARS": "Characters kept in the continuity sheet",
    "TASK_VRAM_WAIT_S": "VRAM wait before a task step gives up (seconds)",
    "LLAMACP_BACKEND": "LLM backend: llama-swap or direct llama.cpp",
    "LLAMA_SWAP_URL": "llama-swap API URL",
    "LLAMACPP_URL": "Direct llama.cpp API URL",
    "CONTEXT_HISTORY_PERCENT": "Manual cap on the conversation share of the window (0 = derived from what the session holds)",
    "CONTEXT_SAFETY_MARGIN": "Tokens reserved below the context limit",
    "TEMPLATE_OVERHEAD_TOKENS": "Minimum tokens reserved for the prompt template (the measured prompt wins when larger)",
    "TOKEN_CHARS": "Fallback characters per token for model types without a coefficient",
    "IMAGE_TOKENS_PER_IMAGE": "Tokens charged for one attached image",
    "MEDIA_CONTEXT_CHARS": "Characters of media descriptions kept in context",
    "ROUTER_CONTEXT_MESSAGES": "Recent messages passed to the router",
    "ROUTER_CONTEXT_MSG_CHARS": "Characters per message passed to the router",
    "ROUTER_SLM_FACTS": "Long-term facts passed to the router",
    "KERNEL_ENABLED": "Route through the request kernel (one JSON decision) instead of the marker router",
    "KERNEL_CONSTRAINED": "Ask the server for a JSON-object reply from the request kernel",
    "KERNEL_STRICT_SCHEMA": "Ask for a schema-constrained reply from the request kernel",
    "SERVICE_RETRY_ATTEMPTS": "Startup health-check attempts per service",
    "SERVICE_RETRY_DELAY": "Delay between startup health checks (seconds)",
    "VRAM_WAIT_TIMEOUT_S": "How long to wait for VRAM to free (seconds)",
    "SD_WRAPPER_URL": "Image generation wrapper URL",
    "SD_MODEL_TYPE": "Model used for image generation",
    "SD_EDIT_MODEL_TYPE": "Model used for image editing",
    "SD_CPP_TIMEOUT": "Image generation timeout (seconds)",
    "SD_CPP_DEFAULT_WIDTH": "Default image width (pixels)",
    "SD_CPP_DEFAULT_HEIGHT": "Default image height (pixels)",
    "SD_CPP_DEFAULT_STEPS": "Default diffusion steps",
    "SD_CPP_DEFAULT_CFG_SCALE": "Default classifier-free guidance scale",
    "VIDEO_BACKEND": "Video backend (ltx or wan)",
    "LTX_VIDEO_WRAPPER_URL": "LTX-Video wrapper URL",
    "LTX_VIDEO_MODEL": "LTX-Video model file",
    "LTX_VIDEO_TIMEOUT": "LTX-Video generation timeout (seconds)",
    "WAN_VIDEO_URL": "Wan video wrapper URL (sd.cpp container)",
    "WAN_VIDEO_MODEL": "Wan 2.2 model file",
    "WAN_VIDEO_TIMEOUT": "Wan generation timeout (seconds)",
    "WAN_VIDEO_STEPS": "Wan denoising steps (4 for Turbo)",
    "WAN_VIDEO_CFG_SCALE": "Wan classifier-free guidance scale",
    "WAN_VIDEO_FLOW_SHIFT": "Wan flow shift",
    "WAN_VIDEO_ALLOW_CPU": "Allow Wan video generation on a CPU-only host",
    "MAX_IMAGE_SIZE": "Largest single image side (pixels)",
    "MAX_IMAGE_SIZE_MB": "Largest image upload (MB)",
    "MAX_IMAGE_SIZE_MULTI": "Side limit when several images are attached",
    "MAX_IMAGE_WIDTH": "Maximum accepted image width",
    "MAX_IMAGE_HEIGHT": "Maximum accepted image height",
    "MAX_CHAT_IMAGES": "Images per chat message",
    "MAX_CHAT_AUDIO": "Audio attachments per chat message",
    "MAX_SOUNDTRACK_SIZE_MB": "Largest audio file accepted as a video soundtrack (MB)",
    "MEDIA_STILL_MAX_SECONDS": "Longest video built from a still picture (seconds)",
    "MEDIA_MUX_TIMEOUT_S": "ffmpeg mux timeout for a clip and its soundtrack (seconds)",
    "MAX_AUDIO_SIZE_MB": "Largest audio upload (MB)",
    "MAX_AUDIO_DURATION_SECONDS": "Longest audio accepted for transcription (seconds; 0 = unlimited)",
    "WEMM_VIDEO_ENABLED": "Let a chat message with a clip be analysed (WeMM-Video sidecar)",
    "WEMM_VIDEO_URL": "WeMM-Video sidecar URL",
    "WEMM_VIDEO_TIMEOUT_S": "One video analysis timeout (seconds)",
    "WEMM_VIDEO_MAX_SECONDS": "Longest clip accepted (seconds)",
    "WEMM_VIDEO_MAX_FRAMES": "Frame ceiling for one analysis",
    "WEMM_VIDEO_FPS": "Frames sampled per second",
    "WEMM_VIDEO_CONTEXT": "Context window for the WeMM runtime",
    "WEMM_VIDEO_THREADS": "CPU threads (0 = the runtime default)",
    "WEMM_VIDEO_VRAM_MB": "VRAM reserved on a GPU host (MB)",
    "WEMM_VIDEO_HEALTH_TTL_S": "How long an availability answer is trusted",
    "MAX_VOICE_SIZE_MB": "Largest voice message (MB)",
    "GRAPH_RAG_ENABLED": "Use the knowledge graph in retrieval",
    "GRAPH_AUTO_EXTRACT": "Extract entities while idle (auto: on for a GPU host)",
    "GRAPH_EXTRACT_MODEL": "Model that extracts entities (multimodal or reasoning)",
    "GRAPH_HOPS": "Traversal depth around the seeds",
    "GRAPH_MAX_SEEDS": "Entities seeded per question",
    "GRAPH_MAX_EDGES": "Relations turned into retrieval candidates",
    "GRAPH_SHARE": "Share of the evidence budget the graph may take",
    "GRAPH_SECTION_TOKENS": "Cap for the graph block in the prompt",
    "GRAPH_MAX_NODES": "Node cap of one graph API response",
    "GRAPH_DOC_SIMILARITY": "Cosine threshold for a document-to-document edge",
    "GRAPH_DOC_NEIGHBOURS": "Document edges kept per document",
    "RLM_ENABLED": "Enable deep analysis",
    "RLM_ACTOR_MODEL": "Model driving the analysis loop",
    "RLM_MAX_STEPS": "Hard ceiling on analysis steps",
    "RLM_TASK_TIMEOUT": "Wall-clock limit (0 = derived from the step budget)",
    "RLM_CODE_TIMEOUT": "Sandbox execution limit (seconds)",
    "RLM_OBS_TRUNC": "Characters kept per observation",
    "RLM_SUB_MAX_TOKENS": "Tokens per sub-model call",
    "RLM_WEB_MAX_FETCHES": "Web lookups per analysis",
    "RLM_MAX_CORPUS_CHARS": "Largest corpus accepted (characters)",
    "PIPER_URL": "Piper TTS service URL",
    "PIPER_TIMEOUT": "Piper synthesis timeout (seconds)",
    "KOKORO_URL": "Kokoro TTS service URL",
    "KOKORO_TIMEOUT": "Kokoro synthesis timeout (seconds)",
    "WHISPER_API_URL": "Whisper speech-recognition URL",
    "WHISPER_GPU": "Run Whisper transcription on the GPU",
    "WHISPER_VRAM_MB": "VRAM budget for the Whisper container (MB)",
    "WHISPER_API_TIMEOUT": "Transcription timeout (seconds)",
    "WHISPER_IDLE_TIMEOUT_S": "Stop the Whisper container after this many idle seconds (0 = never)",
    "MEMORY_EMBED_URL": "Memory embedding sidecar URL",
    "MEMORY_EMBED_TIMEOUT_S": "Memory embedding timeout (seconds)",
    "SLM_RECALL_LIMIT": "Facts recalled per message",
    "SLM_SIMILARITY_THRESHOLD": "Minimum similarity for a recalled fact",
    "SLM_AUTO_EXTRACT": "Automatic fact extraction mode (auto, on, off)",
    "SLM_MIN_RECALL_SCORE": "Minimum recall score for non-profile facts",
    "SLM_ADAPTIVE_RECALL": "Adaptive memory recall threshold (relative to the query)",
    "SLM_ADAPTIVE_FLOOR": "Minimum score for a recalled fact (adaptive floor)",
    "SLM_ADAPTIVE_RATIO": "A recalled fact must reach this share of the best score",
    "SLM_ADAPTIVE_CONTRAST": "Minimum gap between the best recalled fact and the background",
    "SLM_ADAPTIVE_MAX_FACTS": "Most non-profile facts injected per message",
    "MEMORY_EXTRACT_QUIET_S": "Quiet window before fact extraction starts (seconds)",
    "SLM_MIN_CONFIDENCE_FOR_DECAY": "Confidence below which a fact starts decaying",
    "SLM_TEMPORAL_DECAY_DAYS": "Days after which a fact loses weight",
    "MERGE_CONTEXT_SIZE": "Facts considered in one merge pass",
    "MERGE_FACT_MAX_CHARS": "Characters per merged fact",
    "MERGE_MAX_FACTS": "Facts kept per merge batch",
    "MERGE_MAX_FIT_FACTS": "Facts that must fit the model window",
    "SESSION_SUMMARY_MAX_CHARS": "Characters in a rolling session summary",
    "SESSION_SUMMARY_MAX_FETCH": "Messages read when building a summary",
    "SESSION_SUMMARY_MIN_MESSAGES": "Trimmed messages needed before summarizing",
    "HISTORY_SEARCH_LIMIT": "History matches per search",
    "HISTORY_MAX_RESULTS_CHARS": "Characters of history context passed to the model",
    "HISTORY_MAX_MESSAGE_CHARS": "Characters per history message",
    "MAX_HISTORY_MESSAGES": "Messages kept in the conversation window",
    "MESSAGES_DEFAULT_LIMIT": "Messages loaded per session by default",
    "MESSAGES_MAX_LIMIT": "Largest message page the API returns",
    "API_ENABLED": "Enable the public OpenAI-compatible API",
    "API_RATE_LIMIT": "Rate limits, e.g. 120 per minute;5000 per hour",
    "WEB_SEND_RATE_LIMIT": "Web chat message limit, e.g. 30 per minute;600 per hour",
    "LOGIN_RATE_LIMIT": "Login attempts limit, e.g. 5 per minute;30 per hour",
    "API_MAX_CONCURRENT_WAITS": "Synchronous API waiters per instance",
    "API_SYNC_MAX_WAIT": "How long a synchronous request waits (seconds)",
    "API_CORS_ORIGINS": "Allowed origins for /v1, comma separated",
    "REDIS_RESULT_TTL": "How long API results stay in Redis (seconds)",
    "CAMERA_ENABLED": "Enable camera support",
    "CAMERA_API_URL": "Room snapshot service URL",
    "CAMERA_API_TIMEOUT": "Camera service timeout (seconds)",
    "CAMERA_CHECK_INTERVAL": "Camera availability check interval (seconds)",
    "CAMERA_API_KEY": "Shared API key of the room snapshot service",
    "CAMERA_MCP_URL": "Camera MCP server URL (agent mode)",
    "MCP_ENABLED": "Offer tools from the configured MCP servers to the chat model (applies immediately)",
    "MCP_TIMEOUT_S": "Timeout for one MCP request (seconds)",
    "MCP_SERVERS": "Configured MCP servers: a JSON array of {name, url, token, allow} (applies immediately)",
    "SCHEDULER_MISSED_REMINDER": (
        "A reminder missed while the server was down: all of them, only the last one, or none"
    ),
    "SCHEDULER_MISSED_ACTION": (
        "An action missed while the server was down: all of them, only the last one, or none"
    ),
    "SCHEDULER_CATCHUP_MAX": (
        "The most firings one catch-up delivers; past it only the newest arrives, with how many were skipped"
    ),
    "SCHEDULER_ACTION_LEAD_MIN": (
        "Minutes before its target an action is queued, so its answer is ready on time; this"
        " is the floor and the answer when there is no history to measure"
    ),
    "SCHEDULER_ADAPTIVE_LEAD": (
        "Queue an action ahead by the median of its own recent completed runs instead of the"
        " fixed lead"
    ),
    "SCHEDULER_LEAD_MARGIN_S": "Seconds added to that median before converting it to whole minutes",
    "SCHEDULER_LEAD_MAX_MIN": "The largest lead the measured history may ask for, in minutes",
    "SCHEDULER_MAX_LATENESS_MIN": (
        "Minutes after its target a run that never started is cancelled with a short notice"
    ),
    "SCHEDULER_WEBHOOK_URL": "Fallback destination when an account has no webhook of its own (empty disables)",
    "SCHEDULER_WEBHOOK_SECRET": "Secret used to sign the webhook body (X-FLAI-Signature, sha256=...)",
    "SCHEDULER_GRACE_MIN": "Minutes late before a firing counts as missed rather than on time",
    "SCHEDULER_RUN_ROUNDS": "How many model rounds one action may spend before it must answer",
    "SCHEDULER_RUN_TIMEOUT_S": "Seconds one action may run before it stops; checked before each round",
    "SCHEDULER_ACTION_MIN_MINUTES": (
        "The smallest step between two runs of a recurring action (5 on a GPU host, 15 on a CPU-only one)"
    ),
    "SCHEDULER_ENABLED": "Deliver scheduled reminders and actions at all",
    "DEPTH_LEVEL": "How much work one task request may spend: min, norm or max (applies after a restart)",
    "VRAM_CO_RESIDENCY": "Keep residents that fit next to a new model (auto) or unload everything (off)",
    "VRAM_HEADROOM_MB": "VRAM kept free for prefill buffers when deciding what to unload",
    "VRAM_FIT_PERCENT": "Share of the card a model may fill and still count as fitting (percent)",
    "RAM_RESERVE_MB": "RAM kept free for the OS before an idle model is unloaded for a service",
    "CPU_RAM_RESERVE_MB": "RAM kept free on a CPU-only host when deciding whether both big models fit",
    "CPU_REASONING_TTL": "CPU-only hosts: idle seconds before the reasoning model releases its RAM",
    "LTX_VIDEO_VRAM_MB": "VRAM budget assumed for the LTX video pipeline when it is not measured",
    "LTX_VIDEO_CPU_TIME_BUDGET_S": "CPU-only LTX generation budget in seconds (0 = 85 percent of the timeout)",
    "WAN_VIDEO_CPU_TIME_BUDGET_S": "CPU-only Wan generation budget in seconds (0 = 85 percent of the timeout)",
    "DEPTH_VERIFY": "When a step is checked: each, final or off (applies after a restart)",
    "CAMERA_SNAPSHOT_WIDTH": "Preview width requested from the camera service (pixels)",
    "CAMERA_PREVIEW_WORKERS": "Parallel camera captures per preview refresh",
    "CAMERA_ALL_ROOMS_MAX": "Snapshots one \"check every room\" request may take",
    "CAMERA_ANALYSIS_WIDTH": "Snapshot width the vision model reads in chat (384 px previews are too small)",
    "TIMEZONE": "IANA timezone used for dates and monitoring",
    "HUGGINGFACE_TOKEN": "Token for gated Hugging Face repositories",
    "MODEL_HUB_MAX_FILE_GB": "Largest model file the Hub may download (GB)",
    "MODEL_HUB_FREE_MARGIN_GB": "Free disk margin kept after a download (GB)",
    "MODEL_HUB_SEARCH_LIMIT": "Results per Hugging Face search",
    "MODEL_HUB_TIMEOUT_S": "Download timeout (seconds)",
    "QUEUE_MAX_WAIT_TIME": "Largest queue wait before a task is rejected (seconds)",
    "GPU_BUDGET_MINUTES_PER_DAY": "Daily GPU minutes per account across media and isolation (0 disables)",
    "DEBUG_API_ENABLED": "Expose the debug endpoints",
    "DEBUG_TOKEN_ESTIMATION": "Log token-estimation details",
}
