# Architecture — FLAI v14.3

This document describes the internal architecture of FLAI in detail. Read it when modifying core logic, queue, modules, or data flow.

For critical rules and commands, see the root `AGENTS.md`.

> **v10.0 change:** Two-model architecture: multimodal (Qwen3VL-8B-Instruct, always resident, `ttl=0`, `preload: on_startup`) + reasoning (on-demand, `ttl=1`). The standalone "chat" model (Qwen3-4B) was removed. Multimodal = LLM router + text chat + vision (image analysis + editing). After a reasoning task, `_preload_multimodal_sync()` reloads the multimodal model synchronously before responding. VRAM management simplified: only one llama.cpp model resident at a time (multimodal XOR reasoning), except embedding runs on a separate CPU/low-VRAM slot. `ensure_vram_for_reasoning()` evicts multimodal; after reasoning, multimodal is reloaded. `app/queue.py` no longer unloads/reloads multimodal in camera or image-chat paths (always resident). `MODULE_TYPES` reduced to `{multimodal, reasoning, embedding}`.

> **v9.1 change:** Web search module (`modules/search.py`) gained `_fetch_page_content()` — downloads pages with empty SearXNG snippets and extracts readable text via `trafilatura`. Later enhanced: `_fetch_page_content()` runs in parallel via `ThreadPoolExecutor` for short snippets (<300 chars), and instructions softened from «USE ONLY THIS DATA» to «use this data as your primary source» in both `modules/base.py` and prompt templates. `format_results_context()` truncates per-result to 2 000 chars and caps total dynamically via `get_search_context_limit()` (the measured-need split, ~11 K chars for a 16 K context). `_get_context_for_model()` returns RAG+SLM without history (instead of empty) when budget is exceeded. Depends on `trafilatura>=2.0.0`. Docker volumes simplified: `./app`, `./modules`, `./prompts` now mounted as directories instead of 35 individual file mounts; `PYTHONDONTWRITEBYTECODE=1` added. (Explicit `categories=general,news` was later removed — caused DuckDuckGo rate limiting.)

## Entrypoint & Structure

- **`app/__init__.py:create_app()`** — Flask application factory.
- **Blueprints** (`app/routes/`): `auth`, `chat`, `admin`, `queue`, `tts`, `messages`, `sessions`, `documents`, `tasks`, `backups`, `events`, `debug`, `rlm`, `api_v1` (public OpenAI-compatible API).
- **Modules** (`modules/`): `base/router`, `multimodal`, `sd_cpp`, `cam`, `rag`, `audio`, `tts`, `slm`, `search`, `video`, `rlm`.
- **Background tasks** (`app/tasks/`): `dry_load.py` (model test load (dry-load) after admin save; auto-rollback reverts model swaps to the previous admin-chosen model — never a hardcoded fallback — and context-only changes restore `context_length`), `health_monitor.py` (crash-loop watchdog that marks modules unhealthy instead of swapping models).
- **Background Tasks subsystem (v12.6)** (`app/tasks/`): one global daemon thread runs an agent loop (planner → executor → verifier) over `tasks`/`task_steps` in PostgreSQL. One task is active globally; media sub-tasks are enqueued through the existing queue. Full description → `docs/TASKS.md`.
  - `executor.py` — the agent loop; task classes 3/4/5 derive from the user's service class; the gate is chat-queue emptiness + `is_gpu_busy()` + a sliding `TASK_QUIET_PERIOD_S` window written by every chat enqueue; abort-inside-step via Redis `task:step_cancel:<step_id>` raised by the chat-activity hook in `app/queue.py`; a 24 h pure-execution budget with a final summary on expiry; clarifying questions park the task `awaiting_user` and release the slot.
  - `store.py` — schema helpers.
  - `tools.py` — capabilities registry `llm`/`search`/`calculate` (the seam for a future skills concept).
  - `runner.py` — direct step + checkpoint verifier.
  - `events.py` — `task_update` on the shared per-user SSE stream.
  - Media sub-tasks (`image_gen`/`image_edit`/`video_gen`/`rlm`) — enqueued at the task's class with a slow-worker gate guard and a `task:deferred_subtasks` deferred list.
  - Internal API and UI — `app/routes/tasks.py` (`/api/tasks*`, owner-scoped) and the Tasks tab in `chat.html` + `app/static/js/chat-tasks.js`.
- **Templates** (`app/templates/`): `admin.html`, `base.html`, `chat.html`, `login.html`.
- **Static**: `app/static/css/` (all CSS), `app/static/js/` (all JS). No inline styles, no CDN.

## Public OpenAI-compatible API (v12.3)

- **Bearer identity is request-local.** `app/routes/api_v1.py:api_token_required` verifies a per-user API key (SHA-256 digest stored by the web API-key panel) and fills `flask.g.api_user` (login, service class, language, style…). The `/v1` blueprint never reads or writes Flask `session`, sets no cookies and is CSRF-exempt.
- **A capability router, not a model server.** Chat is persisted and enqueued exactly like a web message, so the LLM router decides which subsystem answers (RAG/search/history/reasoning/image/video). `model`, `tools`, `response_format` and sampling parameters are accepted and ignored where documented.
- **`app/api_bridge.py`** owns session resolution (`api_conv:<login>:<sha1(user)>` pointers, `metadata.session_id` pinning), enqueue, synchronous/SSE waiting, and the Redis task-owner registry (`api:task:<id>` hash + capped 500-ID per-owner sorted set, `REDIS_RESULT_TTL`); requeued children are followed only with an exact ownership metadata match.
- **Everything heavy goes through the existing queue.** Embeddings/transcriptions run as dedicated `api_*` task types on the fast worker; images, videos, edits and RLM enqueue on the slow worker with the standard GPU lock — no model generation ever runs inside an HTTP request. Media results are served owner-checked via `GET /v1/flai/tasks/{task_id}/content` with realpath containment under `UPLOAD_FOLDER`.
- **Limits and errors.** `API_RATE_LIMIT` is enforced per key owner (OpenAI 429 before enqueue), `API_MAX_CONCURRENT_WAITS` caps synchronous waiters, `API_CORS_ORIGINS` allowlists exact browser origins, and every failure uses the localized OpenAI error envelope starting with `⚠️ `. Full contract: `docs/API.md`; tests: `tests/test_api_v1_*.py`, `tests/test_api_tasks.py`, `tests/test_api_documents.py`, `tests/test_api_rlm.py`, `tests/test_api_sessions.py`, `tests/test_api_inventory.py`.
- **Interactive reference.** flasgger (`flasgger==0.9.7.1`, bundled Swagger UI assets, no CDN) serves the hand-written OpenAPI 3.0.3 spec `docs/openapi-v1.yaml` (26 paths / 32 operations) at `/v1/docs` (UI) and `/v1/openapi.json` (document); both are public — a spec is not data — and are registered in `create_app()` right after the `/v1` blueprint with `rule_filter` disabled so view docstrings are never scanned. `API_V1_SPEC_PATH` is absolute on purpose (a relative `template_file` resolves against `app.root_path`, not the project root), `app/templates/flasgger/head.html` overrides the upstream template that links Google Fonts, and `tests/test_api_docs.py` fails the build on any `/v1` route missing from the spec (and vice versa). The old `docs/openapi.yaml` (internal web/admin API, pre-`/v1`) stays as is and is not served.

## LLM Client

`app/llamacpp_client.py:LlamaCppClient` with two backends:

- **`DirectLlamaBackend`** — direct HTTP calls to `llama-server` at `LLAMACPP_URL`.
- **`LlamaSwapBackend`** — calls via `llama-swap` proxy at `LLAMA_SWAP_URL`.

Selected by `LLAMACP_BACKEND` env var (default: `llama-swap`).

`_ensure_vram()` in `llamacpp_client.py` returns `bool` — every chat/stream call checks VRAM before POST. No model will ever receive 502 due to VRAM — insufficient VRAM returns a proper error message.

## Queue System

`app/queue.py:RedisRequestQueue` — two workers with strict GPU serialization.

**Worker ownership:** workers start only in server processes. `create_app()` calls `RedisRequestQueue(app, start_workers=not _is_cli_process())` — a `flask` CLI process (detected via `sys.argv[0]`) never starts workers. Without this guard a `docker exec flai-web flask <cmd>` invocation became a second, invisible queue consumer (daemon=False worker threads hang the CLI process forever; its logs go to the lost exec stdout). `start_worker()` additionally has a `_workers_started` idempotence guard so a duplicate worker set can never be spawned in one process.

**The ready queue is a sorted set, not a list.** Each lane (`request_queue`,
`slow_request_queue`, `background_queue`, `request_queue:crawl`) is a Redis sorted set whose score is
`class * 10^12 + sequence` (`app/priority.py`): a class-0 request sorts ahead of every class-2 request
already waiting, and inside one class the sequence keeps arrival order exactly. Classes come from
`users.service_class` (0/1/2, default 2) and from the background task derived from it (3/4/5). Strict
class order would starve the bottom of the queue, so a worker counts the pops that skipped the lowest
waiting class and at `QUANTUM` (8) takes that class next — a class-2 request waits at most eight
service slots however fast class-0 requests arrive. `_migrate_ready_queues()` moves anything left in
the old lists into the sets once, at startup, before the workers start.

### Fast Worker (mostly CPU; embedding is GPU-light)
- Router classification (multimodal model, always resident)
- Text processing
- Audio (TTS/STT)
- **RAG search only** (embedding + Qdrant, ~500 MB)

All slow-worker GPU tasks are requeued there — the fast worker never runs generation.

### Slow Worker (GPU-heavy)
- Multimodal (Qwen3VL-8B on 12GB+ GPU tiers, Qwen3VL-4B on 8 GB and CPU)
- Text chat / reasoning answers
- SD (Stable Diffusion; also serves the Wan video backend)
- LTX-Video
- **Reasoning** (Qwen3.6-35B-A3B-UD on GPU tiers; gpt-oss-20b-mxfp4 native MXFP4 in CPU-only mode)
- **RAG generation** (via reasoning model)

Strictly sequential — only one GPU task runs at a time.

### Background Tasks
`fact_extraction_task` and `fact_merge_task` are background tasks that run on the slow worker after chat responses. They are defined in `_BACKGROUND_TASK_TYPES` and have special handling:
- **Not counted in queue status** — `get_user_requests_status()` excludes them from `processing` and `queued` display.
- **Not counted in user queue counter** — `_process_single_task()` skips `_decrement_user_queue_count()` for them.
- **Errors are silently logged** — both `_process_fact_extraction()` and `_process_fact_merge()` are wrapped in try/except so failures never leak to users via SSE.
- They are added directly to `slow_queue_key` via `redis.rpush()` without going through `add_request()`.

### Visual continuity for task images
A task with two or more `image_gen` steps extracts an internal continuity sheet before the first generated image (`prompts/{ru,en}/task_continuity.template`) and stores it in `tasks.visual_bible`. `render_sheet` injects the style and the entities named by each step into the generation prompt, `ensure_entities_in_prompt` keeps them in the final SD prompt, and the verifier checks the same cards. The sheet is a guard, never a plan step. Details → `docs/TASKS.md`, `docs/IMAGE_GENERATION.md`.

### Task Signing
Tasks are HMAC-signed JSON to prevent tampering.

## Database

PostgreSQL only via `app/database.py:get_db()`, a pooled context manager (up to 16 reused LIFO connections, 30 s acquire timeout; commit on success, rollback on exception, broken connections discarded; psycopg2 RealDictCursor). `DATABASE_URL` required.

Document indexing is batched: `RagModule.index_document()` embeds and upserts 64 chunks at a time with the same point ids, payloads, vectors and centroid, and deletes partially written points when a batch fails. The lexical BM25 cache (`rag_stats`, `rag_term_df`) updates by the per-document term delta and refreshes exact totals on every chunk store, re-index or delete; the first document and a missing cache row still rebuild fully, and ranking is unchanged.

**Tables**: `user_sessions`, `chat_sessions`, `messages`, `documents`, `session_groups`, `push_subscriptions`, `session_visits`, `model_configs`, `user_storage`, `slm_import_progress`, `gguf_models_cache`, `camera_rooms`, `model_vram_estimates`.

## Performance and idle behaviour (v14.0)

- **Startup:** `_read_gguf_meta()` in `app/database.py` reads only the scalar GGUF header keys the context fitter needs and seeks over the rest (tokenizer arrays); `create_app()` measured 32.8 → 2.0 s and the stored context windows stayed identical (`tests/test_gguf_meta.py`). Pooling, batched indexing and incremental BM25 live under Database.
- **Legacy attachments:** `flask backfill-attachment-paths [--dry-run]` (`app/cli.py`) clears column-level `messages.file_data` only when the referenced file exists on disk; a missing file is restored from the payload first, never dropped.
- **Logging and transport:** `app.logger` propagates through the single root console handler, so each record is written once (`tests/test_logging_config.py`). `create_app()` gzips static assets and HTML pages for clients that accept gzip; streaming responses and binary files are untouched (`tests/test_compression.py`).
- **Idle chat and request polling:** hidden tabs skip the SSE reconcile poll and session check; `/api/queue/status` carries `counts` so the header counter does not poll a second endpoint, and the reconcile interval is 15 s while SSE events refresh immediately (`tests/test_idle_resource_guards.py`).
- **Caching and executor:** `branding_settings` is cached 60 s and invalidated by both writers; a deterministic empty MCP tool list (every configured server `user_scoped`) is cached while a failed enumeration is retried next turn; the task executor reads in-progress tasks once and asks for an unanswered `user_input` only when a task is `awaiting_user` (`tests/test_branding.py`, `tests/test_mcp_registry.py`, `tests/test_tasks_executor.py`).
- **Idle sidecars and observability:** `app/sidecar_idle.py` stops `flai-svg-trace`, `flai-whisper` and `flai-crawler` after `SVG_TRACE_IDLE_TIMEOUT_S`, `WHISPER_IDLE_TIMEOUT_S` and `CRAWLER_IDLE_TIMEOUT_S` (1800 s each, `0` = never) and the next use wakes them; `/metrics` exposes `flai_open_fds`, the worker's open descriptor count (`tests/test_sidecar_idle.py`, `tests/test_open_fds_metric.py`).
- **Installable PWA and notifications (v14.2):** `/manifest.webmanifest` and `/sw.js` (served from root with `Service-Worker-Allowed: /`) make the UI installable on HTTPS or localhost; the service worker never caches `/api/` or admin responses. The profile button requests browser notification permission and delivered reminders/finished tasks show notifications through the service worker (`window.flaiNotifications`). Optional background Web Push (`app/web_push.py`) stores browser subscriptions in `push_subscriptions`, signs VAPID ES256 requests with keys in `WEB_PUSH_VAPID_FILE` (generated once, mode 0600) and encrypts small `aes128gcm` payloads with `cryptography`; scheduler deliveries and one deduplicated terminal task update trigger it best-effort, and expired endpoints (404/410) are removed. Push works while FLAI is closed but requires outbound access to the browser's push service; the signed scheduler webhook (for example a self-hosted `ntfy` topic) remains the independent fallback. `tests/test_pwa.py` and `tests/test_web_push.py` cover the manifest, scope, encryption and wiring.
- **Stage and GPU-lock metrics (v14.2):** `app/metrics_store.py` keeps in-process histograms exposed on `/metrics`: `flai_stage_duration_seconds{stage}` (progress stages recorded by `_publish_stream_event`, closed at task end) and `flai_gpu_lock_wait_seconds{worker}` (wait before the fast, slow and background GPU-lock acquisitions). The observability pack adds p95 panels and a `FlaiGpuLockWaitHigh` alert for these families (`tests/test_metrics_detail.py`).

## Docker & Services

**Mounts**:
- `./data/` → `/app/data`
- `./services/llamacpp/models/` → `/models:ro`
- `/var/run/docker.sock` for GPU detection and container restarts

**Additional services**:
- `services/room-snapshot-api/` — camera snapshots
- `services/qdrant/` — vector DB for RAG
- `services/openai-whisper/` — speech-to-text
- `services/piper/` — text-to-speech
- `services/kokoro/` — text-to-speech (higher-quality alternative, selected at deploy time; cold-start warmup thread, RUAccent G2P worker unloaded after `KOKORO_G2P_IDLE_TIMEOUT`, torch synthesis worker unloaded after `KOKORO_WORKER_IDLE_TIMEOUT` default 600 s and restarted on the next phrase)
- `services/memory-embed/` — optional CPU embedding sidecar for long-term memory (PostgreSQL store)
- `services/docling/` — optional CPU Docling sidecar (`with-docling`) for structured PDF/DOCX Markdown
- `services/code-interpreter/` — optional CPU `run_python` sandbox (`with-code-interpreter`)
- `services/llamacpp/` — llama.cpp servers
- `llama-swap` — Docker image `ghcr.io/mostlygeek/llama-swap:v284-cuda-b13499` (pinned; upstream changed the config format in v243 and the floating `:cuda` tag then broke fresh deployments — see README CUDA table)

FLAI's own service images are built by `.github/workflows/images.yml` on release tags `v*` (and manual `workflow_dispatch`) and pushed to `ghcr.io/barval/flai-*` with the Docker Hub mirror `docker.io/barval/flai-*`. The compose files name them through `FLAI_IMAGE_REGISTRY` (default `ghcr.io/barval`) and `FLAI_IMAGE_TAG` (default `APP_VERSION`) and keep `build:` for the local fallback; `deploy.sh` pulls by default and `--build` builds locally (`docs/DEVELOPMENT.md`).

**Docker compose profiles**: `with-image-gen`, `with-voice-piper`, `with-voice-kokoro`, `with-tts-piper`, `with-tts-kokoro`, `with-rag`, `with-video`, `with-video-wan`, `with-slm`, `with-search`, `with-crawler`, `with-net-tools`, `with-music`, `with-stems`, `with-svg-trace`, `with-docling`, `with-code-interpreter`, `with-video-understand`, `with-whisper-gpu` and `with-whisper-cpu`. (`with-voice` is kept as an alias for `with-voice-piper`.)
Every voice profile also starts `flai-voice-isolator`, the CPU sidecar behind the "isolate a voice" action; it is not part of the recognition path. The optional `with-stems` profile starts `flai-stem-separator` (Demucs `htdemucs`, MIT), a CPU sidecar that splits a song into vocals and accompaniment and never takes the GPU lock. The optional `with-docling` profile runs Docling (`services/docling`) to convert PDF/DOCX files into structured Markdown before indexing, and `with-code-interpreter` runs the `run_python` sandbox (`services/code-interpreter`) on CPU; both fall back cleanly when stopped. Secrets for both sidecars are generated by the deploy script and stored in `.env` (`DOCLING_API_TOKEN`, `CODE_INTERPRETER_API_TOKEN`).

## Model Lifecycle on a Single Consumer GPU

All llama.cpp models share a single group with `swap: true` in llama-swap. At most ONE model is loaded in VRAM at any time.

**TTLs**:
- `multimodal` = 0 (never unload — stays hot permanently, only swapped when another model needs VRAM)
- `reasoning`, `embedding` = 1s (unload 1 second after response)

Multimodal model preloaded at startup via `hooks.on_startup.preload: ["multimodal"]`. After a reasoning task, `_preload_multimodal_sync()` reloads multimodal synchronously before responding (no cold start on the next request).

SD and LTX-Video use separate GPU contexts. Both video backends (`VIDEO_BACKEND=ltx|wan`) run
strictly one at a time under the same GPU lock; see `docs/VIDEO.md`.

### Sequence of Models

1. **Multimodal (Qwen3VL-8B, ~5.9 GiB incl. mmproj)** — always resident (TTL=0, preloaded at startup). Serves ALL three roles: LLM router + text chat + vision (image analysis and editing). On an 8 GB GPU tier and in CPU-only mode the lighter Qwen3VL-4B (~2.5 GB + mmproj) is seeded instead. Context length is auto-fit at deployment (`_autofit_context()`, 8192–32768 depending on the GPU/RAM tier, 16384 floor to accommodate vision token counts from dynamic image tiling). Swapped out on demand (e.g. for reasoning).

2. **Reasoning (Qwen3.6-35B-A3B-UD-Q2_K_XL on GPU tiers; gpt-oss-20b-mxfp4 in CPU-only mode)** — loaded on demand for complex queries. MoE 35B (~3B active); 8 GB GPU tiers use partial CPU offload. Context length is auto-fit at deployment; TTL=1s → unloaded 1 second after response. After it finishes, `_preload_multimodal_sync()` reloads the multimodal model synchronously.

3. **Embedding (bge-m3 Q8_0, 0.5 GiB)** — runs on the fast worker (RAG search only). TTL=1s → unloaded 1 second after use.

4. **SD / LTX-Video / Wan** — before generation, llama-swap is asked to unload all models via `POST /api/models/unload` (implemented in `resource_manager.py:unload_llamacpp_model()`). This frees ~6 GiB VRAM (multimodal + mmproj). After generation the LTX-Video wrapper has dropped its pipeline but still holds its gunicorn worker's CUDA context (~3.5–4 GB), which `torch.cuda.empty_cache()` does not release: `unload_video_pipeline()` releases it through `/v1/unload`, which recycles that worker, and a container restart (`_force_restart_ltx_video()`) is the fallback when the unload did not free the memory. The release runs **before** the synchronous preload — skipping it left the card short for the full 120 s VRAM gate and queued the next request behind it (v13.7). Wan runs as a one-shot `sd-cli` process in the sd.cpp container (the driver reclaims its VRAM when it exits), but `unload_video_pipeline()` still releases a resident LTX pipeline before the Wan gate — a back-to-back LTX→Wan run would otherwise leave it loaded and starve the Wan fit. Multimodal is then reloaded via `_preload_multimodal_sync()`.

### Example: Video Generation Request
router (multimodal, resident) → [-VIDEO-] → multimodal generates video params (still resident)
→ video pipeline loads (multimodal swapped out / unloaded first) → video generated
→ worker recycle (CUDA context freed)
→ _preload_multimodal_sync() → multimodal reloaded
→ next user request is instant

### CPU-only mode: Video Parameters

On a CPU-only deployment (`app/queue.py:_apply_video_limits` → `modules/video.py:plan_cpu_generation`) the requested 768×512×240 is planned against **two** budgets before generation:

- **RAM** — smaller of host free RAM (`MemAvailable`, `resource_manager._detect_available_ram_mb`) and the LTX-Video container's memory cap from `LTX_VIDEO_RAM_LIMIT_MB` (set in `docker-compose.cpu.yml`); the container cap is binding because an OOM there kills the container despite free host RAM.
- **Time** — `LTX_VIDEO_CPU_TIME_BUDGET_S` (default 85% of `LTX_VIDEO_TIMEOUT`) so the generation reliably finishes before the client request times out. `estimate_cpu_generation_time_s()` predicts wall-clock from a linear per-voxel CPU throughput calibration (`CPU_VOXELS_PER_STEP_S=24_000`, ~495 s/step observed for 384×256×120 on a 12-core host), a per-frame VAE decode/assembly cost (`CPU_VAE_SECONDS_PER_FRAME=45`, calibrated from a 256×192×57 run whose VAE decode alone took ~43 min), and a fixed `CPU_TIME_OVERHEAD_S=300` (T5 encode + upscaler + I/O).

The largest of 768×512×240 → 384×256×120 @ 12 fps → 256×192×57 @ 6 fps satisfying BOTH constraints wins; the user is notified of the exact chosen format (or a clear "too slow / not enough memory" error when nothing fits).

### CPU-only mode: Image Parameters

SD generation and editing on CPU (`modules/sd_cpp.py`) halve **both sides** of the resolution before the request is sent to sd-wrapper: 1024×1024 → 512×512 (~4× fewer pixels, ≈~4× faster) so the diffusion run finishes inside `SD_CPP_TIMEOUT` (previously it timed out around step 3/10). Editing also downsizes the source image itself and the target output to the same halved size. A localised notice (`resize_notice` channel, stored as a `system` assistant message) tells the user about the reduced resolution.

### Model Hub downloads and companion files

`app/model_hub.py` displays a multi-part GGUF model as one entry whose size sums every shard. Non-first shards, imatrix files, MTP/draft heads and FastMTP sidecars are auxiliary files, not standalone model choices. `_companion_files()` associates compatible sidecars with the primary file; supported `noMTP` models can select one Q4_0/Q8_0 draft head (Q8_0 default). Selected companions are validated against the repository listing and included in disk-space checks and `.hubmeta`.

Download state is published in Redis hashes (`model_hub:job:<id>`); the `parts` array is JSON-serialized because Redis hashes accept scalar values. `get_job()` falls back to Redis when polling reaches a web process without the local job object. The browser renders active jobs in a dedicated area outside replaceable search results, persists job IDs in `sessionStorage`, and resumes polling after same-tab reloads. Progress totals are grouped whole MB rounded up. On narrow screens only the filter row scrolls horizontally: Model Hub results, the Models tab's Downloaded models list, Cameras, Backups, Users and Settings render one card per row, so the page never turns into a sideways-scrolling viewport.


## Long-term memory (PostgreSQL)

Free-text memories live in PostgreSQL (`memory_entries`: notes, the always-injected profile block and its closed history); typed facts with validity intervals live in `memory_facts`. The old SuperLocalMemory SQLite daemon and wrapper are gone.

- `modules/slm.py` keeps the `SlmModule` interface (`remember`, `recall`, `list_facts`, `delete_fact`, `delete_profile`, `check_similarity`, `warmup`) and talks to PostgreSQL through `app/memory_store.py`.
- `app/memory_store.py` implements tokenization, keyword scoring, recency/temporal windows, cosine similarity and `hybrid_rank()` (profile block first, then lexical + semantic matches).
- **Recall threshold** — `select_recalled_facts()` keeps the profile block unconditionally and injects non-profile facts above the fixed `SLM_MIN_RECALL_SCORE` (0.5). The experimental adaptive cutoff (`SLM_ADAPTIVE_RECALL`, off by default) instead requires the best candidate to clear `SLM_ADAPTIVE_FLOOR` (0.40), beat the candidate background median by `SLM_ADAPTIVE_CONTRAST` (0.05), and keeps facts within `SLM_ADAPTIVE_RATIO` (0.75), capped at `SLM_ADAPTIVE_MAX_FACTS` (3); it is opt-in because those four thresholds were tuned on too few questions.
- `services/memory-embed/` is the lightweight CPU embedding sidecar (`POST /embed`, FastEmbed/ONNX `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`), configured by `MEMORY_EMBED_URL`. It is enabled by default since v14.1 (`--without-slm` opts out; 591 MiB RAM) because lexical recall cannot match a Russian question to an English fact. When it is absent or down, `app/memory_embed.py` opens a 60-second circuit breaker and recall falls back to lexical scoring.
- **Facts injection** — `_get_context_for_model()` in `modules/base.py` calls `slm.recall(...)` with a doubled limit, measures the real token cost, then fills the remaining budget with conversation history (budget order: query → RAG context → memory facts → history; when the budget is exceeded, RAG+memory is returned without history). `BaseModule._active_facts_block()` is included only when `skip_slm` is false (`app/kernel.py` sets it for identity and small-talk requests whose `sources.memory` is false), and the answer prompts forbid reciting the user's profile unless the user asks about themselves.
- **Extraction** — the background queue calls the resident multimodal model under `_gpu_lock` (`memory_extract_task`, idle only) with the strict schema in `prompts/{ru,en}/memory_triples.template`; typed triples go to `memory_facts`, notes go to `memory_entries`. The explicit "remember" request uses `SLM` config and `_process_remember_task()`.
- **Rule-based fallback and merge** — `app/slm_rules.py`, `app/slm_extract.py` and `app/slm_merge.py` remain CPU-only helpers; merge uses `check_similarity()` (embeddings when available, lexical otherwise), edit distance, fragment detection and temporal decay. The merge watcher queues `fact_merge_task` during idle time.
- **Per-user isolation and GDPR erasure** — every query filters by `user_id`; `userdb.delete_user()` deletes `memory_entries` and `memory_facts` rows with the account (and removes legacy `data/slm/<login>/` if present).
- **Migration** — `flask memory-migrate-slm --user <login> --sqlite ... --meta ...` imports active rows from an old SuperLocalMemory SQLite volume; `flask import-history-to-slm` remains an explicit command and no longer runs automatically on startup.
- **Compatibility names** — historical `SLM_*` config keys (`SLM_RECALL_LIMIT`, `SLM_MIN_RECALL_SCORE`, `SLM_AUTO_EXTRACT`, thresholds) are kept; `SLM_URL` is replaced by `MEMORY_EMBED_URL`.

## Response Style System

`STYLE_INSTRUCTIONS` in `modules/base.py` defines 5 styles: `neutral`, `academic`, `professional`, `friendly`, `funny`. Each includes explicit prohibitions for small model adherence.

- **Single source of truth** in `base.py`. Imported by `rag.py` and `multimodal.py` (no duplicates).
- Style injected into prompts via `{response_style}` placeholder in templates.
- User selects style via dropdown → saved to `session["response_style"]` → passed through queue → injected into system prompt.
- Temperature 0.7 (DB-configured) for all chat/reasoning models — enables style-sensitive generation.
- Router classification always uses `temperature=0.1` (hardcoded in `process_message()`) for deterministic query routing.

## Context Budget Calculation

`_get_context_for_model()` in `modules/base.py` delegates the split to `app/context_budget.py`:

1. Fetch SLM facts (two-phase: session-specific, then general) and measure their real token cost.
2. Subtract the fixed prompt (measured for the request) and the reply reserve (`answer_reserve()` — 10 % of the window, clamped to 512–4 096).
3. For a reasoning request, also subtract the thinking cap (`reasoning_budget_tokens(window)` — 7 348 on a 24 576 window). Measured 2026-12-06: omitting it let history grow to 72.8 % of the window, and two replies were cut mid-code.
4. Split what remains between documents and history by measured need (`app/rag_budget.py`, session length), each side keeping its floor.
5. Load history within the granted budget and combine RAG + SLM facts + rolling session summary + history.

- `RAG_CONTEXT_PERCENT` and `CONTEXT_HISTORY_PERCENT` are optional manual caps (0 = automatic), not fixed shares.
- Template overhead is measured by rendering the request template; `TEMPLATE_OVERHEAD_TOKENS` (default 800) is the floor used when it cannot be rendered.
- History compaction: older fenced HTML documents in assistant answers are folded to a size note (never a ```html block in the person's own message), SVG drawings are folded the same way (every older one, and the newest above 20 000 characters), one oversized message is truncated with a note, and history is measured with the same token coefficient as the final check (`app/db.py`). The chat tool loop bounds only its own payloads: `_bound_tool_context()` never shortens the system message that carries the history or the person's message (`app/queue.py`).
- Final validation: `_validate_prompt_size()` enforces the 95 % hard limit.

### v11.3 — token calibration & rolling session summary

- **Real tokenizer calibration** (`app/utils.py`): after every real LLM call the client records `usage.prompt_tokens` into a per-`(model_type, lang)` char/token calibrator. `estimate_tokens()` prefers the calibrated median chars-per-token over the static `TOKEN_COEFFICIENTS` table once ≥3 samples exist, converging the budget onto the actual tokenizer used by the model. Calls carrying image or audio parts are skipped (their prompt tokens have no text characters), and samples outside 0.1–8 chars/token are ignored. Enabled for both backends (Direct `llamacpp` and `llama-swap`), streaming (`stream_options.include_usage`) and non-streaming.
- **Rolling session summaries**: when the token budget trims old history, the trimmed prefix is folded into a compact summary generated by the multimodal model (`prompts/{ru,en}/summarize.template`) and stored in `chat_sessions.summary`/`summary_upto_id`. The stored summary is injected before history, so long sessions keep the conversation thread. Regeneration is serialized per session (module-level guard) and only covers messages newer than `summary_upto_id`.
- History is trimmed strictly by the token budget (no message-count cap); `MAX_HISTORY_MESSAGES` is now a fetch-window hint (default 90).

### Knowledge graph as a retrieval source (v13.2)

`RagModule.search()` ends with an optional graph stage. Entities are extracted from document chunks by an idle background task (`graph_extract`, one chunk per task, on the resident multimodal model) into `kg_nodes` / `kg_occurrences` / `kg_edges`; documents themselves are linked in `kg_doc_edges` from their chunk centroids, which needs no model at all. At query time the stage seeds from lemma overlap (ranked by how rare each lemma is) and from the entities mentioned in the chunks the dense half already retrieved, traverses `GRAPH_HOPS` steps inside the caller's scopes, and appends the source chunks of the strongest edges as candidates marked `origin="graph"`. A structural relation has no cosine score, so those candidates borrow the best fused score and are bounded by `GRAPH_SHARE` of the evidence budget rather than by the relevance threshold. The strongest relations — and the shortest path when two entities were seeded — also reach the prompt as a separate block, capped by `GRAPH_SECTION_TOKENS`. The whole stage is off unless `GRAPH_RAG_ENABLED` is on, and any failure returns the retrieval exactly as the dense and lexical halves produced it.

## Tool Calling System

`app/tools.py` — native OpenAI-compatible tool calling with `--jinja` in llama-server.

**11 built-in tools** in `TOOL_DEFINITIONS` (optional tools are appended in `get_tool_definitions()`):
1. `get_current_time`
2. `calculator` (safe AST eval)
3. `isolate_voice`
4. `generate_music`
5. `web_search` (SearXNG)
6. `read_page` (Crawl4AI)
7. `rag_search` (Qdrant)
8. `history_search` (PostgreSQL lexical search across prior sessions)
9. `camera_snapshot`
10. `list_rooms`
11. `time_calc` (9 date/time operations via Pendulum)

Optional tools — scheduler (`schedule_reminder`, `schedule_action`), network diagnostics (`net_*`), document tools (`write_document`, `edit_document`, `restore_document_version`, `list_documents`, `read_document`), `flai_check`, `separate_stems`, `image_to_svg`, `activate_skill` and configured MCP tools — are appended by `get_tool_definitions()` when their module, sidecar or configuration is available.

- `MAX_TOOL_ITERATIONS = 5`.
- Tools passed to `chat()`/`chat_stream()` via `tools` parameter.
- Streaming tool_call accumulation in `_tool_calls_by_index` dict.
- `execute_tool()` dispatches to executor functions.
- Tool definitions in `TOOL_DEFINITIONS` (OpenAI function-calling format).

### SSE Tool Events

`tool_call` and `tool_result` SSE events in `events.js`. `TOOL_META` maps tool names to UI labels. `onToolCall(data)` shows progress label, `onToolResult(data)` removes it.

## Agentic Engine (v12.9)

The chat and the background task system share one engine; the differences are
persistence and budget, not code.

### Request kernel

`app/kernel.py` turns one multimodal call into a typed decision — `intent` (thirteen
closed values, the router's marker names), `query`, `sources` and at most six
`tools` — instead of a text marker parsed by substring.
`BaseModule.process_message()` calls it when `KERNEL_ENABLED=1` and returns the
same dict the marker parser returns, so nothing downstream changed; a malformed
reply falls through to the marker router, which stays the reference. The prompt
is English only and ~1 400 tokens against 2 637/3 538 for the marker template.

### Engine loop and sessions

`app/engine/loop.py:run_tool_loop` is the round loop: ask the model, run the tools
it asked for, repeat, with `tool_choice: "none"` on the last round so the model
must answer with what it has. It takes `generate`, `execute`, `is_cancelled` and
two event callbacks, and imports nothing from Flask, the queue or `modules/`.
`app/engine/session.py` holds the `Session` protocol and `ChatSession`, the
in-memory adapter that owns the turn's transcript and routes stage/token/event
publishing back to the queue.

### Tool catalogues and roles

`app/tools.py` holds the chat catalogue, the skill loader and `ROLE_TOOLS`: a
restricted profile (today only the research step) receives a **filtered** list, so
a tool outside its grant is absent from what the model is shown. Chat is the
unrestricted default.

`app/tool_registry.py` is the manifest for everything that is not a chat tool:
task capabilities (`exec="direct"|"queue"`), the RLM sandbox tools
(`exec="sandbox"`, with schemas) and, from it, the planner's prose, the UI badges
and the executor's routing tables.

### Network diagnostics

An optional sidecar (`services/netdiag`, profile `with-net-tools`) owns every network
question: seven chat tools (`net_dns`, `net_whois`, `net_ping`, `net_trace`,
`net_ports`, `net_http`, `net_speed`) turn a typed request into one program run with
`shell=False`, and the container is on a network of its own, shared only with `web`.
`app/netdiag.py` holds the client and the policy that belongs to this application — the
per-user permission, the Redis rate limit and the 24-hour audit — while the catalogue
adds the tools only when the sidecar answers its cached `/health`. Routing is part of
the feature: the kernel rule and the marker category `[-NET-]` send a network question
*and a request to measure one* to ordinary chat — measured before the fix, «measure the
speed to `<host>`» went to web search with the kernel on and to `[-REASONING-]` with it
off, and the model answered from what it was given. Details → [NET_TOOLS.md](NET_TOOLS.md).

### Scheduler

`app/scheduler.py` runs one daemon thread every thirty seconds behind a Redis lease
(`scheduler:tick`, `SET NX EX 25`), so two workers cannot deliver the same item twice.
An item is a row in `scheduler_items` with an absolute `next_run_at` (one indexed query
per tick) and the zone it was created in; `next_after()` computes the following firing on
that wall clock, so nine in the morning stays nine across a daylight-saving change, and the
tick advances from the scheduled moment rather than from the clock. Two kinds share the
loop: a reminder is a prepared sentence delivered into its own chat (plus a popup event), and
an action is a **service run** — a row in `scheduler_runs`, queued as a `service_run` task and
executed by `app/scheduler_runner.py` through the engine loop, so the Tasks tab never sees it;
a run may launch a real task through `start_task`. Creation from chat is the kernel's
`schedule` intent or the marker router's category 13 `[-SCHEDULE-]` — both send the request
to the chat loop, which owns the tools. Details → [SCHEDULER.md](SCHEDULER.md).

### Skills

`skills/<name>/SKILL.md` — `name` / `description` / `allowed-tools` frontmatter,
the format Claude Code, opencode and pi use. Only the catalog (one line per skill)
enters the system prompt through `{skill_catalog}`. Activation is the request
kernel's job: it names the matching skill in the same JSON decision where it picks
the intent (`skills`, ≤2, validated against the catalog), and the chat loop appends
the body to the system prompt before the first round. The `activate_skill` tool
still exists for a model that asks for a skill itself, and is advertised only when a
skill is installed. With the marker router (`KERNEL_ENABLED=0`) nothing names a
skill automatically. `SKILL.<lang>.md` carries a localized
description and body.

Since v13.5 there are **two zones**: `skills/` ships with the project and is tracked,
`data/skills/` is written by the admin panel and is not. `discover_all()` merges them
with the bundled skill winning a name collision (the installed copy comes back
`shadowed`), `active_skills()` additionally drops what `skill_settings` marks
disabled, and every reader — catalog, `activate`, the kernel's known-name set — goes
through that one filter. `allowed-tools` is validated when a skill is saved:
`classify_allowed_tools()` sorts each name into offered / unavailable / typo /
foreign, a typo blocks the write and the rest become marks in the panel. Details →
[SKILLS.md](SKILLS.md).

### Smart help and diagnostics (v14.1)

`app/help_topics.py` is the static registry of thirty-four topics, each with a group,
a gettext title, the check function name and optional `task_types`;
TASK_TYPE_TOPICS maps queue task types to topics for failure diagnosis, and the
shared queue exception handler uses that map so an unexpected failure of a mapped
task type also gets the diagnostic block. The
bilingual how-to text lives in `prompts/en/help_topics.md` and
`prompts/ru/help_topics.md` (one `## <id>` section per topic, at most 1 500
characters) and is read by `load_reference()`, falling back to English.

`app/help_checks.py` runs the read-only checks: one `check_<id>` per topic returns
`Finding` values (`ok`, `warn`, `fail`, `unknown`) with localized text and advice,
with a 1.0 s probe timeout, a 60 s TTL cache per topic/login/language and exception
guards so a check never raises to the model. `run_check` renders a single topic with
its reference section, `run_self_check` runs every topic inside one 6 s deadline,
and `help_tool_text` implements the `flai_check(topic="")` tool contract (empty
topic lists topics, `topic="all"` returns the compact self-diagnostic report,
unknown ids list the valid ids). Probes read settings, module availability,
database rows and configured `/health` endpoints only; the sole outbound
reachability probe is a fixed neutral `example.com` DNS lookup plus a short HTTPS
`HEAD`, cached with the rest and used only by `web_search`, `page_reading` and
`model_hub`.

The help route is the kernel intent `help` or the marker category 16 `[-HELP-]`:
both send the request to the chat loop with the narrowed tool selection containing
only `flai_check` (action tools are not exposed on a help turn) and the bundled
`skills/flai-help` skill body loaded ahead of the question when the skill is active. A disabled `flai-help` still routes to
`flai_check`, whose description tells the model when to call it. `diagnose_failure`
and `append_diagnosis` render the deterministic `🩺` block from actionable fail/warn
findings within a 2 s wall-clock budget; `app/queue.py` appends it to the original
error for ordinary web-chat failures only, skipping API requests (`api_request`,
sync and async `/v1`), background-task sessions, cancellations, validation errors
and any path with no topic, and leaving the error byte-identical when nothing
actionable is found or any exception occurs. Because the chat has no administrator
account, every output is written for a regular user and never names secrets, hosts,
ports, paths or admin-panel instructions; topics 25-30 are explained as managed by
the installation administrator. Details → [HELP.md](HELP.md).

### Plan as a tool, and the research step

The task planner records its plan by calling `write_plan`, whose schema lists the
capabilities as an enum — it cannot name one that does not exist. The `research`
capability runs the engine loop inside one task step (search, open, refine; four
rounds) with the read-only half of the catalogue.

### Depth

`app/depth.py` names the budget in model calls (`turns`, `attempts`, `variants`,
`revisions`, `verify`) and supplies the defaults of `TASK_MAX_STEPS`,
`TASK_STEP_MAX_ATTEMPTS`, `TASK_MAX_REVISIONS` and `DEPTH_VERIFY`
(`each` | `final` | `off`). `norm` reproduces the historical values; an explicit
environment value always wins. The chat loop is outside the axis.

## Web Search Module

`modules/search.py:SearchModule` wraps SearXNG JSON API.

- `search(query, lang, max_results)` → list of dicts.
- `format_results_context()` → formatted string for reasoning model.
- Health check via `/health`.
- Docker profile `with-search`.
- Config: `SEARXNG_URL`, `SEARXNG_TIMEOUT`, `SEARXNG_MAX_RESULTS`.
- Router category 7 (`[-SEARCH-]`) in `prompts/{en,ru}/base_text.template`.
- **Engine roster** — `searxng/settings.yml` enables `google news`, `bing news`, `yahoo news`, `yahoo`, `bing`, `mojeek`, `marginalia`, `presearch`, `qwant`, `yandex`, and `swisscows news` in addition to the default `google cse` and `duckduckgo`, improving resilience when individual engines fail. Engine names/status are restored by the container image build; edits require `docker exec flai-searxng chown` first if the file is root-owned.
- **Retry + soft error** — `_process_search_task()` (fast worker, CPU-only) retries the query once when SearXNG returns 0 results. If both attempts are empty, the user receives a soft localized notification («Search services are temporarily unavailable. Please try again in a few minutes.») instead of a hard «No web search results found» error.
- **Date normalization** — `enhance_query_with_date()` in `modules/search.py` resolves relative date words ("day before yesterday" / "yesterday" / "today" and their English equivalents) to absolute dates in the user's timezone (`app.config["TIMEZONE"]`) before POSTing to SearXNG: "Which IT news was there yesterday?" → "Which IT news was there yesterday (14 September 2026)?". Engines otherwise return generic section landing pages instead of dated articles. Queries without relative date words are untouched — this is query normalization, not routing.

### Tavily provider (v12.4)

`SearchModule.search_with_fallback()` is the single entry point for all web
search. When the requesting user has stored a Tavily key
(`app/tavily_keys.py`) and `TAVILY_ENABLED` is true, `_search_tavily()` runs
first (`POST {TAVILY_API_URL}/search`, `Authorization: Bearer`, `search_depth`
from `TAVILY_SEARCH_DEPTH`, `include_raw_content=false`). Tavily results reuse
the `{title, url, content}` contract; snippets shorter than 300 chars are filled
from the page via trafilatura, exactly like the SearXNG path. Relative dates are
not normalized for Tavily — it resolves them natively. Any failure (missing key,
disabled provider, 401/403, 429, timeout, malformed body, zero results) falls
back to `search()`, the unchanged SearXNG implementation. The caller receives
`(results, provider)` so it can log which backend answered.

## Web Crawler (Crawl4AI, v12.4)

Optional sidecar container (`flai-crawler`, profile `with-crawler`) running the
`unclecode/crawl4ai:0.9.4` image (Apache-2.0; includes Playwright + Chromium).
The 0.9.4 server binds loopback unless `CRAWL4AI_API_TOKEN` is set — the token
is wired through compose (crawler env + web `CRAWL_API_TOKEN`) and every client
call carries `Authorization: Bearer`. It serves two capabilities that plain
search does not provide:

- **`read_page(url)`** — native chat tool (fast worker): renders one page in a
  real browser via `POST /md` (fit filter) and returns markdown. Registered
  only when the container is reachable; closes the gap where pasted URLs were
  never fetched. The chat status label is localized ("🕸️ Opening the page...")
  through `TOOL_META` + `tool_read_page`.
- **`[-CRAWL-]`** — router category for explicit deep-study intents. Queue type
  `crawl_task` runs on a dedicated single-thread worker (no fast/slow-worker
  slot). **The sidecar deliberately rejects deep-crawl strategy objects on
  untrusted requests**, so the BFS lives in the client (`crawl_site`): pages
  are fetched one by one via `POST /md` (`f=raw` keeps links), same-domain
  links are extracted from the markdown, and a start URL deeper than the
  domain root is confined to its path prefix (a `/docs/` start never drifts
  into the portal's global navigation). Caps: `CRAWL_MAX_PAGES` (50) /
  `CRAWL_MAX_DEPTH` (3) / `CRAWL_TIMEOUT_S` (300 s wall clock) /
  `CRAWL_MAX_PAGE_CHARS` (50k) / `CRAWL_MAX_TOTAL_CHARS` (1 MB). The result is
  concatenated as `## <url>` sections **each truncated to the remaining
  context budget** (`get_search_context_limit()` — the first-page exception
  once produced 50035-char contexts and 25802-token prompts), REPLACES the
  per-user document named after the registrable domain (existing deletion
  chain), and the GPU phase (`_run_document_indexing` + VRAM cleanup) runs
  **under `_gpu_lock`** (embeddings are real GPU inference) before re-queuing
  reasoning with `rag_source="crawler"`. The resulting document is a regular
  user document — ordinary RAG search and the Deep analysis (RLM) mode work
  over it.

### Router rules around URLs

A message with ONE link asking about that page's content ("what is this project
<URL>») is neither `[-CRAWL-]` nor `[-SEARCH-]`: it is ordinary chat, and the
`read_page` tool opens the link. Category 6 carries a TOP EXCLUSION with a
literal example — without it the classifier routed such messages to web search
in 2 of 4 runs (search cannot open addresses and answers from strangers'
pages).

### Degradation

| Situation | Behavior |
|---|---|
| Container disabled or down | `read_page` unregistered; `[-CRAWL-]` fails with a localized message (never silently downgraded to light search) |
| Anti-bot block (start page) | `SiteBlockedError` → localized «anti-bot protection — falling back to ordinary search» notice, then the plain web-search path (Tavily → SearXNG) runs with the reason appended to the reasoning query |
| 0 usable pages | Localized soft error suggesting ordinary search |
| Limits reached | Clean stop; collected prefix is indexed |
| Document quota full | Localized quota error; content discarded |

### SSRF posture

`app/crawler_guard.py` validates every URL before it leaves the app: http(s)
only, all resolved addresses must be globally routable, credentials rejected.
Residual risk: the in-browser redirect chain inside the container is validated
only by Crawl4AI's own mechanisms — documented for operators, who can
additionally firewall Docker bridges. Trafilatura remains the first-step
extractor; the crawler is the second step for pages that need a real browser.

## Router Classification & Session Context (v12.1)

The classifier lives in `modules/base.py:process_message()` (`temperature=0.1`) and reads the category prompt from `prompts/{ru,en}/base_text.template`.

- **Action-time principle.** The template opens with an «ACTION TIME» section that decides first whether the request is about a **past** action (past-tense verbs: "we watched", "we discussed", "you sent", "yesterday's footage") — routed to `[-HISTORY-]` — or about an action to perform now/in the future. Action categories (camera, image, video, …) explicitly never capture questions about the past; camera is worded as "show the **current** snapshot", "see the room state **right now**". The document exception: a request to find, list or extract facts that live in the user's uploaded documents ("list all the work on…", "which IPs were added") is `[-RAG-]` even when it describes events in the past — measured on the live instance, the old wording sent exactly that request to `[-HISTORY-]` and then `[-REASONING-]`, both of which skip retrieval, so the answer came from the model's weights.
- **Document library hint.** `build_router_context()` also appends one line with the user's document count and up to `ROUTER_DOC_NAMES` (5) newest file names (`get_user_document_names()` in `app/db.py`), phrased so the classifier knows a document search is possible; the hint is omitted for a user without documents, and it is not tied to the session (it is emitted even when the history is empty).
- **Session micro-context.** `process_message()` accepts `recent_context`; `BaseModule.build_router_context()` (called from `_route_text_action()` in `app/queue.py` before each message is classified) builds it from the newest messages returned by `get_session_recent_history()` in `app/db.py` (the same generation-marker pair filter as `get_session_text_history`, the just-sent message excluded, each message capped at `ROUTER_CONTEXT_MSG_CHARS` chars) plus up to `ROUTER_SLM_FACTS` SLM long-term-memory facts. This lets a follow-up like «did we look at the camera images?» route to history instead of firing the camera again.
- Env vars (defaults in `app/config.py`): `ROUTER_CONTEXT_MESSAGES` (6), `ROUTER_CONTEXT_MSG_CHARS` (240), `ROUTER_SLM_FACTS` (2).

## Conversation History Search

`modules/history.py` implements the `history_search` native tool and the server-side `[-HISTORY-]` router path.

- `search_history()` searches prior sessions with PostgreSQL Russian, English, and simple text-search configurations, ranks matches by the number of matching terms, and bounds indexed message text to prevent large generated code messages from exceeding PostgreSQL's `tsvector` size limit.
- Message content is serialized JSON; only text parts are returned to the model, not attached image/media payloads.
- Router lookups exclude the active session and current message. Broad history-overview requests use stored session summaries when available and otherwise sample first/last user messages from each prior session.
- Search supports Russian and English lexical queries in either UI profile. It does not translate queries across languages.
- `HISTORY_SEARCH_LIMIT`, `HISTORY_MAX_RESULTS_CHARS`, and `HISTORY_MAX_MESSAGE_CHARS` configure result and indexing limits.

### Sessions panel: instant search, groups and pinning (v14.2)

`GET /api/sessions?q=&group_id=` serves the Sessions panel toolbar without a model call:
`get_user_sessions()` filters the user's titles and message text with PostgreSQL full-text
search plus a substring fallback, and accepts `group_id="__ungrouped__"` or a group UUID.
`session_groups` (unique per user and lower-case name) and `chat_sessions.group_id`/`pinned`
back owner-scoped group CRUD, moving a session and pinning it; pinned sessions sort first.
`tests/test_session_search.py` pins the route filters, validation and UI wiring.

### Answer regeneration and branches (v14.2)

`messages.parent_id` links every message to the previous message on its branch and
`chat_sessions.active_leaf_id` names the visible tip; startup backfills existing linear rows
into a parent chain (ordered by timestamp, id) and sets the newest row as the leaf. History and
context readers (`get_session_messages`, `get_session_recent_history`, summaries) walk only the
active path; other variants remain stored and are excluded from the model context.
`save_message()` resolves a missing parent from the active leaf and advances it for a child of
the current leaf (or explicitly activated branch); a request-scoped branch context in the queue
chains notices/transcripts/answers across requeues through `add_request()`.

Routes (owner-scoped): `GET /api/sessions/<id>/messages` returns the active path plus
`branch_index`/`branch_count`/`sibling_ids` and `active_leaf_id`; `POST /api/sessions/<id>/branch`
selects a variant and returns the active leaf. When the selected variant has no descendants of
its own, the first message of the currently active tail is re-parented under it and the existing
leaf stays active, so flipping through regeneration variants keeps every later message visible;
a variant with its own descendants activates its newest descendant leaf. `POST /api/sessions/<id>/messages/<mid>/regenerate` answers the original user message
again as a new active sibling with `skip_memory_extract`; it refuses an answer that already
has later messages (`db.message_has_children`) so the visible tail is never hidden. Sent user messages are not edited: the old edit route and button are gone. Branch mutations clear the rolling
summary so it is rebuilt from the active path. The chat UI shows a regenerate action (🔄, last answer only) and a variant switcher (`◀ 1/N ▶`) on sibling assistant answers.
Tests: `tests/test_message_branching.py`.

### Admin update check and deployment rollback (v14.2)

`GET /admin/api/update-check` (admin-only, explicit button) reads GitHub's latest release/tag
with a 6-hour in-process cache, compares semantic versions and returns banner data; failures
are reported as data instead of raising, and there is no background polling or telemetry.
`deploy.sh` / `deploy-ru.sh` write the previous image tag, compose file and profiles to the
git-ignored `.flai-deploy-state` after a successful deployment. `--rollback` requires that
file, takes a non-empty `pg_dump` backup first (aborting if PostgreSQL is not running), starts
the previous tag and warns that the database schema is not rolled back. Tests:
`tests/test_admin_update_check.py`, `tests/test_deploy_rollback.py`.

## Streaming Reasoning

`modules/base.py:generate_reasoning_response_stream()` yields tokens one-by-one via `_stream_chat()`.

`app/queue.py:_process_reasoning_request()` uses `generate_reasoning_response_stream()` instead of `process_reasoning()`. Tokens are published via `_publish_stream_token()`.

- **Server-side** `_strip_thinking_tags()` in `app/queue.py` handles three patterns: (1) ` thinking... response` blocks are removed entirely; (2) `<|channel|>analysis<|message|>...<|end|>?` (reasoning) is stripped entirely — `<|end|>` is optional to avoid deleting the entire response when gpt-oss-20b omits it; (3) `<|channel|>commentary<|message|>...<|end|>` (actual answer) is **unwrapped** — tags removed, inner content kept. Malformed `<|channel|>...` without `<|message|>` is stripped. **`app/llamacpp_client.py:_process_stream_chunk()`** performs an unconditional buffer flush on `_thinking_active` transition to prevent token loss between `analysis` and `commentary` blocks. `_strip_generic_reasoning()` removes plain-text chain-of-thought (e.g. "Analyze Persona:", "Final Answer Generation:"); it lives in `queue.py` (a wrapper over `llamacpp_client._strip_generic_reasoning()`) and is applied in `_process_reasoning_request()`. **Structured replies are exempt:** a reply whose first non-space character is `{`, `[` or a code fence is returned untouched — a task plan and a checkpoint verdict legitimately contain marker-like phrases («Analyze attached images…», «Identify commonalities…»), and stripping them garbled the payload (2026-10-16: tasks failed with «the planner returned an unreadable plan»). The streaming twin `_ReasoningStreamFilter` is lossless in the same sense: it only ever strips the not-yet-emitted head, so a marker appearing later inside the answer can no longer splice out text already buffered for emission. English action words (`Analyze`, `Review`, `Plan`, `Check`, …) count as markers only as a line-start heading followed by a colon, and `Let me know` / `Let's get started` are ordinary prose, so a greeting capability list is never cut to its tail (tested in `tests/test_llamacpp_client.py` and `tests/test_reasoning_strip_js.py`).
- **Client-side** `_stripThinkingTags()` in `events.js` mirrors server logic and is applied during streaming (`<|channel|>...` tags and generic reasoning), with `_stripGenericReasoning()` stripping generic reasoning patterns in real time.
- **Repetition-loop detection** — `app/llamacpp_client.py` routes all streamed content through a `_LoopGuard` (`_repetition_cutoff`: scan window 4096 chars, block = last 200 chars, cycle = ≥3 equal-gap repetitions). The guard holds back the last 1500 chars so a detected loop is cut before reaching the user (`⚠️ … interrupted by a repetition loop`). **Adaptive hold (slow streams):** the hold is sized in chars, so on a CPU box (~1.6 tok/s) a typical 600–1400 char answer never exceeds it and would arrive as one block after generation finished. Both `_LoopGuard` and `_ReasoningStreamFilter` therefore shrink their hold adaptively: after 40 `feed()` calls (many small feeds = slow stream) the hold linearly shrinks by 30 chars per extra feed, flooring at 300 chars. Fast GPU streams (few large chunks) keep the full hold-back; loop detection is unaffected (it needs 600+ chars of history, and the post-stream safety net cuts anything the smaller hold let through). On clean stream end both backends flush in a fixed order — `_stream_buffer` remainder (through `_loop_guard.feed()`), `_reasoning_stream.flush()`, `_loop_guard.flush()` — so short answers (< hold-back) are never dropped or reordered. A server-side safety net, `strip_repetition_loop()` in `_process_reasoning_request()`, cuts loops missed in streaming and retries once.
- **Answer text hygiene (v14.2)** — `app/text_hygiene.py:sanitize_foreign_script_insertions()` runs in `_save_and_respond()` and the chat-tool finalization: it removes CJK/Kana/Hangul runs glued directly to Cyrillic/Latin letters (for example, a Russian word followed immediately by the Chinese word for "remind", or the Chinese word for "little person" attached to a Russian adjective), preserves spaced, quoted, code-block and all-CJK content, repairs a Latin run inside a Russian word (`пасmurно` → `пасмурно`) while leaving URLs, code and ASCII acronyms untouched, and maps a known English stem glued to a Russian ending (`warmая` → `тёплая`). Chat/reasoning prompts require the response language and forbid unrequested script switches, Latin/Cyrillic mixing and foreign words. Tests: `tests/test_text_hygiene.py`.
- **Thinking-phase status** — the reasoning model streams no content tokens during `reasoning_content` (thinking), so between "model loaded" and "first content token" the queue would otherwise show nothing. Both backends accept a `status_callback` and fire it with `"generating"` right after the completion POST returns (model loaded, SSE headers back); `_process_reasoning_request()` turns it into the `reasoning_thinking` stage («Thinking...»), which the frontend ticks with a per-second counter until the first content token removes the indicator.

**Web search context**: `_get_context_for_model()` prepends web search results with a prominent heading ("Web search results — use this data as your primary source.") so the reasoning model treats them as authoritative; `reasoning.template` (ru + en) contains the same softened rule ("use them as primary source"). (Historically the instruction was the stricter "USE ONLY THIS DATA".)

## RLM Deep Analysis (v12.1)

An explicit **"Deep analysis" toggle** in the chat UI (`chat.html` `#rlm-toggle`; `sendRlmAnalysis()` in `chat-init.js` branches off the normal send flow) submits the current question + selected documents to `POST /api/rlm/analyze` (`app/routes/rlm.py`). Documents are picked by clicking them in the documents panel (`rlmSelectedDocs` in `chat-documents.js` is the corpus, read by every submit through `window.getSelectedDocIds()`, and highlights picks with a green `.rlm-selected` frame + `✓`); an image can be attached alongside the question. A toggle with no corpus (no documents and no image) and no attached document refuses the send with a localized notice and stays checked — it used to un-check silently and send an ordinary chat, so the user never learned that the analysis had not run; an image without a question is rejected by the route. The route accepts `multipart/form-data` (`session_id` + `doc_ids` JSON + `text` + optional `file`), enforces authentication, session + document ownership, validates quota/downscales the image, persists the user message (text + image) so it survives page reload, and returns `202` with `task_id`/`position`/`user_message_id`/`resize_notice`.

### Task orchestration

`rlm_analysis` is a slow-worker GPU task: `_classify_queue_fast()` routes it to the slow queue, `_get_model_for_task()` maps it to `reasoning`, and the slow worker holds `_gpu_lock` for the whole task. `_process_rlm_task()` in `app/queue.py`:

1. requests `ensure_vram_for_reasoning()`, then marks the GPU busy for the whole analysis (`ResourceManager.mark_rlm_busy()` / `mark_rlm_idle()`; `_rlm_busy` extends `is_gpu_busy()`, so the v11.5 watchdog-skip guard covers RLM too) and publishes the `loading_reasoning_model` stage;
2. builds the corpus from the **selected documents only** (text extracted via `extract_text_from_file()`) — not RAG;
3. if the request carries an attached image (`file_data` in the task payload), requests `ensure_vram_for("multimodal")` and describes it through `MultimodalModule.describe_image_for_rlm()` (new `prompts/{ru,en}/rlm_image.template`), adding the detailed text description to the corpus as an `"Image (file_name)"` document; a failed or empty description returns the localised «Unable to recognize the image for deep analysis» error; after the image phase `ensure_vram_for_reasoning()` is re-checked (the multimodal model gets unloaded);
4. rejects the corpus before any GPU work when its total size exceeds the `RLM_MAX_CORPUS_CHARS` (default 50 000 000 chars) OOM cap — the localized error tells the user to select fewer/smaller documents and the model is never loaded; then runs a reasoning actor loop (`modules/rlm.py:RlmModule.run()`) capped at `RLM_MAX_STEPS` (default 18). The per-host step allowance comes from the resource ladder `_resource_step_budget()` (24 GB+→18, 16 GB→12, 12 GB→10, 8 GB→8, CPU/<8 GB→6); the context window never cuts steps — `_obs_trunc_for_context()` compresses per-step observations instead (down to an 800-char floor) so the trajectory fits 95% of the reasoning `context_length` minus a 1000-token reserve, and a window too small even for a minimal one-observation-per-step trajectory still degrades to 1 step instead of dying with «Request too long». Each step calls the resident reasoning model with the four tools `python` / `llm` / `web_fetch` / `final`; `final(answer)` (or a plain text answer) ends the loop. **The final step offers only the `final` tool** — the template stays tool-aware (withholding ALL tools made some models, e.g. Qwen3.6, print the call as plain text that leaked to the user as «internal dialogue»), but `python`/`llm`/`web_fetch` are unreachable; a `parse_leaked_tool_calls()` guard parses printed `<function=…><parameter=…>` blocks back into structured calls (a leaked `final` yields the answer, a leaked `python` runs and the analysis continues), and a non-final tool executed on the last step grants ONE bounded final-only finalize call so the gathered observation reaches the answer instead of dying at «step limit reached». `llm()` is a sub-model call capped at `RLM_SUB_MAX_TOKENS` (1024); `web_fetch()` runs a SearXNG search (top 3 results, snippet-based) through the **parent** process, capped at `RLM_WEB_MAX_FETCHES` (5) per analysis. Cancellation (Redis flag) is checked each step. The answer **language** is pinned via `{response_language}` in `prompts/{ru,en}/rlm.template` plus localized `build_user_prompt()` and `broker_llm()`, and an anti-premature-`final` guard rejects a `final()` call for a multi-file corpus before any `python` inspection has run — the run continues with a corrective tool message instead of closing early. The templates also tell the actor that `re`/`math` are already available in the sandbox (no `import`, no `lambda`) and that a failing python call must be fixed, not repeated.

The whole analysis is **one GPU task**: the reasoning model is JIT-loaded once and kept resident across the actor's turns (its `ttl=1s` reload cost is accepted). On completion the per-step trace (step/tool/args/observation) is stored to the Redis key `rlm_trace:<task_id>` (TTL 3600) and the answer is saved via `_save_and_respond()` with `extra` metadata `model_type="rlm"` / `rlm_trace_task_id` / `rlm_steps`. The DB message carries `model_type="rlm"` (its own 🔬🧠 header emoji), and the trace also persists (as a diagnosable key) when the run ends in an error.

### Sandbox isolation

`app/rlm_sandbox.py:RlmSandbox` executes model-generated code in a persistent forked child process:

- code is AST-whitelisted before execution — `validate_code()` rejects imports, function/class definitions, `with`/`lambda`/`yield`, and dunder access (`FORBIDDEN_NODES` / `FORBIDDEN_NAMES` / `FORBIDDEN attribute`); the child namespace is limited to `SAFE_BUILTINS`;
- `RLM_CODE_TIMEOUT` (default 15 s, refreshed on each IPC callback) bounds every snippet; on timeout the child is killed. rlimits: address space (2 GB), CPU seconds, zero processes/files/core;
- the child has **no direct network or filesystem access** — `llm()` and `web_fetch()` are IPC callbacks (`SandboxBroker`) that round-trip to the parent, which executes the tool and streams the result back into the sandbox namespace;
- `final(answer)` raises an internal signal that ends the run with the answer; observations are truncated to `RLM_OBS_TRUNC` (4000 chars).

### Config, stages & UI

Env vars (`app/config.py`, mirrored in `.env` / `.env.example`): `RLM_ENABLED` (true), `RLM_ACTOR_MODEL` (reasoning), `RLM_MAX_STEPS` (18 — hard ceiling; the ladder and platform decide the real budget), `RLM_TASK_TIMEOUT` (0 — auto-derive the wall-clock deadline from the step budget and platform: GPU 120+90×steps, CPU 240+300×steps seconds; `-1` disables, any positive value is used as-is; on expiry the run ends with the localized «task exceeded the time limit» error and the partial trace is saved), `RLM_CODE_TIMEOUT` (15 s), `RLM_OBS_TRUNC` (4000 — upper bound; the context-fitted value may be lower), `RLM_SUB_MAX_TOKENS` (1024), `RLM_WEB_MAX_FETCHES` (5), `RLM_MAX_CORPUS_CHARS` (50 000 000).

Progress stages stream via `task_progress`: `loading_reasoning_model`, then `rlm_reading` ("Deep analysis: reading documents"), `rlm_step` ("🔬 Deep analysis: phase %s", with a per-step counter via `STAGE_COUNTER_KEYS`), `rlm_searching_web` (reuses the existing search label), `rlm_submodel`, and finally `rlm_finalizing`. On completion `appendRlmTraceBlock()` in `events.js` attaches a collapsible «🔬 Deep analysis (N steps)» summary to the last assistant message — the full per-step trace stays in the Redis key and is not rendered yet.

## Document Image Processing and Scanned PDF OCR (v12.1)

`describe_document_image` handles uploaded image documents and PDFs that contain no extractable text. For a scanned PDF, the worker reads the page count with `pdfinfo`, renders each page to a 1536-pixel JPEG with `pdftoppm`, and asks the multimodal model to describe the page and transcribe readable text. For an uploaded image, it describes the image directly. The output is saved beside the original as `.recognized_text` and queued for normal RAG indexing, making scanned pages, labels, and diagrams searchable. Poppler utilities are installed in the web image.

## HTML Message Preview

`GET /api/html-preview/<message_id>` (`app/routes/messages.py`) serves the first HTML code block from an authenticated user's own chat message in a separate response with a preview-specific CSP. This avoids the chat page's strict CSP blocking local previews. `_ensure_three_importmap()` repairs generated Three.js pages that import CDN addon modules without an import map: it injects a JSON-serialized map and rewrites compatible CDN imports to `three` aliases. Only `from`/`import` module specifiers are rewritten — a classic loader keeps its CDN URLs in string literals, and rewriting those once made `s.src='three'` request `/api/html-preview/three` (404 JSON) while the saved file worked (measured 2026-12-06). Pages with an existing map are left untouched.

## Task Cancellation

- **Client**: cancel button (`■`) in streaming messages → POST `/api/cancel_task/{task_id}`.
- **Server**: `cancel_task(task_id)` sets Redis flag `task:cancel:{task_id}` with TTL. It finds the request in the four queue lists as well as the processing hashes, so a request that has not been dequeued yet is cancellable too.
- `_is_task_cancelled(task_id)` checked in every streaming loop iteration, and once more **before** the work starts (`_process_single_task` → `_drop_cancelled_task`): a request cancelled while waiting used to run to completion and hold the GPU. A dropped request stores a localized cancellation envelope so the client's poll terminates.
- **Deleted chat**: `POST /api/sessions/<id>/delete` calls `cancel_session_requests()` first — `cancel_session_tasks()` flags every queued/in-flight request of the session and sets `session:cancelled:<id>` for the children a running request requeues after the delete (`_process_single_task` drops a request whose session marker is set). Without it the request kept the GPU and the queue slot and wrote its answer into the deleted session.
- **SSE event**: `stream_cancelled` → updates UI.
- **Image gen/edit**: pre/post checks before blocking HTTP calls (`_call_wrapper()`, `generate_image_params()`).
- **Video gen**: background cancel checker thread (`_start_cancel_checker()`) polls every 2s, restarts LTX container on detection. 8 cancel return points across 4 task types.

## Generation Progress

- **SSE events**: `task_progress` (stage labels), `video_step` (progress bar), `image_step` (progress bar), `image_preview` (base64 preview during generation).
- **Chat/reasoning stages** — `routing` → `searching_documents`/`searching_web` → `loading_reasoning_model` → `reasoning_thinking` → streaming indicator. Stage→label maps: `events.js:STAGE_LABEL_KEYS` (+ `STAGE_COUNTER_KEYS` for `results`/`chunks` counts with `%s` placeholders), localized labels in `chat.html` TRANSLATIONS. Counters and the per-phase elapsed-seconds timer are client-side; the frontend keeps one progress element per session because phase chains cross task ids (fast-worker search → requeued reasoning task).
- **Server endpoints** in `app/routes/queue.py`: `POST /api/queue/internal/sd_preview`, `POST /api/queue/internal/sd_step`, `GET /api/queue/progress/<task_id>`.
- **Progress persistence**: `_save_progress()` stores in Redis hash (`task_progress:{task_id}`) with TTL 30 min. `_cleanup_progress()` removes on completion.
- **Client restore**: `restoreTaskProgress()` in `events.js` fetches `/api/queue/progress/{taskId}` on SSE reconnect/page reload.

**Stage labels** (Russian): `preparing_gpu`, `analyzing`, `analyzing_image`, `analyzing_prompt`, `generating_video`, `generating_image`, `editing_image`, `loading_reasoning_model`, `capturing_snapshot`.

## Camera Rooms CRUD

- **`app/cameradb.py`** — CRUD for `camera_rooms` table.
- **`app/morph.py`** — pymorphy3 Russian morphological analysis (generates declension forms: nomn, accs, loct).
- **`app/static/js/admin-cameras.js`** — admin UI.
- **DB table**: `camera_rooms` (code TEXT PK, name_forms TEXT[], enabled BOOLEAN, sort_order INTEGER, created_at, updated_at).
- **API endpoints** in `app/routes/admin.py`: `GET /admin/api/cameras`, `PUT /admin/api/cameras/<code>/toggle`, `POST /admin/api/cameras/sync`, `GET /admin/api/cameras/<code>/proxy`.
- **Morphology**: `generate_room_name_forms(name)` generates up to 3 declension forms. Filters adjectives by gender to avoid wrong-gender forms.
- **Router prompt**: `modules/base.py:_build_camera_prompt_section()` dynamically builds camera section from DB with all declension forms.
- **Camera module**: `modules/cam.py` loads rooms from DB, resolves declensions via `get_room_code()`.
- **Migration**: `migrate_name_forms()` in `app/__init__.py` regenerates existing room forms with pymorphy3 on startup.
- **Dependency**: `pymorphy3>=2.0.6`.

## Voice dialog (v14.3)

`app/static/js/chat-voice-dialog.js` implements the web voice dialog: on desktop `🎤` records a one-shot voice message and `🗣️` opens the dialog; on mobile one `🎤` opens a choice sheet. Opening starts listen-on-pause immediately on an armed recorder (a small pre-roll buffer, speech-frame start, ~1.2 s silence stop). The compact panel has one primary button: red **Stop recording** while listening and dark-yellow **Stop / Interrupt** while transcribing, queued, thinking or speaking. Turns post to `POST /api/voice/dialog/turn` and run as a `voice_dialog` task on the shared chat queue and `_gpu_lock`; the worker performs one JSON combined triage call (`app/voice_triage.py`, `prompts/{en,ru}/voice_triage_combined.template`) that returns dialog reply + action + slots. Layer 1 saves the reply directly; Layer 2 handles time, scheduler reminders and human-readable FLAI help (`app/voice_help.py`); Layer 3 publishes a style-matched prelude from `prompts/{en,ru}/voice_preludes_by_style.json` and re-queues the transcript through the normal chat pipeline (`long_handoff` closes the panel for video and background tasks). Streamed sentences are spoken in order, with the current sentence highlighted through `::highlight(voice-reading)`. Regular per-message TTS highlights through `::highlight(tts-reading)` using the same token-based helper in `chat-utils.js`. Tests: `tests/test_voice_dialog.py`, `tests/test_voice_dialog_ui.py`, `tests/test_voice_triage.py`, `tests/test_voice_help.py`.

## Combined Voice + Image Recording

`app/static/js/chat-recording.js`: if image already attached when voice is recorded, voice stored as `attachedVoiceBlob` instead of replacing `attachedFile`. Preview shows `"image.jpg + 🎤 voice.webm"`.

Server: `_process_transcribe_task()` continues with a `type: "image"` task whenever the message carries an image (`type: "doc_chat"` when it also carries a document, otherwise a plain `text` task). The pairing works in BOTH attachment layouts: the audio items are read from the `voice` field and the `file` parts first, then the image is taken from the legacy slot when that slot holds one, otherwise from the first queued image, and the full image list travels in `request_data["images"]` so the vision model receives every attached picture. Audio bytes are never handed to the multimodal call as an image. Tests: `tests/test_voice_image_pairing.py`.

## Images Already in the Conversation (v14.3)

A follow-up question about an earlier picture does not need the file attached again.
`app/session_images.py:list_session_images()` walks the active branch of a session
and collects every image stored in message rows — user attachments (including the
extra images in the content JSON), camera snapshots and generated images — with a
stable id `message_id:index`, origin, file name and short caption. The chat loop
injects this catalogue into the system context (`format_session_images_section`);
the router/kernel digest gets a compact version that tells the classifier a
follow-up about an existing image is ordinary chat with `view_image`, never
history search, camera, RAG or image generation.

The `view_image` tool accepts an image id or file name (or the most recent image
when omitted) and a question. It resolves the image inside the caller's own
session — or the attached images of a background task step — reads the bytes only
after a realpath containment check inside `<UPLOAD_FOLDER>/<session-or-task>/`,
and calls the multimodal model in `mode="view"` (`prompts/{en,ru}/view_image.template`).
The call is wrapped in `RedisRequestQueue.gpu_lock_guard()`: a chat worker already
holds the global GPU lock and re-enters it, while a background-task step acquires
the lock and the client's VRAM gate before loading the model. `view_image` is in
`NARROWING_EXEMPT_TOOLS`, so the request kernel cannot remove it from the turn.
Tests: `tests/test_session_images.py`.

## Multiple Audio Attachments

A chat message or a task submission accepts up to `MAX_CHAT_AUDIO` (4) audio items in total — one microphone recording plus audio files, e.g. 1 voice + 3 files or 4 files (`app/config.py`, `.env`, `.env.example`). The chat route (`app/routes/messages.py`) collects every `file` part the audio module recognizes plus the separate `voice` recording (the recording first, then the files in attachment order), refuses the excess with the localized `max_audio_reached` message and stores every part on disk with its `file_path` in the content JSON. A document or an image attached to the same message rides along (`doc_file_*`, `image_data` / `images`) because the audio type wins the request type — the document used to win it and the audio was never transcribed.

`_process_transcribe_task()` (`app/queue.py`) transcribes every item in order, writes one assistant message per audio (`🎤 Transcribed (name): ` when several items ride the message, the plain `🎤 Transcribed: ` for a lone one) and always re-queues the answer: `doc_chat` when a document is attached, `image` when an image is, otherwise `text`. The model's question is the typed text followed by every transcript (no file-name labels inside it), so an audio file next to a typed question is answered — the old handler keyed the whole answer on `voice_record`, and a plain audio file was transcribed and then dropped. Tasks share the cap through `_save_task_audio()` (`app/routes/tasks.py`); the frontend mirrors it with a toast (`app/static/js/chat-init.js` when attaching, `chat-recording.js` when recording, the `max_audio_reached` msgid). Tests: `tests/test_multi_audio_chat.py`, `tests/test_multi_attachment_ui.py`, `tests/test_tasks_ui.py`.

## Clipboard Image Paste

`app/static/js/chat-init.js` adds a `paste` listener on the message input. Behavior priorities:

1. **Text only in clipboard** → default text paste (handler returns early, browser handles it).
2. **Image only** → `preventDefault()`, blob is wrapped into a generated `File` named `pasted_YYYYMMDD_HHMMSS.<ext>` (extension derived from MIME type, `jpeg` → `jpg`), attached as `attachedFile`, and the standard file preview (name + size) is shown.
3. **Both text and image** (e.g. copying a picture from a browser carries an HTML/text snippet alongside the bitmap) → the image wins: `preventDefault()` fires and the text is discarded.

No backend changes: the pasted file travels through the same `FormData` upload path as a file picked via the attach button. Non-image clipboard content (files, PDFs) is ignored.

## Multi-Tab Session Fix

**Problem**: `session_id` was read exclusively from Flask cookie. Flask cookies are shared between all tabs of the same browser. When a user created a new session in one tab and sent a message in another, the message could end up in the wrong session.

**Solution**: Client now sends `session_id` in the request body. Server validates it (UUID v4 + user ownership) and uses it if valid, falling back to Flask cookie for backward compatibility.

- `app/static/js/chat-init.js`: `sendMessage()` includes `session_id: currentSessionId` in both JSON and FormData requests.
- `app/routes/messages.py`: `send_message()` reads `session_id` from request body, validates (UUID v4 + DB ownership), updates Flask session.

## UI Queue Indicators

`chat-queue.js`:
- `fetchQueueStatus()` builds `newInfo` from server data only (no `pendingRequestIds` race guard).
- **Multiple ⚡ prevention**: only one session shows ⚡ at a time — the rest show ⏳ with real queue positions from server.
- **Queue position display**: uses nullish coalescing (`??`) — position 0 (extra processing tasks) shows ⏳ without a number, normal queue positions show ⏳ N.
- **Background tasks invisible**: `fact_extraction_task` and `fact_merge_task` are filtered out by `_BACKGROUND_TASK_TYPES` in `get_user_requests_status()` — they never trigger ⚡ or ⏳ indicators.

**⚡ recovery after task chain**: `events.js` — after every `clearSessionQueue()` call, `setTimeout(fetchQueueStatus, 500)` is scheduled. This polls the server for the next queued task, restoring ⚡ when the next task moves from queue to processing.

## Per-Request Token Usage Counters

Every assistant message header shows real billed tokens between the ⏱️ duration and the 🚀 tokens-per-second segments: `…| ⏱️ 12.4 s | 🔢 (▲1 234 ▼45) tok | 🚀 0.8 tok/s |` (▲ first = the user's outgoing request — everything billed on the way IN: prompt text, images, video frames, documents; ▼ second = the model's incoming answer — completion, `tokens_unit` msgid, rendered per language).

**Backend** (`app/queue.py` + `app/utils.py`):
- `_process_request()` opens ONE thread-local usage account per task (`begin_usage_account()` in `app/utils.py` — `begin/record/finish/current` family) for every LLM task type; bookkeeping-only types (`index_document`, `reindex_all_embeddings`, `fact_extraction_task`, `fact_merge_task`) are excluded and `_process_single_task()` finally drops leftovers.
- Every LLM call accumulates its real `prompt_tokens`/`completion_tokens` through `_record_prompt_tokens()` in `app/llamacpp_client.py` → `record_usage_for_current()`.
- Requeued tasks (reasoning, image_gen, video) carry the fast worker's half-account inside `request_data` (`request_id`, `submitted_at`, `usage_accum`; `_requeue_*_task()`), `_process_request()` re-seeds it with the bias on the slow worker.
- `_save_and_respond()` consumes the account (`finish_usage_account()`): the result dict and `messages.prompt_tokens` (new INTEGER column, `app/database.py` migration) both carry the totals; `process_time` is overridden to the full request duration (`submitted_at` → finish). `consume_usage=False` keeps the account open for multi-message tasks (camera snapshot + description pair; the description consumes the merged totals).
- Unknown/absent values (legacy rows with `prompt_tokens=NULL`) are stored as NULL and render only the known side.

**Frontend** (`chat-utils.js:tokenStatsHTML()`, shared by history render and live finalize):
- `tokenStatsHTML()` renders only the known sides (e.g. `🔢 (▲1 234) tok` when the answer side is unknown); empty/zero totals render nothing.
- The `window.displayMessage` wrapper in `chat-init.js` must forward ALL positional parameters of the wrapped function — it previously dropped the 19th (`promptTokens`), hiding input tokens in every SSE path. Guard: `tests/test_js_signatures.py` asserts wrapper signature == wrapped signature and positional forwarding.

## Admin User Token Totals

`GET /admin/api/users` returns `outgoing_tokens` and `incoming_tokens` for each non-admin account. These are computed from messages joined through the user's `chat_sessions`: outgoing (the user's requests) sums `messages.prompt_tokens`, and incoming (the model's answers) sums `messages.completion_tokens`. The admin users table displays the columns immediately after Sessions; both are sortable numeric fields. No schema change is needed. Full backups include `chat_sessions` and `messages`, so both inputs to these aggregates are restored; users-only backups include only `users` and intentionally do not preserve chat history or token totals.

## Chat Auto-Scroll

- **`_isLoadingMessages` flag** in `chat-messages.js` prevents N competing async scroll callbacks when loading message history.
- **`isNearBottom()`** threshold = 200px — only auto-scrolls when user is near the bottom of the chat.
- **`scrollToBottom()`** simplified — single `scrollTo()` call with `behavior: 'smooth'`.
- **`overflow-anchor: none`** on chat container CSS — prevents browser from auto-scrolling to anchored element during DOM updates.

## Lazy Loading

All `<img>` and `<video>` elements created with `loading = 'lazy'`.

## llama-swap Configuration

- All llama.cpp models share a single `llm_fast` group with `swap: true`.
- `seen_aliases` set in `generate_yaml()` prevents duplicate aliases when multiple modules share the same GGUF file.
- Config auto-generated from DB at startup into `llama-swap-config/`.
- `include_preload` parameter controls `hooks.on_startup` preload hook: `False` on initial startup (prevents crash from stale on-disk YAML), `True` on admin reload and dry_load.

## Multimodal Models

MUST be in a subdirectory with `mmproj-*.gguf` (e.g. `Qwen3VL-8B-Instruct-Q4_K_M/`).

## Helpers

- `app/circuit_breaker.py` — per-model-type circuit breakers (chat, reasoning, multimodal, embedding)
- `app/resource_manager.py` — centralized VRAM management (see `docs/VRAM_MANAGEMENT.md`)
- `app/llama_swap_config.py` — llama-swap YAML generation
- `app/slm_import.py` — SLM background import
- `app/model_config.py` — model configuration
- `app/config.py` — app configuration (env vars loaded here; both `.env` and `.env.example` must be kept in sync)
- `app/db.py` — database helpers; `save_message()` returns the real message id via `INSERT … RETURNING id` (`cursor.lastrowid` is always 0 on PostgreSQL/psycopg2)
- `app/events.py` — SSE event publishing
- `app/userdb.py` — user database operations
- `app/validators.py` — input validation
- `app/cli.py` — Flask CLI commands
- `app/cameradb.py` — camera rooms CRUD
- `app/morph.py` — Russian morphology
- `app/utils.py` — shared utilities: `clean_markdown_for_tts()` strips markdown before TTS synthesis, `estimate_tokens()` estimates token count, `chunk_text()` splits text, `_gguf_scalar()` extracts Python scalars from GGUF reader fields, `translate_sd_error()` translates sd.cpp errors; per-request usage accounts (`begin_usage_account()` / `record_usage_for_current()` / `finish_usage_account()`) feed the message-header token counters
