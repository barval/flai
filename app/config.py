# app/config.py
# Configuration loader for FLAI application
import os
import time
from datetime import timedelta
from typing import Any

import pytz
from dotenv import load_dotenv
from pytz.exceptions import UnknownTimeZoneError

load_dotenv()

APP_VERSION = "14.3"


def setting(name: str, default: Any = None) -> Any:
    """Read a setting the admin panel may override.

    Order: the running app's config (which already carries the database
    override), then the environment, then ``default``. Callers that run both
    inside a request/worker context and outside one — ResourceManager, the
    llama-swap generator, the CLI — use this instead of ``os.getenv`` so a value
    saved in the panel actually reaches them.
    """
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            value = current_app.config.get(name)
            if value is not None:
                return value
    except Exception:  # noqa: BLE001 — no Flask at all: fall through to the environment
        pass
    return os.getenv(name, default)


def graph_auto_extract_enabled(app=None) -> bool:
    """Whether a freshly indexed document is queued for graph extraction.

    ``auto`` follows the platform: extraction is one call per chunk on the
    resident model, which is affordable on a GPU host and would run for days on
    a CPU-only one.
    """
    if app is not None and app.config.get("GRAPH_AUTO_EXTRACT") is not None:
        mode = str(app.config.get("GRAPH_AUTO_EXTRACT")).strip().lower()
    else:
        mode = str(setting("GRAPH_AUTO_EXTRACT", "auto")).strip().lower()
    if mode in ("on", "true", "1", "yes"):
        return True
    if mode in ("off", "false", "0", "no"):
        return False
    platform = ""
    try:
        if app is not None:
            platform = str(app.config.get("FLAI_PLATFORM") or "")
    except Exception:  # noqa: BLE001 — a missing config is not a failure here
        platform = ""
    if not platform:
        platform = str(setting("FLAI_PLATFORM", "") or "")
    return platform.strip().lower() != "cpu"


def resolve_action_floor(platform: str, configured: int) -> int:
    """The smallest step between two runs of a recurring action.

    Work costs a planning loop and the GPU: five minutes apart on a GPU host, fifteen on a
    CPU-only one where the same loop would occupy the machine all day. An explicit value
    wins over the platform.
    """
    if configured > 0:
        return configured
    return 15 if str(platform or "").strip().lower() == "cpu" else 5


def load_config(app):
    app.config["APP_VERSION"] = APP_VERSION
    """Load all variables from .env into Flask config."""
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")
    if not app.config["SECRET_KEY"]:
        raise ValueError("SECRET_KEY must be set in .env file")
    app.config["JSON_AS_ASCII"] = False
    # Kept in MB (what the panel shows) AND in bytes (what Flask reads), so a
    # value saved in the panel reaches Flask through refresh_derived().
    app.config["MAX_CONTENT_LENGTH_MB"] = int(os.getenv("MAX_CONTENT_LENGTH_MB", "256"))
    # A clip sent in 8 MB pieces (app/routes/uploads.py) may be far larger than
    # one request body; only the re-encoded copy is stored.
    app.config["MAX_CHUNKED_UPLOAD_MB"] = int(os.getenv("MAX_CHUNKED_UPLOAD_MB", 2048))
    app.config["MAX_CONTENT_LENGTH"] = app.config["MAX_CONTENT_LENGTH_MB"] * 1024 * 1024
    app.config["TIMEZONE_STR"] = os.getenv("TIMEZONE")
    app.config["REDIS_URL"] = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    app.config["DEBUG_API_ENABLED"] = os.getenv("DEBUG_API_ENABLED", "false").lower() == "true"

    # Database configuration (PostgreSQL required)
    app.config["DATABASE_URL"] = os.getenv("DATABASE_URL")

    # llama.cpp server settings
    app.config["LLAMACPP_URL"] = os.getenv("LLAMACPP_URL")
    app.config["LLAMACP_BACKEND"] = os.getenv("LLAMACP_BACKEND", "llama-swap")
    # Compute platform override (nvidia | amd | intel | cpu) — detected
    # automatically when empty; see app/platform_detect.py
    app.config["FLAI_PLATFORM"] = os.getenv("FLAI_PLATFORM", "")
    app.config["LLAMA_SWAP_URL"] = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
    # How long ensure_vram_for waits for a busy GPU before it gives up
    # (one 12 GB load/unload cycle can outlive a 15 s deadline).
    app.config["VRAM_WAIT_TIMEOUT_S"] = int(os.getenv("VRAM_WAIT_TIMEOUT_S", "120"))
    # stable-diffusion.cpp settings (uses sd-wrapper HTTP API)
    app.config["SD_MODEL_TYPE"] = os.getenv("SD_MODEL_TYPE", "z_image_turbo")
    app.config["SD_EDIT_MODEL_TYPE"] = os.getenv("SD_EDIT_MODEL_TYPE", "flux-2-klein-4b")
    app.config["SD_WRAPPER_URL"] = os.getenv("SD_WRAPPER_URL", "http://flai-sd:7861")
    app.config["SD_CPP_TIMEOUT"] = int(os.getenv("SD_CPP_TIMEOUT", 900))  # 15 min for editing
    # SD default generation parameters
    app.config["SD_CPP_DEFAULT_WIDTH"] = int(os.getenv("SD_CPP_DEFAULT_WIDTH", 1024))
    app.config["SD_CPP_DEFAULT_HEIGHT"] = int(os.getenv("SD_CPP_DEFAULT_HEIGHT", 1024))
    app.config["SD_CPP_DEFAULT_CFG_SCALE"] = float(os.getenv("SD_CPP_DEFAULT_CFG_SCALE", 1.0))
    app.config["SD_CPP_DEFAULT_STEPS"] = int(os.getenv("SD_CPP_DEFAULT_STEPS", 10))

    # Video backend: "ltx" — LTX-Video 2B distilled (fast, up to 10 s) or
    # "wan" — Wan 2.2 TI2V 5B Turbo (slower, 5 s, better motion and detail).
    # Both are separate containers; the deploy script exposes exactly one.
    app.config["VIDEO_BACKEND"] = os.getenv("VIDEO_BACKEND", "ltx").strip().lower()

    # LTX-Video settings (uses ltx-wrapper HTTP API)
    app.config["LTX_VIDEO_WRAPPER_URL"] = os.getenv("LTX_VIDEO_WRAPPER_URL")
    app.config["LTX_VIDEO_MODEL"] = os.getenv("LTX_VIDEO_MODEL", "ltxv-2b-0.9.8-distilled")
    app.config["LTX_VIDEO_TIMEOUT"] = int(os.getenv("LTX_VIDEO_TIMEOUT", 600))
    # CPU-only hosts: the wall-clock budget a generation may spend, 0 = 85 % of
    # the timeout. Read by modules/video.py through the app config so the panel
    # can change it.
    app.config["LTX_VIDEO_CPU_TIME_BUDGET_S"] = int(os.getenv("LTX_VIDEO_CPU_TIME_BUDGET_S", "0"))

    # Wan 2.2 TI2V 5B settings (uses the sd-wrapper video endpoint, same
    # container as image generation). Defaults are the Turbo preset measured
    # on a 16 GB card: 832×480, 121 frames @ 24 fps (5 s), 4 steps.
    app.config["WAN_VIDEO_URL"] = os.getenv("WAN_VIDEO_URL", "http://flai-sd:7861")
    app.config["WAN_VIDEO_TIMEOUT"] = int(os.getenv("WAN_VIDEO_TIMEOUT", 1800))
    app.config["WAN_VIDEO_MODEL"] = os.getenv("WAN_VIDEO_MODEL", "wan2.2-ti2v-5b-turbo-Q4_K_M.gguf")
    app.config["WAN_VIDEO_STEPS"] = int(os.getenv("WAN_VIDEO_STEPS", 4))
    app.config["WAN_VIDEO_CFG_SCALE"] = float(os.getenv("WAN_VIDEO_CFG_SCALE", 1.0))
    app.config["WAN_VIDEO_FLOW_SHIFT"] = float(os.getenv("WAN_VIDEO_FLOW_SHIFT", 3.0))
    # Wan on a CPU-only host is ~90 minutes for a 5-second clip and needs more
    # RAM than the probe container had — refused by default, opt-in only.
    app.config["WAN_VIDEO_ALLOW_CPU"] = os.getenv("WAN_VIDEO_ALLOW_CPU", "0").strip().lower() in ("1", "true", "yes", "on")

    # Music generation (ACE-Step 1.5 sidecar, MIT). Off unless a URL is set,
    # because the container ships under its own profile `with-music`.
    app.config["MUSIC_URL"] = os.getenv("MUSIC_URL", "").strip()
    app.config["MUSIC_ENABLED"] = bool(app.config["MUSIC_URL"])
    app.config["MUSIC_TIMEOUT_S"] = int(os.getenv("MUSIC_TIMEOUT_S", 900))
    app.config["MUSIC_MODEL"] = os.getenv("MUSIC_MODEL", "acestep-v15-turbo")
    app.config["MUSIC_LM_MODEL"] = os.getenv("MUSIC_LM_MODEL", "acestep-5Hz-lm-0.6B")
    app.config["MUSIC_DEFAULT_DURATION_S"] = int(os.getenv("MUSIC_DEFAULT_DURATION_S", 30))
    app.config["MUSIC_MAX_DURATION_S"] = int(os.getenv("MUSIC_MAX_DURATION_S", 600))
    # ACE-Step writes wav, mp3, flac, opus or aac. mp3 is the default (~1.4 MB
    # per minute); wav is lossless and larger (~11.5 MB per minute).
    app.config["MUSIC_FORMAT"] = os.getenv("MUSIC_FORMAT", "mp3").strip().lower()
    # 2 renders two takes and keeps the one Whisper recalls better. Only a song
    # with lyrics can be scored, and scoring needs the CPU Whisper: on a GPU
    # Whisper the card is already held by the render, so the second take is not
    # attempted. 1 (the default) keeps one render.
    app.config["MUSIC_TAKES"] = int(os.getenv("MUSIC_TAKES", 1))

    # Voice isolation (Inworld Voice Isolator v1, Apache-2.0). A CPU-only sidecar
    # that starts with the voice profiles; an empty URL disables the client and every
    # transcription uses the audio exactly as it arrived.
    app.config["VOICE_ISOLATION_URL"] = os.getenv("VOICE_ISOLATION_URL", "").strip()
    # WeMM-Video: an optional sidecar that watches a clip and answers in text.
    # Empty URL disables it; a chat with a clip then keeps the old behaviour.
    app.config["WEMM_VIDEO_URL"] = os.getenv("WEMM_VIDEO_URL", "").strip()
    app.config["WEMM_VIDEO_ENABLED"] = os.getenv("WEMM_VIDEO_ENABLED", "1").strip().lower() in (
        "1", "true", "yes", "on"
    )
    app.config["WEMM_VIDEO_TIMEOUT_S"] = int(os.getenv("WEMM_VIDEO_TIMEOUT_S", 900))
    app.config["WEMM_VIDEO_MAX_SECONDS"] = int(os.getenv("WEMM_VIDEO_MAX_SECONDS", 120))
    app.config["WEMM_VIDEO_MAX_FRAMES"] = int(os.getenv("WEMM_VIDEO_MAX_FRAMES", 32))
    app.config["WEMM_VIDEO_FPS"] = int(os.getenv("WEMM_VIDEO_FPS", 1))
    app.config["WEMM_VIDEO_CONTEXT"] = int(os.getenv("WEMM_VIDEO_CONTEXT", 32768))
    app.config["WEMM_VIDEO_THREADS"] = int(os.getenv("WEMM_VIDEO_THREADS", 0))
    # Measured peak 7 171 MiB at 32K context; the gate evicts the chat model.
    app.config["WEMM_VIDEO_VRAM_MB"] = int(os.getenv("WEMM_VIDEO_VRAM_MB", 7200))
    app.config["WEMM_VIDEO_HEALTH_TTL_S"] = int(os.getenv("WEMM_VIDEO_HEALTH_TTL_S", 60))
    # Which path answers a clip: auto picks WeMM only when the card can hold it
    # beside the chat model, hybrid uses stills plus a Whisper transcript, off
    # keeps the plain text turn. See app/video_mode.py.
    app.config["VIDEO_UNDERSTAND_MODE"] = os.getenv("VIDEO_UNDERSTAND_MODE", "auto").strip().lower() or "auto"
    app.config["VIDEO_WEMM_MIN_VRAM_MB"] = int(os.getenv("VIDEO_WEMM_MIN_VRAM_MB", 24576))
    app.config["VIDEO_FRAMES_COUNT"] = int(os.getenv("VIDEO_FRAMES_COUNT", 8))
    # An uploaded clip is stored at a usable size, not at phone resolution:
    # re-encoded when it is wider than the cap or heavier than the target, and
    # cut at the seconds ceiling (app/video_prepare.py).
    app.config["VIDEO_UPLOAD_TARGET_MB"] = int(os.getenv("VIDEO_UPLOAD_TARGET_MB", 25))
    # The hybrid path extracts stills at up to 768 px, so a wider stored copy
    # gives the model no extra detail (measured 2026-12-17).
    app.config["VIDEO_UPLOAD_MAX_WIDTH"] = int(os.getenv("VIDEO_UPLOAD_MAX_WIDTH", 768))
    app.config["VIDEO_UPLOAD_MAX_SECONDS"] = int(os.getenv("VIDEO_UPLOAD_MAX_SECONDS", 1800))
    app.config["VIDEO_TRANSCRIPT_MAX_SECONDS"] = int(os.getenv("VIDEO_TRANSCRIPT_MAX_SECONDS", 900))
    app.config["VOICE_ISOLATION_ENABLED"] = os.getenv("VOICE_ISOLATION_ENABLED", "1").strip().lower() in (
        "1", "true", "yes", "on"
    )
    app.config["VOICE_ISOLATION_TIMEOUT_S"] = int(os.getenv("VOICE_ISOLATION_TIMEOUT_S", 7200))
    app.config["VOICE_ISOLATION_MAX_MB"] = int(os.getenv("VOICE_ISOLATION_MAX_MB", 100))
    app.config["VOICE_ISOLATION_MAX_MINUTES"] = int(os.getenv("VOICE_ISOLATION_MAX_MINUTES", 30))
    # The ceiling is a policy choice, not a cost estimate: 300 s is the
    # longest recording people send. The cost is measured (12-20x on CPU,
    # ~0.3x on a card) and the tool states the estimate for the active device.
    app.config["VOICE_ISOLATION_ACTION_MAX_SECONDS"] = int(
        os.getenv("VOICE_ISOLATION_ACTION_MAX_SECONDS", 300)
    )
    # The isolation peak is the render chunk, not the recording: measured
    # 2026-12-04 with a 20 s clip on a 16 GB card — 8 s -> 8 500 MB, 4 s -> 4 782,
    # 2 s -> 3 159, 1 s -> 2 156, 0.5 s -> 1 203. 0 keeps the checkpoint default
    # of 8 s; quality below 2 s has not been listened to, so 8 is what ships.
    # The VRAM key at 0 means "derive from the chunk" (measured table in
    # vram_estimate); an explicit number wins for a card that differs from the
    # reference. The old 2500 MB came from the allocation named in a CUDA OOM.
    # 2 s is the shipped chunk: on real recordings 2026-12-05 the 0.5 s and 1 s
    # outputs were audibly worse, so 2 s is the floor. It costs 3 159 MB instead of
    # 8 500 — the call still evicts the 14.5 GB Qwen4 default, just with less to
    # reload. 0 means "the checkpoint's own 8 s".
    app.config["VOICE_ISOLATION_CHUNK_SECONDS"] = float(os.getenv("VOICE_ISOLATION_CHUNK_SECONDS", 2) or 0)
    app.config["VOICE_ISOLATION_OVERLAP_SECONDS"] = float(os.getenv("VOICE_ISOLATION_OVERLAP_SECONDS", 0) or 0)
    app.config["VOICE_ISOLATION_VRAM_MB"] = int(os.getenv("VOICE_ISOLATION_VRAM_MB", 0))
    app.config["VOICE_ISOLATION_HEALTH_TTL_S"] = int(os.getenv("VOICE_ISOLATION_HEALTH_TTL_S", 60))
    # Demucs sidecar: splits a recording into vocals and accompaniment. CPU-only
    # in the first iteration — the CUDA build needs ~7 GB of a 16 GB card and a
    # GPU gate this task does not take, so it would collide with the chat model.
    app.config["STEM_SEPARATION_URL"] = os.getenv("STEM_SEPARATION_URL", "").strip()
    app.config["STEM_SEPARATION_ENABLED"] = os.getenv("STEM_SEPARATION_ENABLED", "1").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    app.config["STEM_MAX_MINUTES"] = int(os.getenv("STEM_MAX_MINUTES", 15))
    app.config["STEM_SEPARATION_TIMEOUT_S"] = int(os.getenv("STEM_SEPARATION_TIMEOUT_S", 3600))
    # Unlimited-SVG sidecar: redraws a raster image as editable SVG. CPU-only in the
    # first iteration — the encoder allocates ~1.2 GB of CUDA and the card belongs to
    # the chat model; measured 11.7 s for a small diagram on the CPU.
    app.config["SVG_TRACE_URL"] = os.getenv("SVG_TRACE_URL", "").strip()
    app.config["SVG_TRACE_ENABLED"] = os.getenv("SVG_TRACE_ENABLED", "1").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    app.config["SVG_TRACE_TIMEOUT_S"] = int(os.getenv("SVG_TRACE_TIMEOUT_S", 900))
    app.config["SVG_TRACE_MAX_TOKENS"] = int(os.getenv("SVG_TRACE_MAX_TOKENS", 12000))
    # A photo the tracer cannot outline generates until the token ceiling; the
    # deadline ends the read and the closed stream cancels the generation.
    app.config["SVG_TRACE_DEADLINE_S"] = int(os.getenv("SVG_TRACE_DEADLINE_S", 180))
    app.config["SVG_TRACE_HEALTH_TTL_S"] = int(os.getenv("SVG_TRACE_HEALTH_TTL_S", 60))
    # Stop the CPU tracer container after this many idle seconds (0 = never);
    # the next trace starts it again through Docker (cold load ~14 s).
    app.config["SVG_TRACE_IDLE_TIMEOUT_S"] = int(os.getenv("SVG_TRACE_IDLE_TIMEOUT_S", 1800))
    # Five minutes of audio costs 75-100 minutes on the CPU and the sidecar serves
    # one request at a time, so one account gets a daily ceiling in input seconds.
    # 0 disables it.
    app.config["VOICE_ISOLATION_DAILY_MINUTES"] = int(os.getenv("VOICE_ISOLATION_DAILY_MINUTES", 60))
    # mp3 keeps a delivered recording small; wav is lossless and larger.
    app.config["VOICE_ISOLATION_FORMAT"] = os.getenv("VOICE_ISOLATION_FORMAT", "mp3").strip().lower()
    app.config["WAN_VIDEO_CPU_TIME_BUDGET_S"] = int(os.getenv("WAN_VIDEO_CPU_TIME_BUDGET_S", "0"))

    # VRAM and RAM policy. These used to be read with ``os.getenv`` from deep
    # inside ResourceManager and the llama-swap generator, which meant the admin
    # panel could not reach them; every reader now goes through ``setting()``.
    app.config["VRAM_CO_RESIDENCY"] = os.getenv("VRAM_CO_RESIDENCY", "auto").strip().lower()
    app.config["VRAM_HEADROOM_MB"] = int(os.getenv("VRAM_HEADROOM_MB", "1200"))
    # Share of the card a model may fill and still count as "fits in VRAM".
    # 95 fits the measured 131 072 windows on 16 and 24 GB cards; a host with a
    # desktop can lower it in Admin → Settings.
    app.config["VRAM_FIT_PERCENT"] = int(os.getenv("VRAM_FIT_PERCENT", "95"))
    app.config["RAM_RESERVE_MB"] = int(os.getenv("RAM_RESERVE_MB", "1024"))
    app.config["CPU_RAM_RESERVE_MB"] = int(os.getenv("CPU_RAM_RESERVE_MB", "4096"))
    app.config["CPU_REASONING_TTL"] = int(os.getenv("CPU_REASONING_TTL", "60"))
    app.config["LTX_VIDEO_VRAM_MB"] = int(os.getenv("LTX_VIDEO_VRAM_MB", "8500"))

    # Storage quotas (per user)
    app.config["MAX_UPLOAD_STORAGE_MB"] = int(os.getenv("MAX_UPLOAD_STORAGE_MB", 1024))
    app.config["MAX_DOCUMENTS_STORAGE_MB"] = int(os.getenv("MAX_DOCUMENTS_STORAGE_MB", 1024))
    app.config["MAX_DOCUMENTS_PER_USER"] = int(os.getenv("MAX_DOCUMENTS_PER_USER", 1000))

    # Admin Monitoring tab: how long a computed payload stays cached in Redis
    app.config["MONITORING_CACHE_TTL"] = 60

    # Image validation settings (shared)
    app.config["MAX_IMAGE_WIDTH"] = int(os.getenv("MAX_IMAGE_WIDTH", 3840))
    app.config["MAX_IMAGE_HEIGHT"] = int(os.getenv("MAX_IMAGE_HEIGHT", 2160))
    app.config["MAX_IMAGE_SIZE_MB"] = int(os.getenv("MAX_IMAGE_SIZE_MB", 15))
    # 2048 px is where the vision model stops receiving more image tokens;
    # larger inputs cost transfer time and storage without extra detail.
    app.config["MAX_IMAGE_SIZE"] = int(os.getenv("MAX_IMAGE_SIZE", 2048))
    # Multi-image messages: when more than one image is attached, every image is
    # downscaled to this long side first — 4 images × ~1–4K vision tokens must
    # fit small context windows too.
    app.config["MAX_CHAT_IMAGES"] = int(os.getenv("MAX_CHAT_IMAGES", 4))
    # Audio attachments of one chat message or task: a voice message plus audio
    # files, this many audio items in total (1 voice + 3 files, or 4 files).
    app.config["MAX_CHAT_AUDIO"] = int(os.getenv("MAX_CHAT_AUDIO", 4))
    app.config["MAX_IMAGE_SIZE_MULTI"] = int(os.getenv("MAX_IMAGE_SIZE_MULTI", 1024))

    # Document upload settings
    app.config["MAX_DOCUMENT_SIZE_MB"] = int(os.getenv("MAX_DOCUMENT_SIZE_MB", 50))
    app.config["MAX_VOICE_SIZE_MB"] = int(os.getenv("MAX_VOICE_SIZE_MB", 15))
    app.config["MAX_AUDIO_SIZE_MB"] = int(os.getenv("MAX_AUDIO_SIZE_MB", 15))
    # 15 MB of a low-bitrate MP3 can hold more than an hour, so size alone is
    # not a transcription budget. 0 disables the duration ceiling.
    app.config["MAX_AUDIO_DURATION_SECONDS"] = int(os.getenv("MAX_AUDIO_DURATION_SECONDS", 1800))
    # A soundtrack attached to a message is not a voice note: 300 s of mp3
    # does not fit the 15 MB voice/audio cap, and a still-image video is capped here.
    app.config["MAX_SOUNDTRACK_SIZE_MB"] = int(os.getenv("MAX_SOUNDTRACK_SIZE_MB", 25))
    app.config["MEDIA_STILL_MAX_SECONDS"] = int(os.getenv("MEDIA_STILL_MAX_SECONDS", 300))
    app.config["MEDIA_MUX_TIMEOUT_S"] = int(os.getenv("MEDIA_MUX_TIMEOUT_S", 300))

    # Scanned-PDF OCR page budget (chat documents and Documents uploads share it):
    # after this many seconds the collected pages are indexed and the user is
    # notified how far the recognition got.
    app.config["OCR_TIME_BUDGET_S"] = int(os.getenv("OCR_TIME_BUDGET_S", 1800))
    # Optional Docling sidecar: structured Markdown from complex PDF/DOCX files.
    # An empty URL or disabled flag keeps the built-in extractors.
    app.config["DOCLING_ENABLED"] = os.getenv("DOCLING_ENABLED", "false").lower() in ("true", "1", "yes")
    app.config["DOCLING_URL"] = os.getenv("DOCLING_URL", "").strip()
    app.config["DOCLING_API_TOKEN"] = os.getenv("DOCLING_API_TOKEN", "")
    app.config["DOCLING_TIMEOUT_S"] = int(os.getenv("DOCLING_TIMEOUT_S", 300))
    app.config["DOCLING_MAX_FILE_MB"] = int(os.getenv("DOCLING_MAX_FILE_MB", 100))
    # Optional code interpreter sidecar (pandas / matplotlib / openpyxl).
    app.config["CODE_INTERPRETER_ENABLED"] = os.getenv("CODE_INTERPRETER_ENABLED", "false").lower() in (
        "true",
        "1",
        "yes",
    )
    app.config["CODE_INTERPRETER_URL"] = os.getenv("CODE_INTERPRETER_URL", "").strip()
    app.config["CODE_INTERPRETER_API_TOKEN"] = os.getenv("CODE_INTERPRETER_API_TOKEN", "")
    app.config["CODE_INTERPRETER_TIMEOUT_S"] = int(os.getenv("CODE_INTERPRETER_TIMEOUT_S", 60))
    app.config["CODE_INTERPRETER_DAILY_RUNS"] = int(os.getenv("CODE_INTERPRETER_DAILY_RUNS", 100))
    # Daily per-account indexing budget: documents submitted for indexing and
    # pages sent through vision OCR. 0 disables either ceiling. Indexing is the
    # lowest-priority slow-queue work, so chat and media tasks go first.
    app.config["INDEX_DAILY_LIMIT"] = int(os.getenv("INDEX_DAILY_LIMIT", 100))
    app.config["OCR_DAILY_PAGES"] = int(os.getenv("OCR_DAILY_PAGES", 100))

    # Whisper ASR settings
    # Empty means "derive from WHISPER_GPU": the CPU and the GPU ASR containers
    # have different names, because profiles are additive and both can run.
    app.config["WHISPER_API_URL"] = os.getenv("WHISPER_API_URL", "")

    # Timeouts for services (not model-specific, used for HTTP requests)
    # 30 minutes of audio measures ~200-230 s on the reference CPU
    # (RTF 0.11-0.12), so 600 s leaves room for a cold start and a slower host.
    app.config["WHISPER_API_TIMEOUT"] = int(os.getenv("WHISPER_API_TIMEOUT", 600))
    # Stop an idle Whisper container to free its resident model (0 = never).
    app.config["WHISPER_IDLE_TIMEOUT_S"] = int(os.getenv("WHISPER_IDLE_TIMEOUT_S", 1800))

    # Camera settings
    app.config["CAMERA_API_URL"] = os.getenv("CAMERA_API_URL", "http://flai-room-snapshot-api:5000")
    app.config["CAMERA_ENABLED"] = os.getenv("CAMERA_ENABLED", "true").lower() in ("true", "1", "yes")
    app.config["CAMERA_API_TIMEOUT"] = int(os.getenv("CAMERA_API_TIMEOUT", 15))
    app.config["CAMERA_CHECK_INTERVAL"] = int(os.getenv("CAMERA_CHECK_INTERVAL", 30))
    # room-snapshot-api v1.3 authenticates every endpoint with a shared key.
    app.config["CAMERA_API_KEY"] = os.getenv("CAMERA_API_KEY", "")
    # Streamable-HTTP MCP endpoint of the same service (agent-mode seam).
    app.config["CAMERA_MCP_URL"] = os.getenv("CAMERA_MCP_URL", "")
    # Preview thumbnails are captured at this width (the service resizes).
    app.config["CAMERA_SNAPSHOT_WIDTH"] = int(os.getenv("CAMERA_SNAPSHOT_WIDTH", 384))
    # Parallel preview fetches per request (the service captures concurrently).
    app.config["CAMERA_PREVIEW_WORKERS"] = int(os.getenv("CAMERA_PREVIEW_WORKERS", 4))
    # "Check every room" in chat: how many snapshots one request may take.
    app.config["CAMERA_ALL_ROOMS_MAX"] = int(os.getenv("CAMERA_ALL_ROOMS_MAX", 12))
    # Images the vision model reads in the chat camera path: 384 px is a
    # preview, and a cat on the floor is a few pixels at that size.
    app.config["CAMERA_ANALYSIS_WIDTH"] = int(os.getenv("CAMERA_ANALYSIS_WIDTH", 1024))

    # Long-term memory settings (PostgreSQL store + optional CPU embedding sidecar)
    app.config["MEMORY_EMBED_URL"] = os.getenv("MEMORY_EMBED_URL", "")
    app.config["MEMORY_EMBED_TIMEOUT_S"] = float(os.getenv("MEMORY_EMBED_TIMEOUT_S", "10"))
    app.config["SLM_RECALL_LIMIT"] = int(os.getenv("SLM_RECALL_LIMIT", 7))
    app.config["SLM_DATA_DIR"] = "/app/data/slm"

    # SLM Merge settings (background fact cleanup)
    app.config["MERGE_MAX_FACTS"] = int(os.getenv("MERGE_MAX_FACTS", 100))
    app.config["MERGE_CONTEXT_SIZE"] = int(os.getenv("MERGE_CONTEXT_SIZE", 4096))
    app.config["MERGE_FACT_MAX_CHARS"] = int(os.getenv("MERGE_FACT_MAX_CHARS", 120))
    app.config["MERGE_MAX_FIT_FACTS"] = int(os.getenv("MERGE_MAX_FIT_FACTS", 62))

    # SLM rule-based extraction and merge settings
    app.config["SLM_SIMILARITY_THRESHOLD"] = float(os.getenv("SLM_SIMILARITY_THRESHOLD", 0.85))
    # Whisper on the GPU: opt-in profile (see docker-compose.whisper-gpu.yml).
    app.config["WHISPER_GPU"] = os.getenv("WHISPER_GPU", "false").lower() in ("true", "1", "yes")
    app.config["WHISPER_VRAM_MB"] = int(os.getenv("WHISPER_VRAM_MB", "3000"))
    app.config["MEMORY_EXTRACT_QUIET_S"] = int(os.getenv("MEMORY_EXTRACT_QUIET_S", "45"))
    app.config["SLM_AUTO_EXTRACT"] = os.getenv("SLM_AUTO_EXTRACT", "auto")
    app.config["SLM_MIN_RECALL_SCORE"] = float(os.getenv("SLM_MIN_RECALL_SCORE", "0.5"))
    app.config["SLM_ADAPTIVE_RECALL"] = os.getenv("SLM_ADAPTIVE_RECALL", "0")
    app.config["SLM_ADAPTIVE_FLOOR"] = float(os.getenv("SLM_ADAPTIVE_FLOOR", "0.40"))
    app.config["SLM_ADAPTIVE_RATIO"] = float(os.getenv("SLM_ADAPTIVE_RATIO", "0.75"))
    app.config["SLM_ADAPTIVE_CONTRAST"] = float(os.getenv("SLM_ADAPTIVE_CONTRAST", "0.05"))
    app.config["SLM_ADAPTIVE_MAX_FACTS"] = int(os.getenv("SLM_ADAPTIVE_MAX_FACTS", "3"))
    app.config["SLM_TEMPORAL_DECAY_DAYS"] = int(os.getenv("SLM_TEMPORAL_DECAY_DAYS", 90))
    app.config["SLM_MIN_CONFIDENCE_FOR_DECAY"] = float(os.getenv("SLM_MIN_CONFIDENCE_FOR_DECAY", 0.5))

    # Stage-1 turn-based voice dialog (desktop/mobile chat UI + compact LLM path)
    app.config["VOICE_DIALOG_ENABLED"] = os.getenv("VOICE_DIALOG_ENABLED", "true").lower() in (
        "true",
        "1",
        "yes",
    )
    app.config["VOICE_DIALOG_HISTORY_MESSAGES"] = int(os.getenv("VOICE_DIALOG_HISTORY_MESSAGES", 6))
    app.config["VOICE_DIALOG_HISTORY_MSG_CHARS"] = int(os.getenv("VOICE_DIALOG_HISTORY_MSG_CHARS", 400))
    app.config["VOICE_DIALOG_MAX_TOKENS"] = int(os.getenv("VOICE_DIALOG_MAX_TOKENS", 300))
    app.config["VOICE_DIALOG_MAX_SECONDS"] = int(os.getenv("VOICE_DIALOG_MAX_SECONDS", 30))

    # TTS settings (selectable backend — exactly one URL is active in .env)
    app.config["KOKORO_URL"] = os.getenv("KOKORO_URL")
    app.config["KOKORO_TIMEOUT"] = int(os.getenv("KOKORO_TIMEOUT", 60))
    app.config["PIPER_URL"] = os.getenv("PIPER_URL")
    app.config["PIPER_TIMEOUT"] = int(os.getenv("PIPER_TIMEOUT", 30))

    # SearXNG web search settings
    app.config["SEARXNG_URL"] = os.getenv("SEARXNG_URL")
    app.config["SEARXNG_TIMEOUT"] = int(os.getenv("SEARXNG_TIMEOUT", 10))
    app.config["SEARXNG_MAX_RESULTS"] = int(os.getenv("SEARXNG_MAX_RESULTS", 7))
    app.config["SEARXNG_MAX_RESULTS_CHARS"] = int(os.getenv("SEARXNG_MAX_RESULTS_CHARS", 5000))
    app.config["RAG_MAX_RESULTS_CHARS"] = int(os.getenv("RAG_MAX_RESULTS_CHARS", 5000))

    # Tavily web search (optional per-user provider, tried before SearXNG)
    app.config["TAVILY_ENABLED"] = os.getenv("TAVILY_ENABLED", "true").lower() in ("true", "1", "yes")
    app.config["TAVILY_API_URL"] = os.getenv("TAVILY_API_URL", "https://api.tavily.com")
    app.config["TAVILY_TIMEOUT"] = int(os.getenv("TAVILY_TIMEOUT", 20))
    app.config["TAVILY_USAGE_TIMEOUT"] = int(os.getenv("TAVILY_USAGE_TIMEOUT", 8))
    app.config["TAVILY_MAX_RESULTS"] = int(os.getenv("TAVILY_MAX_RESULTS", 7))
    app.config["TAVILY_SEARCH_DEPTH"] = os.getenv("TAVILY_SEARCH_DEPTH", "basic")
    app.config["TAVILY_ADMIN_CACHE_TTL"] = int(os.getenv("TAVILY_ADMIN_CACHE_TTL", 300))
    app.config["TAVILY_NEGATIVE_CACHE_TTL"] = int(os.getenv("TAVILY_NEGATIVE_CACHE_TTL", 60))

    # Web crawler (optional Crawl4AI sidecar; reads pages and deep-studies sites)
    app.config["CRAWL_ENABLED"] = os.getenv("CRAWL_ENABLED", "false").lower() in ("true", "1", "yes")
    app.config["CRAWLER_URL"] = os.getenv("CRAWLER_URL", "http://flai-crawler:11235")
    app.config["CRAWL_API_TOKEN"] = os.getenv("CRAWL_API_TOKEN", "")
    # Stop an idle Crawl4AI container to free its permanent Chromium (0 = never).
    app.config["CRAWLER_IDLE_TIMEOUT_S"] = int(os.getenv("CRAWLER_IDLE_TIMEOUT_S", 1800))

    # Network diagnostics (optional netdiag sidecar; tools granted per user)
    app.config["NET_TOOLS_ENABLED"] = os.getenv("NET_TOOLS_ENABLED", "false").lower() in ("true", "1", "yes")
    app.config["NETDIAG_URL"] = os.getenv("NETDIAG_URL", "http://flai-netdiag:8099")
    app.config["NETDIAG_API_TOKEN"] = os.getenv("NETDIAG_API_TOKEN", "")
    app.config["CRAWL_MAX_PAGES"] = int(os.getenv("CRAWL_MAX_PAGES", 50))
    app.config["CRAWL_MAX_DEPTH"] = int(os.getenv("CRAWL_MAX_DEPTH", 3))
    app.config["CRAWL_TIMEOUT_S"] = int(os.getenv("CRAWL_TIMEOUT_S", 300))
    app.config["CRAWL_PAGE_TIMEOUT_S"] = int(os.getenv("CRAWL_PAGE_TIMEOUT_S", 30))
    app.config["CRAWL_MAX_PAGE_CHARS"] = int(os.getenv("CRAWL_MAX_PAGE_CHARS", 50000))
    app.config["CRAWL_MAX_TOTAL_CHARS"] = int(os.getenv("CRAWL_MAX_TOTAL_CHARS", 1000000))
    app.config["CRAWL_CONCURRENCY"] = int(os.getenv("CRAWL_CONCURRENCY", 2))

    # Tasks subsystem: sliding quiet window after chat activity, 24 h
    # pure-execution budget, step retry attempts, executor poll interval.
    app.config["TASKS_ENABLED"] = os.getenv("TASKS_ENABLED", "1").lower() in ("1", "true", "yes")
    app.config["TASK_QUIET_PERIOD_S"] = int(os.getenv("TASK_QUIET_PERIOD_S", "15"))
    app.config["TASK_TOTAL_BUDGET_S"] = int(os.getenv("TASK_TOTAL_BUDGET_S", "86400"))
    # Scheduler (v13.5): a firing missed while the server was down is governed by the
    # per-kind policy, and these are read on every tick, so a panel change applies
    # without a restart.
    app.config["SCHEDULER_ENABLED"] = os.getenv("SCHEDULER_ENABLED", "1").lower() in ("1", "true", "yes")
    app.config["SCHEDULER_MISSED_REMINDER"] = os.getenv("SCHEDULER_MISSED_REMINDER", "last")
    app.config["SCHEDULER_MISSED_ACTION"] = os.getenv("SCHEDULER_MISSED_ACTION", "last")
    app.config["SCHEDULER_CATCHUP_MAX"] = int(os.getenv("SCHEDULER_CATCHUP_MAX", "20"))
    app.config["SCHEDULER_WEBHOOK_URL"] = os.getenv("SCHEDULER_WEBHOOK_URL", "").strip()
    app.config["SCHEDULER_WEBHOOK_SECRET"] = os.getenv("SCHEDULER_WEBHOOK_SECRET", "").strip()
    app.config["SCHEDULER_GRACE_MIN"] = int(os.getenv("SCHEDULER_GRACE_MIN", "2"))
    # A run takes seconds, so one minute of lead is enough to have the answer ready on time.
    app.config["SCHEDULER_ACTION_LEAD_MIN"] = int(os.getenv("SCHEDULER_ACTION_LEAD_MIN", "1"))
    # Measured, not assumed: the lead follows the median duration of the item's own
    # completed runs plus a margin, capped so one slow day does not redefine the schedule.
    app.config["SCHEDULER_ADAPTIVE_LEAD"] = os.getenv("SCHEDULER_ADAPTIVE_LEAD", "1").lower() in (
        "1",
        "true",
        "yes",
    )
    app.config["SCHEDULER_LEAD_MARGIN_S"] = int(os.getenv("SCHEDULER_LEAD_MARGIN_S", "30"))
    app.config["SCHEDULER_LEAD_MAX_MIN"] = int(os.getenv("SCHEDULER_LEAD_MAX_MIN", "10"))
    app.config["SCHEDULER_RUN_ROUNDS"] = int(os.getenv("SCHEDULER_RUN_ROUNDS", "3"))
    app.config["SCHEDULER_RUN_TIMEOUT_S"] = int(os.getenv("SCHEDULER_RUN_TIMEOUT_S", "180"))
    app.config["SCHEDULER_MAX_LATENESS_MIN"] = int(os.getenv("SCHEDULER_MAX_LATENESS_MIN", "60"))
    # A recurring action is work: five minutes apart on a GPU host, fifteen on a CPU-only
    # one where the same loop would occupy the machine all day. 0 means "decide from the
    # hardware"; any positive value wins.
    platform = str(app.config.get("FLAI_PLATFORM") or "")
    if not platform:
        try:
            from app.platform_detect import get_platform_info

            platform = "cpu" if get_platform_info().accelerator == "none" else "gpu"
        except Exception:  # noqa: BLE001 - an unknown host is treated as a CPU one
            platform = "cpu"
    app.config["SCHEDULER_ACTION_MIN_MINUTES"] = resolve_action_floor(
        platform, int(os.getenv("SCHEDULER_ACTION_MIN_MINUTES", "0") or 0)
    )

    # The depth axis (app/depth.py) supplies the defaults; an explicit key in the
    # environment still wins, so one number can be tuned without a profile.
    from app.depth import depth_defaults

    depth = depth_defaults(os.getenv("DEPTH_LEVEL", "norm"))
    app.config["DEPTH_LEVEL"] = os.getenv("DEPTH_LEVEL", "norm")
    app.config["DEPTH_VERIFY"] = os.getenv("DEPTH_VERIFY", str(depth["DEPTH_VERIFY"]))
    app.config["TASK_STEP_MAX_ATTEMPTS"] = int(os.getenv("TASK_STEP_MAX_ATTEMPTS", str(depth["TASK_STEP_MAX_ATTEMPTS"])))
    # Plan-correction guardrails: a review may not rewrite the plan forever,
    # the plan may not grow without bound, and a passing step only triggers a
    # review every N steps (a failed/skipped step and a fresh user answer always
    # trigger one). The 24 h budget stays the final ceiling.
    app.config["TASK_MAX_REVISIONS"] = int(os.getenv("TASK_MAX_REVISIONS", str(depth["TASK_MAX_REVISIONS"])))
    app.config["TASK_MAX_STEPS"] = int(os.getenv("TASK_MAX_STEPS", str(depth["TASK_MAX_STEPS"])))
    app.config["TASK_REPLAN_EVERY_N"] = int(os.getenv("TASK_REPLAN_EVERY_N", "3"))
    # Media repair: one image edit after every generation attempt (3 + 3 by
    # default) before the best-effort pick of the closest candidate.
    app.config["TASK_STEP_MAX_REPAIRS"] = int(os.getenv("TASK_STEP_MAX_REPAIRS", "3"))
    # A plan review that repeats the failed step's goal verbatim re-opens that
    # step instead of adding a duplicate plan position; this caps the re-opens.
    app.config["TASK_STEP_REDO_MAX"] = int(os.getenv("TASK_STEP_REDO_MAX", "1"))
    # Media steps: total characters of the context handed to the generator.
    # The declared source step gets the leading share (cap - 4000).
    app.config["MEDIA_CONTEXT_CHARS"] = int(os.getenv("MEDIA_CONTEXT_CHARS", "16000"))
    app.config["TASK_POLL_INTERVAL_S"] = int(os.getenv("TASK_POLL_INTERVAL_S", "1"))
    # How many executor cycles a subtask's failed liveness probe may hold the
    # step before it is failed anyway (a broken queue must not wedge a task).
    app.config["TASK_SUBTASK_ALIVE_UNKNOWN_MAX"] = int(os.getenv("TASK_SUBTASK_ALIVE_UNKNOWN_MAX", "3"))
    # How long ONE direct step may wait for a busy GPU before it gives up
    # (the step retries with backoff inside this budget, see runner._call_reasoning).
    app.config["TASK_VRAM_WAIT_S"] = int(os.getenv("TASK_VRAM_WAIT_S", "600"))
    # How many executor cycles a subtask result may stay absent before the
    # poller checks whether its queue worker is still alive (default 10 = 10 s
    # with TASK_POLL_INTERVAL_S=1; exhausted+dead ⇒ step failed, task continues).
    app.config["TASK_SUBTASK_POLL_CYCLES"] = int(os.getenv("TASK_SUBTASK_POLL_CYCLES", "10"))

    # Visual continuity sheet: on/off switch and the sheet's char budget.
    app.config["TASK_CONTINUITY_ENABLED"] = os.getenv("TASK_CONTINUITY_ENABLED", "1").lower() in ("1", "true", "yes")
    app.config["TASK_CONTINUITY_MAX_CHARS"] = int(os.getenv("TASK_CONTINUITY_MAX_CHARS", "2000"))

    # Token estimation settings
    app.config["TOKEN_CHARS"] = int(os.getenv("TOKEN_CHARS", 3))
    # 0 = automatic (history gets what it holds, capped by what is left).
    app.config["CONTEXT_HISTORY_PERCENT"] = int(os.getenv("CONTEXT_HISTORY_PERCENT", 0))

    # NEW: Context safety margin (use only 85% of calculated capacity)
    app.config["CONTEXT_SAFETY_MARGIN"] = float(os.getenv("CONTEXT_SAFETY_MARGIN", 0.85))

    # NEW: Maximum messages to load from history
    app.config["MAX_HISTORY_MESSAGES"] = int(os.getenv("MAX_HISTORY_MESSAGES", 90))

    # Session rolling summary: compresses old history when it no longer fits
    # the context budget, so the conversation thread is preserved.
    app.config["SESSION_SUMMARY_MIN_MESSAGES"] = int(os.getenv("SESSION_SUMMARY_MIN_MESSAGES", 6))
    app.config["SESSION_SUMMARY_MAX_FETCH"] = int(os.getenv("SESSION_SUMMARY_MAX_FETCH", 120))
    app.config["SESSION_SUMMARY_MAX_CHARS"] = int(os.getenv("SESSION_SUMMARY_MAX_CHARS", 1500))

    # Router recent-context digest: a tiny slice of the current session
    # (last N short messages + up to ROUTER_SLM_FACTS long-term facts) given
    # to the classifier so it can separate retrospective questions from
    # live-action requests. Kept small to keep the router fast.
    app.config["ROUTER_CONTEXT_MESSAGES"] = int(os.getenv("ROUTER_CONTEXT_MESSAGES", 6))
    app.config["ROUTER_CONTEXT_MSG_CHARS"] = int(os.getenv("ROUTER_CONTEXT_MSG_CHARS", 240))
    app.config["ROUTER_SLM_FACTS"] = int(os.getenv("ROUTER_SLM_FACTS", 2))

    # Request kernel: one JSON decision (intent, search phrase, sources, tools)
    # instead of marker classification. Off by default so the marker router stays
    # the reference implementation until the kernel is measured against it.
    app.config["KERNEL_ENABLED"] = os.getenv("KERNEL_ENABLED", "0") == "1"
    # Schema-constrained decoding removes a whole class of malformed replies on
    # small models; it is off only for a backend that rejects the field.
    app.config["KERNEL_CONSTRAINED"] = os.getenv("KERNEL_CONSTRAINED", "1") == "1"
    app.config["KERNEL_STRICT_SCHEMA"] = os.getenv("KERNEL_STRICT_SCHEMA", "0") == "1"

    # External MCP servers (see app/mcp_registry.py). Off by default: with no
    # server configured the assistant exposes no tool it did not have before.
    app.config["MCP_ENABLED"] = os.getenv("MCP_ENABLED", "0") == "1"
    # A JSON array: [{"name": "...", "url": "https://host/mcp", "token": "...", "allow": ["tool"]}]
    app.config["MCP_SERVERS"] = os.getenv("MCP_SERVERS", "")
    app.config["MCP_TIMEOUT_S"] = int(os.getenv("MCP_TIMEOUT_S", 10))
    # NEW: Enable token estimation debugging
    app.config["DEBUG_TOKEN_ESTIMATION"] = os.getenv("DEBUG_TOKEN_ESTIMATION", "false").lower() == "true"

    # Qdrant settings for RAG
    app.config["QDRANT_URL"] = os.getenv("QDRANT_URL")
    app.config["QDRANT_API_KEY"] = os.getenv("QDRANT_API_KEY")
    # RAG settings - defaults only, actual values come from DB
    app.config["RAG_CHUNK_SIZE"] = int(os.getenv("RAG_CHUNK_SIZE", 500))
    app.config["RAG_CHUNK_OVERLAP"] = int(os.getenv("RAG_CHUNK_OVERLAP", 50))
    app.config["RAG_CHUNK_STRATEGY"] = os.getenv("RAG_CHUNK_STRATEGY", "fixed")
    app.config["RAG_TOP_K"] = int(os.getenv("RAG_TOP_K", 80))
    # Hybrid retrieval (dense + Russian full-text, fused by RRF) is on by
    # default: measured on a 22-question set it beats dense-only on hit@k,
    # MRR and nDCG (0.909/0.744/0.965 vs 0.864/0.688/0.751).
    app.config["RAG_HYBRID_ENABLED"] = os.getenv("RAG_HYBRID_ENABLED", "true").lower() in ("true", "1", "yes")
    app.config["RAG_HYBRID_CANDIDATES"] = int(os.getenv("RAG_HYBRID_CANDIDATES", 30))
    app.config["RAG_RRF_K"] = int(os.getenv("RAG_RRF_K", 60))
    app.config["RAG_RERANK_ENABLED"] = os.getenv("RAG_RERANK_ENABLED", "false").lower() in ("true", "1", "yes")
    app.config["RAG_RERANK_CANDIDATES"] = int(os.getenv("RAG_RERANK_CANDIDATES", 10))
    app.config["RAG_RERANK_TIMEOUT"] = int(os.getenv("RAG_RERANK_TIMEOUT", 10))
    # 0 = automatic: the share is derived from the window and the measured need
    # (app/context_budget.py). A positive value pins the documents' share.
    app.config["RAG_CONTEXT_PERCENT"] = int(os.getenv("RAG_CONTEXT_PERCENT", 0))

    # Knowledge graph (v13.2). Retrieval stays off until the corpus is built;
    # extraction is automatic only while the instance is idle, and on a CPU-only
    # host it is off by default for the same reason SLM_AUTO_EXTRACT is.
    app.config["GRAPH_RAG_ENABLED"] = os.getenv("GRAPH_RAG_ENABLED", "false").lower() in ("true", "1", "yes")
    app.config["GRAPH_AUTO_EXTRACT"] = os.getenv("GRAPH_AUTO_EXTRACT", "auto").strip().lower()
    app.config["GRAPH_EXTRACT_MODEL"] = os.getenv("GRAPH_EXTRACT_MODEL", "multimodal")
    app.config["GRAPH_HOPS"] = int(os.getenv("GRAPH_HOPS", 2))
    app.config["GRAPH_MAX_SEEDS"] = int(os.getenv("GRAPH_MAX_SEEDS", 8))
    app.config["GRAPH_MAX_EDGES"] = int(os.getenv("GRAPH_MAX_EDGES", 12))
    app.config["GRAPH_SHARE"] = float(os.getenv("GRAPH_SHARE", 0.15))
    app.config["GRAPH_SECTION_TOKENS"] = int(os.getenv("GRAPH_SECTION_TOKENS", 600))
    app.config["GRAPH_MAX_NODES"] = int(os.getenv("GRAPH_MAX_NODES", 1000))
    app.config["GRAPH_DOC_SIMILARITY"] = float(os.getenv("GRAPH_DOC_SIMILARITY", 0.75))
    app.config["GRAPH_DOC_NEIGHBOURS"] = int(os.getenv("GRAPH_DOC_NEIGHBOURS", 8))

    # RAG relevance thresholds (used only if DB doesn't have values)
    app.config["RAG_RELEVANCE_THRESHOLD_DEFAULT"] = 0.3
    app.config["RAG_RELEVANCE_THRESHOLD_REASONING"] = 0.25

    # Conversation history search (history_search tool + [-HISTORY-] route)
    app.config["HISTORY_MAX_RESULTS_CHARS"] = int(os.getenv("HISTORY_MAX_RESULTS_CHARS", 5000))
    app.config["HISTORY_SEARCH_LIMIT"] = int(os.getenv("HISTORY_SEARCH_LIMIT", 5))
    app.config["HISTORY_MAX_MESSAGE_CHARS"] = int(os.getenv("HISTORY_MAX_MESSAGE_CHARS", 20000))

    # Model Hub (admin): search & download GGUF models from Hugging Face
    app.config["MODEL_HUB_MAX_FILE_GB"] = int(os.getenv("MODEL_HUB_MAX_FILE_GB", 40))
    app.config["MODEL_HUB_FREE_MARGIN_GB"] = int(os.getenv("MODEL_HUB_FREE_MARGIN_GB", 4))
    app.config["MODEL_HUB_SEARCH_LIMIT"] = int(os.getenv("MODEL_HUB_SEARCH_LIMIT", 20))
    app.config["MODEL_HUB_TIMEOUT_S"] = int(os.getenv("MODEL_HUB_TIMEOUT_S", 3600))
    app.config["HUGGINGFACE_TOKEN"] = os.getenv("HUGGINGFACE_TOKEN", "").strip()

    # Debug translations
    app.config["DEBUG_TRANSLATIONS"] = os.getenv("DEBUG_TRANSLATIONS", "false").lower() == "true"

    # Debug JS console.log output
    app.config["DEBUG_JS"] = os.getenv("DEBUG_JS", "false").lower() == "true"

    # Upload folder for images and files
    app.config["UPLOAD_FOLDER"] = os.getenv("UPLOAD_FOLDER", "data/uploads")
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    # Documents folder for uploaded documents
    app.config["DOCUMENTS_FOLDER"] = os.getenv("DOCUMENTS_FOLDER", "data/documents")
    os.makedirs(app.config["DOCUMENTS_FOLDER"], exist_ok=True)

    # Admin branding assets (custom logo, Personalization tab)
    app.config["BRANDING_FOLDER"] = os.getenv("BRANDING_FOLDER", "data/branding")
    os.makedirs(app.config["BRANDING_FOLDER"], exist_ok=True)
    # Optional per-installation Web Push VAPID keys (generated on first use)
    app.config["WEB_PUSH_VAPID_FILE"] = os.getenv("WEB_PUSH_VAPID_FILE", "data/web_push_vapid.json")

    # Timezone setup
    if app.config["TIMEZONE_STR"]:
        try:
            app.config["TIMEZONE"] = pytz.timezone(app.config["TIMEZONE_STR"])
            app.logger.info(f"Using timezone: {app.config['TIMEZONE_STR']}")
        except UnknownTimeZoneError:
            app.logger.error(f"Unknown timezone '{app.config['TIMEZONE_STR']}'")
            app.config["TIMEZONE"] = None
    else:
        app.config["TIMEZONE"] = None
        app.logger.error("TIMEZONE not found in .env file")

    # Session cookie settings for CSRF and security
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Secure flag: True only when HTTPS is explicitly enabled
    # When behind HTTPS proxy (nginx), set HTTPS_ENABLED=true in .env
    app.config["SESSION_COOKIE_SECURE"] = os.getenv("HTTPS_ENABLED", "false").lower() in ("true", "1", "yes")
    # Allow sessions across different hostnames/IPs in local network
    app.config["SESSION_COOKIE_DOMAIN"] = None  # None = allow all domains, or set specific domain

    # Session expiry - sessions expire after 8 hours of inactivity. The name is
    # SESSION_REFRESH_EACH_REQUEST; the misspelled key did nothing, so the
    # default (also True) was in force and an active user never expired.
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
    app.config["SESSION_REFRESH_EACH_REQUEST"] = True

    # CSRF configuration
    app.config["WTF_CSRF_ENABLED"] = True
    app.config["WTF_CSRF_CHECK_DEFAULT"] = True
    app.config["WTF_CSRF_IGNORE_LOCALHOST"] = False
    # CSRF token lifetime (1 hour)
    app.config["WTF_CSRF_TIME_LIMIT"] = 28800

    # Service retry settings
    app.config["SERVICE_RETRY_ATTEMPTS"] = int(os.getenv("SERVICE_RETRY_ATTEMPTS", 5))
    app.config["SERVICE_RETRY_DELAY"] = int(os.getenv("SERVICE_RETRY_DELAY", 2))

    # Redis queue settings
    app.config["REDIS_RESULT_TTL"] = int(os.getenv("REDIS_RESULT_TTL", 3600))
    app.config["QUEUE_MAX_WAIT_TIME"] = int(os.getenv("QUEUE_MAX_WAIT_TIME", 300))
    # A daily ceiling in GPU minutes per account, across every media task and the
    # voice isolator. 0 is off: on a single-user installation there is nobody to
    # share the card with.
    app.config["GPU_BUDGET_MINUTES_PER_DAY"] = int(os.getenv("GPU_BUDGET_MINUTES_PER_DAY", 0))

    # RLM (deep analysis)
    app.config["RLM_ENABLED"] = os.getenv("RLM_ENABLED", "true").lower() in ("true", "1", "yes")
    app.config["RLM_ACTOR_MODEL"] = os.getenv("RLM_ACTOR_MODEL", "reasoning")
    # Hard ceiling; the per-host allowance comes from the resource ladder
    # (24 GB+→18, 16 GB→12, 12 GB→10, 8 GB→8, CPU/<8 GB→6) in modules/rlm.py.
    app.config["RLM_MAX_STEPS"] = int(os.getenv("RLM_MAX_STEPS", 18))
    # Wall-clock deadline: 0 = auto-derive from step budget and platform
    # (CPU hosts get ~3x per-step budget), -1 = disabled, N = fixed seconds.
    app.config["RLM_TASK_TIMEOUT"] = int(os.getenv("RLM_TASK_TIMEOUT", 0))
    app.config["RLM_CODE_TIMEOUT"] = int(os.getenv("RLM_CODE_TIMEOUT", 15))
    app.config["RLM_OBS_TRUNC"] = int(os.getenv("RLM_OBS_TRUNC", 4000))
    app.config["RLM_SUB_MAX_TOKENS"] = int(os.getenv("RLM_SUB_MAX_TOKENS", 1024))
    app.config["RLM_WEB_MAX_FETCHES"] = int(os.getenv("RLM_WEB_MAX_FETCHES", 5))
    app.config["RLM_MAX_CORPUS_CHARS"] = int(os.getenv("RLM_MAX_CORPUS_CHARS", 50_000_000))

    # Message pagination settings
    app.config["MESSAGES_DEFAULT_LIMIT"] = int(os.getenv("MESSAGES_DEFAULT_LIMIT", 100))
    app.config["MESSAGES_MAX_LIMIT"] = int(os.getenv("MESSAGES_MAX_LIMIT", 200))

    # Session and context settings
    app.config["TEMPLATE_OVERHEAD_TOKENS"] = int(os.getenv("TEMPLATE_OVERHEAD_TOKENS", 800))

    # Image token estimation
    app.config["IMAGE_TOKENS_PER_IMAGE"] = int(os.getenv("IMAGE_TOKENS_PER_IMAGE", 1000))

    # Web chat and login rate limits (flask-limiter syntax); each key is per
    # login (or per IP for a guest) and applies to the web UI only.
    app.config["WEB_SEND_RATE_LIMIT"] = os.getenv("WEB_SEND_RATE_LIMIT", "30 per minute;600 per hour")
    app.config["LOGIN_RATE_LIMIT"] = os.getenv("LOGIN_RATE_LIMIT", "5 per minute;30 per hour")

    # Public OpenAI-compatible API
    app.config["API_ENABLED"] = os.getenv("API_ENABLED", "true").lower() == "true"
    # Blocking wait budget for /v1/chat/completions. Kept below the gunicorn
    # timeout (900s) so a slow task still returns 408 instead of a hard kill.
    app.config["API_SYNC_MAX_WAIT"] = int(os.getenv("API_SYNC_MAX_WAIT", "600"))
    # Per-key-owner request budget for the expensive /v1 endpoints.
    # Reported by GET /v1/flai/me, so it must be the limit that is enforced.
    app.config["API_RATE_LIMIT"] = os.getenv("API_RATE_LIMIT", "120 per minute;5000 per hour")
    # How many /v1 requests may wait for a queued task at the same time. Each
    # waiter holds a request thread for up to API_SYNC_MAX_WAIT, so an uncapped
    # burst would pile up on a single-worker server; a full set is shed with
    # 429 instead of queueing silently.
    app.config["API_MAX_CONCURRENT_WAITS"] = int(os.getenv("API_MAX_CONCURRENT_WAITS", "64"))
    # Comma-separated exact origins allowed to call /v1 from a browser. Empty
    # (the default) keeps the API closed to browser clients.
    app.config["API_CORS_ORIGINS"] = os.getenv("API_CORS_ORIGINS", "")

    # File validation settings
    app.config["MAX_EXTENSION_LENGTH"] = int(os.getenv("MAX_EXTENSION_LENGTH", 10))

    # Static file cache busting version (changes on every restart)
    app.config["STATIC_VERSION"] = str(int(time.time()))
