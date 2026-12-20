## [v14.3] — Unreleased

### Added

- **Follow-up questions about images already in the conversation.** A chat now
  lists the images on the active branch (user attachments, camera snapshots and
  generated images) with stable ids (`message_id:index`) and asks the vision
  model through the `view_image` tool, so the person can ask another question
  about an earlier picture without attaching it again. The tool resolves an id or
  file name, confines reads to the caller's own session/task upload folder and
  runs under the GPU lock; the session list is injected into the chat context and
  the router/kernel prompts treat image follow-ups as ordinary chat rather than
  history search. Tests: `tests/test_session_images.py`.

### Fixed

- **Web turns keep the kernel's tool selection.** The dictated-voice fallback
  rebuilt the whole tool catalogue whenever `display_text` was absent — which is
  every ordinary web or API turn — so `generate_music` (and other generators)
  stayed exposed on questions about an image and a song was created in the
  background. `_chat_tools_for_turn()` now rebuilds the catalogue only when
  `display_text` is explicitly present and empty; normal chat keeps the kernel's
  narrowed tools. Image-follow-up rules in the router/kernel prompts and the
  image hint now route a question about an existing image to ordinary chat with
  `view_image`, never RAG, search, reasoning, history, camera or generation, even
  for a short follow-up. Tests: `tests/test_session_images.py`,
  `tests/test_voice_isolation.py`.
- **Image follow-up status labels are localized.** `view_image` has its own
  `tool_view_image` label and `viewing_image` progress stage in `events.js` and
  `chat.html`, with English and Russian catalog entries, so the Russian profile
  never shows the raw tool name. `tests/test_tool_stages.py` now verifies every
  tool label and stage translation in both catalogs.

### Changed

- **Document cards are split into three rows.** A document card now shows the
  name with the delete icon at the end of its first row, the date/time, size and
  processing duration in the second row, and the embedding/description model,
  share audience, graph, versions, share, move and index controls in the third
  row. Tests: `tests/test_document_card_rows.py`.
- **Deploy scripts migrate PostgreSQL major versions.** Before the stack is
  rebuilt, `deploy.sh` and `deploy-ru.sh` detect the major version stored in the
  PostgreSQL volume and the one configured in Compose. On a major bump they take
  a `pg_dump` backup and a tar archive of the old volume, replace the volume,
  start the new PostgreSQL image and restore the dump before launching the
  stack; a downgrade or a stopped database with pending data aborts with an
  actionable message. Tests: `tests/test_deploy_pg_migration.py`.

## [v14.2] — 2026-12-20

### Added

- **Clickable RAG citations.** Numbered retrieved chunks carry a safe
  `/api/documents/<id>?chunk=<index>` link in the prompt; answers repeat that exact Markdown
  link and the chat client opens the caller's document preview instead of downloading. The
  citation prompt is installed in both languages and only links to retrieved, readable
  documents. Tests: `tests/test_rag_citations.py`.
- **Instant session search, groups and pinning.** `GET /api/sessions` accepts `q`
  (PostgreSQL full-text plus substring fallback over titles and messages, no model call) and
  `group_id`; `session_groups` plus `chat_sessions.group_id`/`pinned` back the new
  group CRUD, per-session group and pin endpoints, and the Sessions toolbar/filter UI.
  Existing `session_folders`/`folder_id` databases are migrated automatically at startup
  (see Migration). Tests: `tests/test_session_search.py`.
- **Installable PWA and browser notifications.** `/manifest.webmanifest` and root-scoped
  `/sw.js` make the web UI installable on HTTPS/localhost; the service worker never caches
  API/admin responses. The profile button requests notification permission, and reminders
  and finished tasks post notifications through it; optional background Web Push sends to
  subscribed browsers through the browser's push service while FLAI is closed (see below).
  Tests: `tests/test_pwa.py`.
- **Optional background Web Push.** `app/web_push.py` implements VAPID ES256 and RFC 8291
  `aes128gcm` delivery without a bundled relay; each account opts in from the profile
  popup, subscriptions live in `push_subscriptions`, keys are generated once in
  `WEB_PUSH_VAPID_FILE` (mode 0600), and `cryptography` is declared explicitly. Scheduler
  deliveries and one deduplicated terminal task update trigger it best-effort; expired
  endpoints (404/410) are dropped. Requires HTTPS/localhost and outbound internet to the
  browser push service. Tests: `tests/test_web_push.py`.
- **Observability pack and detailed metrics.** `monitoring/grafana/flai-dashboard.json` and
  `monitoring/prometheus/flai-alerts.yml` cover existing `/metrics` series plus p95 panels
  and the `FlaiGpuLockWaitHigh` alert for the new histograms; Grafana is not bundled
  (AGPL-3.0) and remains operator-managed. `/metrics` now exposes
  `flai_stage_duration_seconds{stage}` and `flai_gpu_lock_wait_seconds{worker}` recorded by
  the queue. Docs: `docs/MONITORING*.md`; tests: `tests/test_monitoring_pack.py`,
  `tests/test_metrics_detail.py`.
- **Admin update check and `deploy.sh --rollback`.** An explicit admin button calls a
  cached, read-only GitHub release check (no background polling or telemetry) and shows a
  localized banner/link. Deploy scripts record the previous image tag and stack state in
  git-ignored `.flai-deploy-state` and update `FLAI_IMAGE_TAG` in `.env`; `--rollback` takes
  a mandatory pre-rollback PostgreSQL dump, restores the previous tag, and warns that
  database schema changes are not reversed. Tests: `tests/test_admin_update_check.py`,
  `tests/test_deploy_rollback.py`.
- **Answer regeneration and variants.** `messages.parent_id` and
  `chat_sessions.active_leaf_id` form a message tree (existing linear rows are backfilled);
  history/context reads follow the active branch, branch mutations clear the rolling
  summary, and regeneration skips memory extraction. `POST /api/sessions/<id>/messages/<mid>/regenerate`
  answers the original user message again as a new active sibling; earlier answers are refused
  by the route and lose the button, with a localized notice. Switching to a variant that has no
  descendants re-parents the active tail under it, so every later message stays visible and
  the selected variant plus the shared tail feed the model context. The chat UI shows a
  regenerate button (🔄, last answer only) and variant switcher (`◀ 1/N ▶`); sent user
  messages are not edited in place (the edit route and ✏️ button are removed, so audio and
  voice messages have no edit affordance either). The assistant help explains the remaining
  controls and session groups. Tests: `tests/test_message_branching.py`,
  `tests/test_help_topics.py`.
- **Targeted edits inside a document.** `edit_document` accepts an `edits` list with
  locators — unique `replace` snippet, markdown `heading` section, spreadsheet `row` or
  `cell` (optional sheet) — beside whole-body replacement, refusing ambiguous/missing
  locators before writing; the version note records what changed and the versions dialog
  keeps its diff. Tests: `tests/test_document_targeted_edits.py`.

### Changed

- **Dependency refresh for v14.2.** `requirements.lock` moved to gunicorn 27.0.1, tree-sitter 0.27.0, protobuf 7.37.1, regex 2026.12.19 and xlsxwriter 3.3.7; the Python/Debian base digests, DOMPurify 3.5.1 (closes 24 advisories), marked 18.4.2, 3d-force-graph 1.81.2 and force-graph 1.52.1 were refreshed. Runtime images moved to PostgreSQL 19.0 (dump/restore into a fresh volume, counts preserved), Redis 8.12.2, SearXNG 2026.12.19, Whisper 2.0.1, llama-swap v284 with llama.cpp b13499 and stable-diffusion.cpp commit `da36a8e`. Sidecars moved to soundfile 0.14.0, Demucs 4.1.0, torch 2.16.0/torchaudio 2.11.1 (plus LTX CPU torch 2.16.0/torchvision 0.29.1), Piper Flask 3.1.3 and gunicorn 27.0.1; LTX/ACE-Step commits and dependencies are pinned. The sd.cpp wrapper now uses `--backend te=cpu` and `--attn-type off,diffusion=flash`. Heavy live gates (image, Wan/LTX video, music, WeMM, voice isolation) passed sequentially with host-memory guarding; docs: `docs/UPGRADES*.md`; tests: `tests/test_runtime_pins.py`, `tests/test_video_backends.py`.

### Fixed

- **Personal facts stay out of unrelated answers.** `_active_facts_block()` is now called
  only when `skip_slm` is false; the request kernel marks identity and small-talk requests
  as needing no memory and the answer prompts forbid reciting the user's profile unless
  asked. Stored facts are still recalled when the question actually needs them. Tests:
  `tests/test_context_assembly.py`.
- **Accidental glued foreign-script inserts are removed from answers.**
  `app/text_hygiene.py:sanitize_foreign_script_insertions()` strips CJK/Kana/Hangul runs
  glued directly to Cyrillic or Latin letters on both answer-save paths, while spaced,
  quoted, code and all-CJK content is left untouched; the answer prompts also state the
  response-language rule and forbid unrequested script switches. Tests:
  `tests/test_text_hygiene.py`.
- **The empty-message refusal uses the standard warning prefix.**
  `POST /api/send_message` now answers an empty message with the localized
  `⚠️ Empty message` error instead of a bare sentence. Tests: `tests/test_routes.py`.
- **Expired sessions are noticed when the tab wakes and before a message is sent.**
  `_FlaiSessionInterface.should_set_cookie()` keeps the `/api/session` liveness poll out
  of the eight-hour idle timeout, every 401 under `/api/` carries `session_expired`, and
  the chat checks the session on focus, `pageshow`, `online`, input focus and before
  send, redirecting once to the login page with the draft preserved. Tests:
  `tests/test_session_state.py`.
- **Text selection is visible on message bubbles in both themes.** Separate
  `--flai-selection_bg` / `--flai-selection_text` tokens replace the pale accent-soft
  selection colour in `app/static/css/theme.css`.
- **SVG requests and unadvertised tool calls are handled correctly.** The request kernel's
  `svg-graphics` skill now takes over an `image` intent so the request reaches the chat
  loop and produces SVG instead of a raster image; an explicit empty kernel tool list
  no longer offers `generate_music` and `isolate_voice`; a tool call that was not offered
  in the current turn is refused instead of executed, and the chat prompts forbid
  `generate_music` unless the person asks for music. Tests:
  `tests/test_kernel_route.py`, `tests/test_kernel_tool_selection.py`,
  `tests/test_tool_call_wiring.py`, `tests/test_chat_engine_wiring.py`.

### Migration

- **Session folders become session groups.** `init_db()` creates `session_groups` when
  missing, then renames `session_folders` to `session_groups`, `chat_sessions.folder_id` to
  `group_id`, and their index and constraints (`idx_session_folders_user_name` to
  `idx_session_groups_user_name`, `session_folders_pkey` to `session_groups_pkey`,
  `session_folders_id_not_null` to `session_groups_id_not_null`) on startup. On a legacy
  database the freshly created empty `session_groups` table is dropped before the rename
  (or, if both tables already hold rows, the legacy rows are copied by id before
  `session_folders` is dropped). Existing groups, names and session assignments are
  preserved, the migration is idempotent, and the old `/api/session-folders` endpoint is
  gone (the new endpoint is `/api/session-groups`). Take the usual database backup before
  the first start of v14.2.

## [v14.1] — 2026-12-19

### Added

- **Smart help and diagnostics.** Chat how-to, setup and troubleshooting questions
  (web search, video, documents, notifications, why an answer is slow, "check
  yourself") now route through the kernel intent `help` or marker category 16
  `[-HELP-]` to the chat loop with the bundled `skills/flai-help` skill and the
  read-only `flai_check` tool. The registry `app/help_topics.py` defines 31 topics
  with bilingual how-to references in `prompts/{en,ru}/help_topics.md`; the check
  layer `app/help_checks.py` returns localized findings and reference steps
  (`flai_check(topic="")` lists topics, `topic="all"` runs a 6 s self-diagnostic
  report) with a 1.0 s probe timeout, a 60 s TTL cache, no writes and no secrets,
  hosts, ports, paths or admin-panel instructions in user-facing text (the chat has
  no administrator account; topics 25-30 are explained as managed by the installation
  administrator). On an ordinary web-chat failure with an actionable finding, a
  deterministic `🩺` cause and next step are appended to the same error message
  (`diagnose_failure`, 2 s budget, no model call); API requests (sync and async
  `/v1`), background-task sessions, cancellations, validation errors and healthy
  checks leave the error unchanged. Docs: `docs/HELP.md` / `docs/HELP-ru.md`, README
  links and the sixteen-category count, AGENTS map, ARCHITECTURE and SKILLS entries;
  `check_readme_features.py` requires the smart-help phrase in both READMEs. Tests:
  `tests/test_help_topics.py`, `tests/test_help_checks.py`, `tests/test_help_tool.py`,
  `tests/test_help_skill.py`, `tests/test_kernel_help.py`, `tests/test_router_help.py`,
  `tests/test_help_failure_diagnosis.py`, `tests/test_help_docs.py`.

### Changed

- **New light and dark colour schemes on a shared token layer.** The light theme
  is now **Cool Slate** (cool grey-blue canvas, white cards, deep slate header,
  calm blue accent) and the dark theme **Graphite** (refined dark panels, cleaner
  surface hierarchy, brighter blue accent). Every component stylesheet in
  `app/static/css/` now references semantic `--flai-*` variables defined in the
  new `theme.css` (`:root` for light, `.dark-theme` for dark); `dark-theme.css`
  keeps only the dark-specific rules and native-control colour scheme. The
  light palette gained clearer active tabs, visible microphone/attachment
  buttons, muted meta tone for session dates and message headers, and the dark
  button keeps its saturated red. The offline demo pages were rebuilt with the
  new themes; exported chats include `theme.css`. Tests:
  `tests/test_theme_tokens.py`.
- **Revoked API keys can be deleted.** The profile popup now shows a Delete button
  on already revoked keys; `DELETE /api-keys/tokens/<id>` removes only a revoked
  key owned by the caller and refuses active keys (`404`), so the key list no
  longer grows forever. The confirmation text is localized; the strikethrough
  now applies to the data cells, leaving the action button readable.
- **Long-term memory now lives in PostgreSQL and no longer needs a torch sidecar.**
  Free-text notes, the always-injected profile block and its closed history moved
  from the SuperLocalMemory SQLite daemon into `memory_entries`, beside the typed
  `memory_facts` intervals. `SlmModule` keeps its interface and now talks to
  PostgreSQL directly (`app/memory_store.py`); the old `flai-slm` container,
  its named volume and the per-user SQLite files are gone. Recall ranks the
  profile block first, then lexical token matches with recency and optional
  cosine similarity.
- **Lightweight CPU embedding sidecar for semantic recall.** `services/memory-embed`
  serves `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` through FastEmbed/ONNX on
  `POST /embed`; `MEMORY_EMBED_URL` / `MEMORY_EMBED_TIMEOUT_S` configure the client
  in `app/memory_embed.py`, whose 60-second circuit breaker falls back to lexical
  recall when the sidecar is down or not configured. The `with-slm` profile now
  starts this sidecar instead of SuperLocalMemory; images workflow and Docker Hub
  metadata publish `flai-memory-embed`.
- **Adaptive memory recall threshold (opt-in, off by default).** The adaptive
  cutoff requires the best candidate to clear `SLM_ADAPTIVE_FLOOR` (0.40), stand
  out from the query's background median (`SLM_ADAPTIVE_CONTRAST`, 0.05), and
  keeps facts within `SLM_ADAPTIVE_RATIO` (0.75), capped at
  `SLM_ADAPTIVE_MAX_FACTS` (3) — but it ships off (`SLM_ADAPTIVE_RECALL=0`):
  its four thresholds were tuned on too few questions (a five-question probe
  hit@5 0.8 / MRR 0.7 is four hits of five), so the fixed
  `SLM_MIN_RECALL_SCORE=0.5` is the default. The 300-fact synthetic benchmark
  stays a diagnostic only.
- **Memory migration and cleanup.** `flask memory-migrate-slm` imports active
  rows from a legacy SuperLocalMemory SQLite database (optionally with the
  wrapper metadata side store). Automatic history import on startup is gone;
  `flask import-history-to-slm` remains explicit. Admin user counts read
  `memory_entries` from PostgreSQL, backups include `memory_entries` and
  `memory_facts`, and `/health` reports the memory store and sidecar separately.

- **Dependency and runtime refresh for v14.1.** `flai-web` moved from Python
  3.11.16 to **Python 3.13.18** (`python:3.13-slim` digest-pinned); `requirements.lock`
  was regenerated on 3.13 (97 packages, OSV clean; networkx 3.7, qdrant-client 1.20.1,
  trafilatura 2.4.0, reportlab 5.1.3, urllib3 2.8.1, pdfplumber 0.11.11).
  Crawl4AI moved to **0.9.6** (security release), PostgreSQL to **18.7**, Redis to
  **8.12.0**, Qdrant server to **1.20.4**, SearXNG to **2026.12.12** (digest-pinned),
  Whisper to **v1.11.0** (healthcheck moved from the removed curl binary to python;
  v2.0.1 deferred), and the llama-swap/Vulkan pins were aligned to **v283 /
  llama.cpp b13360** (fixing the deploy-script drift that still pointed to v273/b12407).
  Sidecars memory-embed, Kokoro, voice-isolator and stem-separator moved to Python 3.12
  with pinned bases and requirements; netdiag/wemm updated to Flask 3.1.3 and gunicorn
  26.2.0. CI tests now install `requirements.lock` before test tooling, and the image
  scan matrix tracks the new pins. The Kokoro image now keeps its preloaded
  RUAccent cache in `/app/hf-cache`, so the first Russian phrase works offline
  without a runtime download, and `.dockerignore` excludes local backups and
  working notes from the web build context.

- **Raised upload, storage and API limits; tuned image, video and audio ceilings.**
  `MAX_IMAGE_SIZE_MB`, `MAX_AUDIO_SIZE_MB` and `MAX_VOICE_SIZE_MB` rose to
  **15 MB**, `MAX_DOCUMENTS_PER_USER` to **1000**, `MAX_DOCUMENTS_STORAGE_MB`
  and `MAX_UPLOAD_STORAGE_MB` to **1024 MB**, and `API_RATE_LIMIT` to
  **120 per minute;5000 per hour**. `MAX_IMAGE_SIZE` rose from 1536 to
  **2048 px** (`MAX_IMAGE_SIZE_MULTI` stays 1024 px), `VIDEO_UPLOAD_MAX_WIDTH`
  from 480 to **768 px**, `WHISPER_API_TIMEOUT` from 120 to **600 s**, and the
  new `MAX_AUDIO_DURATION_SECONDS` caps transcription at **1800 s (30 min;
  0 = unlimited)** with a localized refusal before Whisper is woken. Measured
  on the reference host: a 12.7 MB 7000×5000 image resizes to 2048 px in 0.21 s,
  and vision receives 2104 prompt tokens at 2048 px and the same 2104 at
  2560–3840 px and the unscaled photo (2048 px call: 2.60 s; 1536 px: 2.12 s),
  so larger images add no detail; a 15 s/30 MB 1080p clip re-encodes at 768 px
  in 1.05 s to 0.47 MB and gives 8 hybrid stills 2743 vision tokens in 3.63 s
  against 1015 tokens / 2.93 s at 480 px (1080/1920 px give the same 768 px
  stills because the frame cap is 768); Whisper took 6.9/7.2/13.8 s for
  30/60/120 s audio after a ~7 s cold start (RTF 0.11–0.12), so 30 minutes need
  about 200–230 s.

- **Memory and help follow-up fixes.** `flask memory-migrate-slm` (declared in
  `app/cli.py`) is now registered on the app CLI, so the documented legacy-memory
  migration command runs instead of `No such command`. Typed fact extraction
  deduplicates against active `memory_facts` instead of the free-text
  `memory_entries` list: a personal statement first stored by the explicit
  `remember` path no longer suppresses the extractor with an "already known"
  profile entry, so `lives_in` / `has_pet` facts and their validity intervals are
  created and a later move closes the old interval. The kernel help rule and the
  bundled `flai-help` skill now route "how do I look at the room?" or "how do I
  check ping?" to `help`/`flai_check` with the exact `camera`/`net_tools` topic
  instead of camera or action tools (and ask for concise, non-repeating answers).
- **Web chat and login limits are configurable and raised.** `POST /api/send_message`
  now allows 30 messages per minute and 600 per hour per login (or IP for a guest),
  and `/login` allows 5 attempts per minute and 30 per hour. Both are editable in
  **Admin → Settings → API** (defaults in `.env` are `WEB_SEND_RATE_LIMIT` and
  `LOGIN_RATE_LIMIT`), so a panel save applies without a restart. The web UI sends a localized 429 once a budget is
  spent; the public API budget stays `API_RATE_LIMIT` (120/min, 5000/hour).
- **API keys popup layout.** The Created and Used columns are merged into one
  two-line «Created / used» column so the key table fits a phone without
  horizontal scrolling, and the Revoke and Delete buttons stay on one line. The
  header's span rule is scoped to the first header row, so all four popup
  headings («Scheduled», «Internet search via Tavily», «Scheduler webhook»,
  «API keys») render at the same 16 px / 600 weight.

### Fixed

- **Self-diagnostic reports only real problems.** Idle-stopped optional sidecars
  (crawler, SVG trace, Whisper) count as available because they wake on the next
  request; the camera check trusts the loaded module instead of a 1 s probe that
  raced the camera health endpoint; the running self-check task is excluded from
  the queue and GPU-lock snapshot; expected expert-layer offload on a 16 GB
  Qwen4 host is no longer reported as a warning. `flai_check` is rate-limited per
  account (10/min, 60/hour), its progress label is localized ("Checking FLAI…")
  instead of the raw `flai_check` name and diagnostics cache per request.
- **WeMM-Video covers the whole clip and answers in the user's language.** Clips
  with a known duration are sampled at `min(fps, max_frames/duration)` with
  fractional fps support in the sidecar (so 32 frames cover 120 s instead of the
  first 32 s), the answer carries an explicit coverage line, and a second pass
  through the chat model turns WeMM's observation into a localized answer (raw
  WeMM text remains the fallback).
- **Memory defaults.** The embedding sidecar is enabled by default on deploy
  (`--without-slm` opts out) so recall works across languages; automatic
  extraction also runs on idle CPU hosts, and interruption is checked on every
  raw stream line through `chat_stream(stop_check=...)` (~0.5 s) instead of
  relying on held-back emitted text.
- **Indexing is budgeted and lowest priority.** Daily per-account caps
  `INDEX_DAILY_LIMIT` (100 documents) and `OCR_DAILY_PAGES` (100 vision-OCR
  pages) refuse submissions with localized messages (and stop long scans with a
  partial notice); pure indexing tasks are forced to slow-queue class 5 so chat
  and media tasks go first.

## [v14.0] — 2026-12-16

### Changed

- **Database connections are pooled.** `get_db()` reused nothing and opened a new
  PostgreSQL connection per call; the Tasks executor alone asked for three
  connections a second while idle. A LIFO pool (16 connections, 30 s acquire
  timeout) now returns clean connections, rolls back on exceptions and discards
  broken ones; test double creators are isolated. Commit/rollback semantics and
  answers are unchanged (`app/database.py`, `tests/test_db_pool.py`).
- **Documents are embedded and upserted in batches.** `RagModule.index_document`
  processes 64 chunks at a time and keeps only one batch of vectors/points in
  memory; point ids, payloads, vectors and the document centroid are unchanged,
  and a failed batch deletes the partially written document points from Qdrant
  (`modules/rag.py`, `tests/test_rag_batch_indexing.py`).
- **BM25 statistics update incrementally.** Adding, re-indexing or deleting a
  document applies only its term-frequency delta to `rag_term_df`; `n_chunks` and
  `avgdl` stay the exact aggregate without the corpus-wide `unnest`/`group`. The
  first document and a missing cache still rebuild fully, and ranking is unchanged
  (`app/db.py`, `tests/test_rag_lexical_stats.py`).
- **Less idle memory in the web process and sidecars.** The camera morphology and
  the RAG lemmatizer share one pymorphy3 analyser; `python-docx` and `trafilatura`
  load only when used; the SLM merge watcher starts only when SLM is configured.
  Kokoro's torch worker is released after `KOKORO_WORKER_IDLE_TIMEOUT` seconds
  (600 by default, `0` = never) and restarts on the next phrase, which returns
  the model's idle RPM while keeping synthesis quality
  (`services/kokoro/app.py`, `docs/VOICE.md`).
- **Hidden tabs stop polling the queue.** `events.js` skips its reconcile poll
  and fallback queue poll while `document.hidden` and refreshes queue state when
  the tab becomes visible again; an open background tab no longer posts
  `/api/queue/status`.
- **One poll feeds both the queue icons and the header counter.** The chat used
  to fetch `/api/queue/status` and `/api/queue/counts` side by side every poll
  cycle; the status response now carries the same two counters and the counter
  renders them without its own request. The reconcile interval rose from 5 to 15
  seconds — SSE events still refresh the queue immediately, the interval is only
  the lost-event safety net.
- **Branding is cached between page renders.** Every rendered page read the
  `branding_settings` singleton row and resolved the logo path on disk. The row
  is now cached for 60 seconds and invalidated by the two branding writers, so
  an admin change still takes effect immediately in the worker that saved it;
  the TTL only covers another worker process. Callers receive a copy, not the
  cached dict (`app/db.py`, `tests/test_branding.py`).
- **A user-scoped MCP configuration is not re-read on every chat turn.** The
  tool list was cached only when non-empty, so a configuration whose every
  server is user-scoped re-parsed `MCP_SERVERS` and logged the same line on
  every message. That deterministic empty result is now cached for the TTL; an
  enumeration that failed because a server was down is still retried on the next
  turn (`app/mcp_registry.py`, `tests/test_mcp_registry.py`).
- **An idle task executor no longer looks for an answer that cannot exist.** The
  resume query joins the task to `status = 'awaiting_user'`, so a cycle with no
  such task could never return a row, yet paid for a two-table index lookup
  every second. The in-progress tasks are read once and the answer lookup runs
  only when a task is actually awaiting an answer. Measured on the live instance:
  idle PostgreSQL transactions 11.4 → 3.4 per second (~70 % fewer) with no change
  to the 1 s poll and no change in task start latency
  (`app/tasks/executor.py`, `tests/test_tasks_executor.py`).
- **The voice-isolator and stem-separator sidecars no longer import torch in
  their parent process.** The model runs in a CLI child; the parent only needed
  torch to answer `/health` and `/v1/vram_info`, keeping ~100 MB resident per
  sidecar after the first probe. Idle memory measured live: voice-isolator
  159.7 → 23.9 MiB, stem-separator 151.6 → 22.6 MiB (~265 MiB saved).
- **Queue progress routes close their Redis clients.** Both progress handlers in
  `app/routes/queue.py` created a client per request and left it open, a likely
  source of the historical file-descriptor leak; `try/finally: close()` now
  closes them.
- **Idle optional sidecars are stopped and woken on demand.** `app/sidecar_idle.py`
  runs a daemon that stops `flai-svg-trace`, `flai-whisper` and `flai-crawler`
  after their configured idle timeout (`SVG_TRACE_IDLE_TIMEOUT_S`,
  `WHISPER_IDLE_TIMEOUT_S`, `CRAWLER_IDLE_TIMEOUT_S`, 1800 s each, `0` = never)
  and the next trace/transcription/page read starts the container through the
  Docker socket and waits for its health URL. A busy flag keeps a running request
  from being stopped; the availability checks treat an intentionally idled
  container as available so the tools stay offered; stopping loses no data and
  changes no answer, only the first request after a long pause pays the cold start.
- **Startup no longer parses whole GGUF files.** `_read_gguf_meta()` used
  `gguf.GGUFReader`, which built every metadata field including tokenizer arrays:
  measured 4–7 s per model and ~17 s inside `init_db`. It now reads only the
  scalar header keys the context fitter needs and seeks over the rest.
  `create_app()` measured 32.8 → 2.0 s; gunicorn start to `/health` 200 took ~2 s
  instead of ~24 s; `model_configs.context_length` values stayed identical
  (`tests/test_gguf_meta.py`).
- **Open file descriptors are observable.** `/metrics` now exposes
  `flai_open_fds` (gauge from `/proc/self/fd` of the serving worker) so the
  historical descriptor leak can be watched before it reaches the process limit
  (`tests/test_open_fds_metric.py`, `docs/MONITORING.md`).
- **Every log line is emitted once.** Flask's default handler on `app.logger`
  emitted each application record once and the root handler emitted it again
  (measured: 134 app lines and 134 duplicates in five minutes). `app.logger`
  now propagates through the single root console handler
  (`tests/test_logging_config.py`).
- **Static text assets and HTML pages are gzipped** when the client accepts it:
  the ~1 MB JS/CSS tree and rendered templates travel compressed (for example
  `events.js` 50 547 → 19 394 bytes) with `Vary: Accept-Encoding`; streaming
  responses (SSE, media) and binary files are untouched
  (`tests/test_compression.py`).
- **Legacy column base64 is cleaned without destroying missing files.** The
  backfill command now clears `messages.file_data` only when the referenced file
  exists, and writes the payload back to its recorded path when the file is
  missing. On the live instance 12 redundant blobs were cleared and 7 missing
  files restored (21 MB of base64 removed; `messages` 58 MB → 1.1 MB after
  `VACUUM FULL`) (`app/cli.py`, `tests/test_cli.py`, `docs/DEVELOPMENT.md`).
- **Prebuilt images are the default install path.** `deploy.sh` pulls the service
  images (GHCR `ghcr.io/barval/flai-*`, Docker Hub mirror `docker.io/barval/flai-*`
  as fallback, local build as the last fallback) instead of compiling every
  service; `--build` forces the local build. Compose files keep `build:` for the
  fallback and name images through `FLAI_IMAGE_REGISTRY` (default
  `ghcr.io/barval`) and `FLAI_IMAGE_TAG` (default = `APP_VERSION`).
  `.github/workflows/images.yml` publishes the image matrix on release tags `v*`
  and manual `workflow_dispatch`, logging in with `GITHUB_TOKEN` and repository
  secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`; no secret is stored in the
  repository (`tests/test_prebuilt_images.py`, `README.md`,
  `docs/DEVELOPMENT.md`).

## [v13.9] — 2026-12-14

### Added

- **A clip larger than one request body goes up in pieces.** A phone video of a
  few minutes is gigabytes while the body is capped at 256 MB, so the browser
  sends 8 MB pieces to `/api/uploads/init` and `…/chunk?index=N` and then a
  message carrying `upload_id`; `send_message` assembles the temporary file,
  re-encodes it like any other clip and deletes the pieces, so only the small
  copy is stored and charged. A piece that arrives out of order, is oversized or
  belongs to another account is refused, stale directories are swept after six
  hours, and the ceiling is `MAX_CHUNKED_UPLOAD_MB` (2048). The send button shows
  the percentage while the pieces go up.

- **An uploaded clip is stored at a usable size.** A phone records at tens of
  Mbit/s, so the stored copy is re-encoded when it is wider than
  `VIDEO_UPLOAD_MAX_WIDTH` (480 px) or heavier than `VIDEO_UPLOAD_TARGET_MB`
  (25 MB): an mp4 at 480 px, CRF 30, mono 16 kHz audio, cut at
  `VIDEO_UPLOAD_MAX_SECONDS` (1800 s), with a system line in the chat and no
  kept original — the policy an uploaded picture already follows
  (`app/video_prepare.py`). The transcript gets its own cap,
  `VIDEO_TRANSCRIPT_MAX_SECONDS` (900 s), because Whisper's budget is a timeout,
  not a length, and the prompt now says how far the transcript reached. The
  request body rose to 256 MB so a phone clip reaches the converter at all.

- **The public API accepts a clip.** `POST /v1/chat/completions` (and the async
  variant) now takes a FLAI extension content part, `video_url` with an inline
  base64 `video/*` data URL — one clip per request, never together with images,
  at most 25 MB and 120 s. It takes the same path the web chat takes: the WeMM
  sidecar when configured and the card holds it, otherwise stills plus a Whisper
  transcript. The request is answered without streaming, because the clip task
  produces one message.

- **A clip is understood on hosts where WeMM does not fit.** With no sidecar (the
  shipped default and every CPU host) a clip used to fall back to a text turn that
  answered nothing about it. `VIDEO_UNDERSTAND_MODE` now chooses the path: `auto`
  keeps WeMM only when the card can hold it beside the chat model (at least
  `VIDEO_WEMM_MIN_VRAM_MB`, 24 576 MB), otherwise `VIDEO_FRAMES_COUNT` stills plus a
  Whisper transcript are answered by the resident chat model. Measured on the
  reference host (7 questions, 4 clips): hybrid 5.4 s and 0.95 correct against
  WeMM-on-GPU 4.2 s and 0.88, while WeMM needs 7.3 GB the 16 GB card cannot spare
  (every clip evicted the chat model, and the next message waited 29–64 s). A clip
  without a soundtrack is answered from the stills; `off`, `wemm` and a host without
  ffmpeg keep the old text turn.

- **A clip's stills are one per scene.** The hybrid path used to take the midpoint
  of each equal segment, so a cut that had just started a new shot was missed while
  a close-up and an empty landscape could take half the frames. ffmpeg's scene score
  now gives the hard cuts; the timeline is split into `VIDEO_FRAMES_COUNT` equal
  buckets and each contributes the middle of the scene it overlaps most, never a
  scene already used. The count does not change — scenes decide where the frames
  come from, never how many — and a clip with fewer scenes than frames keeps the
  equidistant midpoints. Measured on the 560 s cartoon (2026-12-14): with four
  stills the midpoints spent two of them on a face and an empty snowfield and
  missed the glowing-flower climax, while four scene-aware stills covered four
  different shots including it; at six the midpoints still missed it; at eight both
  were readable, the scene-aware set as eight distinct shots. The scan costs 1.2 s
  on that clip (0.5 s for 60 s of 1080p). `VIDEO_FRAMES_COUNT` now defaults to 8
  instead of 4, because eight scene stills cost one extra second of scanning and
  keep the climax in view. `app/video_frames.py`,
  `tests/test_video_frame_selection.py`.

- **A photo asked into SVG is vectorized in under a second.** The image
  classifier gained a second pair, `[-SVG-VECTOR-]`/`[-SVG-VECTOR-SAVE-]`, for
  photographs, illustrations and logos: `vtracer` (MIT OR Apache-2.0, Rust, no
  model) traces the raster geometrically and shows the drawing inline or stores a
  document. The generative tracer keeps diagrams with readable text; on a photo it
  drew texture past 6 400 tokens before the new 90 s deadline stopped it.

- **The assistant can watch a clip.** A message with an attached video and a
  question is queued as `video_understand` and answered by WeMM-Video 2B
  (Apache-2.0, 5.0 GB) in an optional `with-video-understand` sidecar: it reads
  the frames and the soundtrack together and answers in text. Measured on the
  reference host: a 55 s clip takes 12.5 s and 6 859 MiB on the GPU, 35.3 s on
  the CPU. The clip is capped at 120 s and 25 MB; a longer one is refused before
  the model is loaded. With the sidecar off, the old text behaviour stays.
  Details → `docs/VIDEO_UNDERSTANDING.md`.

- **Asking for an SVG of an attached picture now produces one.** The image
  classifier has a fifth variant, `[-SVG-TRACE-]`: a vector request on an
  attached picture is traced by Unlimited-SVG and shown inline in the chat, like a
  drawing written from text; `[-SVG-SAVE-]` stores it as a document only when a
  file is asked for. The tracer now stops at the first `</svg>`, so a photo it
  cannot outline no longer runs to the token ceiling.

- **The composer shows how full the context window is.** Right after the Deep
  analysis toggle, `24K (18%)` reads as "24 000 tokens used, 18 % of the window":
  the used amount is the real prompt size of the newest answer's final model
  call (`messages.context_tokens`), the draft being typed is estimated on top,
  and the window is the answering model's `context_length`. The badge is green
  up to 75 %, yellow from 76 to 95 % and red from 96 %.

- **A song comes with timed lyrics for karaoke.** When a song has lyrics, the task
  writes an `.lrc` document and links it under the player. The lines are spread
  proportionally across the rendered duration — honest about being approximate,
  because Whisper's transcript of singing cannot time a verse reliably. The full
  scenario is a song, `separate_stems` for the instrumental, and the `.lrc` in any
  player. Details → `docs/MUSIC.md`.

- **A page can be kept as an HTML document.** HTML joins the stored formats as a
  save-only type: a page is answered as a ```html block and written only when the
  person asks to keep it (`format="html"`), or through the 💾 button beside the ▶
  preview (`POST /api/documents/from-message`, no model call; with several blocks it
  stores the one the button belonged to). The Documents panel shows a stored page
  as source — never runs it — with the chat block's 📋 copy and ▶ open buttons;
  ▶ serves the page in its own tab under the chat preview's CSP (`frame-ancestors
  'none'`, so it cannot be embedded). It is indexed only through the card's switch, and `read_document` /
  `edit_document` work on it like any text document. A `.html` name with another
  format is still refused, and an HTML body under markdown is still refused.

- **An attached picture can be traced into editable SVG.** `baidu/Unlimited-SVG`
  (MIT) runs as an optional CPU sidecar (`with-svg-trace`, Q8 GGUF + projector
  through llama.cpp `b12973`). The `image_to_svg` tool pads the image to 2048,
  validates the markup with the SVG safety rules and stores it as a document of
  the caller, so it can be previewed, read and edited. Measured 9.5 s for a small
  diagram on the CPU; no GPU lock is taken. Details → `docs/SVG_TRACE.md`.

### Changed

- **A document or a clip may be 50 MB, not 25.** `MAX_DOCUMENT_SIZE_MB` now
  defaults to 50. It is the same key the chat's clip upload and `/v1` video
  content part use, so an attached video also goes up to 50 MB. The body cap rose
  with it to `MAX_CONTENT_LENGTH_MB` = 256 MB, and a clip larger than one body
  goes up in 8 MB pieces (see the entry above), so a phone video of a few
  gigabytes still reaches the same preparation. The
  API reference no longer claims a
  120 s clip limit: that ceiling belongs to the WeMM-Video sidecar, and the stills
  path has no duration limit at all.

- **The default model and window are chosen per card.** The project default is now
  **Qwen4 GSQ-RCO IQ3_XXS** wherever the host brings 32 GB of RAM: 256K on a 24+ GB
  card with every layer on the GPU, 128K on a 16 GB card with twelve expert layers
  in RAM (measured 15 392 MiB, 102.5 t/s). A GPU host with 24 GB of RAM keeps the
  Qwen3.6 tier (Q4_K_M on 24+ GB, IQ3_XXS on 16 GB), the 12 GB card keeps Q2_K_XL
  with a ~10 % CPU offload at 24 576, and the universal Q2 stays for a CPU host
  from 15 GB of RAM (8K / 16K / 32K window by RAM). The reference 16 GB installation
  moved from 256K to 128K: seven fewer expert layers in RAM and 102.5 t/s against
  35.9. `VRAM_FIT_PERCENT`
  defaults to 95, which is what makes the 131 072 windows fit — at 85 the same
  loads miss by 129–383 MB and the fitter offloads a layer for nothing. The 8–16 GB
  context override no longer pins a 12 GB card to 4096. `deploy.sh` offers
  `--models=auto|none`: auto downloads only the tier's defaults (no spare models),
  none leaves the choice to Admin → Model Hub.

- **A webhook delivery is retried and kept when it never lands.** Three attempts
  with 1 s and 4 s pauses; after the last failure the request goes to
  `scheduler:webhook:dead_letter` (Redis, newest 100). `X-FLAI-Timestamp` is sent
  and the HMAC now covers `timestamp + "." + body`, so a receiver can reject a
  replay.

- **Stem separation announces a measured time.** A 180 s track took 83.5 s on the
  reference CPU host (RTF 0.46, model load included), while the old estimate said
  190 s. `stems.estimate_seconds()` builds the announcement from that point plus
  ten seconds, and the full-track figure is recorded in BENCHMARKS.

- **A song that was only partly sung says so.** A single take was never scored, so
  a 0.40-recall render arrived as a finished song. The kept take is now transcribed
  when lyrics exist and Whisper runs on the CPU, and a result below
  `MUSIC_RECALL_WARN` (0.6) carries a localized warning naming the percentage.
  Per-verse coverage is logged, so a missing chorus is visible even when the total
  clears the threshold. One extra CPU transcription per song; `WHISPER_GPU` keeps
  the previous behaviour.

- **A scanned PDF opened by `read_document` names the way out.** An upload with
  no text layer used to end on "the document is empty", which reads like a broken
  file. The refusal now names the OCR path: the page count and the advice to
  index the document from the Documents panel, where recognition runs within the
  OCR budget. No OCR inside the tool call — a page render belongs to the
  indexing job, not to a read.

### Fixed

- **A CPU host can build the WeMM sidecar.** The final Docker stage declared
  `ARG BACKEND=cuda` in its own scope, overriding the CPU default of the builder:
  `--with-video-understand` on a CPU-only host failed with
  `/src/native/install-cuda: not found` (measured 2026-12-14). The stage now
  defaults to `cpu`, and the NVIDIA overlay still passes `BACKEND=cuda`.

- **`--skip-disk-check` lets an update proceed.** The preflight estimate counts a
  whole installation, so an existing host with most of it on disk refused an
  update that needed only the new sidecars (measured 2026-12-14: 61 GB free,
  ~150 GB estimated, ~9 GB missing). The flag prints the free space and the
  estimate, warns, and continues; an ENOSPC during the build still fails loudly.

- **An attached clip is a video from the first render, and its notice follows
  it.** `displayFileType()` still carried the old lone-clip demotion: a `.mp4`
  (and `.mov`, `.mkv`, `.avi`) optimistic render became `audio/mp4`, so the chat
  showed an audio player until a reload drew the stored `video/mp4` row
  (measured 2026-12-14). The list now holds only browser recordings (webm, ogg,
  oga, m4a). The "video has been reduced" notice was also written before the
  user's message and therefore stood above it; both notices (image and clip) are
  now saved after the message row.

- **A chunked clip is visible at once, not only after a reload.** The optimistic
  render of a clip sent in pieces had no bytes to show, and the user-message echo
  is skipped while the optimistic element is unconfirmed, so the player appeared
  only after F5 (measured 2026-12-14). The render now paints the picked File
  through a blob URL, and the extras renderer carries a clip (or any queued file)
  the same way instead of dropping everything that was not an image. The bubble
  is now painted before the pieces go up, so a phone upload no longer leaves the
  chat empty for minutes with only a percentage on the button.

- **A body over the limit answers with the limit, not an HTML page.** The web
  routes had no 413 handler (only `/v1` did), so an oversized upload reached the
  chat as Flask's HTML page and was reported as "invalid server response". A new
  handler returns `{"error": "⚠️ The request is larger than N MB; attach smaller
  files."}` for the web chat and the OpenAI envelope for `/v1`.

- **An attached clip is a video player, not a nameless "file" chip.** A message
  whose only attachment was a clip stored its path in `file_path` but left
  `file_type`/`file_name` empty — those lived only inside the content JSON — and
  the chat, which builds the primary attachment from the row columns, fell
  through to the generic "file" chip (measured 2026-12-14). New rows store the
  type and name themselves; `_fill_primary_attachment_meta()` copies them out of
  the content JSON for the rows already written, so reloading the chat turns the
  existing chip into a player; and the extra-attachment renderer now knows
  `type: "video"` parts, which used to be dropped from a message that carried a
  picture as well. The same fix gives a chat-attached document its real name in
  the chip instead of "file".

- **Raw search results are no longer passed off as the answer.** A request to
  collect a report from the documents made the model run five `rag_search`
  rounds; on the last one, with the tools already withdrawn, it printed another
  call as text, the leaked-call parser recovered nothing, and the existing
  "silent model" fallback saved the last search result — five spreadsheet
  fragments — as the finished report (measured 2026-12-12). A retrieval result
  (`rag_search`, `web_search`, `read_page`, `history_search`, `list_documents`)
  can no longer become the answer; the turn ends with a localized
  "could not form an answer" notice instead. Before that fallback, a turn whose
  tool rounds produced no prose now gets one answer-only call with the tools
  withdrawn and an instruction to answer from the results already collected, so
  the user usually gets a reply rather than an error.
- **The context badge reports the prompt, not the bill.** It read
  `prompt_tokens`, which sums every LLM call of a request — the router prompt
  and each tool round send the same history again — so five plain answers all
  showed ~12.2K against a final prompt of ~8K and a tool turn jumped to 21.9K
  (measured 2026-12-12). The badge now reads `context_tokens`, the newest
  call's real prompt size, stored per message (`messages.context_tokens`,
  migration `ADD COLUMN IF NOT EXISTS`); an older row falls back to
  `prompt_tokens`. The number also used to stay on the previous turn for the
  whole generation, because usage arrives in the final stream chunk: the
  assembled prompt is measured before the call and published as a
  `context_usage` event, then corrected by the real count when the answer is
  saved. The badge therefore changes when the answer starts, and a drop now
  means the prompt really shrank (history folding, a smaller RAG set), not a
  different count of calls.
- **A lone video file is analysed, not transcribed as a voice note.** A phone sent a
  19 MB `.mp4` cartoon with the MIME `audio/mp4`; the ffprobe answer was unavailable, the
  fallback trusted the MIME, and the clip was stored as audio — the turn queued
  `transcribe_audio`, Whisper could not read the 19 MB file, and the answer was
  the localized "Could not recognize speech" warning with no frames (measured 2026-12-14). Video-first
  extensions (`.mp4`, `.mov`, `.mkv`, …) now count as a clip when the probe is silent,
  and a lone video file is no longer demoted to a recording; with no text it takes the
  `video_frames`/`video_understand` path, which describes the stills and transcribes the
  sound. Only a browser recording (`webm`/`ogg`, or a container without a video stream)
  stays a voice note. The audio route's container conversion now sends the rewritten mp3 as
  `audio/mpeg` (it used to keep the original `audio/mp4`, and the ASR answered 200 with no
  segments), and the film transcript gets a 600 s budget instead of the 120 s voice-note
  timeout. The hybrid path no longer applies WeMM's 120 s ceiling — it takes the stills
  and the transcript of any length (measured 2026-12-14: the WeMM cap refused a 19 MB
  cartoon as a video turn). `tests/test_video_attachment_kind.py`.

- **The public API returns the prose of a media message, not its web envelope.** A
  media handler stores `{"prefix", "text"}` so the web UI can draw a caption; the API
  sent that JSON verbatim, e.g. an image request answered with the envelope instead of
  the sentence (measured 2026-12-13). `result_text()` and the task-result sanitizer now
  unwrap it, so `/v1/chat/completions` and `/v1/flai/tasks` answer in words.
- **A claimed background task is a promise.** An answer that said the background task
  was scheduled passed the promise guard while no task existed (measured 2026-12-13);
  the guard now recognises the Russian and English "task created/scheduled/started"
  forms and asks the model to perform the action or say it is unavailable.

- **A media sidecar that is rendering is busy, not down.** The health check
  gives every sidecar 5 s to answer; SD and LTX block their own web server for
  the length of a render, so the panel logged `ERROR ... Read timed out` every
  ~35 s for minutes (measured 2026-12-13) — noise that would bury a real outage.
  While `ResourceManager.is_gpu_busy()` is true the service is reported `busy`
  and logged at debug; an idle sidecar that times out is still an error.
- **The deploy script checks the host before it downloads anything.** The README
  tiers were prose only: a short disk or two cores were never checked, and an
  ENOSPC halfway through a 15 GB model left a truncated file. `check_resources()`
  now computes the free disk this stack needs (40 GB base, +35 image generation,
  +30 video, +35 music, +5 SLM, +5 crawler), refuses the deployment below it,
  and warns about fewer than 4 cores, less than 16 GB of RAM, a card under 8 GB,
  or a 16+ GB card with less than 32 GB of RAM (where Qwen4's table does not
  fit). The storage row in both READMEs now says 60 / 100 / 150 / 200 GB,
  matching the measured model directories (LLM 29 GB, SD 31 GB, LTX 25 GB,
  music 30 GB).
- **The transcription API accepts a plain `curl -F` upload.** A client that sends
  `application/octet-stream` (curl's default) had its valid mp3 refused by the
  ASR, while the same bytes worked as wav (measured 2026-12-13). The route now
  derives the audio type from the filename when the MIME is generic. Whisper's
  imperfective credit line ("Subtitles created by …") is filtered too.
- **The first answer after a restart keeps long-term memory.** The first SLM
  recall exceeded the 15 s request timeout, so that one answer ran without
  facts. The background warm-up now performs one recall with a 90 s budget.
- **An empty spreadsheet sheet is no longer accepted as a table.** The writer's
  description states that every sheet needs at least one row (a header counts);
  measured 2026-12-13, "an Excel table with two sheets" produced two empty
  sheets. The kernel and the marker router also gained the two routing rules
  measured in that sweep: "is X a real city / does X exist" is a web search in
  every language, and "explain a concept" is reasoning, not plain chat.

- **A page pasted after a sentence no longer styles the chat.** A reply that began
  "Document: rubik (2).html" and then carried the whole page was parsed as markup:
  `wrapBareHtmlDocument()` only looked at the start, so the page's `<style>`
  applied `#scene { position: fixed }` and `#ui { position: fixed; bottom: 0 }`
  to the interface, covering every click until a reload — and the message is
  stored, so it came back on every load. The wrapper now finds the first document
  marker anywhere (outside a fence), and DOMPurify forbids
  `style`/`html`/`head`/`body` in message content. The stored message renders as
  a ```html block; the ▶ preview finds the page after the prefix.
- **An invented HTML file is a chat page, not a document.** `write_document` saves
  with format html only when the person names a `.html` file or says save/keep;
  "in one HTML file" is not such a request. Measured 2026-12-12: a request to
  create a Rubik's-cube page was saved as `rubik (2).html`, and the next fix
  request worked on the document instead of the chat. The tool boundary now
  refuses an invented page and tells the model to answer with a ```html block;
  the prompt and the documents skill say the same.

- **A MoE that does not fit offloads expert layers, not "experts".**
  `--n-cpu-moe` takes a *layer* count, but `compute_llamacpp_config()`
  multiplied the expert count (256) by the offloaded fraction and passed the
  result on — 20–50 layers on a Qwen4 instead of the 2–19 the deficit needs —
  while also reducing `n_gpu_layers`, so whole layers and experts were both
  moved to the CPU and Flash Attention was switched off. A MoE now keeps every
  attention layer and the KV cache on the card and offloads only the routed
  experts of the first N layers (`_moe_cpu_layers()`), counting against the
  ~93 % of weights the experts hold. Qwen4 also carries ~1.5–1.8 GB the
  analytic footprint misses (MTP draft resources, compute buffers, a hybrid KV
  ~1.85× the sparse-attention formula); that charge applies only to `qwen4exp`,
  so a Qwen3.6 that fits is not degraded. Measured on GSQ-RCO IQ3_XXS:
  12 expert layers at 131 072 (102.5 t/s), 19 at 262 144 (35.9 t/s on a
  160-token answer). The CPU-RAM gate no longer counts the mmap-backed n-gram
  table, which refused a load the host can serve.

- **A model directory with a projector no longer loads the projector as the
  model.** `get_model_path()` returned `glob()`'s first hit, which is readdir
  order: in the GSQ-RCO directory it picked `mmproj-...gguf` and started a
  server with `-m mmproj` and 156 GPU layers. Projectors are excluded and the
  shards sorted now, so the first shard is the model.

- **A debug follow-up on a page stays in the chat, and its status clears.** "A blank
  screen with no animation" was classified as reasoning because the kernel saw the page
  in the recent context; the reasoning path spent 60 915 characters of thinking and
  answered with an explanation instead of a fixed page, and the "Thinking..." element
  stayed on screen because a result delivered by the polling fallback was cleaned up
  only by the new task id. The kernel rule and marker category 8 now treat fixing or
  debugging an existing page as ordinary chat; `handleCompletedResult` and
  `handleErrorResult` clear progress by session. A page also must work without
  internet: a browser library is loaded from a CDN only when the person asks for
  three.js, otherwise the page is self-contained (canvas/CSS/SVG).

- **An animated page is answered in the chat, not by the reasoning path.** The
  kernel rule and the marker template's category 8 sent "create a 3D animation in
  one HTML file" to `[-REASONING-]`. There the model spent 56 717 characters of
  thinking against a 16 384-token budget, then returned five incomplete drafts
  and an apology instead of a page (25 628 characters, 264 s; the preview opened
  a 3.6 KB draft with `pineTree(){return null;}`). Both routers now answer
  `none`: thinking is off in the chat, the page rules apply and
  `app/code_check.py` repairs the markup. Verified with `flask kernel-eval` on
  the exact request — intent `none`, accuracy 1.000 in kernel and marker modes.

- **The Qwen4 placement flag does not break the config file.** llama.cpp b13186
  needs the full tensor name, so the override became
  `per_layer_token_embd.weight=CPU`; written as `per_layer_token_embd\.weight=CPU`
  inside the generator's double-quoted YAML scalar it was an invalid escape, and
  llama-swap refused the whole file ("found unknown escape character"). It kept
  the previous model, every chat answered 404 "no router for requested model",
  and the circuit breaker opened. The dot is a regex wildcard and matches the
  tensor without the backslash; a test now parses the generated command as YAML.
  Measured at 65 535 tokens: Qwen4 IQ2_XS loads with the table in RAM, the MTP
  head and the projector (15 559 MiB); 131 072 still does not fit. The context
  migration now raises only a value that still holds the pre-v13.9 default, so a
  window the person chose (65 535 here) survives a restart.

- **A silent tool round no longer looks frozen, and the output budget follows the
  window.** A 24 KB three.js page was composed inside `write_document` arguments:
  the chat showed "Generating… (0.2 tok/s)" for seven minutes because tool-call
  arguments are not streamed, three rounds were cut at the fixed 8 192-token cap
  and rejected as invalid JSON, and the page was saved only on the fifth attempt
  (414 s). The indicator now ticks elapsed time on its own interval, the cap is
  `min(16 384, window − prompt − 5 %)` with the tool catalogue counted, and a call
  cut by the output limit is told to stop repeating and answer a page as an HTML
  block in the chat. The kernel no longer names `svg-graphics` for a 3D scene.

- **A soundless clip is watched instead of transcribed.** A 10 s `.mp4` without a
  soundtrack arrived labelled `audio/mp4`, so the lone-clip rule demoted it to
  audio: ffmpeg found no stream, Whisper answered 500, and the question ended with
  "Failed to recognize speech" instead of being answered from the stills. The
  demotion now asks the file (`media_probe.has_audio_stream`) rather than the MIME
  type, and a soundless clip takes the hybrid stills path. Measured 2026-12-11.

- **A failed transcription no longer shows its error twice.** The handler saved
  the error row (published as `message_new`) and returned the same text in the
  result without the saved `message_id`, so the tab drew two bubbles: one from the
  event, one from `result_completed` that had nothing to deduplicate with. The
  early error returns carry the id now.

- **A refused clip was explained in English only.** Eight sentences of the `/v1`
  video path — the data-URL refusals, `max_video_size_reached`, "a video cannot be
  combined with images" and the message-shape sentence — had never reached the
  catalogs: the API accepted a clip in v13.9, but a Russian account read the reason
  a rejected one failed in English. Both catalogs now carry them and
  `check_catalog_drift.py` reports no drift.

- **A stored page shared by another account no longer runs in the panel's
  origin.** `/api/documents/<id>/preview/html` served every stored page with the
  chat preview's relaxed CSP — CDN scripts, inline scripts, eval — and the file a
  shared document resolves to may come from another account, so a page could call
  `/api/...` as the viewer and post the answer out through an https image. The
  route now runs only the page the caller generated themselves (the same
  deliberate action as ▶ in the chat); an upload or a shared page is served
  `sandbox` with `default-src 'none'`, no scripts and no network. The sandbox test
  that had been failing since `ea114596` passes again.

- **An HTML page is answered in the chat and is not thrown away.** Three defects
  broke the page path at once. `write_document`'s schema omitted the `html`
  format its writer accepts, so the model emitted a value the schema called
  impossible. The missing-writer round then demanded `write_document` for a
  request that only says "in one HTML file", although a page is a block by
  design. And the forced tool call replaced a finished page with its own note.
  The schema enum and the refusal sentence now name every writable format (a
  parity test pins the two together), a page request is no longer treated as a
  document request, and a round that already produced a fenced answer is not
  overridden. Measured 2026-12-11: the same 3D-scene request that used to end in
  the library now answers as a ```html block.

- **The generated page itself works.** The chat prompts, the documents skill and
  the SVG skill now say in one voice that a page is delivered as a ```html block
  and is not a file, that three.js loads as an ES module with one exact pinned
  version (`three@0.164.0`, an invented `0.163.2` is a 404) instead of the removed
  `examples/js` controls, and that the script is plain readable JavaScript with
  every variable declared. Measured on the same request: a dead `OrbitControls`,
  then a syntax error, then a rendered scene that animates.

- **The CUDA image of the video-understanding sidecar builds again.** Two defects
  stopped `docker compose build wemm` on an NVIDIA host: the builder defaulted to
  plain `ubuntu` without nvcc, and the link failed with `undefined reference to
  cuMemCreate` because the toolkit image ships the driver stub as `libcuda.so`
  while llama.cpp links against `libcuda.so.1`. The overlay now passes
  `BUILDER_IMAGE=nvidia/cuda:13.0.1-devel-ubuntu24.04` and the Dockerfile aliases
  the stub where the linker expects it. Verified: the image builds through
  compose, the container reports healthy, and a clip through `/v1` answered in
  9.4 s.

- **An ongoing turn no longer fails because a tool call was shortened.** A model
  that put a 14 KB page into one `write_document` call had it written, and then
  the follow-up round was refused: `_bound_tool_context()` cut the call's
  `arguments` string as plain text, the JSON stopped parsing, and llama-server
  rejected the whole request in 3 ms ("Failed to parse tool call arguments as
  JSON", line 2, column 0). Both retries re-sent the same history, so the person
  read that the file was not created while it sat in the library. Long argument
  values are now replaced with a note and the call is serialized back (valid JSON,
  `name`/`format` kept), and a round that fails after a successful write answers
  with the writer's own result instead of the error. Measured live: the same
  request went from 500 with an error to 200 in 58 s with the file delivered.

- **A quoted skill description no longer shows its quotes.** `svg-graphics` carried
  `description: "…"`, and the three-line frontmatter reader is not a YAML parser: the
  pair stayed in the value, so the panel and the prompt catalogue both printed
  `svg-graphics: "Creating vector graphics…"`. One matching pair of quotes is now
  stripped on read (which is what an uploaded Claude Code skill writes), with tests;
  the bundled skill itself is unquoted.

- **Deleting a scanned document removes its recognized text.** A picture or a
  scanned PDF is indexed through a `<stem>.recognized_text` companion written
  beside the file, and the delete path unlinked only the main file: measured
  2026-12-10, two companions survived a whole mega sweep in `data/documents/`.
  `remove_recognized_companion()` now runs in both delete branches (content
  addressed and legacy), with tests.

- **The chat prompt asks for the file the person named.** Measured 2026-12-10:
  "Save the project settings to settings.json" answered with a
  `list_documents` listing and wrote nothing, and "check ping … and save
  the report" stopped at "I will check now". Two rules now say that a named file is
  `write_document` even when similar names exist, and that a turn must not end
  with a promise of an action it did not take. Re-measured: the file request
  wrote in 2 of 3 runs, the ping-and-report case produced the file in 2 of 3.

- **The SVG tracer calls its endpoint again and reads Cyrillic as UTF-8.** Two
  defects sat behind one blank field. The streaming rewrite posted to
  `{base}/v1` instead of `/v1/chat/completions`, so every diagram answered 404
  (measured 2026-12-10: a metro-scheme request, no drawing); and the event
  stream was decoded as latin-1, which turned station labels into mojibake whose
  C1 control characters made the SVG invalid — the browser refused the data URI
  and left an empty frame. Both fixed, with a test that pins the URL and one that
  keeps a Cyrillic label intact. The trace deadline is 180 s instead of 90,
  because a dense scheme needs the longer window (a 4 094-character metro drawing
  took 60 s).

- **A drawing over the viewer limit says so.** A traced photo that exceeds the
  700 000-character cap stays markup, and the block alone looked like a failed
  render: measured 2026-12-10, a 436 813-character answer arrived as code in a tab
  opened before the cap was raised, with nothing explaining it. The viewer now
  puts a short notice above the block — its size in characters and a download
  button for the `.svg` file — localized in both catalogs.

- **The context badge updates on an answer that did not stream.** An SVG, image,
  camera or deep-analysis reply reaches the browser through the completion path,
  which never called `updateContextUsage()`, so a fresh chat kept showing only
  the typed draft ("7 (0%)") until a reload. `handleCompletedResult()` and
  `onMessageNew()` now set the badge from the answer's real `prompt_tokens`.
  `tests/test_context_usage_ui.py`.

- **A drawing no longer fills the context window.** A fenced ```svg answer is
  stored as text, and history kept it whole: one traced photo was 343 698
  characters, more than the 65 535-token window. `get_session_text_history()`
  now folds a drawing to a size note — every older answer, and the newest one
  above 20 000 characters — exactly as it already folded HTML pages.
  The stored message is untouched. `tests/test_context_assembly.py`.

- **A traced photo arrives as a picture, with its small detail kept.** The
  all-spline trace of a photograph produced hundreds of thousands of characters
  and the ladder had to fall back to 700 px, 8 colours and 101 regions. Tracing
  **polygons** costs five to eight times fewer characters, and the viewer limit
  now admits a drawing of 700 000 characters (measured in Chrome: 437 000
  characters with 3 699 regions render in ~65 ms; 2 670 000 with 9 797 regions in
  ~183 ms), so the first attempt keeps 1200 px, 32 colours and small speckles —
  436 802 characters, 3 699 regions, 22.8 dB PSNR against 17.6 dB before — then
  steps down to 900 and 700 px and refuses an unreadable picture with a
  localized sentence.

- **Reminders no longer leave through one shared receiver.** A scheduler webhook
  can be set per account in the profile popup (`users.webhook_url` /
  `webhook_secret`, secret masked and never returned); the panel URL stays as the
  fallback. On a multi-user install the shared URL sent every person's reminder to
  the same endpoint.

- **`separate_stems` was failing before it started.** The client probes the
  recording length with a POST, the sidecar route answered only GET, so every call
  ended on "stem separator answered 405". The route accepts both methods now.

- **A clip and its generated soundtrack keep both seeds.** The video result now
  records `seed` and `requested_seed`, and a generated soundtrack adds
  `soundtrack_seed`; the song is rendered with the clip's seed. Repeating the pair
  is now a request, not a guess. `tests/test_media_seeds.py`.

- **Queue waits are counted per task type.** Each completed task records the time
  from enqueue to processing (including the GPU lock) and its run time in
  `queue:stats:<type>` (Redis, 24 h). The Monitoring tab shows the top types by
  average wait, which is how a media transition is measured instead of guessed.
  `tests/test_queue_wait_stats.py`.

- **A zero from a present card is logged, not trusted.** The host charts already
  degrade to `None` when a source is absent, but a card answering with a total
  and zero used looked exactly like an idle host. `sample()` now warns, and
  `tests/test_monitoring_sanity.py` pins the three cases: a real reading keeps
  its usage, a host without a card reports `None`, and the zero case is flagged.

- **A tool call whose Hermes markup was never closed no longer collapses into
  `name`.** Measured 2026-12-09: a Three.js request reached the writer as
  `name="index.html<parameter=format>txt<parameter=content><!DOCTYPE html>…"` with
  no closing tag at all, plus a leaked `<function=list_documents>` fragment as a
  second key. The argument repair understood only closed blocks, so it put the
  whole page into `name`, the writer refused with "the body goes in `content`",
  and the page was neither saved nor offered as a block. The repair now splits on
  the opening tags and drops a leaked `<function=…>` fragment: the same call
  reaches the proper refusal — an HTML page is answered in the chat as a fenced
  HTML block. Tests: `tests/test_tool_arguments_markup.py`.

## [v13.8] — 2026-12-09

### Changed

- **The isolation chunk ships at 2 s, and below that was audible.** Blind
  listening on two real recordings (2026-12-05) put 8 s and 2 s on par and made
  0.5 s and 1 s sound worse, so `VOICE_ISOLATION_CHUNK_SECONDS` defaults to 2
  instead of the checkpoint's 8. The reservation follows the measured table:
  3 159 MB instead of 8 500. The call still evicts the 14.5 GB Qwen4 default
  (14 884 + 3 159 + 1 200 is above 16 311) and the next answer reloads it in
  about 15 s, but with 5 GB less to move than before.

- **Two candidates closed by decision.** Stem separation stays on the CPU: the
  CUDA build needs ~7 GB of a 16 GB card that already holds Qwen4 at 14.5 GB, so
  every split would evict the chat model and reload it afterwards, while the CPU
  sidecar already finishes a song in 6.2 s. An instrumental keeps rendering one
  take, which is what the code already does — `MUSIC_TAKES=2` picks by lyric
  recall and refuses to score without lyrics.

- **An expired session is announced when it happens, and the draft survives it.**
  The chat now polls `GET /api/session` every minute and on tab focus (401 with
  `session_expired`), keeps the typed text in `sessionStorage` and leaves for
  `/login?expired=1` immediately; the login page says the session expired and the
  text returns to the input after signing in. Before this the expiry surfaced only
  when Send was pressed, the server answered 401 and the composed message was lost.
  The same handler covers a send that loses the race. `PERMANENT_SESSION_LIFETIME`
  stays at 8 hours and `SESSION_REFRESH_EACH_REQUEST=True` is now spelled
  correctly — the old key was `SESSION_REFRESH_EACH_OTHER` and did nothing.

- **Qwen4 is a supported model, not just a measured one.** Five parts:
  llama-swap moved to `v279-cuda13-b12973` (b12407 knows `qwen4exp` but not the
  `qwen4` tokenizer, so it rejected the file outright); the generated command
  carries `-ot per_layer_token_embd=CPU`, keeping the 11.5 GB n-gram table in RAM
  and the 12.95 GiB transformer on the card; `estimate_cpu_ram_mb()` charges that
  table even when every layer is on the GPU (it used to answer 0 while 11.5 GB was
  resident); the Hub classifies Qwen4 by its transformer, not by the table; and
  `available_models()` no longer offers the table shard as a model of its own.
- **The built-in MTP head is worth 37 %.** Qwen4's draft head lives in the main
  file, so `--spec-type draft-mtp` needs no extra download. Measured with the same
  image and flags: generation 89.1 → **122.0 t/s** on `IQ2_XS` (prefill 1 990 →
  1 935), 41.7 → 46.8 on `IQ3_XXS`; through the app's llama-swap path 1 892 / 120.2
  with the projector loaded at 14 889 MB VRAM. On CPU (12 threads, 8 192 ctx) the
  same head takes 2.3 → 2.8 t/s for −11 % prefill, and `Qwen3.6-35B-A3B Q2_K_XL`
  measures 2.6 t/s there. With MTP, Qwen4 `IQ2_XS` is the fastest generation
  measured on this card, and `flask kernel-eval` scores 0.949/0.943 intent.

- **Correction: Qwen4 does fit a 16 GB card — the n-gram table goes to RAM.**
  The first measurement treated both GGUF files as transformer weights. The
  second is the per-layer n-gram table (Engram, 11.5 GB at IQ4_NL), an embedding
  lookup that the model was designed to keep in system memory. With
  `-ngl 999 -ot per_layer_token_embd=CPU` the 12.95 GiB transformer sits on the
  card (13 123 MB) and the table in RAM; `--ple <table>` was verified live on
  b12977 with the same result (1 996 t/s prompt / 80.9 t/s generation). So the
  earlier "no Qwen4 file fits" verdict was wrong: it runs at 94 % of the
  incumbent's prefill and 70 % of its generation on this card. `BENCHMARKS.md`
  carries the corrected verdict, `MODELS.md` the launch recipe and the table's
  role, and `--lazy-mode` is the SSD path.

- **Qwen4-35B-A3B measured in both requested quants, and the verdict is
  "not on this card".** `UD-IQ2_XS` (24.08 GiB) gives **2 013 t/s prompt /
  81.8 t/s generation** at 13 023 MB VRAM plus 9 GB in RAM; `UD-IQ3_XXS`
  (28.70 GiB) gives 1 184 / 62.3 at 14 882 MB plus ~14 GB. Against the incumbent
  measured the same way (2 145 / 117.4) that is 70 % and 53 % of generation. The
  reason is structural: the smallest published Qwen4 quant is 21.3 GiB
  (`UD-IQ1_S`), so **no Qwen4 file fits a 16 GB card**, and 8–12 GB is two to
  three times too small. Quality spot checks passed (`17*23` → 391, "Four." from
  a fact question), `mmproj` vision works (14 084 MB with the projector), and the
  model thinks by default — `enable_thinking: false` answers in 3 tokens.
- **A second prerequisite surfaced before the benchmark could run: the pinned
  llama.cpp cannot load Qwen4 at all.** b12407 knows the `qwen4exp` architecture
  but rejects the file with `unknown pre-tokenizer type: 'qwen4'`; the tokenizer
  exists only in newer upstream (build b12977 loads it). Any Qwen4 adoption
  therefore starts with moving the llama.cpp pin, which is now recorded in
  `UPGRADES.md`.

- **LTX-Video's PyTorch is pinned, and stable was measured before it was
  rejected.** The image used to install `--pre torch` from the nightly index, so
  every rebuild produced a different stack. Both options were measured on
  2026-12-04 through the same harness (pipeline unloaded, chat model evicted) with
  one 768×512×240 clip: 105.4 s and 120.1 s on two builds of
  `2.12.0.dev20260408+cu128`, and 166.5 s on stable `2.11.0+cu128`. Since stable is
  58 % slower on this card and 2.10.0 could not be measured (its scratch container
  stalled fetching model files), the roadmap's real goal — reproducible builds — is
  met by pinning the exact nightly rather than by moving to stable.

- **Redis moved from 8.4.8 to 8.10.3, and the queue was tested on it, not
  re-tagged.** The jump was validated live on 2026-12-04 rather than by editing a
  tag: the AOF loaded all 51 keys, then the primitives the queue is built on
  answered as on 8.4 — sorted-set class ordering, `BZPOPMIN` on an idle lane, the
  `SET NX EX` scheduler lease, the result pipeline with its TTL, a request on a
  deleted session reading back as cancelled, the chat-activity step flag, one
  real embedding task through the worker (1 vector, 1024 dimensions) and one
  reminder delivered by the live scheduler tick 63 s after it was created. 8.10
  was chosen over 8.12.0 because it has three patch releases behind it.

- **`app.modules` is typed per key, not as `dict[str, BaseModule]`.** The roadmap
  entry assumed a common base class; there is none — `SlmModule`, `SearchModule`,
  `CamModule`, `AudioModule`, `MultimodalModule`, `SdCppModule`, `TTSModule` and
  `VideoModule` derive from `TranslationMixin`, while `RagModule`, `RlmModule`,
  `CrawlerModule` and `MusicModule` derive from nothing, so a single value type
  would have been wrong for every key but `base`. `app/app_types.py:ModuleMap` is
  a `TypedDict` with one row per key instead: all 174 lookups are now precise,
  `.get("slm")` returns `SlmModule | None` without a cast, and `mypy` accepted the
  whole code base with a single cast at the builder seam (measured: the
  `dict[str, BaseModule]` variant raised six attribute errors in five files before
  this was clear). `tests/test_module_map.py` reads `create_app`'s source and fails
  if the builder writes a key the map does not declare, or the map declares a key
  the builder never writes.

- **The tool catalogue is 10 % smaller with the same routing.** The four largest
  definitions were rewritten on 2026-12-04 — `time_calc` 3 463 → 2 213 characters,
  `write_document` 2 511 → 2 195, `schedule_action` 2 074 → 1 779,
  `schedule_reminder` 1 900 → 1 649 — so the whole catalogue is 19 990 instead of
  22 102 (~5 000 tokens). No rule was dropped: the examples were reduced to one
  per operation, the accepted period values kept their list. `flask kernel-eval`
  still reports intent 1.000 and tool exact 1.000 on 47 cases, and eight live
  questions (five date, one document, two scheduler) produced the same calls as
  before. `tests/test_tools.py::TestCatalogueBudget` is the ratchet.
- **A small-card candidate now has a rule and a verdict.** `BENCHMARKS.md` states
  the four conditions a model must meet to enter a tier's seed list and records
  the Bonsai 2.5 decision: no-go on 16 GB (44.6 t/s plain, 89.8 with the MTP head,
  against 117.4 for Qwen3.6-35B-A3B, and the head needs a fork), unresolved on
  8–12 GB because no card of that class exists here and 44.6 t/s was measured on
  16 GB.
- **Batch audio was already delivered and is now recorded as such.** A chat
  message carries up to `MAX_CHAT_AUDIO` (4) audio items, the browser caps them
  (`chat-init.js`), the route saves every part to disk and the worker transcribes
  each in order, saving one labelled message per file and joining the transcripts
  into the question. The archive-document alternative was not built: separate
  messages already give every file its own result.

- **The voice isolator's VRAM reservation comes from a measurement, and it is
  8 500 MB, not 2 500.** Measured 2026-12-04 on a 16 GB card with the chat model
  unloaded: the call holds 8 110–8 137 MB of device memory, and the number is the
  same for an 8 s and a 20 s clip, so it is a fixed working buffer rather than a
  cost that follows the recording. The old 2 500 MB was the allocation named in a
  CUDA OOM message (1.76 GB) and was three times short of the peak, which let the
  gate report a fit that the call then lost. Eviction of the chat model is
  therefore correct on a 16 GB card (13 254 + 8 137 + 1 200 against 16 311 MB),
  not a defect to remove; the remaining question — a smaller buffer — is recorded
  in the roadmap.

- **A download link names its file even when the browser is asked to save the link.**
  Generated media is stored as `session/<uuid>.mp3` while the chat shows
  `music-2026-12-02_12-23-41.mp3`. A plain click saved the readable name (the
  anchor's `download` attribute), but "Save link as…" read the response header
  and offered the UUID — the route sent `Content-Disposition: inline;
  filename=<uuid>.mp3`. Download links now carry the name as `?download=`, and
  `/api/files` returns it as `attachment; filename="…"` after stripping path
  separators and control characters; the name only ever reaches the header and
  never the filesystem. Players and previews keep the plain URL, so audio and
  video still stream inline. Measured 2026-12-02 on a generated song.

- **The music sidecar answers a lifecycle contract, so the card is given back without a
  restart.** `services/music/flai_contract.py` imports the upstream FastAPI app and adds
  `GET /v1/vram_info` and `POST /v1/unload` beside it — no upstream file is patched, and
  the image serves the contract through its own entrypoint. `resource_manager` now asks
  what the sidecar holds and unloads the weights first; a restart remains only the
  fallback for a card where the remainder does not fit. Measured 2026-12-01: unload takes
  4 s and leaves ~180 MB of process memory (2.2 GB only after a failed init), and
  `ensure_vram_for("multimodal")` then found 15 399 MB free against 14 178 MB needed and
  loaded the chat model **without restarting** `flai-music`. A sidecar that reports no
  model but still holds memory is released too — that state was measured after a failed
  init and flag-only logic skipped it.

- **A finished song reaches the chat 9.2 s sooner.** The music sidecar keeps ~5.5 GB
  after a song and has no unload endpoint, so the task used to restart it inside a
  `finally` — the answer waited for the restart. Measured 2026-12-01: 3.2 s of the
  docker command plus 6.0 s until the new process answered `/health`. The restart now
  happens in the background preload that follows every task (`ensure_vram_for`
  restarts the sidecar in its full-unload branch), so the song arrives immediately
  and the card is reclaimed behind it. If the next request arrives within that window,
  the VRAM gate performs the same restart in the request's own thread.

  The same measurement withdrew the old "~170 s for the first song after a container
  start": the container is up in 9.2 s, `/v1/init` takes 18–26 s (19 s of it the 0.6B
  LM) and a 30 s song 12.2 s, so a cold path is ~39 s.

- **A drawing stays in the answer, and `read_document` reads uploaded files.** A
  fenced ```svg block used to be stored as a document the moment it appeared, so a
  drawing made in passing became a library entry and was offered to
  `edit_document`. It is now rendered inline: a picture in the message (and in a
  task result) with click-to-enlarge, download, replay and a source toggle, no
  script execution, and the library is untouched. A file exists only when the
  model calls `write_document`, which is how an explicit "save it" request is
  carried out. Animation plays in the message; a **stored** drawing still accepts
  CSS animation only, because the writer refuses SMIL.

  `read_document` resolved only documents the assistant wrote, so "read the
  contract and fix clause 3" stopped at the first step. Reading is not editing: an
  upload is now read from its indexed chunks, or extracted on demand when it was
  never indexed, under the documents-root containment check and a character limit.
  A scanned PDF without a text layer is reported, never OCRed inside a tool call.
  An upload has no version, so the tool header omits it. Editing an upload stays
  refused.

### Added

- **The isolation buffer is the render chunk, and it is now a setting.** Measured
  2026-12-04 with a 20 s clip on a 16 GB card (`--precision fp32`): an 8 s chunk
  peaks at 8 500 MB, 4 s at 4 782, 2 s at 3 159, 1 s at 2 156 and 0.5 s at
  1 203, at the same 8 s wall time. `VOICE_ISOLATION_CHUNK_SECONDS` and
  `VOICE_ISOLATION_OVERLAP_SECONDS` pass the value to the sidecar, and
  `VOICE_ISOLATION_VRAM_MB=0` (the new default) makes the reservation come from
  `app/vram_estimate.py:voice_isolation_vram_mb`, the measured table, so the gate
  reserves what the call will take. Verified live: with the chat model resident a
  0.5 s-style 1 s chunk call answers 200 where the 8 s default no longer fits.
- **The remaining GPU allowance is visible before a refusal.** The profile popup
  asks `GET /api-keys/gpu-budget` and shows "N of M minutes left today", so the
  daily ceiling is not discoverable only by being turned away.

- **SenseNova Loop 9B was measured and parked.** The published GGUF declares
  `general.architecture = sensenova_loop` (read from the file header), and the
  llama.cpp build this project pins (b12407, commit `e574a17b0`) contains no such
  architecture, so the loader refuses it; upstream support is an unmerged pull
  request, and the best published fork number is 18.1-21.0 t/s on an 8 GB card
  against 72.6 t/s for the incumbent there. The decision and the rule it fails are
  recorded in `BENCHMARKS.md`; the model is parked until the architecture is
  merged with a CUDA path.

- **The kernel evaluation set is worth its name.** `tests/data/kernel_eval.jsonl`
  grew from 47 to **276 cases**, at least ten per intent in both languages over the
  twelve intents, and `flask kernel-eval` gained `--matrix` (the full
  expected-by-predicted grid, which also shows a category that never fires) and
  `--misses` (each wrong decision with its message). Scoring treats `schedule` as
  satisfied by `none`, because the runtime maps both to the same action.
  Measured 2026-12-04: intent 0.953, tool exact 1.000, 0 false tools, skills 0.975;
  the wider set immediately caught three real prompt gaps (a skill overriding the
  image intent, an analysis falling to search, scheduling never labelled) and the
  prompt now states the first two.

- **Stem separation is a second audio sidecar, not a stronger denoiser.** Measured
  on a song, `isolate_voice` kept 11-19 % of the level and removed the voice too,
  so "separate the vocals from the music" needed a different model: the optional
  `services/stem-separator` runs Demucs v4 `htdemucs` (MIT, ~80 MB of checkpoints)
  and answers with one zip of `vocals.mp3` and `accompaniment.mp3`. The tool
  `separate_stems` is offered only while the sidecar answers `/health`, refuses a
  recording over `STEM_MAX_MINUTES` before promising work, and runs on the
  crawler's CPU lane without a GPU lock. CPU-only in this image on purpose: the
  CUDA build needs ~7 GB of a 16 GB card, which the chat model cannot spare, and
  the task takes no gate. Measured 2026-12-04: a 6.2 s song takes 6.2 s warm
  (14.7 s on the first run, which downloads the checkpoints), peak RSS 951 MB, and
  the card does not move. `deploy.sh --with-stems` starts the profile.

- **SVG validation is an allowlist.** `app/svg_safety.py` now accepts only the 40
  element names, 95 attribute names and 53 CSS properties a drawing may contain,
  with distinct codes for each (`svg_element`, `svg_attribute`, `svg_css`) so the
  model can correct the drawing instead of reading "unsafe". The list was built
  from the 53 SVG documents the installation had produced by 2026-12-04, and all
  53 still validate — measured, not assumed. `<image>` joined the forbidden set:
  a raster is either a remote fetch or a `data:` URI nothing here inspects.

- **Two takes of a song, chosen by what Whisper hears.** `MUSIC_TAKES=2` renders
  the song twice and keeps the take whose transcript contains more of the
  requested lyric (`app/music_takes.py`: the share of distinct lyric words, so
  punctuation, case and order do not matter; the winning `recall` is stored in the
  message and the losing file is deleted). It was measured that two runs of one
  configuration scored 0.04 and 0.50 recall, so a single take is a lottery. Two
  limits are deliberate: an instrumental has nothing to score, and a GPU Whisper
  is skipped because the render already holds the card. One by default.

- **A daily GPU budget per account.** `GPU_BUDGET_MINUTES_PER_DAY` (0 = off,
  the default) caps GPU time across image generation and editing, video, music,
  deep analysis, media muxing and voice isolation, per login and per day in Redis
  (`app/gpu_budget.py`). The check runs before the task starts, with a per-type
  reserve, so a ten-minute video is refused on the last ten seconds instead of
  after it ran; the charge afterwards is the measured wall time around the task,
  not the queue wait. Chat and reasoning are deliberately outside it. The refusal
  names the used and limit minutes. Seven unit tests, including a wiring guard
  that the queue checks before dispatch and charges after.

- **A scheduler firing can leave FLAI.** `SCHEDULER_WEBHOOK_URL` POSTs every
  delivered reminder and action result as JSON (`event`, `kind`, `user`, `item_id`,
  `title`, `text`, `message_id`, `fired_at`), signed with `X-FLAI-Signature:
  sha256=<hex>` when `SCHEDULER_WEBHOOK_SECRET` is set. The call runs in a daemon
  thread with a 5 s timeout and never blocks the tick; a receiver that is down is
  logged, not retried. Measured 2026-12-04: no URL sends nothing, a failing
  receiver returns False and never raises, and the HMAC matches an independent
  computation.
- **The tool catalogue is measured.** 26 definitions, 22 102 characters (~5 500
  tokens); the kernel's narrowing sends 9-10 tools (~11 500 characters) when it
  has an opinion, and the full set only when it returns none. Kernel baseline on
  the 47-case seed set: intent 1.000, tools exact 1.000, skills 0.915.

- **Document versions are visible, comparable and counted.** A generated document
  keeps its last ten states; the card now carries a 🕘 button that lists them with
  their size and shows a unified diff between two neighbours (`GET
  /api/documents/<id>/versions`, `.../versions/<n>` and `.../versions/<from>/diff/<to>`,
  owner-scoped, diff computed on the stored body in `app/documents_diff.py`). A
  container version opens the list and reports that there is no text to compare.
  The stored version bodies are now part of `get_user_storage_usage()`, so the quota
  the admin sees matches the bytes the volume holds. Measured 2026-12-04: two 500-byte
  bodies raise the reported usage by 1000 bytes; the diff names the changed line.

- **Voice isolation has a daily allowance and states its place in the queue.**
  The sidecar serves one request at a time and five minutes of audio costs
  75-100 minutes on the CPU, so `VOICE_ISOLATION_DAILY_MINUTES` (panel, default
  60, `0` disables) is charged in input seconds per account per day in Redis. A
  recording that does not fit is refused before it is promised, with the limit in
  the message; otherwise the answer names the requests ahead of it and adds their
  estimated wait. Measured 2026-12-04: the allowance counts, refuses at the
  ceiling, and `0` disables it.

- **A song take is reproducible.** The sidecar already reported the seed it used
  and the message already stored it; now that number can be passed back
  (`generate_music` → `seed`), which turns `use_random_seed` off and renders the
  same take. The message metadata keeps both `seed` (what the render used) and
  `requested_seed` (what the caller asked for). Measured 2026-12-04: without a
  seed the payload keeps `use_random_seed: true` and carries no seed.

- **The voice isolator answers the media lifecycle contract.** `GET /v1/vram_info`
  reports whether a child is running and what CUDA holds (nothing, between
  requests), and `POST /v1/unload` ends the running child — the same action as
  `/cancel`. `resource_manager` gained `voice_isolation_vram_info()`,
  `unload_voice_isolation()` and `release_voice_isolation_vram()`, and the CUDA
  isolation path asks them before `ensure_vram_for()`, so a previous isolation
  can no longer hold the card while the gate decides it is free. Whisper is
  documented as the single exception: its third-party image has no unload route,
  so the branch now returns whether the container restart succeeded instead of
  reporting an unload that never happened. Measured on the reference host: an
  idle sidecar reports zero, and `/v1/unload` returns `cancelled: false` with no
  child running.

- **A message can carry an audio file as the soundtrack of a video.** A microphone
  recording is always transcribed and used as the text of the request; an attached audio
  file depends on the message. Audio alone is transcribed; audio with "clean the voice"
  is isolated; audio with a clip and no text is muxed as is, cut to the clip's length;
  audio with a still image and no text becomes a video of the image for the audio's
  length (capped by `MEDIA_STILL_MAX_SECONDS`, 300 s, editable in Admin -> Settings ->
  Media generation); audio with text or an image asking for a video gives the generated
  clip with that audio. The two mux routes are ffmpeg in the CPU lane: no model, no GPU
  lock, so a long picture does not wait behind a render. A short track is looped and a
  long one cut; a browser clip (VP9/VP8) is re-encoded to H.264 because mp4 cannot carry
  it; audio is AAC 192 kbit/s through EBU R128 loudnorm. `MAX_SOUNDTRACK_SIZE_MB` (25)
  is separate from the voice-note cap.

- **A clip can carry a soundtrack, and only when it is asked for.** "With music", "with a
  soundtrack" or "set to a song" adds an instrumental track under the generated clip: the
  video pipeline is released, `ensure_vram_for("music")` takes the card, ACE-Step writes a
  track of the clip's length (never under its 10 s floor) and `ffmpeg` muxes it — video
  copied, audio AAC 192 kbit/s through EBU R128 `loudnorm`. The answer is one mp4; the
  silent clip and the raw track are deleted. A plain clip request stays silent.

  The soundtrack is decided by a **second, independent call** on the multimodal model with
  its own template. One JSON carrying both halves bled in measurement: the visual prompt
  gained "music playing" (the video model cannot hear and draws artefacts) and the music
  prompt described the scene (ACE-Step narrated the clip instead of scoring it). The video
  templates now forbid mentioning sound at all. If the song fails, the clip is still
  delivered, with a localized note — a soundtrack never costs the video.

- **`./deploy.sh --down` stops the whole installation.** `docker compose down` without a
  profile sees only the services without one — measured on the reference stack, it left
  eleven `flai-*` containers running because they live in profiles, and it never touches
  the camera sidecar, which is its own compose project. The script stops the main
  project with `--profile "*" --remove-orphans`, stops the camera sidecar when it is
  running, and lists any remaining `flai-*` container with the `docker stop` command for
  it. The platform (and therefore the compose file) comes from `.env`, `--cpu` or
  `--platform=`. A section in both READMEs documents the command and warns that
  `down -v` deletes the database and uploaded documents.

### Fixed

- **A follow-up to a long answer no longer receives a history marker as the
  answer.** Two defects compounded (measured 2026-12-08). The tool loop's payload
  bound (`_bound_tool_context`) shortened *every* message over 12 000 characters,
  including the system message that carries the whole conversation: a
  29 739-character prompt was cut to its first 10 000 and last 2 000 characters,
  the page the follow-up had to change fell into the dropped middle (the chat
  prompt measured 15 295 tokens untruncated and 9 489 after the cut), and the
  model answered with a marker it could still see. The bound now applies only to
  assistant turns and tool results. The same request also lost an import map
  quoted by the person, because `collapse_html_blocks()` folded every message
  except the newest answer regardless of role; only assistant answers are folded
  now. Tests: `tests/test_tool_context_bound.py`,
  `tests/test_history_compaction.py`.

- **The CPU music image carries the lifecycle contract.** `Dockerfile.cpu`
  copied only the entrypoint, so uvicorn failed with «Could not import module
  flai_contract» and `flai-music` restart-looped while `/health` reported
  `music: error` (measured on the CPU deployment, 2026-12-07). The contract is
  copied as in the GPU image, and a test pins the line in both Dockerfiles.

- **The Qwen4 requirements and the pinned build agree.** MODELS and UPGRADES
  named `b12977` while the image pins llama.cpp `b12973`; the README's 16 GB
  tier asked for 24 GB of RAM without saying Qwen4's 11.5 GB n-gram table is
  why. Both languages now say `b12973`, the README/MODELS/FAQ explain the RAM
  requirement, and `check_model_requirements.py` is a pre-release and GitHub
  CI gate for the pinned build and the Qwen4 VRAM/RAM facts.

- **A CPU-only host can plan its model configuration.** `compute_llamacpp_config()`
  read `model_info` before the GGUF cache branch had assigned it (and `config`
  could be unbound when the DB lookup raised), so the first call on a host
  without a GPU raised `UnboundLocalError`. Both are initialized; the CPU-only,
  8/16/24 GB and Vulkan tests pass (found by the GitHub CPU CI on 2026-12-07).

- **`lxml-html-clean` is 0.4.7.** The locked 0.4.6 carries CVE-2026-141555:
  with `comments=False`, a comment inside `<noscript>` could survive cleaning
  and become live markup when the output is rendered. The patch release fixes
  it. GitHub's `pip-audit --strict` gate failed on 0.4.6; the lock is bumped
  and the local audit is clean. `tests/test_read_page_tool.py` and
  `tests/test_crawler_module.py` pass with 0.4.7.

- **Editing an upload is refused at once.** The `edit_document` description now
  tells the model to answer that an upload is never modified in place and to
  offer a new document, instead of asking what to change (I16b). Verified live:
  the answer refused the in-place write and offered `editme_updated.md`.

- **An oversized document call names the limit.** The request parser rejects a
  very large tool-call JSON before the writer's 256 KB check runs; the parse
  error now tells the user that one call holds at most 256 KB of text (5 MB for
  docx/xlsx/pdf) and suggests a smaller file or a split (M9). The invalid-argument
  path for `write_document`/`edit_document` returns the same sentence instead of
  a generic JSON error (the E14 log showed the call arriving as invalid JSON and
  the model then calculating `409600 / 85`). The writer's own `too_large` message
  already named the limit. The model still chooses its own behaviour on a 400 KB
  request (measured: it wrote a 22 KB file and then reported the limit), so this
  remains a model limitation, not a size-limit guarantee.

- **Reading one named file is `read_document`, not RAG.** The kernel rule now
  sends "read the uploaded X" to `none` with `read_document`; when two uploaded
  files share the display name, the tool names both and the answer does not pick
  one (I16a, measured live with two `dupY.md` files).

- **A task asks at most two clarifying questions.** G07 asked a third question
  after two complete answers and produced no artifact for 20 minutes; the next
  question is skipped with the localized «stopped asking for clarification»
  sentence and the task continues with its best assumption
  (`TASK_MAX_QUESTIONS` = 2, measured 2026-12-07).

- **A value from the user's documents is document search, even when it looks
  like a network lookup.** F06 ("Who owns 203.0.113.42?") went to `net_whois`
  although the answer was in the uploaded CSV. The marker category 5 and the
  kernel `rag` rule now say that a person, IP, domain, amount or date present in
  the user's files is answered from those files, not from WHOIS/ping/DNS.
  Verified live: the answer names Petrov from `access.csv`.

- **The document tools say what they are for and what they hold.** `write_document`
  states the 256 KB text / 5 MB container limit and tells the model to refuse an
  oversized request with the limit instead of writing a small file; `read_document`
  says a create/save request is `write_document`, never a read (E14: the model no
  longer reads a file that does not exist). A 400 KB request still ends in the
  generic "could not form a tool call" fallback because the model attempts the
  oversized call — recorded as a measured limitation, not as a size-limit refusal.

- **An audio upload with an unknown MIME no longer blocks the slow lane.**
  `_classify_task` matched `transcribe_audio` only at the top level; a web
  upload with `file_type=application/octet-stream` fell through to the slow
  default, sat in `slow_processing_requests` for hours and kept Whisper idle
  (measured 2026-12-07, F31). The request type is matched as well.

- **A retry clears the cancel flag.** `task_retry` re-queued a cancelled task
  without deleting `task:cancelled:<id>`, so the executor read the old flag and
  cancelled the fresh run again (measured 2026-12-07, G13: HTTP 202, status
  `cancelled`). The flag is deleted before the re-queue.

- **A redo keeps the plan's arguments, and a replan cannot install an
  unrunnable `chat_tool`.** A redo carried only the row's runtime `extra` and
  asked for `tool ''` (measured 2026-12-07, G09); the plan step at that `seq`
  is now merged in, and `_apply_replan` refuses a `chat_tool` without
  `extra.tool` even if a parser was bypassed.

- **A task document step replaces its own generated file instead of
  multiplying copies.** An existing generated name used to push each retry to
  `name (2)`, `name (3)` while the verifier rejected the renamed copy
  (measured 2026-12-07, G02: six copies, no requested file). The step passes
  `overwrite=True`: the generated file with the requested name is replaced and
  versioned; an upload with that name is still refused.

- **A document name is a file name, not the sentence around it.** The planner
  sometimes puts the whole instruction in `extra.name`; the first file-like
  token of the goal (then the name, then the request) is used (measured
  2026-12-07, G03/G08).

- **A typed question about an image or clip is answered even when the attached
  audio has no speech.** The transcription error used to end the turn with
  «Failed to recognize speech» and the visual was never described (measured
  2026-12-07, F41/F49).

- **One picture per video with sound.** Four pictures plus an audio file used
  to produce a mux of the first one; the route now refuses with a localized
  sentence (measured 2026-12-07, F46).

- **RTF and EPUB are extracted again.** The installed `striprtf` exposes no
  `parse_rtf` (the import succeeded, the extractor failed), and the EPUB path
  imported a module that does not exist and read the zip as text ("raw
  binary"). RTF uses the package's helper with the pure fallback; EPUB is read
  with `zipfile` and HTML stripping, so no AGPL reader is added (measured
  2026-12-07, F14/F17: both index and answer "Romashka LLC").

- **A WebP/HEIC/AVIF chat image is converted before validation.** The upload
  path already converted them; the chat image path validated the raw format
  and answered "WEBP not supported" (measured 2026-12-07).

- **A copied skill body can no longer reach the answer.** The chat's guard checked
  the loaded bodies and the loader result only when the answer *started* with the
  marker; a line of preamble before the copied body passed. It now matches the
  marker anywhere in the answer and regenerates once, then refuses with a localized
  sentence. Measured 2026-12-06: one answer carried the whole `documents` body after
  such a preamble; 3/3 clean runs then produced the requested JSON file.

- **Document indexing holds the GPU lock.** `index_document` and
  `reindex_all_embeddings` were classified as `none`, so a concurrent chat could
  unload the embedding model between chunks; the task then failed after three
  retries with `group: model unloaded`. Both now run under `_gpu_lock`, like every
  embedding call.

- **A task's document step finds the file name in the goal and keeps a table a table.**
  The planner now passes `rows`, but the runner still wrote a `.md` file when the name
  lived only in the goal ("create a table named penalty-fix.xlsx"): the name was not
  extracted and an empty format defaulted to markdown. `_quoted_file_name()` also reads
  "named …", a step with `rows`/`sheets` and no format defaults to `.xlsx` (`.csv` only
  for a `.csv` name), and `sheets` reaches the writer; a markdown table left in
  `content` is parsed into rows instead of failing with «A table needs rows».
  Measured 2026-12-06.

- **A task's document step is told how to pass a table.** The planner schema and
  the `document` capability prose named `{name, content, format, append}` only, so
  a spreadsheet step sent a markdown table in `content`, the writer refused it with
  «A table needs rows», and the task completed without the file. Both now name
  `rows` and `sheets`.

- **The thinking cap is reserved before history is granted.** The context
  allocator subtracted the fixed prompt and the reply reserve, but not the
  7 348-token reasoning cap. At 72.8 % of a 24k window the next prompt left no
  room for thinking plus an answer, and the reply was cut mid-code twice in a
  row (measured 2026-12-06: 17 050 + 11 192 and 23 140 + 5 205 tokens against a
  24 576 window). `context_budget()` now takes `thinking_tokens`; the chat and
  RAG builders pass the model's cap, so history is trimmed earlier.

- **A CDN URL in a classic loader survives the preview rescue.** The
  import-map repair rewrote every Three.js CDN URL inside an inline script to
  the bare specifier `three` — including the string literals a classic loader
  keeps in `THREE_URLS`. In the preview `s.src='three'` resolved to
  `/api/html-preview/three` (404 JSON), so the page reported the CDN unreachable
  while the saved file worked. Only actual `from`/`import` specifiers are
  rewritten now; loader URLs stay absolute. Verified live: a snow-globe preview
  loaded three.js from jsdelivr (200) and rendered.

- **A persisted chat error is an answer, not HTTP 500.** When a model could not
  form a tool call after two retries, the queue stored the localized warning but
  its result carried only `error`, no `response`. The API layer treats `is_error`
  without a response as a failed task and answered HTTP 500, so the OpenAI client
  never saw the `⚠️` sentence the web chat showed. The error result now carries
  the same text as `response`, and a unit test pins both shapes.

- **The universal model carries the reasoning budget.** A Rubik's-cube request
  spent 84 198 characters of reasoning twice and returned nothing: the
  `--reasoning-budget` flag was added only to the `reasoning` entry, while
  single-model mode serves the reasoning role from `universal`. The flag (and
  its budget message) is now emitted for both. Verified live: the same request
  answered in 141 s with a ```html block, reasoning 26 819 characters.

- **A VRAM measurement no longer includes the desktop.** `measure_model_vram()`
  stored `total - free`, the whole card, including ~1.25 GB of desktop and
  drivers. The gate then required 15 432 MB free on a 16 311 MB card, which can
  never exist, and the next request after an unload failed with
  `TIMEOUT after 120s` and HTTP 500. The stored value is now the used amount
  minus an idle baseline recorded while no llama model is resident; a row that
  leaves less than `VRAM_HEADROOM_MB` is ignored and the analytical estimate is
  used. Verified live: the gate asked for 13 812 MB and the model loaded.

- **An HTML page is never saved as a document.** Measured 2026-12-06: "create
  page.html" reached the writer as `format="md"` with the page inside a fenced
  block, and the library got a markdown stub. A requested `.html`/`.htm` name, or
  a markdown body that wraps `<!DOCTYPE html>`/`<html>`, is now refused with the
  sentence that the page belongs in the chat as a ```html block. Verified live:
  forced save requests created no document (208 to 208), and the refusal names
  the rule.

- **A chat answer no longer opens with narration about the request.** The
  universal model sometimes emitted "The user is asking ..." or "The user's
  request is ambiguous ..." as the first sentence, below the two-marker threshold
  of the old strip. The chat path now runs the generic strip, and one leading
  English meta sentence is removed when a real answer follows. Unit tests pin
  both observed forms and keep a normal answer that begins "The user guide ...".

- **A refusal is not a server failure.** A request for a camera answered
  `500 task_failed` when the account had no permitted room: the camera fan-out
  named the reason but no status. It now answers `403` (`invalid_request`), while
  an unknown room keeps its `404`, both with the localized sentence. Measured
  2026-12-03 in the English sweep: the same request in Russian already answered
  `404 Unknown room: …`; the English one lost the room name and ended in a 500.

- **A search outage answers 503.** When every engine times out the request used to
  return `500 task_failed` with a "try again" sentence; that status says the client
  sent something wrong. It is now `503`, and the same query succeeds on retry
  (measured 2026-12-03: three searches failed that way while SearXNG engines timed
  out, and all three passed a minute later).

- **A promised action gets a real chance.** The corrective round that catches "I'll
  ping the first one now" missed the Russian phrasing for "I will create ... now" and the bare
  "I will check the plan:" opening, and even when it fired it only asked the model again.
  The detector now covers those forms, and a turn that was asked for a file and
  promised one is corrected with the writer forced: measured 2026-12-03, three runs
  of "produce the penalty notice as a PDF" produced one or two files before, and three of three after.

- **A markdown table in a generated PDF is a table.** The reader used to get
  a two-column Russian parameter/value header row as body text; `render_pdf()` now renders the rows
  with the grid and the header row, and a cell keeps its bold runs. Measured
  2026-12-03 on a model-composed penalty notice.

- **An uploaded plan is not a camera.** "Describe the office plan" could be routed
  to the room list, answering "no cameras are configured"; the kernel prompt now
  says an uploaded or library plan, diagram, screenshot or photo is rag (or none
  when attached) and never a live room. Measured 2026-12-03 on `plan.png`: three of
  three English runs describe the image and save the file after the rule.

- **A clip and a song attached together are muxed, not transcribed and re-generated.**
  A browser may label an `.mp4` as `audio/mp4`, and Whisper can read the sound of any
  container, so the audio branch took every clip: `video_part` was never set, the music
  was transcribed (Whisper invented a Russian subtitle-credit line over it) and the text
  request became a fresh LTX generation that ignored both attachments. `ffprobe` now
  decides at upload (`app/media_probe.py`): a container with a picture stream is the
  clip, one without stays an audio file, and a video MIME the probe cannot read falls
  back to the MIME type.

- **The text decides the role of an audio file before Whisper touches it.** The design
  said the router reads the text first; the transcription task still transcribed every
  file and only then routed, so "make a video with sound" spent 3.5 s of ASR on a song
  and showed its hallucination as the question. With typed text and no voice recording
  the router is now asked first (under the GPU lock, because it loads the chat model); a
  video or song intent skips the file transcription and the file travels as the
  soundtrack. Any other intent transcribes as before.

- **A request that carries a clip and asks for a video is muxed.** The router's video
  intent always rendered a new clip, so a supplied clip was thrown away. When the message
  carries both the clip and its audio, the answer is the ffmpeg mux of those two files.

- **The video-music decision was never asked.** `create_video_music.template` carried a
  raw JSON sample whose braces `format_prompt` read as fields, so every call raised
  `KeyError: '\n  "music"'` and the caller fell back to "no soundtrack". The braces are
  escaped in both languages; a video request that asks for music now gets one.

- **A muxed clip answers the video task's own name and path.** `_add_music_to_clip`
  returned a path relative to the upload root and the caller opened it directly:
  `os.path.getsize` raised `FileNotFoundError`, the task died, and the chat received
  a localized warning followed by the raw `[Errno 2] No such file or directory: '<session>/…_music.mp4'`. The helper
  answers an absolute path, the task stores the relative one, sizes the absolute one and
  shows `clip-audio-<date>.mp4` instead of the UUID stem.

- **An unexpected task failure no longer prints the exception.** That `FileNotFoundError`
  reached the chat as a raw `str(e)` with an internal path. The message is now a localized
  sentence; the traceback stays in the log.

- **Whisper's Russian subtitle-credit line is filtered.** The verb was missing from the
  Russian credit list, so a credit line over music became the transcript of the message.

- **A transcription no longer deadlocks the fast worker.** A transcription task carries
  `file_type: audio/mpeg`, and `_get_model_for_task()` sent anything with an audio file
  type to the multimodal model — so the fast worker took `_gpu_lock` before the task ran.
  The pre-transcription router call then asked for the same non-reentrant lock and blocked
  on itself: the request sat at the "waiting for the GPU" status for good, the session list kept its
  🎤 "transcribing" mark, and every later fast-lane task queued behind it. Transcription
  now resolves to `whisper`/`none` by its own request type, and the task takes the lock
  only when the worker did not already take it for this task.

- **A generated page no longer makes the next short question fail.** A 43 604-character
  HTML answer cost 21 803 reasoning tokens, but history was measured at the global
  `TOKEN_CHARS` (3 characters/token) while the final prompt check used the model
  coefficient (2.0 for Russian reasoning): the same answer counted as 14 739 tokens in
  the budget and 21 803 in the check, the assembled prompt reached 24 046 against a
  23 347 limit, and a 114-character follow-up was answered "Request too long, please
  simplify your request" without the model being called. History is now measured with
  the same coefficient as the validator; fenced HTML documents older than the newest
  answer are folded to a size note (`[HTML document: N characters — not repeated]`),
  a single message larger than the whole budget is truncated with an explicit note
  instead of disappearing, and the fixed prompt is measured by rendering the template
  (`TEMPLATE_OVERHEAD_TOKENS` is only a floor). The refusal sentence now names the real
  cause: "Session history is too long — start a new chat" when history is the bulk,
  "Request too long, please shorten the request" otherwise. `CHANGELOG-ru.md` is added
  as the Russian twin of this file; `check_doc_headings.py` compares the two.

- **Crawl4AI runs on the CPU stack.** The sidecar was added in v12.4 only to the GPU
  compose file, so `--with-crawler` started nothing on a CPU host although it is
  Playwright + Chromium with no GPU requirement. `docker-compose.cpu.yml` now carries
  the same service, the CPU `web` receives `CRAWL_API_TOKEN`, and both deploy scripts
  write `CRAWL_ENABLED=true` and the shared token into an `.env` that never had them
  (the old `enable_env_key()` only edited an existing line). The release gate
  `check_compose_profiles.py` now compares the service sets of the default GPU stack
  and the CPU file, with `whisper-gpu` as the one declared GPU-only exception.

- **The copy button on a sent message copies the text, not the JSON envelope.**
  A user message is stored as `[{"type": "text", "text": "..."}]`, and the copy
  handler fell back to `data-raw-text` because the parts array never produced
  `data-clean-text`: the clipboard received the JSON. The extractor now fills
  `data-clean-text` for the parts array, which also fixes TTS reading the envelope
  aloud.

- **The "file was not created" notice is localized, and the HTML refusal says what
  to do next.** The two notices appended when every file-writing call was refused
  were plain constants, so `pybabel extract` never saw them: a Russian profile got
  the English sentence after `write_document` refused an HTML page. They are now
  `N_()`-marked and translated, and the refusal tells the model to write the page
  as a ```html block now instead of stopping at the refusal. The malformed-tool-call
  message now says the arguments were not valid JSON instead of reading as a size
  limit (measured 2026-12-07: raw newlines in a generated write_document call).

- **A page the model tried to save is delivered, and a JSON slip no longer degrades
  the GPU.** When `write_document` was refused and its arguments already held a whole
  HTML document, the chat asked the model again; the retry emitted raw newlines in the
  JSON, llama-server answered 500 twice, and the user got "could not form a tool call".
  The page is now recovered from the refused call and returned as a ```html block
  without another model call, and the corrective round and "file was not created"
  notice are skipped. `_record_llama_failure(degrade=False)` keeps a malformed call
  from rewriting llama-swap to `n_gpu_layers=20` — the 2026-12-07 failure halved every
  later answer until the container was restarted.

- **The admin VRAM hint can no longer report a reload as the answer.** Saving 65 535
  showed "5% — optimal" while llama-swap was between reloads: the actual branch
  accepted any listed model regardless of state or context, and the string hardcoded
  "RAM: 0%". It now requires a `ready` model whose `--ctx-size` matches the requested
  window and otherwise shows the analytical estimate; the hint reports the real VRAM
  percentage with no RAM claim. Universal mode counts the vision projector, like
  multimodal (the 858 MB omission flipped the fit verdict at the margin).

- **Qwen4 is estimated as the model that actually runs.** The panel charged the
  15% MTP factor although Qwen4's head is a separate file, applied the 95% MoE
  discount although the experts sit on the card, assumed trimmed layers while the
  runtime keeps all 41, and never counted the 10 986 MB n-gram table in RAM or in
  the fit check. It now estimates 14 349 MB at 32 786 against 14 582 MB measured
  and reports the table as 35% of RAM; a host whose free RAM cannot hold the
  table is rejected before any smaller-context suggestion.

- **The long-context recommendation is stated where models are chosen.** Both READMEs,
  `docs/CONTEXT*.md` and `docs/MODELS*.md` now say: for long-context and coding tasks
  use a context window of at least 64K, 128K and above recommended. The 32K defaults
  stay a footprint choice, and the fit check decides what the card can hold.

- **The 16 GB seed is Qwen3.6 Q2_K_XL, not Qwen4.** Qwen3.6 puts its 11.7 GB
  transformer on the card and reaches a 65 535-token window (117 t/s); Qwen4 IQ2_XS
  is faster (122 t/s with MTP) but its 11.5 GB n-gram table lives in RAM and caps
  the 16 GB window near 32K. The seed, both deploy scripts and the deployment skill
  now download Qwen3.6 Q2_K_XL; Qwen4 remains selectable in the panel.

- **Quantization guidance sits beside the context guidance.** Both READMEs,
  `docs/CONTEXT*.md` and `docs/MODELS*.md` now say: for coding and complex tasks use
  a model quant no lower than Q2_K_XL, Q4_K_M and above recommended.


## [v13.7] — 2026-11-30

### Added

- **A recording can be cleaned on request, and that is all it is for.** A CPU
  sidecar (`services/voice-isolator`, Inworld Voice Isolator v1, 64M, 48 kHz,
  Apache-2.0) removes music, traffic, room noise and other voices while the
  speaker's timbre, breaths and laughter stay. The `[-VOICE-]` category answers
  `none`, the chat loop calls `isolate_voice`, and the `voice_isolate` task runs
  on the crawler's CPU lane and delivers a 16-bit PCM 48 kHz mono WAV with a
  player and a download; the original file is never modified. The container
  declares every voice profile, so an installation that can transcribe can also
  clean, and weights (245 MB) are cached on the first request.

  The first design put the isolator in front of every transcription. The
  reference CPU run rejected it: a 10.8 s recording took 130–220 s (12–20× real
  time), and — measured with `large-v3-turbo` — cleaning did not improve the
  transcript at all: the vendor's noisy sample and a speech-plus-music mix
  transcribed correctly raw and lost words after cleaning, while a heavy
  pink-noise mix degraded further. Whisper already ignores what surrounds the
  voice. The seam was removed, and a test keeps it removed. The same file on a
  16 GB card took 3 s of model time, but the model needs ~1.7 GB and does not
  fit beside a 13 GB chat model, so that first iteration kept the sidecar on the
  CPU and capped the action at one minute. The Fixed entry below replaced both:
  the NVIDIA stack builds it with CUDA and the ceiling is five minutes.

  The run also fixed what only a container shows: the image never installed
  Flask; the peak RSS of 7 GB per render chunk killed 2 GB and 4 GB ceilings;
  the bind-mounted weights directory was root-owned while the service ran as
  uid 10001 (`entrypoint.sh` hands it over and drops privileges); and the
  response carried decoded PCM without a RIFF header, so every delivered file
  was unplayable.

### Fixed

- **The watchdog checks the models a single-model host actually runs, and checks the embedding server correctly.** On a CPU-only host in single-model mode `/running` holds `universal`, which the loop skipped, so crash detection covered nothing there; and the embedding server (started with `--embeddings`) was health-checked with a chat completion, which it answers with HTTP 500, so a healthy model was marked UNHEALTHY every three minutes (measured on lenovo-book, 2026-11-30). The loop now includes `universal` and checks the embedding entry through `/v1/embeddings`. The SD module also stopped waiting 20 s for VRAM that a host without an accelerator can never report — forty «0 MB free» lines before every CPU image.

- **A video no longer leaves the card short for two minutes.** The LTX wrapper drops its pipeline after every generation but keeps the gunicorn worker's torch CUDA context (~3.5–4 GB measured), and `unload_video_pipeline()` short-circuited on `pipeline_loaded=false` — the one fact that never says whether the context is still there. The video task's synchronous preload then waited the full 120 s `VRAM_WAIT_TIMEOUT_S` for memory only an unload could create, and the next chat request queued behind the held GPU lock (measured 2026-11-29: the video ended at 20:09:20, the chat stayed silent for 68 s and the answer came after a further 11 s container restart). `/v1/unload` now answers 200 and recycles the worker on a timer after the response — an immediate `os._exit(0)` dropped the connection, so `requests` raised `RemoteDisconnected` and FLAI never saw an unload succeed. `/v1/vram_info` reports `process_reserved_mb` (the worker's own reservation, not the card-wide figure), the pre-flight skips only when it is at or below 512 MB, and the video handlers release the context **before** the preload, restarting the container only when the release failed. Measured after the fix: video end → task done in 22 s, 19 s of which is the chat model actually loading, and no 120 s timeout.

- **A request that waits for the GPU says so, and a song says it is being rendered.** A queued chat request published its first stage only after it acquired `_gpu_lock`, so a video or image task holding the lock left the chat silent (measured 2026-11-29: 68 s of nothing, then the answer). Both workers now publish `waiting_for_gpu` before taking the lock, and the music task publishes `generating_music` instead of one "Preparing resources..." followed by minutes of silence. Labels `stage_waiting_for_gpu` and `stage_generating_music` exist in both languages.

- **A request that combines a lookup with saving a file is answered by the chat loop, not by the search path.** "Find the weather and save it to a file" was classified as `search`, and the search path has no tools: the answer promised the file and none appeared. The kernel rule now states that a request to create a file is `none` — never reasoning and never search — because the chat loop can search and then call `write_document` in the same turn.

- **A task's document step gets a real file name and a composed text.** Measured 2026-11-27: the planner emitted a `document` step with an empty `extra`, so the file was named after the whole instruction and its suffix (`doc"`, with the closing quote) was not recognised, landing as `.md`; the step also saved the raw `search` output, including unrelated snippets. The plan template now requires the name and format in `extra` and a composing `llm` step as the source, the runner takes the name from the quoted file name of the request when the plan omits it, and the writer resolves a suffix that arrives with trailing punctuation.

- **A requested `.doc` becomes a Word file, and inline emphasis is formatting, not asterisks.** A weather report asked for as `… .doc` was stored as `.md`: the writer honoured only a `.svg` suffix and everything else fell back to markdown, and the tool schema has no legacy format, so the model's own `.docx` name was the only reason the earlier file looked right. `.doc` is now an alias of `.docx` (the binary 97-2003 container is still not produced). The container renderer also left inline markup literal — a Word file showed ``**Date:**`` literally — so `**bold**`, `*italic*` and `code` are parsed into runs; in a PDF italic stays upright, because the image ships no oblique face.

- **A recorded clip plays as audio on the first render, not as a blank video.** The browser
  labels a `.webm` (and `.mp4`, `.ogg`) picked from disk as `video/*` even when the file carries
  only a microphone track, while the server stores it as `audio/webm` — so the message drawn
  while sending built a `<video>` at its intrinsic 300 px and only a reload replaced it with the
  player. The optimistic render now classifies the attachment by container extension, as the
  server already did.

- **The mypy backlog is gone.** All 38 modules that `pyproject.toml` silenced with
  `ignore_errors` (204 findings at the start) now type-check clean, and the override block is
  removed, so the check covers the whole project. Two of the findings were real defects, not
  typing noise: `app/tasks/events.py` imported `get_queued_task_positions` from
  `app.database`, where it does not exist — every queued-task SSE update raised `ImportError`
  inside the best-effort publisher, so the hourglass queue-position badge never reached the
  client; and `app/tasks/runner.py`'s history step passed the `get_history_overview()` string
  to `format_history_context()`, which expects a fragment list — the fallback raised
  `AttributeError` whenever the topic search found nothing. Everything else in the clearance
  was type-only.

- **Redis 8.4.7 → 8.4.8.** The 8.4 patch closes a heap overflow when a `PUBLISH`/`SPUBLISH` larger
  than 4 GB crosses the cluster bus; FLAI runs a standalone instance, so it was never reachable and
  the bump is hygiene. The image was pinned at 8.4.7 only because the `-alpine` variant the stack
  uses was missing; it exists now, and so do alpine images for 8.8, 8.10 and 8.12, which makes the
  line jump a queue test rather than a tag edit (`docs/ROADMAP.md`).

- **The voice action is reachable, honest about its cost, and survives long
  recordings.** Three defects met on the first real request. Chat history hides
  every non-text attachment part, so a message with an mp3 reached the model as
  text only and it answered "there is no audio" without calling the tool — the
  question now names the attachment, and `isolate_voice` also survives the
  request kernel narrowing the catalogue. The tool promised "cleaning has
  started" before the length was known and the task then failed, so the tool now
  asks the sidecar for the duration (`POST /duration`) and refuses over the
  limit with the actual length. Whisper's credit-line hallucination over music
  and silence is filtered out of every transcript.

  The ceiling is 300 seconds (`VOICE_ISOLATION_ACTION_MAX_SECONDS`), the
  timeout 7200 s, and the answer states the measured estimate for the active
  device: about fifteen times the recording on the CPU, about a third plus ten
  seconds on a card — in seconds below a minute. On the NVIDIA stack the sidecar is built with CUDA and
  the task evicts the chat model under the global GPU lock; CPU-only and
  AMD/Intel installations keep the CPU image.

  A run can be cancelled while it is going: the task announces an "Isolating
  the voice..." stage, the chat shows its stop button for it, and the button
  flags the task. The task polls the flag every second around the blocking
  call, and the sidecar's `POST /cancel` terminates the running CLI child,
  answering the request with `499 cancelled`. `POST
  /api/queue/voice/cancel` does the same for a caller without a task id.
  Tests: `test_voice_isolation` 32, `test_audio_module` 14.

  **Migration:** an existing `.env` keeps what it had, and the environment
  beats the code default. For the new behaviour set
  `VOICE_ISOLATION_ACTION_MAX_SECONDS=300` and `VOICE_ISOLATION_TIMEOUT_S=7200`
  (plus `VOICE_ISOLATION_VRAM_MB=1800`), or change the same values in Admin →
  Settings → Voice, which overrides `.env`. A CPU-only install needs no change
  beyond the two numbers; the CUDA image is built by the NVIDIA compose file.

- **A task plan is validated before its first step, and a dead step says why.** A `chat_tool` step without its tool name was executed three times and failed every attempt; the parser now rejects such a plan (and such a replan), so the planner retries with runnable arguments instead of spending attempts on a call that cannot start. A planner that returns nothing usable degrades to one answer step rather than failing the task, and a step whose own check rejected a file still counts as written, so the final answer no longer denies the file the person can see in the library.

- **A task's document step saved the last tool's dump instead of the report.** After DNS, ping and HTTP steps, the `document` step wrote only the HTTP headers while the answer described a full report. A document step now takes the step above only when that step composed text (`llm`/`research`/`rlm`); after raw tool steps it takes the whole results digest. A crawl step also accepts a bare domain (`example.org` → `https://example.org`) instead of failing with the chat sentence "no link in your message".

- **A NUL byte in a retrieved chunk crashed a task step.** One EPUB chunk in the vector store carried `\x00`, and PostgreSQL rejects it in both `text` and JSONB: the step failed three times with no reason and the executor cycle died. Chunks are cleaned before embedding, every retrieval path strips NUL on the way out, and the task store sanitises every value it writes.

- **The assistant can find and read its own documents by the name a person uses.** `list_documents` returns the exact display names (newest first, filter, cap, shared ones marked), `read_document` returns the stored body before an edit, and `edit_document`/`restore_document_version`/`write_document(append=true)` resolve "the report" by the base of the file — one match is used, several are named back, uploads stay refused. Two uploads with one name no longer produce "matches X, X": they are reported as an upload, and `rag_search` is the path. Measured: a read → edit produced version 3 with one section changed and the rest preserved; three "fix the report" turns answer from the library instead of asking for a file name.

- **A chat turn performs the actions it announces.** "Find the IPs, ping the first and save a report" ended with "Now I'll ping the first one" after the search; a first-person future marker next to an action verb now gets one round that performs it, and a request to save a report by verb and noun counts as a file request even without a name. A file-writing call printed as text instead of made is not accepted as a saved document: the turn appends the localized "the file was not created" notice with its own wording.

- **Routing and API corrections.** A question about a record in the user's own register, table or access list is `rag`, not `whois` (measured 3/3: the public TEST-NET range was answered instead of the owner). An over-long prompt answers `400 invalid_request` instead of `500`, a subsystem refusal keeps its own status (camera: unknown room 404, denied 403) with `code: invalid_request`, and a 5xx keeps `task_failed`.

- **A document call that invents fields is told what the body field is.** Some SVG runs sent `title`/`desc` (once `defs`/`g`) instead of `content`, got "the content is empty", and the answer blamed the server for blocking SVG. The refusal now names the fields and the description states that the whole document is one `content` string. Measured after: 9 of 10 drawing runs produced a valid SVG, one gave an honest refusal naming SMIL animation, none blamed the server.

## [v13.6] — 2026-11-24

### Changed

- **The `[-MUSIC-]` marker is documented in both READMEs.** The readme-features gate
  requires every router marker to appear in the request table, and the new category was
  missing, so CI failed on a tree whose docs and code were otherwise consistent.

- **Music on CPU is measured instead of asked.** The deploy script enabled music by itself
  when the host had at least 30 GiB of RAM and 25 GB of free disk, instead of refusing until
  a person remembered `MUSIC_ALLOW_CPU=1` — the numbers the guard quoted were already met.

- **`--with-music` needs no extra flag.** That threshold still refused a host one gigabyte
  short, and the same run then had to be repeated with an environment variable in front.
  Music now starts whenever the flag is passed; the script measures RAM and free disk and
  warns when either is below the working size, and always warns that video and music must not
  run together. Both scripts, `MUSIC.md` and the READMEs say the same.

- **Only an indexed document offers the graph.** The 🕸️ button was unconditional, so every
  generated SVG carried it while the graph API itself asks for `index_status = 'indexed'` — the
  card opened an empty canvas, and the document had no entities at all (`kg_occurrences` 0 for all
  four drawings). The button now appears for `indexed` and `stale` only; a generated file gains it
  when the person ticks the index switch. Tests: `tests/test_graph_ui.py`.

- **A malformed tool call is generated again instead of answered without tools.** Measured on a
  22 KB HTML call: llama-server answered HTTP 500 "Failed to parse tool call arguments", and the
  fallback dropped the whole catalogue, so the round answered "the model could not form a tool
  call" instead of the file. The round is now generated again with the tools it needs, and only a
  second failure falls back to an answer without them. The HTML request also cost a refused
  `write_document(format="html")` first — `chat.template` and the `svg-graphics` skill now say an
  HTML page is a ```html block, never a document, because there is no html format to store.
  Tests: `tests/test_llamacpp_client.py`.

- **A drawing pasted into the answer becomes a document.** Measured: a request for an
  "svg-document" came back as a 13 000-character ```svg block, which chat renders as code with no
  way to open it and which never reaches the library. Before the answer is saved, the first fenced
  svg block is validated by `app/svg_safety.py` and stored through the same writer `write_document`
  uses; the block is replaced by the sentence that names the file. A drawing that fails validation
  stays text. The block is also **not streamed**: measured, the model narrated, streamed the whole
  drawing as text and then called `write_document` anyway, so the user watched the markup for a
  minute before the file appeared. The stream stops at the fence and says "Creating an SVG document…"
  while the call finishes. Tests: `tests/test_write_document.py`, `tests/test_svg_answer.py`.

- **A malformed tool call no longer breaks the conversation.** Measured on a 19 KB SVG: the
  arguments arrived with raw newlines inside the JSON string, the call was rejected — correctly —
  but the rejected call was also written into the transcript, and llama-server re-parses every
  tool call in the message history, so every later round failed with the same parse error and the
  user was told "the model could not form a tool call". Two changes: control characters inside an
  argument string are accepted (`json.loads(..., strict=False)`, which is the one deviation a
  drawing needs), and a call that still does not parse enters the transcript with `{}` so the
  model sees the rejection and can try again. A call that mixed the XML pseudo-call into its JSON
  values — `name="scene.svg</parameter><parameter=format>svg"`, which once produced a document
  named `parameter>svg.md` — is refused as `argument_markup` instead of being written, and an
  absent format follows an `.svg` name. Tests: `tests/test_tool_argument_repair.py`,
  `tests/test_write_document.py`.

- **A renamed document is reported as renamed.** The server never overwrites a name: an existing
  one becomes "name (2)". Measured, the model then told the user the name it had asked for while
  the tool result carried the real one, so the result now says why the name changed and
  `chat.template` requires the exact name from a tool result. The document stages gained their
  emoji (📄, 🎨, ✏️, ↩️), and a stage id the page does not know no longer replaces the label it is
  already showing with "⚙️ Working…" — measured, renaming a stage turned a correct label into the
  generic one in every tab opened before the restart. Tests: `tests/test_write_document.py`,
  `tests/test_tool_stages.py`.

- **The READMEs describe the product again.** They had no scheduler, no network diagnostics, no
  assistant-written files, no document sharing and no panel-installed skills, and the TL;DR still
  said eleven router categories while the prompt had fourteen. Both languages now cover them, the
  router table gained `[-NET-]`, `[-SCHEDULE-]` and `[-WRITE-]`, the documentation table links
  SCHEDULER, NET_TOOLS, SKILLS and GRAPH, and the profile table carries the measured netdiag
  footprint (~11 MiB) instead of presenting optional profiles as part of the core.
  `check_readme_features.py` keeps it that way: every `docs/` page linked, every router marker in
  both files, the category count matched to the router, and 27 capability phrases checked per
  language.

- **The assistant's description of itself caught up with the product.** `prompts/{en,ru}/skills.txt`
  — the list injected as `{skills_section}`, which the model answers "what can you do?" from —
  named ten things and omitted page reading, crawling, network diagnostics, reminders, file
  writing and rollback, deep analysis, background tasks, long-term memory and skills. All of them
  worked; none were mentioned, so the assistant could not offer them. Both languages now carry 18
  capabilities, and `check_skills_coverage.py` derives the inventory from `_EXECUTOR_MAP` (23
  tools) and `TOOL_SPECS` (16 task capabilities), failing when a tool or capability has no line,
  when a phrase disappears from either language, or when the two lists differ in length.

- **The type check runs and blocks CI.** `mypy app/ modules/` was advisory (`|| true`) and, as
  configured, did not run at all: `python_version = "3.11"` met numpy 2.5's stub, written with
  PEP 695 syntax, and mypy aborted before reaching `app/`. It now targets 3.12 — the runtime is
  still 3.11, and `python -m compileall` in the same CI job guards that the code parses there —
  and the `|| true` is gone. The backlog is bounded rather than hidden: the 38 modules that still
  carry errors are listed with `ignore_errors` in `pyproject.toml`, and
  `check_mypy_ratchet.py` fails an entry that no longer reports anything, so the list can only
  shrink. Three findings were real defects and are fixed: `update_task`/`update_step` are
  annotated `dict | None`, which is what they already returned; a bytes `stderr` slice is
  decoded before it reaches a log line; and `CamModule.camera_api_url` starts as an empty string
  instead of `None`, so `.rstrip()` cannot raise before `init_app()`.

### Added

- **The assistant can write a song.** ACE-Step 1.5 (MIT on code and weights) runs as its own
  container under the `with-music` profile; a chat request with lyrics is queued as one GPU task,
  rendered and returned as an audio message, and the file is kept under `uploads/music/<login>/`.
  Measured on the reference 16 GB card: a 30 s Russian song takes 12–15 s and peaks at 7.0 GB,
  the first song after a container start takes ~170 s. Two rules come from measurement: lyrics
  need `[verse]`/`[chorus]` structure (without it the same words produced no intelligible vocal,
  0.00 word recall against 0.78–0.83 with it), and the duration must fit the lyric length — six
  lines at 60 s made the planner emit an instrumental. The client adds the tags and refuses a
  duration outside 10–600 s instead of clamping. On CPU hosts the same model runs only with
  `--with-music` on a CPU host: measured 74–77 s to load, ~90 s for a 10 s song and 15 GB of RAM, so a
  30 s song is 4–5 minutes. The XL 4B tier does not fit a 16 GB card (CUDA OOM at a 15.8 GB
  peak) and needs 24 GB. The web container now carries `ulimits: nofile: 65536`: its worker
  exhausted the image's soft limit of 1024 after about 14 hours, after which every health check
  failed with `Errno 24`. A song arrives as **mp3** by default (~4 MB for three minutes;
  `wav` stays one setting away), the message shows the lyrics under the player without the
  `[verse]`/`[chorus]` markers, and every `MUSIC_*` key is editable in Admin → Settings →
  Music generation. Details → [MUSIC.md](docs/MUSIC.md).

- **A document request says what it is doing.** The chat status stopped at "Thinking…" while the
  model composed a `write_document` call: in the measured case an SVG cost 25 s of argument
  generation, and the tool itself then ran for 0.6 s, so a stage announced at execution time would
  have covered nothing. The stream now reports the tool as soon as its **name** arrives in the
  first delta — "Writing the document…" — and switches to "Creating an SVG document…" once the format
  is known; `edit_document` and `restore_document_version` announce themselves the same way.
  Tests: `tests/test_tool_stages.py`.

- **Skill selection is measured, and it depends on the model.** The evaluation harness now scores
  skills — `EvalCase.expected_skills`, `skill_exact`, `false_skills` and `missed_skills` — and the
  seed set grew to 47 cases with five positive cases and five traps. Measured with
  `flask kernel-eval --mode kernel`: in universal mode (Qwen3.6-35B-A3B Q2) the kernel never fills
  the `skills` field — 0.894 exact, 0 false, 5 missed — and four prompt variants (the discouraging
  "often the empty array" line removed, the section moved above the tool catalogue, an imperative
  with examples added) changed nothing, while the container log contains no skill activation at
  all. In the pair, with Qwen3VL-8B as the kernel, three of the five fire — every Russian positive,
  both English ones missed — at 0.957 exact and 0 false; the same run scores intent 0.957 and tool
  selection 0.400, against 1.000 and 1.000 on the universal model, so the mode choice trades routing
  precision for skill activation. The kernel now applies the same availability filter as the chat
  prompt: a skill whose tools are absent is neither listed nor nameable, which previously let it
  route into a loop carrying instructions for tools that were not offered.

- **The assistant can draw SVG.** `write_document` gained an `svg` format: a diagram,
  chart or icon is stored as a document of the user, previewed as an image and never
  indexed — a drawing's markup is not a text corpus. The writer validates the document
  before storing it (scripts, `on*` handlers, external `href`/`url()`, `foreignObject`,
  a doctype and SMIL animation are refused; only local `#id` references pass), the
  preview carries a sandbox CSP, and the card has no index switch. An SVG is edited
  rather than appended. The bundled `svg-graphics` skill teaches layouts, charts, icons
  and CSS-only animation. Tests: `tests/test_svg_safety.py`,
  `tests/test_write_document_svg.py`.

- **Two built-in skills: network diagnostics and documents.** `net-diagnostics` carries the
  order of checks (DNS first, then ping, trace, ports, HTTP, whois, and speed only when asked),
  what counts as proof and what does not, the one-host-per-call rule, and the refusal path.
  `documents` carries when an answer should become a file, which format fits, that a generated
  document can be edited and rolled back while an upload is only ever rebuilt under a new name,
  and that indexing a generated file is a manual switch. A skill is now offered only while its
  tools exist: `catalog(available=…)` drops a skill whose every `allowed-tools` name is missing
  from the live catalogue, so `net-diagnostics` disappears when the sidecar is off; a skill
  with no tools is never hidden. Per-user permission deliberately does not hide it — the tools
  stay advertised and `execute_tool` refuses with a sentence, as for the camera. Tests:
  `tests/test_skills_availability.py`.

- **The assistant can change what it wrote.** `edit_document` replaces the body of a generated
  document and `restore_document_version` brings an earlier state back. An upload is refused
  rather than edited: its bytes may be shared with everyone the document is shared with, so a
  request to fix one is answered by writing a new document built from it, under a different
  name. The format is fixed by the existing document — an edit cannot turn `.md` into `.docx` —
  and a container is re-rendered from the body stored in `document_versions`, which is also the
  only way a PDF can come back: a PDF is a drawing, not text, so it is never patched byte by
  byte. History is append-only (a restore is itself a new version, so undoing one is another
  restore), the last 10 states are kept and are not charged to the quota, and an edit marks an
  indexed document `stale` so search cannot serve the old body. Tests:
  `tests/test_documents_edit.py`.

- **An action is queued by what it actually costs.** The lead was a constant, so a check that
  takes four minutes was queued a minute ahead and delivered late by design, while a two-second
  probe held the queue early for no reason. `action_lead_minutes()` now takes the **median of the
  item's last five completed runs plus 30 s**, bounded by `SCHEDULER_LEAD_MAX_MIN` (10) and, for
  a frequent action, by half its interval; `SCHEDULER_ACTION_LEAD_MIN` stays the floor and the
  answer until there is history. The tick fetches with the ceiling as its window and judges each
  item by its own lead, so a long-running item is not missed. Three settings in Admin → Settings
  → Scheduler: `SCHEDULER_ADAPTIVE_LEAD`, `SCHEDULER_LEAD_MARGIN_S`, `SCHEDULER_LEAD_MAX_MIN`.
  The margin is a starting point, not a measurement on the reference card. Tests:
  `tests/test_scheduler_lead.py`.

- **A weekly schedule can name several days.** "Every Tuesday and Thursday at 19:45" used to
  become a single Thursday item: a weekly row held one `weekday`, and the server took the
  weekday of the moment the model handed over — today's, since only a time was named. The
  answer then told the person the system could not choose weekdays at all, which was wrong in
  both directions. `scheduler_items` now stores `weekdays SMALLINT[]` (Python numbering; the
  tools take ISO 1–7), `next_after()` fires on the soonest day of the set, and one item covers
  the whole agreement, so editing or deleting it cannot leave a second copy behind. Two
  weekdays with any other repeat, or a set that cannot be read, are refused with `⚠️` instead
  of being silently ignored. The old `weekday` column is folded into the array and dropped on
  the first start after the upgrade. Tests: `tests/test_scheduler_recurrence.py`,
  `tests/test_scheduler_tools.py`.

### Fixed

- **The test suite no longer leaks a Tasks executor thread per app.** `create_app()` starts the
  executor, and the fixture stopped the module singleton at teardown — which is not that app's
  instance once a test resets it or a later app replaces it. The orphaned thread kept polling the
  shared test database for the rest of the file and froze or interrupted tasks of later tests:
  measured, a full run of `tests/test_tasks_executor.py` failed 2, then 5, then 4 of 190 tests
  with different names, while every one of them passed alone. The fixture now holds the instance
  it started and stops that one; two consecutive full runs are green (190 passed each).
  Tests: `tests/conftest.py`, `tests/test_tasks_executor.py`.

### Migration

- **`scheduler_items.weekday` is dropped on the first start after the upgrade.** The column held
  one weekday for a weekly item and `weekdays SMALLINT[]` replaces it. `init_db()` adds the array,
  copies the old value into it for every weekly row that has none, and only then drops the column,
  so no stored schedule is lost — but the drop is permanent and runs on every installation the
  moment the new version boots. Take the usual backup first, and count what is affected on a copy
  of the real schema:

  ```
  SELECT count(*) FROM scheduler_items WHERE repeat = 'weekly' AND weekday IS NOT NULL;
  ```

  Checked on the installation this release was prepared on: the one weekly item still fires on its
  day (`weekdays = {3}`), and the drop has run on every start since without error.

  The change exists because two columns held the same agreement and an edit could leave the second
  copy behind.

## [v13.5] — 2026-11-19

### Changed

- **A language you do not use is no longer a blocker.** Personalization used to demand both site names at once and reset the pair when either was emptied; now each language stands alone — save the Russian name and leave English blank (or the reverse), and only an empty pair falls back to the built-in brand. Forcing a translation in either direction was wrong: a Russian admin should not be required to write English, and an English one should not be required to write Russian.

### Added

- **A scheduled action is a run, not a task.** An action used to become a task on the Tasks engine, so every firing occupied the single task slot, sat in the Tasks tab beside the work a person started by hand, and competed with that work for the same queue position. A firing now creates a **run** in its own table (`scheduler_runs`) and executes as a short service loop — three model rounds at most, the chat tool catalogue minus the skill loader and scheduling itself, a deadline checked before each round. A run cannot appear in the Tasks tab by construction rather than by a filter, it is queued one minute ahead instead of ten, and chat outranks it without cancelling it. Overlap, the lateness window, deletion and restart recovery all read runs, so a crash can no longer leave an item silenced by a row nobody advances.

- **An action can start a real task.** A run carries `start_task(goal, title)`: when the goal asks for work larger than a few rounds — "check every room and write the events to a file" — the model calls it, and an ordinary task appears in the Tasks tab titled **🛠️ Scheduler: <name>**, with its result and its history like any task. The run's message is the tool's confirmation, verbatim, and one run launches at most one task. The model decides this from the goal; no phrase is matched in code.

- **Two knobs in Admin → Settings → Scheduler:** `SCHEDULER_RUN_ROUNDS` (model rounds one run may spend, default 3) and `SCHEDULER_RUN_TIMEOUT_S` (seconds one run may take, checked before each round, default 180).

- **A background task can do what a chat turn can.** Two capabilities close the gap: `chat_tool` runs any tool the chat catalogue offers, through the same gate the chat uses — so the per-user permission, the rate limit and the audit still apply — and `document` writes a file, including **appending** a line to one the assistant wrote, which is what a growing log needs. The planner can also name a skill, and its instructions reach every step. Tests: `tests/test_tasks_chat_tool.py`, `tests/test_write_document_append.py`, `tests/test_tasks_skills.py`.

- **The assistant can hand you a file.** `write_document` writes a report, a summary, a letter or a table as an ordinary document of the person who asked — it appears in the Documents panel, can be opened, shared and deleted, and is **not** indexed on arrival: the index switch on its card is what puts it into search and the knowledge graph, so a file written on nearly every answer cannot fill them with the assistant's own output. Seven formats — text (`.md` default, `.csv`, `.json`, `.txt`) and containers rendered in the image (`.docx`, `.xlsx`, `.pdf` with an embedded DejaVu font, so Russian is real text) — 256 KB of text or 5 MB of container per call, a spreadsheet cell that starts with `=` stored as text so it cannot execute, the name sanitised by the server and never overwriting an existing file, the quota checked before a byte is written. For a table the model passes rows rather than a hand-built string, so a comma inside a value cannot corrupt the file. Every document now records where it came from (`upload`, `generated`, `crawl`, `chat`), and the panel badges everything that was not an upload. → [DOCUMENTS.md](docs/DOCUMENTS.md)

- **Skills are installed from the panel, and an install never touches git.** A skill used to mean editing a tracked folder, so anything an administrator added landed in the next `git status` and the next release. There are now two zones: `skills/` ships with the project and is read-only in the panel, `data/skills/` is git-ignored and written by **Admin → Skills** — upload a `.md`, create or edit one as text, switch it off, delete it. A name a bundled skill owns is refused; one a release later ships is handled by letting the bundled copy win and listing the installed one as shadowed with a Rename action, so nothing an administrator wrote disappears. → [SKILLS.md](docs/SKILLS.md)

- **`allowed-tools` is checked when a skill is saved.** The field was parsed and read by nobody. Each name is now sorted into four classes: in the catalogue (plain), a real tool whose service is not running (warning — the crawler may come back), one keystroke away from a real name (`web-serach` → `web_search`, **blocks the save** with the suggestion), or a name from another harness (`Read`, `Bash(git:*)`, warning and saved verbatim). The last class is why the upload button accepts skills written for Claude Code instead of refusing exactly those files. The field remains a contract, not a sandbox: the tool list is not narrowed at runtime.

- **A disabled skill cannot be activated, even by a stale answer.** Enabled state lives in `skill_settings` in PostgreSQL rather than in the frontmatter, so an editor cannot change behaviour behind the panel's back, and the catalogue, the `activate_skill` enum and the request kernel's known-name set all read the same filtered list.

- **Network diagnostics from chat, behind a permission you grant per user.** Seven tools answer what a terminal used to answer: `net_dns`, `net_whois`, `net_ping`, `net_trace`, `net_ports`, `net_http`, `net_speed`. They live in their own container (`services/netdiag`, profile `with-net-tools`) that validates every field and runs one program per request — no command line, no shell — with `cap_drop: ALL` plus the single capability ping and mtr need. It joins its own Docker network shared with the web service only, so a permitted user cannot reach PostgreSQL or Redis through Docker's networking. Without the permission the answer is a localized «network tools are not available to you» — a sentence, not silence. A `/24` is host discovery only, port scans are the 100 most common ports on one host, and loopback and link-local are refused whatever the permission says. Ten calls a minute, sixty an hour, and a 24-hour audit line per call read by `flask net-audit` and the Monitoring tab. → [NET_TOOLS.md](docs/NET_TOOLS.md)

- **The assistant can be asked to do something later.** Two kinds, because they are not the same thing: a **reminder** is a sentence prepared when it was created (no model, no queue — a hundred can fire in one second), an **action** is a short service run with your tools that never appears in the Tasks tab, may run late and says so, and launches an ordinary task when the work is larger than a few rounds. Ask in chat — "remind me tomorrow at nine about the report", "every Friday at 16:00 check the logs" — and the assistant answers with the concrete stored moment, the one chance to notice a misunderstanding before it fires. Recurrence is a closed set computed on the installation's wall clock, so nine stays nine across a daylight-saving change, and the tick advances from the scheduled moment rather than from the clock. Deliveries land in two system chats (recreated if deleted); a reminder also pops up on screen, and a queued popup waits instead of replacing the one being read. Missed firings follow a per-kind policy (all / last / none) with a cap, an action refuses to overlap itself while its previous run is queued or running, and a result that finished early waits for its time. The list lives in the profile popup, where deleting an item also cancels what it started. → [SCHEDULER.md](docs/SCHEDULER.md)

### Migration

- **Three `tasks` columns are dropped:** `scheduler_item_id`, `scheduler_deliver_at`, `scheduler_delivered_at`. `init_db()` removes them on the first start after the upgrade. Tasks created by the v13.5 action path remain ordinary tasks in the Tasks tab; their answers had already been delivered, so nothing is lost. Checked on an installation that ran the v13.5 path: 42 such tasks existed, all with `scheduler_delivered_at` set. A downgrade to v13.5 re-adds the columns empty — those actions would then be unscheduled, not duplicated.

### Fixed

- **A network check is no longer routed away from its tools.** «Measure the speed to `<host>`» was classified as a web search with the request kernel on and as `[-REASONING-]` with it off — both paths then offered no `net_*` tool at all, and the model answered, truthfully, that it had no access to network tools; the same request spelled «iperf3 `<host>`» worked, which is what made the gap look like a model failure. A network question *and a request to measure one* now route to ordinary chat: the kernel rule gained the measurement forms, and the marker router gained category 12, `[-NET-]`, because adding prose to categories 6 and 8 was measured and did not move the decision. Measured after the change: five phrasings in both languages route to `none` with the right tool on the kernel path and to no marker on the marker path, while a weather question still goes to search. `net_speed` also stops reporting a failed connection as a successful measurement — a non-zero iperf3 exit now carries `⚠️ `, and the connection attempt is bounded at five seconds instead of waiting out the client timeout. → [NET_TOOLS.md](docs/NET_TOOLS.md)

## [v13.4] — 2026-11-16

### Added

- **The request kernel can answer under a grammar instead of JSON mode.** `KERNEL_STRICT_SCHEMA=1` (or the panel switch) sends the kernel's own schema as `response_format`, so an intent outside the eleven-value list physically cannot be emitted; the older build refused such a request with HTTP 400. Measured on the 37-case seed set, JSON mode and the schema both score 1.000 intent accuracy with zero fallbacks, so the switch ships **off**: it buys the guarantee, not a number, and on a server that rejects the schema the kernel call fails into the marker router. → [CONFIGURATION.md](docs/CONFIGURATION.md)

- **`flask doctor` reports the whole stack in one command.** PostgreSQL (are the schema tables there), Redis, llama-swap and which roles it serves, the configured model files and their vision projector, the VRAM budget against the card, the document folders and the optional services — each with a hint when it fails. It is read-only, exits non-zero when something is broken, and `--json` gives the same report machine-readable. It honours single-model mode (the pair's rows are inactive there) and resolves a model name the way the llama-swap generator does, so a model kept in its own directory is not reported missing a projector. First live run found two defects in the check itself — a wrong import and a projector test that bypassed the resolver — both fixed before shipping.

- **The graph view can hide relation types, and a path can be cleared.** The **Relations** menu lists every predicate in the scene with its count; unchecking one removes those links from the drawn view without another request (the server answer is kept whole), and the choice is remembered per browser in `localStorage`. A highlighted path — right-click one node, click the second — now has a **Clear path** button that restores the normal colours instead of leaving the scene dimmed until a redraw. Both states are reset when a filter changes, so a stale highlight never sits under a new view. Nothing on the server changed: `/api/graph` and `/api/graph/path` answer as before.

- **Entities mentioned in one chunk are now linked.** The graph was sparse by construction — measured on a live corpus: 0.62 edges per node, 43 % of nodes isolated — because each entity is usually named once and the model states few relations between them. Two entities extracted from the same chunk now get an edge `co-occurs` with the minimum weight, so it never outranks a stated relation, and `ON CONFLICT DO NOTHING` keeps a rebuild idempotent. The pairing is capped at four entities per chunk (six pairs): a chunk that names forty things would otherwise become a 780-edge clique. No model call is added.

- **Two of the caller's own graph nodes can be merged from the view.** `POST /api/graph/merge` keeps the second node and folds the first into it through the existing `merge_kg_nodes` — occurrences and edges move, duplicate occurrences in the same chunk are deduplicated — and the panel's **Merge into another node…** button turns the next node click into the target, with a confirmation naming both. Only the caller's own nodes are eligible (a share recipient reads a graph, it does not rewrite it), and a node somebody else shared offers no button. This is the honest alternative to automatic name matching: measured on the same corpus, embedding similarity ≥ 0.90 proposed 56 pairs, and the strongest ones were *different* things — two date nodes one month apart, `vz-10095` against `vz-10096`, `.com` against `.ru`.

- **The existing graph gained the co-occurrence edges without re-extraction.** `flask graph-cooccurrence [--user <login>] [--dry-run]` pairs the entities each stored chunk already mentions — the `kg_occurrences` table knows them, so no model call is made. Measured on the live corpus (1 436 nodes, 990 edges): 761 chunks produced 2 525 new edges, and the share of isolated nodes fell from **615 (43 %) to 263 (18 %)** — term 40 → 18 %, place 45 → 24 %, organization 37 → 10 %, project 40 → 7 %, document 67 → 31 %. Of the new links 1 548 connect different kinds of entity and 977 the same kind. They carry the minimum weight and the `co-occurs` predicate, so retrieval can tell them apart from what a model actually stated, and the view's Relations filter hides them in one click.

- **The Relations menu reads as labels, and co-occurrence starts hidden.** `co-occurs`, `works for` and the rest of the extractor's closed predicate list — Russian, because that is the language the prompt asks in — are shown under translated names — the untranslated predicate stays for anything the model invented. Co-occurrence is a structural link, not a claimed relation, so it is unchecked by default: the first view shows what a model actually stated. The default is versioned in `localStorage`, so it is applied once and a reader who switches the type back on keeps it on; an explicit empty list is respected as-is.

### Changed

- **A Vulkan card is planned as a GPU, and image generation has a Vulkan build.** The planner read `cuda_detected`, so an AMD or Intel host got `n_gpu_layers=0` — the model on the CPU with the card idle; it now reads `GpuInfo.accelerator` (`cuda | vulkan | none`), and a card that reported no VRAM gets its own message instead of being called a small card. `sd_wrapper` resolves the backend, confirms a Vulkan device with `sd-cli --list-devices` instead of assuming one, and keeps `--rng cuda`, `--diffusion-fa` and the offload levels off a Vulkan device; the AMD and Intel compose files run `flai-sd_cpp:vulkan`, and `modules/sd_cpp.py` accepts the Vulkan accelerator. **Not verified on real AMD or Intel hardware** — the project has NVIDIA and CPU only, so `docs/UPGRADES.md` records exactly what is missing. → [UPGRADES.md](docs/UPGRADES.md)

- **The graph does not earn its context, and that is now measured rather than assumed.** Swinging `GRAPH_SHARE` down from 0.15 to 0.02 on the same 30 questions moves one question of thirty: the hit rate holds at 0.933 only from a share of 0.10, and at 0.05 and 0.02 it falls back to the baseline 0.900 while the context stays 42–84 % larger. The judged answers at 0.10 are not better either — mean 0.417 against 0.433 with the stage off, the same 33 % fully right, two questions better and two worse. `GRAPH_RAG_ENABLED` stays false, and the roadmap question that asked whether a smaller share would pay off is answered by the measurement.

- **The queue honours a request's class, and no class waits forever.** Every lane was a plain Redis list, so `user_class` — 0/1/2 from the user profile, 3/4/5 for the background task derived from it — lived only in the payload: a class-0 request waited behind every class-2 request that arrived first. The lanes are sorted sets scored by `class * 10^12 + sequence` (`app/priority.py`), so a class-0 request sorts ahead of a waiting class-2 one while a single-class workload keeps exact arrival order. Strict ordering would starve the bottom, so a worker counts the pops that skipped the lowest waiting class and at `QUANTUM` (8) takes that class next. Three properties are pinned in `tests/test_queue_priority.py`: none of twenty class-2 requests is served before a class-0 request queued behind them, a class-2 request reaches a slot within eight pops even when a class-0 request arrives before every pop, and a hundred same-class requests keep arrival order. `_migrate_ready_queues()` moves anything left in the old lists at startup, so an upgrade does not lose waiting requests.

- **llama.cpp 1.0.0, through llama-swap v273.** The model server moves from llama-swap v267 (llama.cpp b11889) to **v273 (b12407)** — the build that image bundles, the closest published one to the `v1.0.0` tag, which is b12359 and has no image of its own. Every switch the generator emits survives the release's API prune, the projector passes the stricter Qwen-VL spatial-merge check, and the gate is green: a multimodal answer, `reasoning_content` together with its answer, a tool call, `flask doctor`, and the Vulkan image rebuilt from the new pin. Measured on a ~4 700-token prompt: prompt processing **2 300 → 2 747 t/s (+19 %)**, generation unchanged at 114–116 t/s across three runs each. The build also accepts a full `json_schema` response format, which b11889 answered with HTTP 400 — recorded, not yet used, because constrained decoding needs its own measurement; the MoE expert cache and FP8 KV arrive available and off. Pins move together in both compose files, `deploy.sh`, `deploy-ru.sh` and the Vulkan Dockerfile; `docs/UPGRADES.md` carries the gate.

- **A search no longer counts the corpus to score it.** BM25 needs three corpus-wide numbers per query — chunk count, average lemma count and per-term document frequency — and the lexical half obtained them by scanning every chunk of the user on every search. They now live in `rag_stats` and `rag_term_df`, rebuilt in the same transaction that stores or removes a document's chunks, so the query is two primary-key reads. Measured with `python -m bench.lexical stats`: the live count takes 16.5 ms at 1 000 chunks and 97.1 ms at 10 000, while `_lexical_search` end to end stays at 14.9 ms on both. A user whose installation has not been backfilled keeps working — the first query counts live as before and rebuilds the row — and `flask rag-stats-rebuild [--user <login>]` recomputes it on demand. This changes where the numbers are stored, never how a chunk is scored: `tests/test_rag_lexical_stats.py` asserts that the cached and the live path return the same rows with the same scores.

- **A document's chunks reach PostgreSQL in one statement.** psycopg2's `executemany` still sends one statement per row, so the mirror now uses `execute_values`: one `INSERT` per 500-row page. Measured for 300 chunks: lemmatization alone 32.7 ms, one `INSERT` per chunk 86.9 ms, `store_rag_chunks` as shipped 72.0 ms (0.24 ms per chunk) — the shipped number includes deleting the previous mirror and rebuilding the statistics, which is why the gap is smaller than the insert alone. Callers that store or delete many documents in a row (`flask rag-reindex`, `flask rag-backfill-chunks`, deleting a user's account) defer the statistic rebuild to one pass at the end instead of paying a full corpus pass per document.

- **The task queue poll is indexed.** The executor asks for the next queued task once a second with a predicate no index covered (`status`, then `task_class`, `created_at`); `pg_stat_user_tables` showed 2.26 M sequential scans on `tasks`. The new index matches the predicate's column order. It is not a covering index and the planner still scans a two-row table, so this is a guard for a grown queue rather than a measured speedup.

- **A document deduplicated by content no longer runs the analyzer again.** When the vectors of an identical document are copied, the chunks are the same text and their lemmas already sit in the source's mirror; `store_rag_chunks(lemma_source=…)` reuses them by chunk index instead of lemmatizing again — measured 33 ms per 300 chunks, and it is the whole lemmatization cost of a re-upload of the same file.

- **The unused full-text column left `rag_chunks`.** `tsv` was a generated `to_tsvector('russian', text)` with a GIN index, used by `ts_rank_cd`; BM25 over lemmas replaced that search and nothing has read the column since, while every chunk write paid an `to_tsvector` and an index update. The migration drops the index and the column (`DROP ... IF EXISTS`, so it is idempotent per start) — the table went from 9 800 kB to what the columns and two remaining indexes take, and a chunk insert no longer computes full-text data for nobody.

- **The path between two nodes is reachable without a right click.** The path was built by right-clicking the first node and clicking the second, and a touch screen has no context menu — so on a phone the whole feature was unreachable and its Clear button could never appear. A **Path** button now turns the next two node taps into “from” and “to” (pressed state visible, the second tap on the same node cancels), while the right-click shortcut stays for the desktop.

- **A structural link never reads as a stated relation.** `co-occurs` is drawn dashed in its own amber (a different shade in the light and dark theme), sits in a separate **Structural, no quote** group in the Relations menu with a matching dot, and colours its name in the node card. `/api/graph/path` now excludes structural links by default: a path means "these two things are described in relation to each other", not "their names share paragraphs" — the exclusion is a parameter, so nothing is lost from the data. Tests: `tests/test_graph_api.py::test_a_path_is_made_of_stated_relations_not_shared_chunks`, `tests/test_graph_ui.py`.

### Fixed

- **A correct fact was discarded when the model omitted `confidence`.** The extractor's rules never asked for the field; the example showed it, so the model copied it only sometimes, and the parser defaulted a missing value to zero and dropped the fact. Measured on the live model with six statements that each name a durable fact, four came back as valid JSON and stored nothing — "I live in Tbilisi", "I have a cat", "I speak Russian", "I don't eat mushrooms". The rules now ask for the field in both languages, and a fact without it is accepted at full confidence, because an omitted field is not a hedge. Re-measured on the same six: five store (the sixth, the mushroom sentence, the model itself answers as a note rather than a preference). `tests/test_memory_triples.py` pins both the accepted and the explicitly-low case.

- **A research skill could take a site crawl away from the crawler.** The kernel named the `web-research` skill for "go through all of docs.example.com", and a skill routes a request to the chat loop — where the crawler does not exist, so the request read one page instead of indexing the site. A skill now replaces only the intents that end in a chat answer (`none`, `search`, `reasoning`, `reasoning_web`); a pipeline intent keeps its pipeline and the route reports no skill rather than one the body of which is never loaded. Measured with `flask kernel-eval`: intent accuracy **0.946 → 1.000** on the 37-case seed set, tools unchanged at 1.000.

- **A document whose Qdrant collection is gone kept its lexical mirror.** `RagModule.delete_document()` treats "collection not found" as success, but returned before `_delete_chunks()`, so the chunks stayed in `rag_chunks` and — since this release — kept counting in the BM25 statistics: a document that no longer exists could still be retrieved. The mirror is cleared on that path too.

- **A live answer still showed the vision icon in single-model mode.** The label fix reached the stored row but not the response dict: `_build_success_response()` copied `extra["model_type"]` unchanged, and the chat header is painted from that dict the moment the stream ends — so the answer appeared as `multimodal` (🖼️) until the page was reloaded, when the stored `universal` label took over. The dict is normalised now, on the same rule as the row, and the task view's chat-style header (`/api/tasks`) follows it. Answers stored before the fix keep whatever type they were saved with.

- **"What can you do" was answered with internal tool names.** The chat prompt names the time tools to make the model call them, and the model copied those identifiers into its user-facing summary: the answer listed "time and dates (get_current_time, time_calc)" instead of describing the ability. The prompt now says that an answer must not contain tool names, paths or other internal identifiers.

- **A universal model's answers were labelled with the vision icon only.** The chat header picks the emoji from `model_type`, and every answer from the single universal model was stored as `multimodal` — a picture, while the model also reasons. Answers now carry the type `universal` with a combined icon (brain + picture); media types (`image_gen`, `image_edit`, `video`) keep their own, and the admin card shows the same type instead of the file classifier's "multimodal".

- **A shared graph answered with relations from documents the caller cannot open.** `/api/graph/path` walked the caller's scopes but passed `None` as the scope into `shortest_path_edges`, which means "the owner's whole graph": a recipient of one shared document could right-click two nodes and receive the shortest path across every unshared document of that owner — predicates, verbatim evidence quotes and the names of both endpoints. The scope is forwarded now. The regression test builds a direct relation in an unshared document and a two-hop path in the shared one and asserts that only the shared path is returned.

- **A camera question could be answered with an image-chat marker.** The single-room snapshot path fed the user's message to the image-chat classifier prompt, whose contract is to choose between describing and *editing* and to answer `[-IMAGE-EDIT-] <request>` in the second case. "How are things in the office" was classified as an edit, and the marker itself was saved as the answer and returned over the API. The camera now has its own prompt (`prompts/{ru,en}/camera_question.template`, `mode="camera"`) that answers from the snapshot and offers no marker, used by the single-room path, the per-room fan-out, the streaming fan-out and the `camera_snapshot` tool; a marker from the model is retried once as a plain description and otherwise reported as an error instead of being saved, and the streamed answer drops it before it is stored. Tests: `tests/test_camera_prompt.py`, `tests/test_camera_answer.py`.

- **A model load was announced in every mode, whether or not it happened.** The "loading the reasoning model" stage fired before each reasoning call, but the decision belongs to llama-swap: in single-model mode the universal entry is resident (ttl 0), and on CPU both models can stay resident too. The stage is now emitted only when `/running` reports the role missing or `starting`, and single-model mode says "Loading the model..." instead of naming a reasoning role that does not exist separately. The same rule covers the task planner and replanner, the deep-analysis path and image chat after a video or SD run evicted the vision model. Tests: `tests/test_model_status.py`.

- **The Models tab spent ten seconds before showing the mode.** The universal-model list classified every candidate by reading its chat template through `GGUFReader`, which walks the whole tensor-info table — measured 7–11 s per 11–24 GB file, so the tab waited ~10.8 s for the first answer and the mode looked "not selected" while it loaded. The template is now read straight from the GGUF key/value header (skipping values by their declared size) and the candidate list is cached for 30 s; the endpoint answers in 0.11 s and 0.01 s for the cached call.

- **"Loading the reasoning model" appeared while the model was already loaded.** In single-model mode the universal entry is resident (ttl 0), but the stage fired unconditionally before every reasoning call. It is now emitted only when llama-swap reports the reasoning model as loaded and `ready` — a model that is still loading keeps the honest message.

- **A model that fits the card was still split between GPU and CPU.** The placement divided the VRAM budget by `file_size * 1.2` and then added the KV cache, the compute buffers and the vision projector to that same number — a footprint counted twice. Measured with the universal model on a 16 GB card: the real footprint is 12 611 MB of 16 311, yet the estimator moved 2 of 40 layers and 12 of 256 experts to the CPU, and the answer rate fell from 105–119 to **51.8 t/s**. The budget now counts what actually occupies the card (weights scaled by the layer share, KV at the configured window, buffers, projector) in the placement, the 16 GB guard and the degradation loop alike; the same model now loads with every layer on the card and answers at **116 t/s**. Tests: `tests/test_model_placement.py`, `tests/test_resource_manager.py`, `tests/test_llama_swap_config.py`.

## [v13.3] — 2026-11-13

### Added

- **One universal model instead of the multimodal + reasoning pair, switchable in the admin panel.** Admin → Models → Universal model is the first card of the tab: pick a model and the installation runs it for chat, vision, routing and reasoning; pick "Two models (multimodal + reasoning)" and the historical pair comes back. The mode is a `model_configs` row (`module='universal'`), so switching needs no deployment flag, no second compose file and no restart — the model list reloads in seconds. llama-swap receives one entry (`universal`, `ttl 0`, `--mmproj`) instead of two, and the multimodal/reasoning roles both resolve to it. Only models with a vision projector are offered, because in llama.cpp multimodality *is* the projector file; the projector is matched by the model's own name or as the only one inside the model's subdirectory. Thinking is disabled outside the reasoning role: measured on Qwen3.6-35B, a trivial question spent 294 tokens thinking first, and the request kernel's JSON reply never appeared at all (37 of 37 cases fell back to `none`, 0.216 accuracy against 1.000 with thinking off). A fresh install seeds the mode its hardware can hold — 24 GB+ Qwen3.6-35B Q4, 16 GB Q2, 12 GB gemma-4-26B-A4B Q2, CPU 16+ GB RAM 35B Q2, otherwise the pair — and `deploy.sh` downloads exactly that model plus its projector (`--two-models` keeps the pair). Measured on a 16 GB card: one Qwen3.6-35B with its projector takes 13 459 MiB at a 24k window and generates at 105–119 t/s, gemma-4-26B at 108–120 t/s, the pair cannot be resident together (8 642 + 13 048 MB against 16 311) and pays a 14 s reload per reasoning answer, which the single model removes. On 8 GB the unified model drops to 31 t/s against 72.6 for the small model, so the pair stays; on CPU the single 35B is faster than both members of the pair (17.6 against 15.4 t/s) and uses less RAM (11.3 against 12.9 GB). A model counts as universal only when it both reasons and carries a vision projector: the projector decides multimodality, and the thinking phase in its chat template separates a reasoning model from a chat model — Qwen3-VL-8B has the projector and no thinking phase, so a host where it was the only projector-equipped model showed an empty, honest list instead of offering it. The switch is a two-option control ("One universal model" / "Two models: multimodal and reasoning") plus an «Universal» card with the same fields as the reasoning card, listing only models that carry a projector. **Model Hub downloads the projector with the model** and stores it as `mmproj-<model>-F16.gguf`: a repository without that file would install a text-only model that looks multimodal, and a bare `mmproj-F16.gguf` in a shared models directory cannot be attributed to one model. → [MODELS.md](docs/MODELS.md)

- **Typed personal facts with validity intervals.** Long-term memory stores `(subject, predicate, value)` in the PostgreSQL `memory_facts` table together with a `[valid_from, valid_until]` interval, instead of free text alone. Storing a newer value for the same `(subject, predicate)` closes the old row with `valid_until` set to the new fact's start, and returning to an earlier value reopens it, so nothing is deleted. The predicate list is closed (13 predicates): measured on a synthetic profile, four consolidation runs over the same six free-text facts produced four different splits, one of them inverting a preference, and an open vocabulary would let a typo become a predicate that can never supersede anything. Whatever the schema cannot express is kept as a note, so the typed path does not narrow what memory hears. → [MEMORY.md](docs/MEMORY.md)

- **The profile separates what holds from what no longer does.** Consolidation returns two parts: `CURRENT` is the always-injected block, `CLOSED` is stored under `kind=profile_history` and is never injected; a fact named in `CLOSED` is quoted verbatim and its source row is retired. Before this, "lives in Moscow" and "lives in Tbilisi" reached the context at the same time.

- **A question that names a past year is answered from the interval a fact held.** "Where did I live in 2024" pulls the facts valid in that year, labelled with the year, instead of what happens to be true today.

- **`flask memory-extract-backfill` and `flask memory-triples-backfill`.** The first reports what extraction would produce from stored messages (dry run or write), the second converts existing free-text facts into triples and retires the source row. Both exist because the store fills from live messages only, and an empty store could not be told apart from a dead extractor.

### Fixed

- **The document panel states why an upload was refused.** The route answers `{error: …}` — quota, size cap, unsupported format, an unreadable or password-protected document, the folder limit — and the panel kept only the file name, so every refusal read as the same sentence with no cause.

- **A failed write to long-term memory was reported as saved.** `remember()` checked only the HTTP status, while the wrapper answers `200` with `{"success": false}` when the daemon refuses. The daemon had been down since 9 November: the store silently stopped growing while every call looked successful.

- **Fact metadata survived neither a daemon id change nor a rebuild.** The side store was keyed by fact id alone, and 113 of 226 ids did not match the fact table, so `kind`, `source` and `confidence` became unreadable and every fact looked unclassified. The store now carries a hash of the normalized text, recall falls back to it and repairs the link in place.

- **The published demo could not draw the 3D graph, and a failed 3D attempt explained itself only once.** The demo inliner replaced CSS, JS and image references, but the graph loads its renderer lazily from a JS constant: the page asked `file:///static/vendor/…`, never loaded it, and every published page fell back to the 2D renderer. The bundle is now inlined and the guard rejects a surviving vendor reference. In the running app the reason a 3D attempt failed lived only in a status line the next message overwrote — it now stays on the button, so "it opened in 2D again" can be answered.

- **A question about a named person went to a web search instead of the user's documents.** The marker router has always held the rule that a first-and-last-name question belongs to document search, and the request kernel's prompt omitted it — so with the kernel enabled (the default) "how old is <name>?" reached strangers' pages while the answer sat in the user's files, and the same question with "in my documents" routed correctly. The rule is in the kernel prompt now; two seed cases pin it, and weather and rate questions still go to search. The seed set scores 0.946 rather than 1.000 because its two `crawl` cases are claimed by the shipped `web-research` skill, which routes them to the chat loop on purpose — measured on both the b11889 and the b12407 model server, so it is the dataset and the skill, not the model.
- **A bare `./deploy.sh` on an existing installation switched features off.** With a `.env` already present and no profiles named, the script commented out `SEARXNG_URL`, `CRAWL_ENABLED`, `SLM_URL` and the TTS URL: a plain update silently disabled web search, long-term memory and voice, and built only the core stack. An existing `.env` is now additive — the run enables what it was asked for and keeps the rest, saying so — and `--strict-stack` is how turning services off is requested. The README and the deployment skill now state that an update is the install command repeated, because only that rebuilds the services whose code lives in an image.
- **A retired fact recorded no reason.** `/delete` and `/forget` archive the row rather than dropping it, but `archive_reason` stayed empty for all 226 facts, so a duplicate, a decayed entry and a superseded fact were indistinguishable. The merge pipeline now passes `duplicate` / `decayed` / `model_response`, and consolidation passes `superseded`.

## [v13.2] — 2026-11-12

### Added

- **A knowledge graph of the documents, used by retrieval and visible as a 3D cloud.** Entities and the typed relations between them are extracted from every indexed chunk by a background task that runs only while the instance is idle, one chunk per task, and stops mid-generation the moment a chat request arrives. The graph lives in PostgreSQL — nodes, occurrences, edges, document centroids, build state — and is traversed with NetworkX; Neo4j was rejected because Community Edition is GPLv3, and a graph of 1 000 chunks needs no graph database. At query time the graph seeds from the question's lemmas (weighted by how rare each lemma is) and from the entities mentioned in the chunks the dense half already retrieved, walks two hops inside the caller's scopes, and appends the source chunks of the strongest relations to the candidate pool — bounded by a 15 % share of the evidence budget, because a structural relation has no cosine score. The strongest relations, and the shortest path when two entities were found, reach the prompt as their own block with its own token cap. **The Documents panel gains the view**: 🕸️ on a card opens the graph focused on that document, the same icon in the panel header opens the whole cloud — rotate, zoom, click a node to see its neighbours and documents, right-click two nodes for the path between them, search to fly to one. The renderer (`3d-force-graph`, MIT, with three.js) is vendored and loaded only when the view opens. `GRAPH_RAG_ENABLED` is off by default: the graph is built and visible before it is ever consulted, `flask graph-build --user <login>` backfills existing documents, and `flask graph-status` shows what is done. Entities of a shared document are readable by the recipient through the same scopes the vectors use, and deleting a document removes its occurrences, edges and centroid in the same transaction.


- **Extraction was rewritten around what the numbers said.** Measured on a real 96-document corpus, the first extractor produced 0.19 relations per node and left 77 % of entities isolated: an open predicate vocabulary produced ad-hoc phrases that never merge, a 500-character fragment cut relations that span its boundary, and half the proposed relations were discarded because the model named an endpoint it had not listed. The predicate list is closed (twelve relations per language and matched by stem, so «delivered equipment», «delivery» and «delivers» become one), extraction receives the neighbouring text as context, evidence is accepted when a reordered quote is made of words the window contains, and an endpoint present in the window is created instead of dropping the relation. Same corpus: 4.73 entities per chunk, 1 039 relations proposed and 1 025 kept (99 %), 0.63 relations per node, 43 % isolated — and predicates are a vocabulary again.

- **One entity is one node, and it does not depend on the language.** Names are keyed by a sorted lemma set, so word order carries nothing, and a name that extends a shorter one word by word (a patronymic, a full legal name) is the same entity; leading and trailing legal forms are dropped on both sides. Measured on the live graph, that merged 89 duplicate nodes out of 1 843. English keys are folded by a suffix rule set (the stack has no English analyser), English stop words are dropped, and the closed predicate list is matched as a union of both languages — a call that pinned the Russian list left every English predicate uncanonicalised. Measured on a 12-document English corpus: 2.08 entities per chunk, 14 of 14 relations kept, 0.72 relations per node, 6 % isolated. `flask graph-merge-entities --user <login>` repairs a graph built before the rule existed.

- **Extraction quality is now measurable without a labelled set.** `flask graph-stats --user <login>` reports entities per chunk, relations proposed and kept, density, the share of isolated entities and the dominant predicates, accumulated per document during a build. These proxies answer "is the extractor getting worse" after every build, with no human work; they are what found the extraction defects above.

- **A failed chunk no longer ends its document, and an unparsable answer no longer costs four attempts on a valid one.** A build used to stop a document at the first chunk that could not be extracted — measured, that emptied the queue with 388 of 840 chunks unprocessed — and a model that closed its JSON block and then explained itself, or emitted a stray closing fence, was retried until the chunk failed. Every terminal path now counts the chunk as processed with its error kept and queues its successor, and the first balanced JSON object in an answer is parsed.

- **The graph is off in retrieval by default, and the reason is measured.** With the stage actually running (see the fixed entry below), the graph adds 11 % of context to every request — 31 956 to 35 528 characters — while MRR (0.770) and nDCG@10 (0.848) do not move, at about 65 ms more per query (187 → 252 ms p50). Graded answer quality on the same 30 questions is 0.400 without the graph and 0.367 with it (30 % against 23 % fully right; 2 questions better, 4 worse, 24 unchanged). On a 36-document corpus built so that the bridging document shares no wording with the question, dense retrieval already answered 5 of 5 correctly. The graph therefore ships as a way to *read* a corpus — relations, paths and the documents behind them — and `GRAPH_RAG_ENABLED=true` is a deliberate opt-in.

- **Answers can be graded by a judge instead of an exact match.** `flask rag-eval --judge` asks the model for a 0/1/2 verdict per answer and reports the mean score, the share of fully right answers and how many verdicts were unusable; `flask rag-eval-judge --report <file>` grades a finished run in its own pass, because interleaving verdicts with retrieval evicted the chat model on a 16 GB card and 29 of 30 verdicts came back empty. A dataset item without an `"answer"` field is graded against its `"reference"`.

- **The graph view navigates like a section.** A sidebar tab closes the graph and shows the section it names, the back button is gone, and the two layer buttons became one switch that names the action — while entities are shown it offers documents, and the other way round, on desktop and phone alike. In the document layer a document shared by another account is coloured differently and the node card names the owner, which is what makes an all-purple cloud readable.

### Fixed

- **The graph stage never ran, and the measurement looked like a null result.** `networkx` was declared in `pyproject.toml` only, while the image installs `requirements.lock` generated from `requirements.txt`: the module was absent from the container, the stage raised `ImportError` at its first traversal step, and the optional-evidence guard returned the retrieval exactly as dense search had produced it. Every "graph on" number measured dense search alone. The dependency is declared in both manifests and the lock is regenerated; a missing piece of the graph is now visible in the status line rather than in a silent fallback.

- **A graph share that was deducted instead of capped.** With the graph on, the context shrank from 31 956 to 27 232 characters while quality stayed identical: the graph's 15 % was taken out of the dense half and its candidates duplicated what dense search had already found. The share now caps what the graph may add.

- **A build that stalled on itself.** A prefix merge renamed a short node onto a long name that already had its own row and died on the unique node key; duplicate nodes are now moved onto the keeper in the same transaction, through the helper the CLI merge uses. A failure is no longer sticky either: the chunk is counted with its error and the document continues.

- **3D failing in a browser without WebGL looked like a broken button.** The fallback reason was written to the status line and then immediately overwritten by the node counts. The reason now stays visible, localized, and the 3D button remains a retry.


## [v13.1] — 2026-11-09

### Added

- **The Users tab fits on a desktop screen again.** Four headers now sit on two lines — outgoing and incoming tokens, documents (shared), internet requests — each split from its own single msgid on the first space, so the translation stays one key per header. The storage cell reads "X of" above "Y MB" on a desktop (the limit field stays editable on the second line) and one line "X of Y MB" on a phone, where the card has the room, and the Documents cell carries the shared count in parentheses: `96 (1)` means the user has 96 documents and 1 of them is open to somebody. The count is per document, not per reader — `shared_documents_count` is `COUNT(DISTINCT document_id)` over `document_shares` — so sharing one file with four colleagues still reads `(1)`.

- **Documents can be shared with other accounts, read-only.** The owner opens the share dialog from the document card (👥), sees one checkbox per account and marks who may read it — unchecking revokes; the admin account is not offered, because it has no chats or documents of its own. The owner's own list then marks that document with 👥 N (the readers in the tooltip), and the recipient finds it in their panel marked with the owner's name, opens its preview and download, and their questions search it. Sharing grants no other right: the recipient cannot rename, move, delete or re-share it, and the file, the index and the quota stay with the owner. **Nothing is copied for a share** — the vectors remain in the owner's Qdrant collection, and `RagModule.search()` now visits the collection of every user who shared with the caller plus the caller's own, ranks the merged hits and applies the same budget; an attachment scope is split by owner the same way. Revoking takes effect on the next question. Verified end to end on a scratch database with the real model: the recipient retrieved the shared contract by its content, a third user retrieved nothing, the owner kept working, and after revocation the recipient's search and listing stopped showing it.

- **The assistant knows who it is talking to — in the web chat only.** The account's own name (`users.name`) joins the context as one line, rendered in the answer language, for every answer path that reads it: chat, reasoning and tasks. **API requests never carry it**: a service account (the voice columns, integrations) speaks for itself and must not introduce itself by the account's name, so `api_bridge` marks its tasks and the line is omitted for them.

- **Long-term memory stops injecting imported raw messages.** Keyword recall scored the user's own imported history at 0.63–0.68 and offered it as "facts about the user" — measured on the live store, a request to draw a cat returned a line about water blocks. Facts now carry their source from the memory wrapper, and only a fact the system can place is injected (`llm_extract`, `user_request`, `profile_consolidation`); an import or an unprovenanced legacy row is dropped. Measured after the change on the same query: 6 candidates, **0 injected**, where 6 raw messages used to arrive.

- **Identical documents are not embedded twice.** The content hash that decides whether a file is written also decides whether its vectors are computed: a document whose bytes are already indexed has its chunks copied from that index into the new owner's collection, under the new document's own id. A second upload of the same 9-chunk file made **no embedding call** (measured on a scratch database against the real model) and was still retrieved by its own name, while the original document stayed intact; the copy is taken only when the source was indexed with the current embedding model, and any failure falls back to ordinary indexing.

- **Identical documents are stored once.** An upload is keyed by the file's SHA-256: a document already on the instance is reused instead of written a second time, while each upload keeps its own name, folder and owner, so deleting one removes only that record and the bytes go away with the last reference. The storage quota is charged on what the upload added — the first copy pays, later copies of the same content pay nothing — and the admin Users tab reports the saved volume next to the database sizes.

### Fixed

- **A partly CPU-placed model was never reloaded, because the check counted it against itself.** The reasoning model held 7 095 MB on the card out of an estimated 9 627 MB, and the placement guard refused the reload with "only 9 216 MB is free — reloading would land in the same remainder": the free space was measured *before* the unload, so the model's own 7 095 MB counted against it. The guard now compares the estimate with the card itself and refuses only when the model cannot fit at all, which is the case no unload can fix. Live consequence of the old rule: a question took 176 s, with the first attempt returning an empty answer (`proxy error: EOF` upstream) and the retry running for 103 s. Tests: `tests/test_model_placement.py` (the 7 095 / 9 627 / 16 311 case and the card-too-small case).

- **A question about the noise law was answered from one article while its hours sat in another.** With the law shared read-only, «can repair works be done now» was routed correctly to document search, but the retrieval budget (1.5 chunks per visible document) gave the relevance half a single chunk: article 4, which lists repair works. The context was 1 010 characters — 1.6 % of a 24 576-token window — while the quiet hours live in article 2, thirteen places down the ranking, so the model answered that the fragments did not contain them. A small document that matches best is now passed to the model **whole** (up to `WHOLE_DOCUMENT_MAX_TOKENS` = 2 000; the law is 10 chunks, about 1 900 tokens) and the allocator reserves the room for it: the chunks go in document order at the position of the hit, the rest of the retrieval keeps whatever room is left, and documents that no longer fit are reported as unrepresented. Measured with the same model on the same question: the 3-chunk context answered «probably not, but the hours are not in the fragments», the whole law answered «not now — quiet hours are 22:00–07:00 on weekdays, article 2»; live retrieval now returns all 10 law chunks. The unrepresented counter also counts shared documents now — it compared a shared-aware corpus count against the caller's own documents, so a dropped shared file was never reported.

- **The Users tab stops printing token totals without digit grouping.** The task and planner token sums are SQL `numeric`, which psycopg2 returns as `Decimal` and Flask serializes as a **string**; `String.prototype.toLocaleString()` then ignores the locale and returns the digits unchanged, so a user showed `1469852` where another showed `1 469 852`. The route now casts the totals to `int` where the payload is built, and the cell coerces with `Number()` as a second line of defence. Verified on the live data: all 14 accounts report integers, the largest being 1 469 852 / 321 411.

- **Deleting a document through the API unlinked a file it no longer owned.** `/v1/files/{id}` deleted the physical file directly, so with content addressing a shared blob vanished from under every other document pointing at it — the same defect the single web route had. Every deletion path (web route, folder delete, API) now goes through `db.delete_document_resources()`: the index entry, the blob reference and the row are released together, the bytes are unlinked only with the last reference, and the API still deletes only the caller's own documents.

- **A preview that kept the page but lost three.js stayed black.** Pages that load three as a classic `<script src="…/three.min.js">` were rewritten by the import-map rescue into `<script src="three">` — an import map resolves module specifiers, not src attributes, so the browser asked for a URL that does not exist, `THREE` stayed undefined and the scene never started, while the saved file worked. The rewrite now applies only to inline imports and leaves any script with a `src` attribute alone.

- **A preview opened a snippet instead of the page.** One answer carried an import snippet, two javascript fragments and the 7 KB document; the preview took the first ```html block, so the ▶ button opened a 99-byte `<script>` include and showed a blank page while the code the user could save and run sat in the last block. The preview now prefers a complete document, falls back to the longest block, and keeps the first-document order when a reply offers several.

- **An answer that was a whole web page collapsed to its few text lines.** Asked for a voxel scene, the model returned a complete `<!DOCTYPE html>` document without a ```html fence. The chat rendered the reply as markdown, so the document became markup, `DOMPurify` removed its `<script>` and `<style>` — and what stayed on screen was the three control hints while the 7 KB page sat complete in the session. Such a reply is wrapped as a ```html block before rendering now (visible, copyable, with the ▶ preview), the preview endpoint accepts a bare document as well as a fenced one, and both the chat and reasoning prompts ask for the fence.

## [v13.0] — 2026-11-08

### Added

- **One deployment per GPU vendor, and an honest label on the unverified ones.** The GPU compose file is split into `docker-compose.gpu.base.yml` plus a per-vendor entry, so the NVIDIA file is an `include:` of the shared services and its rendered config is byte-identical to before. Two new entries join it: `docker-compose.gpu-amd.yml` and `docker-compose.gpu-intel.yml`, both running llama.cpp on Vulkan (`services/llamacpp/Dockerfile.vulkan` builds that server — llama-swap v267 with llama.cpp `server-vulkan-b11889`, the same build as the CUDA image — and the image was built and smoke-tested here: `llama-server --version` reports build 11889 and `llama-swap -h` runs). `deploy.sh`/`deploy-ru.sh` gain `--platform=auto|nvidia|amd|intel|cpu`, detect the vendor, pick the file and write `FLAI_PLATFORM` into `.env`; the app gains `GpuInfo.accelerator` so a Vulkan card is a GPU without being CUDA, AMD VRAM is read from sysfs (no ROCm userspace) and Intel from its Vulkan memory heap. **AMD and Intel are experimental and say so in the deploy output and the docs**: this project only has NVIDIA and CPU hardware, so those two files are verified by `docker compose config` and unit tests, never by a run — image generation, video and speech recognition stay on CPU there, and Wan is refused.

### Changed

- **SearXNG is pinned by a dated tag and digest again, three months newer.** The image was a digest from 2026-07-22 while upstream releases monthly; it is now `2026.11.6-ac11e14c5` plus its digest, so the file says which version it runs. Verified live: the existing `settings.yml` is accepted and two queries return seven results each. The rest of the stack was audited on the same day and needs nothing: PostgreSQL 18.6, Qdrant 1.20.0, Whisper 1.10.0 and Crawl4AI 0.9.5 are current, llama-swap v268–v270 has no published images yet, Redis 8.4.8 has no `-alpine` tag, and the OSV batch over all 94 Python packages in the container reports no advisories. The remaining items are recorded in `docs/ROADMAP.md`.

### Fixed

- **A past-tense question about the world was answered from the chat history.** «What was the news yesterday» was classified as `history`, so the evidence stage loaded the conversation and no request left the machine; the answer reported that it had no news. Three minutes earlier «what news is there today» went to search and answered correctly, so it was the wording. The kernel now states that a past-tense question about the world (yesterday's news, last week's events) is search, while past tense about our conversation stays history. Measured with `flask kernel-eval`: 10 news/past-tense cases 0.900 → 1.000, the 35-case seed set unchanged at 1.000; a first, longer wording cost two `image` cases and was narrowed until it did not.

- **Every deployment re-downloaded a Whisper model the ASR container never used.** The download wrote to `cache_dir="/cache"` while `flai-whisper` mounts `data/hf-cache/hub`, and fetched `faster-whisper-medium` although the compose file runs `ASR_MODEL=large-v3-turbo`. The guard that should have skipped it was always false — `[[ -f "…/snapshots/*/model.bin" ]]` does not expand a glob — so each run printed «downloading ~1.5 GB», started a container and reinstalled `huggingface_hub` before hitting the cache. The script now fetches `large-v3-turbo` into the mounted directory and checks both locations with `compgen`.

- **An answer argued with a name the user never wrote.** A Russian question asking a man's age, with his name in a lowercase dative form, was answered with a claim that there was no data about a woman of that surname, beside the correct man from the user's own document — the model declined the lowercase name into the feminine form and then treated its own paraphrase as a second person. Routing and retrieval were right (the document scores 1.0 for both spellings); the answer prompt now says that a close variant of a name in the evidence is the same entity and that a variant the evidence does not contain needs no discussion. Measured: two runs answer with that man's age and birth date directly. The same rule in the kernel was measured too and dropped — it moved one to two image requests into reasoning on the seed set while changing nothing about retrieval.

- **A warm-up after every task hammered llama-swap until a real request failed.** The post-task preload runs `warm_up_chat_model()` on every completed task, and the chat model stays resident (`ttl: 0`), so each task sent a one-token completion nobody needed: 322 of them, with llama-swap answering 429 while a model loaded. On 2026-11-05 that ended a real request with «Model crashed during startup» (`starting reasoning failed: upstream command exited prematurely`). The preload now returns immediately when the chat model is already in `/running`, so it only acts after a reasoning or embedding task actually evicted it.

- **Spoken answers were chopped at every dot.** `splitIntoSentences()` in `chat-tts.js` ended a sentence wherever a `.` appeared, because the terminator was followed by `\s*` instead of a real boundary: a sentence ending in a version number reached the synthesizer as four fragments, a decimal number as two, `example.com` as two, and a closing quote opened the next chunk. The abbreviation list that was meant to prevent this knew the Latin `i.e.` but not its Russian equivalent, and carried two Russian abbreviations plus `vs` twice. Splitting now uses `Intl.Segmenter`, which knows that a dot inside a number, a domain or a version is not a sentence end, with a scanner fallback for browsers without it and a merge for the few forms that never end a sentence. Code fences are removed before splitting, so a fence cut by a boundary is no longer spoken with its markers. The markdown cleaner also gained tables (read as lists), task-list checkboxes, footnotes, `~~~` and indented code, HTML entities, bare URLs and multi-backtick code, and a chunk that cleans to nothing is no longer sent to the synthesizer as an empty string.

- **A chat model whose weights stayed in RAM ran at 7 tok/s for hours.** The first answer of the night took 23.8 s for 170 tokens while `nvidia-smi` showed 2 587 MB on a 16 GB card: llama.cpp had kept most of the 5 900 MB of weights in RAM, so generation ran at 7 tok/s against 78 after a reload. Three defects kept it there. The post-reasoning reload asked llama-swap for the model while the reasoning model still held the card — it now goes through `ensure_vram_for()` like every other load. The degraded placement then measured itself: `measure_model_vram()` read the card, saw 2 900 MB, and stored that as the model's footprint 4 917 times, so `get_vram_needed_mb()` promised 3 230 MB and the placement check — comparing the card against that very number — could never fire. A reading below the model's own files is now neither stored nor trusted, which also retires the poisoned row on read. And a model that is still loading is no longer judged, because a half-uploaded model reads like a failed placement. The placement is now judged everywhere the card is already read: the post-answer measurement records only when the model is the sole resident and unloads one holding less than its own files, and the chat fast path asks the same question before it serves a message (the card is read at most once a minute, so a turn does not pay for an `nvidia-smi`). Verified live: a model placed at 2 310 MB was unloaded and reloaded at 8 086 MB before answering, and the answer took 6.7 s instead of the 23.8 s that started this. Two more defects showed up when the same slowdown came back an hour later. A third preload path — the one fired after every task by `_cleanup_vram_after_task()` — still asked llama-swap directly, so the chat model again loaded next to a resident reasoning model; it goes through the gate now, and skips itself while a worker holds the GPU lock. And the ten-minute per-model window that stops a reload loop held back a *correct* verdict: the check found the model at 2.4 GB, refused to unload it because an unload had already happened nine minutes earlier, and the answer ran at 6.7 tok/s. The window is a minute now, and nothing is unloaded when the free VRAM could not hold the model anyway — a reload would land in the same remainder.

- **A request that checks every camera answered the API with an empty message.** `POST /v1/chat/completions` for «check every room» returned 200 with an empty `choices[0].message.content` while the correct summary was saved in the session, so the client reported that the local model returned no answer — a single room worked, because that path ends in the usual response envelope. The fan-out returned `{messages, session_id}` without `response`, and the serializer reads only that key. The result now carries the composed answer, and `api_bridge.result_text()` falls back to the last message with text for both the non-streaming and the streaming branch, so a handler that saves several messages can no longer produce an empty completion.

## [v12.9] — 2026-11-02

### Added

- **A guard against committing user data.** The RAG evaluation reports under `data/rag_eval/` are built from the installation's own documents (real questions, answers and matched fragment counts), and `data/` is ignored — but an ignore rule holds only until the next `git add -f`. `tests/test_user_data_not_committed.py` fails when anything under `data/` is tracked, when the eval reports stop being ignored, or when `data/` leaves the Docker build-context exclusion.

- **MCP servers are configured in the admin panel and the depth axis has a home.** Every parameter this work introduced is a registry key with the usual precedence (`database > .env > built-in default`), not an `.env`-only switch. The new **MCP** tab owns its three settings: a server table with inline fields, add/remove, a per-row Test that enumerates the server's tools, and one Save that goes through the ordinary settings endpoint. A stored token is never rendered, and the server list is validated by the same loader that reads it, so a broken entry is refused when it is saved rather than silently skipped when it is loaded. `DEPTH_LEVEL` and `DEPTH_VERIFY` joined the Tasks group, enum-validated; `norm` reproduces the historical budgets exactly.

- **A task step can research, not just look something up.** `search` answers one query and `llm` writes one answer, so neither can correct itself when the first result is thin. The new `research` capability runs the shared engine loop inside one step — search, open what looks relevant, refine the query — with the read-only half of the chat catalogue (`web_search`, `read_page`, `rag_search`, `history_search`, `get_current_time`) and four rounds, the last of which withdraws the tools. It is still one plan entry and one checkpoint, and chat preemption aborts it between rounds through the step's own cancel flag.

- **Skills in the portable `SKILL.md` format** — a skill is a folder under `skills/` with a `name` / `description` / `allowed-tools` frontmatter, the same shape Claude Code, opencode and pi use, so a skill written for FLAI works in those harnesses and one written there works here. The system prompt receives only the catalog (one line per skill, injected through `{skill_catalog}` in `chat.template`); a body — which can be thousands of tokens — arrives as the result of the `activate_skill` tool, advertised only when at least one skill is installed. Discovery is cached for a minute, a file with broken frontmatter is skipped with a warning rather than disabling its neighbours, and a folder whose name differs from the skill's `name` is rejected, which is what makes a duplicate name impossible. `SKILL.<lang>.md` beside the file carries a localized description and body. `skills/web-research/` ships as the example.

- **External MCP servers can supply chat tools** — the transport that `modules/cam_mcp.py` had built for the camera server (`initialize`, `tools/list`, `Mcp-Session-Id`, SSE fallback) never called a tool. It is now a general client in `app/mcp_client.py` with `call_tool`, and `app/mcp_registry.py` turns the servers an operator lists in `MCP_SERVERS` into ordinary tool definitions under a namespaced `mcp__<server>__<tool>` name — so two servers may expose the same tool without colliding, and a name the model invents is refused rather than routed to a server it was never offered. Nothing is exposed unless an operator configured it (`MCP_ENABLED`, off by default), a server that is down contributes an empty list instead of an error, and a tool whose `inputSchema` is missing or is not an object still gets a schema llama-server accepts. Verified against the running `flai-room-snapshot-api-mcp`: four tools enumerated and `list_rooms` returned its room names. **That check found a real bug in the transport** — the server answers `text/event-stream` with no charset, so `requests` decoded the body as latin-1, the Cyrillic bytes became characters such as `U+0085`, and `str.splitlines()` — which treats those as line breaks — cut the JSON in half: every `tools/call` failed with «no JSON-RPC result» while `tools/list` worked, because only the call response carried non-ASCII text. The body is decoded from the raw bytes now and the SSE frame is split only on `\n`.

- **A request kernel decides what a message needs before the answer is built** — the router used to emit a text marker, and everything downstream was inferred from it. The kernel is one call to the multimodal model that returns a small JSON object instead: the intent (one of eleven values, the same names as the old markers), the phrase the next stage should search or act on, the context sources, and at most six runtime tools. On the 35-case seed set it scores 1.000 intent accuracy against 0.886–0.914 for the marker router across two runs (Russian 1.000 against 0.889) with no falsely selected tools, and it drops the fixed prompt cost from 2 637 / 3 538 tokens (English / Russian) to about 1 400, because the 186-token tool catalog replaces the full JSON schemas (1 890 tokens for eight tools, 240 for a two-tool selection). The runtime honours a non-empty selection and treats an empty one as "no opinion": measured on a 4B-class model, the kernel answers `[]` for "what time is it?" even when the prompt names the clock tool, and empty is also the one selection that removes every capability at once — the kernel may narrow the tool list, never empty it. `KERNEL_ENABLED=0` by default: an unparsable reply falls through to the marker router, so the flag is safe to switch on one instance at a time. The prompt is English-only on purpose — the kernel returns a machine value, not user-visible prose, and the Russian twin of a prompt costs 1.60x its tokens. Measured with `flask kernel-eval --dataset tests/data/kernel_eval.jsonl`.

- **The Hardware tab shows the CUDA version.** On an NVIDIA node the admin Hardware table prints the CUDA version under the VRAM row. The value comes from the `nvidia-smi` header — `--query-gpu` has no `cuda_version` field — and is cached for the process lifetime. AMD and Intel nodes show no CUDA row: the runtime is NVIDIA-only.

- **More document formats, and the two that lied.** Uploads now accept Markdown, HTML, XLSX/XLS, PPTX, FB2, XML/YAML/TOML/INI/CFG/LOG, EML and the legacy binary `.doc` alongside PDF/DOCX/ODT/RTF/EPUB/TXT/CSV/JSON — each with its own extractor (spreadsheets become Markdown tables, slides keep text frames and tables, FB2 is flattened, EML keeps headers and body). Two formats were broken in opposite directions: `.md` was readable and previewable but rejected by the upload whitelist, and `.doc` was accepted with no parser at all, so the document failed to index a second later. Both are fixed: `.md` is accepted, and `.doc` is parsed directly (`app/doc_extract.py`) — the OLE2 container, the FIB, the piece table and its UTF-16 and single-byte pieces, with field codes reduced to their visible result. `olefile` (BSD) reads the container, so there is no external converter, no GPL dependency and no growth of the image.

- **Several documents at once.** The Documents ➕ picker took a single file and its format list was stale — it hid every format added since. It now takes a batch, uploads the files one after another (a bulk pick must not open N parallel requests that each re-read the quota), shows the position on the button while it runs, reloads the list once at the end and reports every rejected name in one message. The chat attachment picker got the same format list.

### Changed

- **An uploaded HTML page is previewed as a page.** It used to be flattened to extracted text like a .docx; it now renders inside the panel with the server's own policy (`sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:`), so the markup and inline styles show while no script, form, navigation or network request can run. A page that links a sibling stylesheet stays plain, because those files are not served.

- **The tool loop got its camera surface.** `list_rooms` returns the rooms the user may look at (offered only when the camera module is available), and `camera_snapshot` returns a **description** of the snapshot instead of the image: a tool result is text, and a base64 payload would consume the window without telling the model anything.

- **Camera service upgraded to room-snapshot-api v1.4.** The bundled clone moved from v1.3 to v1.4: per-client rate limiting (`RATE_LIMIT_PER_MINUTE`, off by default — behind a reverse proxy every client shares one bucket, so the proxy is the better place), a ceiling on concurrent ffmpeg captures (`MAX_CONCURRENT_CAPTURES`, default 4), IPv6 camera addresses, installation files resolved through `CONFIG_DIR` with per-file overrides, and a lazy Flask app import so the MCP module no longer needs `API_KEY` to be importable. The service no longer requires `SECRET_KEY`. Verified live: both containers healthy, `/health` reports per-camera reachability, FLAI's MCP registry enumerates four tools and `list_rooms` returns the localized names.

- **The context window is split by measured need, not by fixed shares.** Documents used to take 30 % of the window and history 80 %, multiplied by a safety margin — and the search cap multiplied a third percentage on top (75 % × 85 % × 30 %), leaving ~19 % for search content by accident rather than by decision. `app/context_budget.py` now subtracts a reply reserve proportional to the window and the fixed prompt, measures what the conversation actually holds and what the corpus needs, and grants both their need; documents and history each keep a floor so neither can silence the other. `RAG_CONTEXT_PERCENT` and `CONTEXT_HISTORY_PERCENT` became manual caps with `0` meaning automatic, and the same allocator now feeds the chat history budget and the search-context cap. On the live 16 GB instance a 29-document corpus is represented **entirely** (43 fragments, ~11.4k of 21.3k available tokens) where the fixed 30 % produced 20 fragments from 12 documents.

- **Skills activate themselves.** Asked to call `activate_skill` on its own, the small model answered matching requests with a plain web search instead — the skill was never loaded. The request kernel now names the matching skill in the same JSON decision where it already picks the intent and the tools (`skills`, at most two, validated against the installed catalog), and a request with a skill is answered by the chat loop, where the tools the skill names live. The body is appended to the system prompt for that turn: as a synthetic assistant/tool exchange the model read the skill as work already done and answered from memory — measured, the research skill loaded that way produced a confidently wrong rate with **no search at all**. After the change a matching question loads the skill and the loop runs the search the skill prescribes, while time, arithmetic and document questions activate nothing.

- **Deep analysis draws its tools from the same manifest as everything else.** The four sandbox tools were a literal list inside `modules/rlm.py`; they are now `ToolSpec` entries in `app/tool_registry.py` (`exec="sandbox"`, each with its JSON Schema) and `RLM_TOOL_DEFINITIONS` is rendered from them. They remain a separate tuple from the task capabilities on purpose — a planner must never be able to name `python`, and the two inventories are read by different loops.

- **The depth axis supplies the task budgets.** `app/depth.py` presets are now the defaults of `TASK_MAX_STEPS`, `TASK_STEP_MAX_ATTEMPTS`, `TASK_MAX_REVISIONS`, and `DEPTH_VERIFY` decides whether a step is checked at all (`off`), only as the last step (`final`) or every step (`each`, the historical behaviour). An explicit environment value still wins. The chat loop is deliberately outside the budget: forty rounds on one message is a defect, not depth.

- **A profile's tools are pruned by role, not by prose.** `ROLE_TOOLS` in `app/tools.py` lists what a restricted profile may see — today only the research step, with the read-only half of the catalogue — and `definitions_for_role()` filters the definitions themselves, so a tool outside the set is absent rather than discouraged. Chat stays the unrestricted default, and the research step's tool tuple is now derived from the map instead of repeated in its runner.

- **The task planner can record its plan as a tool call.** The plan used to be JSON inside prose, so a small model that decorated the answer, wrote it in the wrong language or dropped a brace lost the whole plan. `write_plan` is a native tool whose schema lists the capabilities as an `enum` — the planner cannot name one that does not exist, which the text parser could only reject afterwards. The arguments are the same dict the parser already accepted, so nothing downstream changed, and a model that ignores the tool still plans from text. A model whose template has no tool calling gets one retry without tools, exactly the previous behaviour. The replan keeps prose: its answer is a plan tail, and a partial-plan schema would be larger than the text.

- **The chat tool loop is a shared engine component** — the round loop (generate → run the asked-for tools → repeat, with `tool_choice: "none"` on the last round) lived inside `RedisRequestQueue._process_chat_with_tools`, tangled with streaming, cancellation and Flask. It is now `app/engine/loop.py:run_tool_loop`, a pure function taking the model call, the tool executor, the cancellation check and two event callbacks as arguments, and `app/engine/session.py` provides the `Session` interface plus `ChatSession` — the in-memory adapter that owns the turn's transcript and routes stage, token and tool events back to the queue. Behaviour is unchanged and no model call was added: the four hygiene rules shipped earlier (argument repair, the 4 000-character output bound, the repeat guard, withdrawing tools on the last round) stay in the helpers the loop calls. The point is the shape — a background task can use the same loop with a `TaskSession` instead of reimplementing it.

- **The task capabilities have one manifest** — a capability used to live in five places: the planner's prose (`CAPABILITIES`), its UI badge (`TOOL_BADGES`), and three literal tables in the executor (`_SUBTASK_TOOLS`, `_SUBTASK_TYPE`, `_MEDIA_TOOLS`). Adding one meant editing all five and hoping they agreed; nothing checked, and the two failure modes were concrete — a capability missing from `_SUBTASK_TYPE` enqueues nothing and hangs the step, and one wrongly listed in `_MEDIA_TOOLS` reports "nothing was produced" as a failed image for a text step. `app/tool_registry.py` is now the single source and every view is derived from it; `app/tasks/tools.py` re-exports the same names, so no importer changed, and three test files assert each view against the manifest. The change is provably behaviour-preserving: the parity tests were written against the literals first and pass unchanged. Unifying the runner's dispatch chain (`run_direct_step`) is deliberately left out — the direct runners need the step context, so that is its own change.

- **A service build no longer ships its model trees as build context.** `services/sd_cpp` and `services/ltx_video` had no `.dockerignore`, so every build sent 31 GB and 25 GB of models to BuildKit, and neither Dockerfile copies anything from the context. With the ignores a fully cached build takes about a second instead of being most of a 700-second rebuild.

- **Per-user document limits are 500 documents and 500 MB** (was 250/250). The folder cap follows the document limit, as before.

### Fixed

- **A model that llama.cpp left in RAM is detected and reloaded.** The multimodal model generated 7-8 tok/s instead of 40-80 for eight hours: after the config was regenerated, llama-swap's `on_startup.preload` started it while the reasoning model still held 12.9 GB, so llama.cpp kept the weights in RAM and put only the vision encoder and the KV cache on the card (1 986 MB instead of 8 156 MB). Measured: 11 tok/s generation and 49 tok/s prefill, against 75 and 933 after a reload. Two changes: the preload hook is gone and the warm-up moved into `app/warmup.py`, where a background thread asks `ensure_vram_for()` for room and only then loads the model, so a model is only ever loaded by a path that went through the gate (the first chat stays fast); and a resident model whose share of the card falls below 60 % of its own estimate is unloaded once, so the next request places it again — at most one attempt per model per ten minutes, with a warning in the log. Nothing had reported the slowdown before.

- **Four defects the release gate found, each in a feature this release added.** **Task failure reasons came back in English**: the wording was chosen into a variable before `_tr()`, and pybabel extracts literals only, so `the step did not pass verification` and its four siblings left the catalogs and reached a Russian user untranslated — the msgid is written at the call site now. **Nineteen admin settings showed their description in English**: the strings existed in `settings_registry.DESCRIPTIONS` but were never added to the template's translation map, so a Russian admin read English help text for every knob this release introduced. **Tasks never fed long-term memory**: `_extract_facts_text()` imported `app.queue._extract_facts_bg`, which does not exist, so the import raised inside a `try` and every task answer was silently dropped — it now schedules the same `memory_extract_task` chat uses. **The new document formats were not installable**: `openpyxl`, `xlrd` and `python-pptx` were added to `requirements.txt` but not to `pyproject.toml`, so `pip install -e .` produced an app that refused every spreadsheet and slide deck. A fifth, found on the next run: `.xlsx` was accepted or refused depending on the libmagic build, because an OOXML marker can sit past the two kilobytes the sniffer is given — an upload is now confirmed by the package itself (the extension decides which entry must exist inside the ZIP), so a renamed archive is still refused while a real workbook always passes.

- **"Check every room" now checks every room.** In chat the camera action carried a single room code, so a question about all rooms was answered from whichever room the router picked — measured, a request to check every room for cats captured the kitchen only and the model itself replied "check the other cameras". A camera request may now carry `*` (the router emits `[-CAMERA-] *` when no room is named or every room is meant): the chat snapshots every room the user may see (bounded by `CAMERA_ALL_ROOMS_MAX`, default 12), emits one camera message per room and composes the answer per room. The first version composed it from one multimodal call over all snapshots and was measured to be wrong: the model placed cats in rooms where a single-image call correctly said «none» (a small VLM contaminates images inside a batch), the 384-px previews left a cat as a few dozen pixels, and repeating the user's own wording per image flipped a kitchen answer from «yes» to «no». Each room is now asked a question **derived from the user's request** (not a hardcoded one — the first version hardcoded «is there a cat», which answered every request with a cat question) on a 1024-px snapshot (`CAMERA_ANALYSIS_WIDTH`), and a final call answers the request from the per-room observations, summing when a total is asked. The rewrite is told not to presuppose the answer: with «where is X» the same frames put the cat in a different room on every run. Measured after the change: three consecutive runs over identical frames gave the identical answer, confirmed by eye; the flow was also checked with people, chairs and flowers. A camera without signal is skipped and logged.

- **Document search stops dropping most of the corpus.** Measured on a real question about 26 work logs: 20 fragments arrived, 8 of them from two unrelated PDFs, and the coverage pass refused outright because 17 documents were missing against a hardcoded cap of 6 — the answer looked complete and covered 10 files out of 26. Retrieval breadth is derived now (`app/rag_budget.py`): the fragment budget comes from the answering model's context window (already auto-fitted to the card), the `RAG_CONTEXT_PERCENT` share and the measured token cost of a fragment, with 70 % of the room for relevance and the rest for coverage. `RAG_TOP_K` became a ceiling for the relevance half instead of the literal count, coverage takes its chunks from the same query (fetched deeper, because one large document can occupy many slots) instead of one query per missing file, and it degrades instead of refusing: the search reports how many indexed documents stay out of the context. On the same question the new budget gathers 28 fragments from 22 documents rather than 20 from 12.

- **A parameter saved in the admin panel now always reaches the code that reads it.** Several readers took their value straight from the environment with `os.getenv` — the VRAM/RAM policy knobs (`VRAM_CO_RESIDENCY`, `VRAM_HEADROOM_MB`, `RAM_RESERVE_MB`, `CPU_RAM_RESERVE_MB`, `CPU_REASONING_TTL`, `LTX_VIDEO_VRAM_MB`), the CPU video time budgets and `VRAM_WAIT_TIMEOUT_S` — so a value stored in the panel was silently ignored for them. They all read `app.config` now (through `app/config.py:setting()`, which falls back to the environment when there is no app context), and the keys that genuinely cannot move were declared bootstrap: mounted-volume paths, the llama-swap config dir/file/port, `LOG_LEVEL`/`LOG_FORMAT`, the container memory caps and `WAN_OFFLOAD_BELOW_VRAM_MB` (read by the sd container). The sweep also found a real defect: **`MAX_CONTENT_LENGTH_MB` was a panel key with no `app.config` entry**, so saving it changed nothing at all — the app now keeps the megabytes in config and derives Flask's byte limit whenever settings are applied. `tests/test_settings_coverage.py` enforces both rules from here on.

- **The chat tool loop survives a small model** — five guards, each measured against the failure it removes. Every tool result is capped at 4 000 characters with both ends kept and a truncation marker (character-based: a minified page is one line, and without the marker the model reads a clipped result as an empty one and calls the tool again). Tool arguments are brought to the shape the schema declares — `"20"` for an integer, `"false"` for a boolean, a stringified object for an object, `null` placeholders — and a call whose argument string is not JSON is rejected with a localized message **instead of running with `{}`**, which is how a document search used to run with an empty query and teach the model nothing. The third identical `(tool, args)` call in one turn is refused, since FLAI's existing loop detector only catches repeated *text*. The last round carries `tool_choice="none"` so the model composes an answer from what it already has rather than the loop showing a raw tool result as the answer; verified live against the shipped llama-server (HTTP 200, no tool call). A tool exception now logs its detail and returns a generic localized sentence — `str(e)` used to put a host name and a port into a result the model can echo into an answer.

- **Camera permissions are enforced on every path, including the ones that only enumerated rooms.** `get_available_rooms` treated `camera_permissions IS NULL` as "every camera" while `check_camera_permission` treats it as a denial, so an account created outside the panel (the demo accounts, the panel-only `admin`) saw the full room list and the all-rooms fan-out tried each camera only to be refused. An unknown room returned `404` with the list of every real room code in `available_rooms`, which any logged-in user could ask for through `/api/cam/snapshot/<anything>`. Both are gone: NULL means no cameras, and the error no longer carries the list.

- **A truncated catalog no longer takes every page down.** An interrupted `pybabel compile` left `translations/en/LC_MESSAGES/messages.mo` at zero bytes, and every template rendering in English answered 500 with `struct.error: unpack requires a buffer of 4 bytes` — the admin panel was down while the Russian interface kept working and hid the cause. The app validates each catalog at startup and moves an unusable one aside (`.mo.broken`), so the language falls back to English text instead of failing; both deploy scripts now treat a missing **or** invalid catalog as an error and recompile, because a zero-length file is invisible to an existence check.

- **Folder names in the search scope were invisible in the dark theme.** `.scope-folder-option` kept the light-theme colour `#444` on a `#2a2a2a` popover — dark grey on near-black. The dark theme sets `#e0e0e0` (white on hover) and lifts the empty-list note to `#999`.

### Security

- **An MCP server cannot carry a per-user answer.** MCP requests have no user identity, so a server whose reply depends on who is asking bypassed FLAI's own permission checks — with the camera MCP server enabled, any account could call `list_rooms`, `room_info` (which returned the camera's internal IP and RTSP URL) and `get_snapshot`. A server marked `user_scoped` now contributes no tools to the chat catalogue and its names cannot be resolved for a call; the camera server is configured that way, and the admin MCP tab has a **Chat** checkbox that writes the flag.

### Documentation

- **ADMINISTRATION.md** (and its Russian twin) documents the MCP tab; the READMEs' "What's New in v12.9" carries the release's five headline changes with links to their owner documents, and the two Russian quotes that had leaked into `AGENTS.md` and `CHANGELOG.md` were replaced with English descriptions.

- **ARCHITECTURE.md**, **TASKS.md**, **README.md**, **DEEP_ANALYSIS.md** and **ROADMAP.md** (and their Russian twins) now describe the v12.9 engine: the request kernel, the shared engine loop and sessions, tool roles, skills, MCP, the capability manifest, the plan-as-a-tool planner, the research step and the depth profile. CONFIGURATION.md documents the new keys and the completed "everything in the panel" rule, including the bootstrap set and the test that enforces it.

## [v12.8] — 2026-10-30

### Changed

- **Service and model audit: Whisper 1.10 with large-v3-turbo, pinned runtimes** — the ASR image was a year behind (v1.9.1 of 2025-07 → **v1.10.0** of 2026-08) and ran `medium`; `large-v3-turbo` transcribes the same 12-second clip in **4.1–4.3 s instead of 5.2 s** (RTF 0.33 vs 0.42) and is more accurate. The GPU profile now uses the `-gpu` tag — the plain image has no CUDA libraries, so the previous `ASR_DEVICE=cuda` on it would have failed. The image grows to 8.19 GB and its first start downloads ~1.3 GB (it pulls pyannote for diarization), so the health start period is 300 s. The LTX pipeline is pinned to the commit the running image was built from (`4b2d053`, package 0.1.2), Kokoro to `0.9.4`. Piper cannot move past 1.2.0: 1.8.0 is GPL-3.0-or-later and copyleft is forbidden, so the MIT version stays. stable-diffusion.cpp is 109 commits behind upstream and still built from a floating clone — recorded as the remaining upgrade item. Docs: `docs/UPGRADES.md` (+ ru), `docs/VOICE.md` (+ ru).
- **Security updates across the shipped stack** — Pillow 12.3.0 → 13.0.0 (CVE-2026-112390, CVE-2026-112396, CVE-2026-112899 and the rest of the October batch reachable through uploaded images, document scans and PDF page renders), python-dotenv 1.0.0 → 1.2.4 (CVE-2026-28684), urllib3 2.7.0 → 2.8.0 (CVE-2026-97687/97688/97689 on every outbound HTTP call) and Werkzeug 3.1.8 → 3.1.9 (CVE-2026-102598). PostgreSQL 18.4 → 18.6 and Crawl4AI 0.9.4 → 0.9.5 follow; Redis moves to 8.4.7 because the 8.4.8 fix has no published image yet. The gate — image upload and resize, PDF page render, document import, web search, the crawler sidecar and a full queue run with an image generation — is green on the live instance. Details → `docs/UPGRADES.md`.
- **A spent thinking budget ends with a sentence** — the reasoning `llama-server` command now carries `--reasoning-budget-message`, so a model that runs out of thinking tokens is told to answer instead of being cut off mid-thought.
- **Prometheus metrics and the v267 image everywhere** — every generated `llama-server` command now carries `--metrics`, so each backend exposes prompt/token and timing counters on its own port inside the Docker network. `deploy.sh`, `deploy-ru.sh` and both READMEs pin llama-swap v267 (b11889) instead of v255, so a fresh deployment no longer disagrees with the compose files; the CUDA 12.x waiver path (`NVIDIA_DISABLE_REQUIRE=1` for drivers 12.2–12.7) was re-verified against the new image, which still ships the CUDA 12.8.1 runtime.
- **llama-swap v267 with llama.cpp b11889** — the model server moves from v255/b10991 to v267/b11889 (the v267 image bundles b11889, the closest published build to the audited b11898). The gate on the new build is green: multimodal answers, reasoning with the thinking budget, web-search tool calls, `/v1/chat/completions`, a full task run and an unchanged RAG evaluation. MTP draft does not apply: the active reasoning model reports `supports_mtp = false`.
- **Qdrant 1.20 and the serving runtime move up** — Qdrant (server and client) goes 1.19.0 → 1.20.0, gunicorn 26.1.0 → 26.2.0 and python-docx 1.1.0 → 1.2.0. The volume was backed up first; every collection came back green with its points intact and the RAG evaluation reproduces the Phase 0 baseline exactly (hit@20 0.900, MRR 0.688, nDCG@20 0.765, p50 39 ms), a DOCX imports and previews correctly, and the service answers under the new gunicorn. Details → `docs/UPGRADES.md`.
- **Memory extraction follows the message's language and survives short answers** — the extraction used the account's UI language, so a Russian message on an English account went through the English prompt and the model answered `[]` for a clear personal statement; the prompt language is now detected from the message, which also keeps the stored facts in the language lexical recall searches. The interrupt check was every 20 chunks (unreachable for a short answer) and is now throttled to twice a second; the client's loop guard still holds back 1500 characters, so a run that has started finishes its ~3 s, while the gate keeps it from starting during a conversation.
- **Memory extraction yields to any user request** — it already ran on the background queue, but nothing stopped it mid-generation and a waiting slow-queue task did not block it. It is now the lowest-priority job in the system: every chat or API request refreshes `memory_extract:interrupt` (`MEMORY_EXTRACT_QUIET_S`, 45 s), the extractor checks it between streamed chunks, and an interrupted run writes nothing and returns its task to the head of the queue, resuming after the quiet window. The background queue also gates on the slow queue, so a queued video or image request always goes first.
- **Memory can be consolidated and measured** — `flask memory-profile --user X [--apply]` rewrites the stored facts into one compact block (the only place where duplicates and contradictions are resolved once instead of on every request; the block is a `kind=profile` fact and leads every recall), and `flask memory-eval --user X --dataset q.jsonl` scores recall the way `rag-eval` scores retrieval: hit@k, MRR, injected facts and latency, with `--no-profile` to keep the always-injected block from saturating the metric. On a CPU-only host the extraction is disabled by default (`SLM_AUTO_EXTRACT=auto`): one call is ~30 s of the model chat is using, so `on` forces it and `off` disables it, while the explicit "remember this" path keeps working. Measured on a five-question set over a live profile: hit@5 0.8, MRR 0.7, 1.6 facts per question, p50 4.5 ms.
- **Long-term memory extracts facts with the model instead of a regex** — measured on the live instance, the rule-based extractor produced **zero** facts from 30 real messages (it only matched explicit first-person statements), while the history import stored every user message verbatim, so the store held arithmetic tasks and image prompts and recall returned them at 0.63 for "do I like apples?". Extraction now runs on the background queue (idle only, under the GPU lock, on the already-resident multimodal model) with a strict JSON schema; questions, low-confidence guesses and duplicates never reach the store, and a personal-marker prefilter decides whether the call is worth making. Facts carry `kind`/`confidence` in the wrapper's own SQLite (the daemon accepts a metadata field and never persists it), the newest `kind=profile` facts are injected on every request regardless of query wording, and other facts only above `SLM_MIN_RECALL_SCORE` (0.5). `flask memory-report --user X --query "…"` shows the store and what would be injected; `flask memory-purge --user X --source auto_import [--yes]` removes the raw imported messages. Docs: `docs/MEMORY.md`, `docs/CONFIGURATION.md` (+ ru). Tests: `tests/test_memory_facts.py`, `tests/test_context_assembly.py`.
- **VRAM footprints are measured, and co-residency is a measured decision** — the KV cache cost now comes from the model's own GGUF shapes (`blocks × kv_heads × (key + value) × bytes`, scaled by the cache type) instead of a per-module constant: on the live 16 GB card the reasoning model needs 0.022 MB/token and the multimodal one 0.0396, where the constants said 0.08 and 0.10 — +1.4 GB and +2.0 GB of phantom VRAM that could turn "fits on the GPU" into "partial offload" on an 8 or 12 GB card. The admin Models tab and Model Hub verdicts use the same number, prefer a real measurement when one exists for that model and window, and an oversized context now reports the largest window that still fits (`ctx_recommended`) instead of calling the model impossible — on a CPU-only host the same KV cache is budgeted out of RAM. `flask vram-probe [--peak] [--store]` measures a model (weights, vision encoder, KV, prefill peak) and `flask vram-plan --module X` prints what would be evicted without touching the card. `ensure_vram_for()` keeps the residents that still fit next to the new model and evicts the least recently used ones one at a time (`VRAM_CO_RESIDENCY=auto|off`, `VRAM_HEADROOM_MB`), so a RAG search no longer throws the chat model out of VRAM: measured 7 648 MB chat model + 1 209 MB embedding + 1 200 MB headroom against 16 311 MB. Docs: `docs/VRAM_MANAGEMENT.md`, `docs/CONFIGURATION.md` (+ ru). Tests: `tests/test_vram_probe.py`, `tests/test_vram_estimate_module.py`, `tests/test_autofit_context.py`.
- **A RAM guard for the services that are not llama models, and Whisper on the GPU as an option** — Whisper, SLM, Postgres, Kokoro and the reranker are always resident and llama-swap knows nothing about them. `ensure_ram_for(service)` checks a per-service RAM budget (`WHISPER_RAM_MB`, `SLM_RAM_MB`, `POSTGRES_RAM_MB`, …) and, when the host is short, unloads the idle llama models first (their weights are in VRAM on a GPU host, so the RAM is page cache); if that is not enough it returns `False` with a recorded reason and the transcription path shows a translated sentence instead of starting a swap storm. `--profile with-whisper-gpu` (with `--profile with-tts-*` for the TTS backend) plus `WHISPER_GPU=true` moves transcription to the card: the request takes `_gpu_lock`, calls `ensure_vram_for("whisper")` with `WHISPER_VRAM_MB`, and the ASR container counts as a resident VRAM consumer whose eviction is a restart (only that releases its CUDA context). Docs: `docs/VRAM_MANAGEMENT.md`, `docs/VOICE.md` (+ ru). Tests: `tests/test_ram_guard.py`.
- **Partial offload is budgeted against RAM, not only VRAM** — when the card cannot hold every layer, the rest lives in RAM and is read on every forward pass, and nothing checked that: `compute_llamacpp_config()` degraded `ngl` by VRAM alone. `estimate_cpu_ram_mb()` (weights left on the CPU + 400 MB) now adds a warning to the generated config (shown in the admin panel) when the CPU part exceeds free RAM minus 1 GB, and `ensure_vram_for()` refuses the load when it does not fit at all — otherwise the model pages weights from disk (10–100× slower) or dies on the KV allocation. A model that is already loaded is never rejected. Docs: `docs/VRAM_MANAGEMENT.md` (+ ru). Tests: `tests/test_vram_probe.py`.
- **A card that holds everything keeps the reasoning model warm** — `_gpu_models_coexist()` checks the three footprints plus the headroom: on 16 GB (7 648 + 11 577 + 1 209 > 16 311) the reasoning model keeps its 10 s TTL and yields the card, on a 24 GB card its TTL becomes 0 and an answer no longer costs an 11.6 GB reload. Explicit unloads before video and image generation still apply, so the arbiter keeps control.
- **A CPU host with RAM to spare keeps both models resident** — the CPU policy set the reasoning TTL to 0 when the two models fit, but the `llm_fast` group still swapped them on every request, so the TTL bought nothing. The group is now emitted with `swap: false` in that case too (the same rule that decides the TTL), so alternating chat and reasoning questions stop reloading 11+ GB from disk; when the RAM cannot hold both, the swap stays and llama-swap remains the guard. Docs: `docs/VRAM_MANAGEMENT.md` (+ ru). Tests: `tests/test_llama_swap_config.py`.
- **Whisper got the cores it needs** — measured on the live stack, 12 s of speech took 11.7 s to transcribe on the two-core limit (RTF ~0.95, slower than real time) while the host has 12 cores and the queue serialises transcriptions anyway. The container now has 6 cores / 3 GB: the same clip takes **5.2 s** (RTF 0.42). Piper measured 2.0–2.5 s for the same audio; neither it nor Kokoro belongs on a GPU, and the Whisper GPU path (CUDA build, NVIDIA runtime, routing through the GPU queue) is documented as an opt-in for long recordings only. Docs: `docs/VOICE.md` (+ ru).
- **One arbiter for what stays resident** — measured live, the `llm_fast` llama-swap group swapped its members by default, so an embedding request evicted the resident chat model even when both fit: the group and the co-residency decision disagreed, and the RAG-search win was not real. On a GPU host the group is now emitted with `swap: false` and `ensure_vram_for()` alone decides (measured footprints, headroom, LRU); embeddings go through the same VRAM check as chat and reasoning instead of relying on the eviction. On a CPU host the swap stays, because there is no VRAM accounting and one-model-at-a-time is the only guard against loading two models into RAM. Live after the fix: embedding + multimodal coexist (`1 209 MB fits next to ['multimodal']`), and a reasoning request evicts only the chat model while the small embedding model stays (`11 695 MB fits next to ['embedding']`). Docs: `docs/VRAM_MANAGEMENT.md` (+ ru). Tests: `tests/test_llama_swap_config.py`.
- **Model TTLs follow the platform, not the GPU** — on a GPU the reasoning model unloads after 10 s idle because it must yield VRAM to the chat model; on a CPU-only host there is nothing to free, so that TTL only bought a reload: the reasoning model now stays resident when the RAM can hold it next to the chat model with a 4 GB reserve (`CPU_RAM_RESERVE_MB`), and releases it after `CPU_REASONING_TTL` (60 s) when it cannot — the `llm_fast` group already swaps the three models, so a resident reasoning model never blocks the chat model, it only makes it reload its own small weights. The embedding model also stays resident on CPU (0.6 GB, used on every search), and an admin-set `ttl` still wins everywhere. Docs: `docs/VRAM_MANAGEMENT.md`, `docs/CONFIGURATION.md` (+ ru). Tests: `tests/test_llama_swap_config.py`.
- **The reasoning prompt is a system turn plus a user turn, and the summary left the request** — the prompt was one `user` message with the question above the transcript, so the model read the question first and the evidence it had to ground sat mid-prompt; it is now a `system` message (rules, role, date, skills) and one `user` message with the context first and the question last. The rolling summary used to be regenerated inside the request that overflowed its history — the multimodal model was loaded, the summary written, then the reasoning model loaded, a second model swap on the critical path; the request now reads the stored summary and queues the refresh as idle work (`session_summary_task`, one per session, under the GPU lock). The Model Hub also reads the KV shapes from the repo's `config.json` or the GGUF header before download, so a not-yet-downloaded model is estimated with its own 0.0396 MB/token instead of the 0.10 module constant. Live check: a reasoning answer with the new layout returned the correct arithmetic (1 582-token prompt, 1 141 tokens of context, 2 SLM facts). Docs: `docs/CONTEXT.md`, `docs/VRAM_MANAGEMENT.md` (+ ru). Tests: `tests/test_context_assembly.py`, `tests/test_vram_estimate_module.py`.
- **Context assembly keeps the prefix cache and the answer** — three changes to how a prompt is built. The recalled long-term facts moved behind the transcript: the fact set changes with every query, and anything after it lost its llama.cpp prefix cache each turn, so the whole history (~5k tokens) was re-processed. The relevance score left the chunk headers (`[Source: file (score: 0.42)]` → `[Source: file]`) — it cost tokens and invited the model to interpret a number it cannot use. And the chat model is no longer reloaded inside the reasoning task: `_cleanup_vram_after_task()` already restores it in the background, while the synchronous call held the slow-worker slot for 5–10 s after the answer had been delivered. Docs: `docs/CONTEXT.md` (+ ru). Test: `tests/test_context_assembly.py`.
- **The lexical half of hybrid retrieval is BM25 over lemmas** — `ts_rank_cd` scored term coverage without IDF or length normalisation, so a rarity gate dropped common words, prefix queries compensated for the stemmer and a title bonus stopped small talk from outranking a resume. The mirrored chunks now carry a `lemmas` array (pymorphy3) and are scored with BM25: on two 30-question sets (generated and paraphrased) the fused MRR rose 0.688/0.653 → 0.802/0.811 and nDCG@20 0.765/0.742 → 0.872, while dense alone already beat the old fusion (0.787/0.786) and a Qdrant-native BM25 without lemmatization came last (0.569/0.500). Existing chunks are lemmatized with `flask rag-lemmatize-chunks --user <login>`. Docs: `docs/DOCUMENTS.md` (+ ru). Tests: `tests/test_rag_bm25.py`, `tests/test_rag_hybrid.py`.
- **The image installs a locked set of 88 packages** — `requirements.lock` is generated from the rebuilt image and is what the Dockerfile installs; `requirements.txt` and `pyproject.toml` remain the human-edited manifests. `python:3.11-slim` and the SearXNG image are pinned by digest, so a floating tag can no longer change the build under the project's feet. Details → `docs/DEVELOPMENT.md`.

### Added

- **Video generation ships two backends: LTX (fast, 10 s) and Wan 2.2 5B (quality, 5 s)** — `VIDEO_BACKEND=ltx|wan` selects one container behind the same `POST /v1/video/generations` contract, so the queue, the VRAM gate, image-to-video and the chat UI are shared. LTX stays the default (768×512×240 @ 24 fps, 8 steps, measured 3 057 MB peak, 8/10 GB cards capped at 512×512×120). Wan runs inside the existing sd.cpp container on the Apache-2.0 Wan 2.2 TI2V 5B Turbo Q4_K_M: 832×480×121 @ 24 fps, 4 steps, CFG 1.0, Euler, flow-shift 3.0 — **209 s and 15 340 MB** on the live 16 GB card — **recommended from 24 GB VRAM**, where the clip no longer competes for every last megabyte. sd.cpp writes avi/webm only, so the wrapper converts the clip to mp4 with the ffmpeg added to the image; diffusion-only checkpoints need `--diffusion-model` (`-m` fails with «get sd version from file failed»), frames must be 4n+1 and sides multiples of 32, so a 10-second request is cut to 121 frames with a visible notice and the parameter templates ask for the backend's own resolution set. The footprint is a calibrated formula (9 800 MB base + 0.1075 MB per latent unit, fitted to the measured run); below 12 GB the umt5 encoder is streamed from RAM (`--offload-to-cpu`) and the same clip needs ~9 GB, so 8/12 GB cards step through 640×384×121 → 512×288×121 → 512×288×49 instead of failing. Wan's own `sd-cli` is one-shot, but `unload_video_pipeline()` still unloads a resident LTX pipeline before the gate — a back-to-back LTX→Wan run otherwise leaves it loaded; the `flai-ltxvideo` base CUDA context survives `/v1/unload` and is covered by the margin. CPU hosts get a localized refusal: measured **98 s and ~12 GB of RAM for a single 256×192 second**, and 512×288×49 exceeded a 12 GB cap and pushed a 30 GB host to 3.3 GB free; `WAN_VIDEO_ALLOW_CPU=1` opts in. Deploy: `--with-video` / `--with-video-wan` are mutually exclusive and write `VIDEO_BACKEND` into `.env`; the same key saved in Admin → Settings switches the backend without a restart (`_refresh_backend()` re-reads the wrapper URL, model and timeout on every request). Wan uses a 100 MB VRAM margin against a 500 MB desktop reserve instead of LTX's 1 GB, because its estimate is a measured peak and already sits above it — with 1 GB the measured 15 003 MB clip would be refused on the 16 GB card that runs it. WanGP was evaluated and rejected — its Community License 2.0 is non-OSI and forbids embedding in a paid product. READMEs and docs now state measured RAM/VRAM per profile (Piper ~0.5 GB, Kokoro 1.6 GB idle / ~4.5 GB warm, LTX 3.1 GB VRAM, Wan 15.0 GB / 9.0 GB offloaded) and per GPU tier. Docs: `docs/VIDEO.md`, `docs/VRAM_MANAGEMENT.md`, `docs/CONFIGURATION.md`, `README.md` (+ ru). Tests: `tests/test_video_backends.py`.
- **Dependency audit and image scanning in CI** — a `pip-audit` job audits the locked set, and Trivy scans the pinned PostgreSQL, Redis and Crawl4AI images for HIGH/CRITICAL findings that have a fix.
- **v12.8 baseline** — the RAG evaluation numbers (hit@20 0.900, MRR 0.688, nDCG@20 0.765 at p50 39 ms), chat throughput (43.4 tok/s reasoning, 28.4 tok/s multimodal) and the model set are recorded in `docs/UPGRADES.md`, so the Phase 2 gate has something to compare against.
- **Room cameras on room-snapshot-api v1.3** — every REST and MCP call carries the shared `API_KEY`, room labels follow `Accept-Language`, snapshots are revalidated with `ETag`/`304`, one parallel request captures all previews, and the admin Cameras tab reports the MCP tool list. The room import sends the key and the language too, so Sync no longer silently returns zero cameras on a v1.3 service. Docs: `docs/CAMERA.md` (+ ru); Compose: `services/room-snapshot-api/docker-compose-local.yml` (REST 5005, MCP 5006).
- **A single document corpus for chat, deep analysis and tasks** — the Documents-panel ticks (individual files, folder checkboxes, and the **Unfiled** root group) are the corpus for ordinary chat RAG, 🔬 Deep Analysis and task `doc_ids`. The 🔍 scope mirrors those ticks live: a folder is checked when all its documents are, shows the **indeterminate** state when only a part is, and a click ticks or clears the whole group; upload dates narrow the selection immediately and there is no **Apply** step. The compact chip shortens a long folder name but never the document count (`📄 documents (7)` / `📁 Kitchen · 📄 documents (7)` / `📁 folders (2) · 📄 documents (3)`). Nothing ticked means all documents; a task with no attachments searches all of them instead of an empty scope; a document attached to a 🔬 message is saved and joins the corpus. Turning the toggle off no longer clears the selection. Docs: `docs/DOCUMENTS.md`, `docs/DEEP_ANALYSIS.md` (+ ru).

### Fixed

- **CI runs the forked suite again: pytest 9.2 broke the forker** — pytest 9.2.0 adds `TestReport._id`, a `NodeId` object, and `pytest-forked` 1.7.5 marshals every report the child sends back; `marshal.dumps` rejects the object (`ValueError: unmarshallable object`), the child dies and the runner reports `EXITED with status 3`. Because the failure is in the forker and not in a test, **every** one of the 3003 tests failed: 2992 failures, zero passes, and the job burned 69 minutes before exiting. It had been red on all 169 GitHub runs since at least v12.6. Reproduced in a throwaway environment (pytest 9.2.0 → 1 of 1 tests fails; 9.1.1 → passes, also under `--cov`); the plugin's latest release is still 1.7.5, so the `[test]` extra now pins `pytest>=9.0.3,<9.2` with the reason inline.
- **A question about the user's own records goes to documents, not to memory** — measured on the live instance, a request to list every change that added an IP address to the exclusions was classified as `[-HISTORY-]` and then `[-REASONING-]`, and both categories skip retrieval, so the model answered from its weights while the indexed files held every record. Category 5 and the ACTION TIME section now state that extracting facts from uploaded documents is `[-RAG-]` even for past events, and the router digest carries the user's document library (count + the five newest file names). A/B against the live model: 3 of 3 record-extraction phrasings flipped from `[-HISTORY-]` to `[-RAG-]`, ambiguous ones (a request for all January records, or for what was worked on in September) follow the library hint, and history, camera, image, reasoning and search classifications are unchanged. Tests: `tests/test_router_documents_hint.py`.
- **Deep analysis refuses to start silently** — with the toggle on and nothing to analyze (no corpus, no image, no attached document) the message was sent as an ordinary chat while the checkbox was quietly cleared, so the user never learned that the analysis had not run. The send is now refused with a localized notice and the toggle stays on; a voice message whose corpus disappeared before the transcription lands says the same instead of only un-checking the toggle. Docs: `docs/DEEP_ANALYSIS.md` (+ ru).
- **The selected corpus reaches deep analysis and tasks even when the Documents panel was never opened** — the selection travelled through the hidden `#rlm-docs` select, whose options are built only by the Documents panel; the search-scope popover (v12.8) can pick whole folders straight from the chat, so the radio list stayed empty while the chip said “documents (12)”. A 🔬 message then silently un-checked the toggle and went out as ordinary chat, and a task was queued with `doc_ids = []`, which means “search every document”: measured on the live instance, both submits of one session carried an empty corpus while the folders were ticked. The corpus now lives in one place (`rlmSelectedDocs`, read through `window.getSelectedDocIds()`) and the hidden select is gone; the dead `applyCorpusFilter`/`corpusGroupNames` leftovers of the removed Apply step went with it. Tests: `tests/test_chat_scope.py`, `tests/test_tasks_ui.py`.
- **The image scan and the dependency audit run again** — `aquasecurity/trivy-action@0.28.0` never resolved (the action's tags carry a `v` prefix), so all three scans failed in their setup step; the jobs now pin `v0.36.0` by commit, which is also the safer reference after the March 2026 Trivy compromise force-pushed 75 of its 76 tags. `pip-audit` flagged the `setuptools` 79.0.1 that ships with `python:3.11-slim` (PYSEC-2026-3447, GHSA-xmj3-9gf7-h52w); the lock now pins 84.2.1 and the image install upgrades it. The three pinned images are scanned as a report (`exit-code: 0`): both newest upstream tags carry hundreds of fixable HIGH/CRITICAL findings that only their own rebuild can close (measured 2026-10-28: postgres 3/26, crawl4ai 49/324, redis clean). Docs: `docs/UPGRADES.md`, `docs/DEVELOPMENT.md` (+ ru).
- **The camera modal shows the native frame and refreshes the thumbnail** — the batch previews are 384 px, so reusing one in the overlay looked thumbnail-sized; the modal now requests `?full=1` (native 1920×1080), fills the overlay immediately, and writes the loaded frame back to the table and its cache, so the next open starts sharp.
- **The demo pages name their video backends and log in as admin** — the injected café clip is labelled Wan 2.2 and the Mars/image-to-video clips LTX instead of `injected`; the GPU-memory errors and the “videos not created” summary are gone from the Mars task; the admin demo login shows `admin` (the chat demo keeps `user`). Guards in `tests/test_demo_content.py` and `tests/test_demo_pages.py`.

## [v12.7] — 2026-10-26

### Added

- **Offline interface demo** — four self-contained pages (`docs/demo/chat-ru.html`, `chat-en.html`, `admin-ru.html`, `admin-en.html`) show the real chat and the real admin panel without a server: download one file, open it, and a pre-filled login screen leads into an interface where every conversation, document, task and admin table is already rendered. The pages are rendered from the real templates, CSS and JavaScript; the API answers come from a captured snapshot; an offline shim answers every request and turns each mutating action into a demo notice while the theme switch, the phone layout and navigation keep working. `python -m demo.capture` drives a running instance with throwaway accounts, `python -m demo.build` regenerates the pages deterministically, and `tests/test_demo_pages.py` fails when a committed page no longer matches the sources. Details → `docs/DEMO.md`.
- **Backups tab and admin buttons** — the backups table carries the same dashed column separators as the Users table and lists «Created» before «Filename» (the phone cards follow the same order); the «Create backup» button sits on the refresh button's line instead of 10 px lower (the `.btn-primary` top margin leaked in from the branding form); and every admin action button — the refresh buttons, logo upload, search, save changes, add user — now darkens on hover instead of switching hue, with `.btn-primary` darkening its own green. The backup type («Users only» / «Full») is plain text: the coloured pills competed with the row's action buttons. On a phone each backup keeps every desktop column in the desktop order (№ · Created · Filename · Type · Size · Actions) and the card no longer widens the page, while the «Download» link centres its label like the adjacent buttons. The Users tab's «Change» and «Delete» buttons gained the same darkening hover, so no admin button falls back to a dead pointer.
- **Hybrid retrieval is on by default; reranked scores stop fighting the relevance threshold** — the lexical half now receives every content word of the query (`_lexical_terms` kept only proper nouns, so the rarity gate saw one common term and silenced the lexical search for exactly the person-centric questions hybrid exists for); on the 22-question set that measured MRR 0.640 → 0.744 and nDCG 0.879 → 0.965. After reranking, `rag.search()` keeps each chunk's own cosine score, so the caller's absolute threshold no longer discards everything but the top one or two (live: 2 of 20 chunks, 1046 chars, a single employer in the answer). Defaults chosen by measurement: `RAG_HYBRID_ENABLED=true` (20-chunk chat window hit 0.909 vs 0.864, MRR 0.744 vs 0.688, nDCG 0.965 vs 0.751; 5-chunk task/tool window hit 0.864 vs 0.727, nDCG 0.815 vs 0.688) and the reranker off (it helps only the 5-chunk window, 0.831 vs 0.815, while lowering the 20-chunk nDCG to 0.922 and costing ~280 ms). The chat and task context builders no longer cut the retrieved list at fifteen chunks: retrieval already bounds it (top_k plus coverage) and the token budget trims the prompt, while the cap dropped the tail of a document's own chunks — on a resume that was the current employer; with the cap gone the resume-scoped answer gained Sarov, Nizhny Novgorod and two more employers. Docs: `docs/DOCUMENTS.md`, `docs/RAG_EVAL.md`, `docs/CONFIGURATION.md`, `docs/CONTEXT.md`, the README search guide (`README.md`, `README-ru.md`) (+ ru twins). Tests: `tests/test_rag_defaults.py`, `tests/test_rag_module.py`, `tests/test_queue.py`.
- **The Model Hub type filter lists rerankers** — the «Model types» row offered reasoning, multimodal and embedding models only, although the classifier and the Models tab already knew the `reranker` type. The new 🎯 box filters them, a download lands in the reranker module, and fit estimation uses the reranker module instead of falling back to reasoning. Test: `tests/test_reranker_module.py`.
- **Model Hub and Users fit a phone** — the context row keeps its caption, slider and value field on one line (the caption shortens to «Context» on a phone so the slider is not squeezed into a stub), the value field is wide enough for a seven-digit window instead of clipping a six-digit one to four visible digits; the fit verdict (`GPU`, `GPU+CPU`, `Impossible`) leads its own line and may wrap, and every card cell now sizes itself — the desktop percentage widths (10/14/20 %) still won by specificity, collapsing the size cell to 6 px and the verdict to three lines — so neither the labels nor the footprint push the card and the page sideways; the results table became one card per file, the «Search» button is the same height as the download buttons, and the results area runs all the way to the footer and the page title's spacing is halved (the browser's default h2 margin over the container padding and the 30 px gap below used a whole phone row) (the tab, container and page bottom paddings added up to a button-height gap) (name, then footprint and fit, then the action) instead of a 680 px-wide sideways viewport. The Users tab dropped its deliberate `min-width: 800px` scroll: every user is a card whose cells carry their own localized heading (`data-label`, added in `admin.js`), with the login acting as the title and the delete button closing the card. Tests: `tests/test_js_signatures.py`, `tests/test_admin_mobile_tables.py`.
- **Admin Models and Settings follow the phone layout** — the reranker card now shows translated labels (`Reranker`, `Cross-encoder reranking`, `Candidates to rerank` were read through `t()` but missing from `TRANSLATIONS`), opens with the legacy file already selected instead of an empty dropdown (an unset row adopts it once), and lays its fields out in the same full-width `.chunks-config` row as the Chunks card. In Downloaded models the hub marker keeps its own fixed column before the size, so every footprint starts at the same x. In the Settings tab the four-column table becomes two columns and two rows per setting (variable over description, input over default with its reset button) with the header repeating the same grid; rows hidden by the search keep `display:none`. In the chat the search scope moved in front of the Deep-analysis toggle, and on a phone it is a pair of emoji with the analysis wording hidden. Tests: `tests/test_admin_mobile_tables.py`, `tests/test_reranker_module.py`, `tests/test_chat_scope.py`.
- **Mobile admin: Cameras and Backups no longer scroll sideways, and the hub badge is translated** — both tables were wider than a phone viewport and the tab itself scrolled horizontally. Each row is now a card: a camera card keeps the number, the enable checkbox, the code and the room on one line and shows the preview below (16:9, full width), a backup card keeps every desktop column in the desktop order instead of scrolling sideways. The `Model Hub` marker in the Downloaded-models list read a key that was never exposed to the script (so the Russian profile showed the English text) — it now uses the short, translated label. Tests: `tests/test_admin_mobile_tables.py`.
- **The reranker is a regular module with a selectable model** — the Models tab rendered a hand-written card with two switches and a hardcoded file (`llama_swap_config.RERANKER_PATH`), and its `Reranker` heading stayed English in the Russian profile because the msgid had been dropped from the catalogs. It now renders like the Embedding card: a model dropdown (GGUF files of type `reranker`), the real metadata read from the GGUF header instead of the invented `BGE Cross-Encoder / ~560M / Q4_K_M / 8192` block, and one Save button that stores both the `model_configs` row and `RAG_RERANK_ENABLED` / `RAG_RERANK_CANDIDATES` / `RAG_RERANK_TIMEOUT`. The type is a first-class classifier result (`reranker`), recognised from the model's own name and architecture — a renamed file still lands in the card, and chat cards no longer offer a cross-encoder. `llama_swap_config` builds the `cpu_only` entry from the chosen file (legacy path as the fallback), so an installation that never picked a model keeps working. A CPU-only reranker is excluded from the VRAM/dry-load path like the embedding module. Details → `docs/MODELS.md`; tests: `tests/test_reranker_module.py`, `tests/test_llama_swap_config.py`, `tests/test_model_hub_client.py`.
- **Admin Models tab: the Reranker card follows the other module cards** — the section was untranslated in the RU profile (the msgid had been dropped from the catalog and only an obsolete entry remained, so the header stayed English) and its Save button sat inside the parameter grid, where the shared `flex: 1` + `width: 100%` rules stretched it across the whole card. The button now lives in a `.model-actions` row like every other card, the checkbox keeps its own size, and the model footprint is a description line. `RAG_RERANK_ENABLED` / `RAG_RERANK_CANDIDATES` are saved by the same button.
- **Personal data removed from the repository** — documentation, code comments and test fixtures referenced the author's login, resume entries, employers, cities and queries. Everything is replaced with fictional examples: `--user <login>`, `demo`, `"login": "demo"`, the fictional company Alfa LLC and the cities Tver and Pskov. The stemmer notes in `modules/rag.py` and `app/utils.py` now describe the mechanism without a real name (and those comments are English again). The CPU reranker's footprint is documented in the system requirements (README, both languages), `docs/MODELS.md`, `docs/VRAM_MANAGEMENT.md` (the `cpu_only` group) and its three settings in `docs/CONFIGURATION.md`: ~0.42 GB on disk and about 0.9 GB of RAM while resident (measured RSS), no VRAM.
- **Admin Monitoring tab** — a new tab between «Users» and «Model Hub» charts eight metrics for one user or all users over 1 h / 6 h / 24 h / 7 d / 30 d: storage (used / limit / percent plus history), sessions, messages, tasks, outgoing tokens, incoming tokens, files and documents. Tokens are chat + task steps + planner/revisions (parity with the Users tab); documents follow the Documents-panel definition; a document attached in chat counts in both Files and Documents. Charts are hand-written SVG bar charts (no chart library, no CDN) with round axis ticks (1/2/2.5/5/10 ladder) on a dense two-direction grid, buckets are UTC and labels use the browser time zone. Storage is sampled hourly into `storage_snapshots`; everything else is aggregated on demand with one bounded query per source and cached in Redis for 60 s (`GET /admin/api/monitoring`). Details → `docs/MONITORING.md`, `docs/MONITORING-ru.md`.
- **Per-user storage limits and readable column separators in the Users tab** — the «Storage» cell now carries an editable limit field (MB): a value saves through `PUT /admin/api/users/<login>` (`storage_limit_mb`), an empty field clears the override and the user falls back to `MAX_UPLOAD_STORAGE_MB`. The override lives in `user_storage.limit_bytes` (included in full backups, erased with the account) and is enforced by `check_upload_quota()` for every upload path — documents, chat attachments and task media. The Monitoring storage card sums the effective limits. Users table columns are separated by thin dashed lines (light and dark theme). Tests: `tests/test_storage_limits.py`.
- **Search scope (metadata filters)** — the chat can restrict retrieval to a folder and/or an upload-date range (both ends inclusive). The scope is resolved to document ids in PostgreSQL before the request is queued, so re-queued tasks keep their scope, moving a document between folders applies immediately, and no payload change or re-index is needed. A scope that matches nothing returns nothing instead of silently searching the whole corpus; a document attached to the message is always part of the context; the file-coverage pass is limited to the same scope. The period is the upload date. `POST /api/send_message` accepts `filter_folder` / `filter_from` / `filter_to`; the public `/v1` API does not expose the scope yet. README (both languages) gained a «how to work with document search» section, `docs/DOCUMENTS.md` the semantics. Tests: `tests/test_rag_filters.py`, `tests/test_chat_scope.py`.
- **CPU cross-encoder reranker** — `bge-reranker-v2-m3` (Q4_K_M, ~0.42 GB) runs as a CPU-only llama-server registered by the llama-swap config, so it takes no GPU slot and never waits behind a chat request. The cpu_only group is `exclusive: false` + `persistent: true`; without that the reranker and the embedding model evicted each other on every query (3.5 s instead of 0.15 s). Scores arrive as raw logits and are sigmoided + scaled to the best candidate, otherwise the relevance threshold dropped every reranked chunk. Off by default (`RAG_RERANK_ENABLED`), `RAG_RERANK_CANDIDATES` defaults to 10: reranking 20 candidates pushed a block of valid entries to the end of the context and the answer regressed. Measured: nDCG@10 0.838 → 0.918 and MRR 0.646 → 0.742 on the mixed set, answers still 3/3, ~170 ms per query warm. Details → `docs/DOCUMENTS.md`, `docs/MODELS.md`.
- **Structure-aware chunking** — a third strategy (`structured`) splits on logical entries: a resume entry or a dated block stays in one chunk together with its closing date and city lines, and only a block larger than the chunk size falls back to the recursive splitter. Two entries never share a chunk, which is what counting questions need. Changing the strategy re-chunks on the next index; existing documents are re-indexed with `flask rag-reindex --user <login>` (old points are deleted first, so no orphans survive). Three real counting questions with the production `top_k=20`: dense answered 0/3, hybrid answered 3/3. On a synthetic 19-question set hybrid costs ranking quality (MRR 0.781 → 0.671), which is why it stays opt-in. Details → `docs/DOCUMENTS.md`; tests: `tests/test_chunk_structured.py`.
- **Hybrid document retrieval** — with `RAG_HYBRID_ENABLED` every chunk is mirrored into PostgreSQL (`rag_chunks`, generated `tsvector` with Russian stemming) and search runs two retrievers: Qdrant by meaning and full-text by terms, merged with reciprocal rank fusion. Lexical terms are chosen as proper nouns / Latin words, filtered by document frequency (ts_rank_cd has no IDF), matched by prefix (the stemmer can return different lexemes for different cases of one name) and boosted when the document title matches the query. On a 24-question set with personal documents hit@10 went 0.833 → 1.000 and nDCG@10 0.738 → 0.993 at p50 33 ms instead of 15 ms; end-to-end answer accuracy on counting questions went 0/3 → 1/3 (retrieval stopped being the bottleneck, chunking is next). Existing documents are mirrored with `flask rag-backfill-chunks --user <login>`. Config: `RAG_HYBRID_ENABLED` / `RAG_HYBRID_CANDIDATES` / `RAG_RRF_K`, also in Admin Panel → Settings. Details → `docs/DOCUMENTS.md`, `docs/RAG_EVAL.md`; tests: `tests/test_rag_hybrid.py`.
- **RAG quality harness** — `flask rag-eval` runs a fixed question set through the real search path and reports hit@k, recall@k, MRR, nDCG@k, latency p50/p95 and context size; `flask rag-eval-generate` builds such a set from a user's indexed chunks with paraphrased questions (chunk-level ground truth, so a small corpus cannot saturate the score). Reports carry the settings snapshot, which makes two runs comparable. Baseline on a 19-question set: hit@10 0.947, MRR 0.750, nDCG@10 0.800, p50 14 ms. Details → `docs/RAG_EVAL.md`, `docs/RAG_EVAL-ru.md`; tests: `tests/test_rag_eval.py`.
- **Admin Settings tab** — 139 of the 149 environment variables are now editable in the browser and stored in the `settings` table. Precedence is database > `.env` > built-in default, so an untouched installation behaves exactly as before; a saved value applies immediately, without a restart, and ↺ drops the override. Fields are grouped (Search and crawl, Documents and RAG, Tasks, Models and context, Media generation, Deep analysis, Voice, Memory and history, API, Cameras, Service, Debug) with a search box. Secrets (`QDRANT_API_KEY`, `HUGGINGFACE_TOKEN`, `CRAWL_API_TOKEN`) are never returned to the browser — only a mask. Every change is written to `settings_audit` (secrets redacted, pruned at 45 days); both tables are in full backups. `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, the folder paths, `HTTPS_ENABLED`, `FLAI_PLATFORM` and the developer debug flags stay in `.env` only. Details → `docs/CONFIGURATION.md`, `docs/ADMINISTRATION.md`; tests: `tests/test_settings.py`.
- **Internet request accounting** — every outbound call FLAI makes is now counted: each search (Tavily or SearXNG), each page downloaded for text extraction and each page a crawl fetched. The Users tab shows a month-to-date figure before the Tavily column (with a hint explaining the period), and Monitoring charts the same rows over 1 h / 6 h / 24 h / 7 d / 30 d. Rows live in `web_requests` (`user_id`, `kind`, `provider`, `request_count`, `occurred_at`) and hold counts only — no queries, no URLs. The table is included in full backups, pruned with the monitoring archive (45 days) and erased with the account (GDPR). Tests: `tests/test_web_requests.py`.
- **Monitoring history survives deletion** — deleting a chat session, clearing a chat, deleting a task or a document now writes a minimal entry to `monitoring_archive` inside the same transaction before the rows disappear, and every chart sums live and archived rows. The archive is pruned at 45 days, included in full backups and erased with the account (GDPR), like `storage_snapshots`. Monitoring therefore reports activity that happened, while the Users tab reports data that still exists.
- **Indexes for the monitoring queries** — `messages(timestamp)`, `tasks(created_at)`, `documents(uploaded_at)`.

### Fixed

- **The reasoning model finally knows the date** — `current_time_str` was passed to `format_prompt()` but no reasoning template used it, and `build_context_prompt()` deliberately drops message timestamps on the promise that the prompt carries the time, so questions about "today" or "this week" had nothing to resolve against. Both templates now print the current date and time.
- **The thinking budget no longer competes with the answer** — `--reasoning-budget` was a flat `ctx*0.4` (9 830 on the 24 576 window) while the prompt may already occupy 64 % of that window, so the remainder could go entirely to `reasoning_content` and the answer came back empty — the historical "Failed to get an answer from the reasoning model". The budget is now `max(1024, min(ctx*0.4, ctx − 64 %·ctx − 1500))`: 7 348 on 24 576, 1 450 on 8 192.
- **Trimmed history no longer starts with an answer** — the budget cut is made from the front, so the oldest kept message could be an assistant reply whose question had been dropped; such orphan answers are now discarded.
- **Deploy flags and the admin panel no longer contradict each other** — `deploy.sh` toggled `SEARXNG_URL`, `CRAWL_ENABLED`, `SLM_URL`, `KOKORO_URL` and `PIPER_URL` by editing `.env`, but those keys are editable in Admin Panel → Settings and the database wins over `.env`, so after an admin saved one the flag printed «enabled» and changed nothing. The script now asks the `settings` table first: a key without an override is written to `.env` as before, a key owned by the panel is left alone with a warning that points at the panel. `validate_env()` also checks the bootstrap keys (`UPLOAD_FOLDER`, `DOCUMENTS_FOLDER`, `BRANDING_FOLDER`, `HTTPS_ENABLED`, `FLAI_PLATFORM`, `DEBUG_JS`, `DEBUG_TRANSLATIONS`), `setup_dirs()` creates `data/branding`, `BRANDING_FOLDER` is documented in `.env.example`, and both READMEs list the «Working with document search» section in the table of contents. Docs: `docs/CONFIGURATION.md` (+ ru). Tests: `tests/test_deploy_scripts.py`.
- **The login screen names the action, not the field** — the heading and the submit button shared the `Login` msgid, whose Russian translation is the noun for a user name, so the same word labelled the input field, the button, the Users column and the admin modal titles; translating the button alone would have renamed the column too. The button now has its own key (`Log in`, the Russian imperative "sign in") and the heading reads `Sign in` (the Russian noun for "entry"), while the field label and every admin label keep `Login`. Both catalogs recompiled.
- **The multimodal validation alert is translated again** — `admin-models.js` asked for `multimodal_model_must_be_vision`, a key no template exposed (only an obsolete catalog entry had survived), so refusing a plain chat model for the multimodal module printed the raw key. The key is injected in both languages again, the hardware table's `CPU` label reads its own key instead of falling back to the raw string, and the catalogs were regenerated: two stale entries dropped, 93 obsolete blocks removed, `.mo` files recompiled. Tests: `tests/test_translations.py` (a new guard fails the build when a `t('…')` key has no template map entry).
- **The 30-day storage chart is no longer empty on a fresh install** — storage buckets were matched against their START, so a daily bucket opened at midnight ignored every snapshot taken during that day: with snapshots only for today the 30-day series was entirely `null` while the hourly ranges looked fine. Each bucket now reports the value as of the end of its window. Tests: `tests/test_monitoring_snapshots.py`.
- **Tavily quota lookups survive the edge WAF and no longer hammer it** — `api.tavily.com/usage` refuses a share of requests with an HTML 403 (measured: the same request alternates 401/403 even without a key), so the old policy of four retries 0.5 s apart usually ended in `unavailable` and the Users tab showed `?`. The lookup now backs off exponentially with jitter (five attempts, 0.8 s base, 8 s cap, 25 s wall-clock) and honors `Retry-After`; a live key answers in 1–5 s with `remaining=980, plan=Researcher`. Results are cached: an answered lookup for `TAVILY_ADMIN_CACHE_TTL` (300 s, keeping the Users tab and the profile popup current), an unreachable endpoint only for the new `TAVILY_NEGATIVE_CACHE_TTL` (60 s), so page reloads stop feeding the block. The cache key includes a hash of the key, so a replaced key never reads the old quota. Search through Tavily is unaffected. Tests: `tests/test_tavily_keys.py`, `tests/test_tavily_key_routes.py`, `tests/test_admin_users_columns.py`.
- **The Users tab documents counter matches the Documents panel** — it filtered `file_ext IN ('.pdf', '.doc', '.docx', '.txt')`, so images and every other format were invisible; it now counts every `documents` row, exactly like the panel and the Monitoring tab.

## [v12.6] — 2026-10-22

### Added

- **Document preview** — clicking a document card in the Documents tab opens a read-only preview in the main window: the header shows «Preview: <name>» (ellipsized), the «Messages» counter is hidden, and the only action is 💾 Save (download the original with its current name). PDF and images render inline in an iframe/img; plain text is shown as-is; DOCX/ODT/RTF/EPUB are converted to text and labelled «Extracted text»; other formats get a localized «Preview is not available» note (text is capped at 200 000 chars). Switching tabs or pressing Escape restores the chat/task window. Owner-scoped `/api/documents/<id>/preview` (JSON/text) and `/preview/file` (inline PDF/image, never HTML; `realpath` contained). Docs: `docs/DOCUMENTS.md`, `docs/DOCUMENTS-ru.md`.

- **Background Tasks (Tasks)** — a new first-class section (the left-column tab between Documents and Sessions, visually identical to Sessions): long-running jobs decomposed into checkpointed steps by a planning call and executed one by one at lower priority than chat. Each task renders as a chat-like conversation — the request, «Plan of N steps:», per-step outputs prefixed «Step N of M:», clarifying-question exchanges (the input becomes the answer box «Answer the clarification…») and a final answer. Live statuses per list item (⏳ queued / ▶ Running (step n of m) / ⏸ Frozen / ⏳ Awaiting answer / ✔ Completed / ✖ Failed / ✖ Cancelled / ⏰ Expired) arrive on the shared per-user SSE stream (`task_update`), no polling.
- **Chat always wins (preemption):** task priority classes are internal (`0→3, 1→4, 2→5`, hidden from the admin panel); **one task runs globally** (class asc, then FIFO; awaiting user input or being frozen releases the slot). The gate before every step = chat queues empty + GPU free + no chat request within `TASK_QUIET_PERIOD_S` (60 s sliding window). Any new chat request **aborts the in-flight step** (partial output discarded, step re-executes on resume) — chat never waits for a task. Media sub-tasks (image/video/RLM) run in the existing queue behind a slow-worker gate guard with a deferred list.
- **24 h pure-execution budget** (`TASK_TOTAL_BUDGET_S`): every step attempt's real runtime counts (aborted/checkpoint/retry attempts included; waits never), on expiry the task finishes with a final summary. Checkpoints verify each step against its criteria; failure triggers corrective retries (≤ `TASK_STEP_MAX_ATTEMPTS` = 3), then the step is failed and the task continues.
- **Full persistence and restart recovery:** `tasks` + `task_steps` PostgreSQL tables (included in full backups); the executor resumes interrupted work after a restart. Internal owner-scoped API `/api/tasks*` (list / create / messages / answer / stop / delete with FK cascade). The capabilities registry (`app/tasks/tools.py`) is the seam for a future skills engine. Details → `docs/TASKS.md`. Env: `TASKS_ENABLED`, `TASK_QUIET_PERIOD_S`, `TASK_TOTAL_BUDGET_S`, `TASK_STEP_MAX_ATTEMPTS`, `TASK_POLL_INTERVAL_S`, `TASK_SUBTASK_POLL_CYCLES`.
- **Admin Users «Tasks» column** — the Users table shows each user's task count (after Sessions, sortable); background task classes are never offered in the admin class editor.
- **Document search in tasks (`rag` step)** — the planner can decompose a request into a document-search step (`rag`) followed by an `llm` step that composes the answer from the returned fragments ("Find it in the documents…" no longer triggers a clarifying question). The search follows the chat's RAG rule: the documents attached to the task — the Documents-panel selection, snapshotted into `tasks.doc_ids` when the request or answer is submitted — scope it; with none attached, every indexed document is searched with file coverage. The step names itself on its own italic service line («📄 Document search:»), like every tool step. Tests: `tests/test_tasks_runner.py`, `tests/test_tasks_api.py`, `tests/test_tasks_ui.py`.
- **Tool steps name the tool on its own line** — a step handled by a tool rather than the reasoning model (calculate, web search, document search, a media sub-task) now shows the localized tool name («🧮 Calculator:», «🔎 Web search:», «📄 Document search:») as its own italic service line right below «⚙️ Step N of M:» (same font), instead of being prefixed to the answer line.
- **Tasks ↔ SLM long-term memory (parity with chat)** — tasks share the user's SuperLocalMemory profile. Recalled facts are embedded into the planning, `llm`-step and final-summary prompts via `recall_slm_facts()` (`app/tasks/runner.py`, chat-identical rendering: session-specific facts first, capped at `SLM_RECALL_LIMIT`, empty section without SLM, recall errors degrade silently). Passed `llm` steps and final summaries trigger the chat's rule-based background fact extraction (`_extract_facts_bg` via the new `TaskExecutor._maybe_extract_facts` / `_extract_facts_text`, daemon thread, never blocks the executor; facts are extracted from the user's request only, ⚠️ errors and tool fragments excluded). The templates gained the `{slm_facts}` placeholder (`task_plan`/`task_step`/`task_final`, ru+en). Tests: `tests/test_tasks_executor.py` (recall rendering/absence/error, step and planner prompts embed facts, extraction starts/skips).
- **History, camera and crawl capabilities in tasks** — `history` searches the user's previous conversations (CPU-only PostgreSQL full-text search via `modules/history`, mirrors `_process_history_task`; wildcard goal degrades to a session overview; the following `llm` step composes the answer); `camera` takes a snapshot of one named room and describes it with the multimodal model as a queue sub-task `camera_task` (the planner gets the user's room list in the planning prompt and emits one step per room; errors fail the step, the task continues); `crawl` runs a deep site study through the Crawl4AI sidecar as a `crawl_task` sub-task (collected pages become the step result bounded by the search context limit and index as a per-user document). Badges: 🕘 Conversation history, 📷 Camera, 🕸️ Site study.
- **Vision capability in tasks (chat-parity attachments)** — images attached in the task view (the same chat chips) ride the task request AND an answer to a clarifying question as multipart `images`: `POST /api/tasks/<id>/request` and `/answer` accept both JSON and multipart form; uploads are quota-checked, downscaled (`MAX_IMAGE_SIZE` single / `MAX_IMAGE_SIZE_MULTI` for several) and saved to disk via `save_uploaded_file` — only `{file_path, file_name}` persists in `tasks.images` (new JSONB column + migration), the summary exposes NAMES only, and the request message renders «Attached images: …». The planner advertises the new `vision` capability ONLY when images are attached (never invents image-analysis steps otherwise); a `vision` step enqueues a `vision_task` sub-task — `TaskExecutor._task_image_parts()` reads the stored files back into data: URLs (missing/escaping paths skipped), and `_process_vision_subtask()` runs ONE joint multimodal call with the per-image-description fallback and the text-only retry for an empty answer — the exact degradation chain of the chat image path. Badges: 🖼️ Image analysis (localized in both catalogs). Tests: `tests/test_tasks_api.py` (multipart save/non-image 400/answer merge/names-only summary), `tests/test_tasks_executor.py` (mapping, capability gating, file reading, enqueue payload), `tests/test_tasks_ui.py` (images ride both submits).
- **Deep Analysis toggle in tasks** — the chat's 🔬 toggle (reads the same `#rlm-toggle`) is accepted at task create/request/answer (`tasks.deep_analysis` snapshot) and re-sent with every follow-up from the UI. With no plan yet the planner prompt gets a localized note to include an `rlm` step over the task's documents; answering an existing plan with the toggle appends an `rlm` step (idempotent, localized checkpoint criteria). The RLM corpus follows the document rule: the task's `doc_ids`, else all indexed documents of the user.
- **Audio and voice attachments in tasks (chat parity)** — a recorded voice message or an audio/video file attached in the task view (the same chips, the paperclip or the microphone) rides the task request or answer as multipart `audio`: saved under the task's upload folder into the new `tasks.audio` JSONB column as `{file_path, file_name, file_type, phase, step_id, transcript}` and transcribed by a background thread (`app/tasks/audio_transcribe.py`) through the chat's Whisper sidecar call — an HTTP request, no GPU lock, a video container is transcribed by its audio track. **The transcript is task context, never a Documents-panel document and never indexed.** While Whisper runs the task is `frozen` (reason `audio_transcript`; the executor skips it and the banner shows «Transcribing audio…»), so a task dictated by voice cannot be planned before its text exists: the planner and EVERY step read the request transcript through the executor's request accessor (`_request_text`, chat-style `[Audio transcript (name)]` blocks), a text task with audio material («analyze the audio recording …») works, and a dictated task with no text takes its title from the transcript. An audio answer is appended to the answer's `user_input` step (the `answer_images` contract); the two background threads share the freeze — an answer with images AND audio is resumed by whichever finishes last, never with a half-enriched answer. The conversation renders the recording as «Attached audio recordings: …» (a 📎 service line) and the transcript as "🎤 Transcribed (name): …" in the regular reading font (`.task-msg-transcript`); a transcription failure fails the task with a localized ⚠️ error instead of queueing an empty request, and a stopped task is never re-queued by a late transcript. Tests: `tests/test_tasks_audio_transcribe.py` (new, module + client behavior), `tests/test_tasks_api.py`, `tests/test_tasks_executor.py`, `tests/test_tasks_ui.py`.

- **Media steps receive their source content, and every produced image is verified against it** — a live task («break the document into scenes and draw each one») drew the right first images and then repeated the first forest: the per-part descriptions lived only in the result of the first step, and every consumer read a prefix of it — `_context_digest` took 3000 characters per step (12 000 total), `_enqueue_subtask` cut the media context to 4000, and the re-planner's digest took 2000 per step — so the later parts never reached the generator, those steps redrew part 1, and content-free goals («draw scene 9») left the verifier nothing to check. The budgets are raised (8000 per step / 16 000 total; 16 000 for the media context via the new `MEDIA_CONTEXT_CHARS`; 4000 per step / 10 000 total for the re-planner), and a media step's context now leads with its declared `source_step`'s own result (12 000 characters; the digest fills the rest and never repeats it), so the part a step materializes cannot be pushed out. Every produced image is then described by the multimodal model and judged in a fixed order: against the expected content (the source step's result, with the step's goal and criterion passed as separate fields) and then against the prompt the generator actually received (reported by the queue as `backend_prompt`/`backend_params` in the sub-task envelope). A substantial mismatch returns the step to the retry loop and the reason becomes the next prompt's instruction (`TASK_STEP_MAX_ATTEMPTS` unchanged); a media step without a source binding is judged by its goal and an edit step by the requested change, a content-free criterion no longer skips the check, an unavailable description skips it instead of failing the step, and artifact inspection is a registry (`app/tasks/artifacts.py`) — a step type with no inspector (camera, vision) is never checked, and a new artifact type is one registration. Both plan templates (`prompts/{ru,en}/task_plan.template`, `task_replan.template`) now require a media step to carry the source part's complete description in `goal` and concrete expected content in `checkpoint_criteria`. Tests: `tests/test_tasks_executor.py`, `tests/test_tasks_media_subtask.py`, `tests/test_tasks_runner.py`, `tests/test_tasks_templates.py`.

### Fixed

- **Long text results are no longer cut mid-word in the accepted results** — the final-results card stored only the first 300 characters of a text step, so a 10-scene description ended in the middle of a word. The card now keeps the full result behind a collapsible row with a word-boundary preview; rows written before the fix are enriched from their source step on read. Tests: `tests/test_tasks_executor.py`, `tests/test_tasks_ui.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **Media step goals no longer carry foreign style tails** — a live Russian-profile task got `Illustration in the unified style of classic Russian folklore art.` appended to every image goal by the plan reviewer. The phrase was stored in `task_steps.goal` and shown as the step body, although the style is already applied by the image pipeline from the continuity sheet. The planner/reviewer prompts now forbid mixing languages inside a goal; a deterministic safety net removes a trailing paragraph written in the other script (English in a Russian profile, Russian in an English profile) when a plan is created or rewritten. Only `image_gen`/`image_edit`/`video_gen` goals are touched; URLs, paths, file names and mixed-language lines are preserved. Tests: `tests/test_tasks_executor.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **The plan reviewer no longer cuts a document enumeration at 4,000 characters** — a live 15-scene task produced a 7,638-character scene list, but `_recent_results_digest()` truncated every step result to 4,000 characters. The cut landed exactly between scene 8 and scene 9, so the reviewer saw «scenes 1-8» and added only 8 image steps; the user got 8 illustrations for 15 scenes. Each step may now use the full 16,000-character review budget, so the latest enumeration reaches the reviewer whole (until the total budget is exceeded). Tests: `tests/test_tasks_executor.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **Task images no longer show a stray file name, document enumerations read the source, and the result count is explicit** — three live defects in one story-illustration task. (1) `_consume_subtask_result()` appended the artifact file name to the visible step body; on a rejected polish edit the stored body carried the **rejected** `*_edit.png` name while `extra.media` kept the accepted image. The file name is now verifier-only (`_artifact_result_text()`), so the body never disagrees with the card. (2) The planner split a document into scenes with an `llm` step, which sees only previous step results, not the attached PDF; it invented three «key scenes» from a character/place digest and wrote «three key scenes» into the checkpoint, so the verifier accepted it. The planner and reviewer templates now state the general enumeration contract: every step that lists ALL items of a source (scenes, chapters, sections, list entries, requirements, characters, dates, amounts) must read the source (`rlm` when available, otherwise `rag` before `llm`), demand ALL items without a «key» subset, and give every item that needs an action its own step with `source_step`. A pre-flight auditor (`task_plan_audit.template`) checks document plans with an `llm` step and re-runs the planner once with the specific reason when the enumeration would read a digest instead of the document; a failed audit is fail-open. (3) The final-results heading (`Accepted results: 5`) counted text and image cards together; it now reports the split, e.g. `Accepted results: 5 (images: 3, texts: 2)`. Tests: `tests/test_tasks_executor.py`, `tests/test_tasks_ui.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **The admin Users tab shows real storage, and the legacy DB sizes are no longer hardcoded zeros** — a new **Storage** column (before Sessions) displays each user's upload usage against `MAX_UPLOAD_STORAGE_MB`, sorts numerically and highlights an over-quota value; it reads the same `user_storage` counter the upload check uses. The «User DB» / «Chat DB» numbers were constant `0.00` after the move to PostgreSQL (the container never measured it); they now report `pg_total_relation_size` for the user tables (`users`, `user_sessions`, `user_storage`) and the chat tables (`chat_sessions`, `messages`, `session_visits`), while «Files DB» / «Documents DB» remain the real sizes of the uploads and documents folders. Tests: `tests/test_admin_users_columns.py`, `tests/test_admin_routes.py`. Docs: `docs/ADMINISTRATION.md`, `docs/ADMINISTRATION-ru.md`.

- **Upload rejections are no longer silent** — a pasted image at 16:56 was answered with `413` and `{"error": "Storage quota exceeded…"}`, but `chat-init.js` handled only `session_expired`, `request_id`, `status` and `response`: the user saw a sent message with no answer and no status, and the unsaved optimistic image stayed in the DOM. A JSON `error` (or any non-2xx response) now renders as a localized `⚠️` assistant line, and the optimistic message is removed. Tests: `tests/test_multi_attachment_ui.py`.

- **Deleting tasks and media no longer leaks disk space and upload quota** — `delete_task()` removed the DB rows but left `uploads/<task_id>/` on disk and never credited `user_storage`; losing image candidates were kept after a passed step; and `cleanup-uploads` deleted orphan files without recalculating the counters. Deleting a task now removes its upload directory (path-contained) and subtracts the freed bytes, every settled media step keeps only the winning candidate, and `cleanup-uploads` rebuilds `user_storage` from the files that actually remain. On this host it removed 459 orphan files (768 MB) and corrected `testuser` from 824 MB to 134 MB. Tests: `tests/test_utils.py`, `tests/test_tasks_executor.py`, `tests/test_tasks_api.py`, `tests/test_cli.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`, `docs/DOCUMENTS.md`, `docs/DOCUMENTS-ru.md`.

- **A request for different styles is no longer forced into one** — the continuity sheet always carried one `style`, so a task explicitly asking for images in different styles would have had that style prefixed to every step and a medium change rejected as critical. The sheet now carries `style_lock`: true by default; for an explicit "different styles" request the extractor sets it false and leaves `style` empty, so `ensure_style_in_prompt`, the prompt's Style line and the verifier's medium rule are all skipped. Different scenes/content without a request for different styles still keep the shared style. Tests: `tests/test_tasks_continuity.py`, `tests/test_tasks_executor.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **A requested illustration style is now placed first and enforced, while realistic/3D requests are honored** — a live children's-book task produced a photorealistic cat, a 3D-looking cat and a 2D illustration in the same series although every prompt carried the sheet style. The style sat at the **tail** of the prompt (where diffusion models ignore it) behind `high detail, sharp focus, masterpiece`, and the verifier still classified a medium change as `minor`. `ensure_style_in_prompt()` now moves the style to the **front**, prefixes `2D`/`hand-drawn`/`flat colors`/`clean outlines` for a 2D illustration style, and removes the realism tags (`photorealistic`, `high detail`, `sharp focus`, `masterpiece`) for 2D; a 3D style gets no 2D cues and keeps the detail/sharpness tags, and a photorealistic style is left alone. The continuity extractor must name the medium/technique, and the media checkpoint treats a clear medium change in either direction (photograph vs drawing/render, 2D vs 3D or 3D vs 2D) as `critical`, with a photograph being correct when the sheet names photorealism. Tests: `tests/test_tasks_continuity.py`, `tests/test_tasks_templates.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`, `docs/IMAGE_GENERATION.md`, `docs/IMAGE_GENERATION-ru.md`.

- **Edited images no longer come back lighter and flatter** — three live Flux.2 Klein edits measured 22–37 luminance levels brighter and with 5–11 points less contrast than their source (e.g. 128.5/44.1 → 165.8/41.7). After every task repair/polish edit and every chat edit that does not explicitly ask to change lighting or colour, `_match_tone()` measures the source and result luminance (YCbCr Y mean/std) and, on a drift over 6 levels or a contrast drop below 90 %, pulls the result fully back to the source exposure/contrast; only the Y channel is touched, so colours and a style change survive. Chat requests like «make it brighter», «darker» or «black and white» skip the correction. The edit prompt templates also state the exposure/contrast rule. Tests: `tests/test_sd_cpp_module.py`. Docs: `docs/IMAGE_GENERATION.md`, `docs/IMAGE_GENERATION-ru.md`.

- **Task verification text is localized, and an extra or missing limb is now a critical defect** — the polish attempt's technical English instruction appeared in «Verification attempts»; new notes are built in the task language, and old English technical rows are replaced on read with a localized line. A live image with an extra paw had been kept as «best of 2» because the verifier never counted limbs (the accepted original scored 85, the polish 35; the paw was not in either verdict): the image-description prompt now counts visible paws/hands/legs, and the media checkpoint treats an extra, missing or duplicated limb as `critical` even when the reference does not mention it. When the optional polish is rejected, the UI now says «Kept the accepted image» instead of «Best of N attempts». Tests: `tests/test_tasks_templates.py`, `tests/test_tasks_executor.py`.

- **Deep analysis no longer leaks `answer="…"` / `<tool_call>` markup into the answer** — Qwen3.6 printed the complete answer as plain content and then repeated it as an unclosed `<tool_call><function=final>\nanswer="…"` block. The leak parser only matched `</function>`-terminated blocks, so it returned the whole text (the answer plus the raw markup) as the RLM result and the task step showed `answer="## …`. `parse_leaked_tool_calls()` now recovers unclosed `<function=…>` tails, parses both `<parameter=…>` and `key="value"` arguments, strips orphan wrappers/closing tags, and prefers the complete printed answer when the leaked final merely duplicates it. Rows stored before the fix are cleaned on read for the task display, the media source context and the step digest, so an old leak neither shows in the UI nor pollutes later prompts. Tests: `tests/test_rlm_module.py`, `tests/test_tasks_executor.py`. Docs: `docs/DEEP_ANALYSIS.md`, `docs/DEEP_ANALYSIS-ru.md`.

- **A series now keeps its requested style, and an accepted image with minor defects gets one polish edit** — a live children's-book task (10 scenes) produced only a few illustrations in the requested style: every final prompt ended with the template's fixed `photorealistic, high detail, sharp focus, masterpiece`, which overrode the continuity sheet's `children's book illustration, warm watercolor…`, while `ensure_entities_in_prompt` enforced only characters/props and the verifier's `minor` mismatches were recorded without any repair (the step passed). The quality tags are now style-neutral (`high detail, sharp focus, masterpiece`), `ensure_style_in_prompt()` forces the sheet style into every final prompt and drops `photorealistic` unless the style itself is photoreal, and a passing verdict with `severity=minor` schedules **one** corrective edit (`polish_used`, images only). A style mismatch is sent as a change (old style removed from `preserve`, sheet style is the target). The polished image is verified again: accepted → kept; rejected → no new generation cycle, all candidates are ranked with the accepted artifact first and the best is kept with the best-of note. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`, `docs/IMAGE_GENERATION.md`. Tests: `tests/test_tasks_continuity.py`, `tests/test_tasks_executor.py`.

- **A task request starting with «1)» keeps its own numbering** — the task view rendered every message through `marked.parse`, so «1) …» became an ordered list with a generated «1.» marker outside the selectable text. User messages in tasks now render as plain text (`textContent`, `white-space: pre-wrap`), exactly as typed; assistant bodies keep markdown + DOMPurify. The chat page is served `no-store`, so after a deploy a normal reload picks up the new `STATIC_VERSION` script URLs instead of keeping the old `chat-tasks.js` until Ctrl+F5. Tests: `tests/test_tasks_ui.py`.

- **A task running a deep-analysis step no longer shows «Frozen»** — `_run_task` consulted the scheduler gate before polling an in-flight media sub-task, and the gate is closed by that very sub-task (RLM keeps `is_gpu_busy()` true for its whole run). The task was frozen with `abort_reason=chat` one second after the step was queued, so the whole analysis was labelled "Paused" in the Russian UI; the poll then aborted the work it was waiting for if a gate check got through. The gate now guards **starting** work only: an in-flight `subtask_queued`/`subtask_running` row is polled without it (chat preemption is the per-step cancel flag), the gate-closed cycle leaves such a task active, and a task already mislabelled as `frozen` is returned to `active`. Tests: `tests/test_tasks_executor.py`. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **Mobile PDF preview and the doubled Save button** — Chrome for Android cannot render a PDF inside an iframe and showed «This content is blocked. Contact the site owner»; the phone preview now renders the first 30 pages server-side as lazy-loaded JPEGs (`pdftoppm`, `/api/documents/<id>/preview/pdf-page/<n>`, with a «Showing the first N pages» note) and an «Open PDF» link, while desktop keeps the inline viewer. The preview header lets the file name use the whole row up to the 💾 button on desktop and mobile, and the chat-stream callbacks no longer re-show the chat 💾 next to the preview's own 💾 (`isDocumentPreviewActive()` guard). Docs: `docs/DOCUMENTS.md`, `docs/DOCUMENTS-ru.md`. Tests: `tests/test_documents_preview_ui.py`.

- **Switching to the Documents tab no longer replaces an open task with the chat window** — `applyCurrentView()` called `leaveTasksView()` for every non-Tasks tab, so browsing documents while a task was open (including a draft being filled in) reloaded the chat into the main window and dropped the task view. Only the Sessions tab restores the chat now; the Documents tab is a sidebar view and leaves the main window untouched (the task stays open, a chat stays the chat), and returning to Tasks keeps the same task. Tests: `tests/test_tasks_ui.py`.

- **Task mode shows Send only when there is something to send, and the dark theme no longer paints a disabled Send blue** — Send used to stay in the input row (grey in the light theme, but still blue in the dark one: `.dark-theme #send-button` matched with the same specificity as `#send-button:disabled` and won by source order) for every task that could not accept a submission. It is now visible only for a draft or a clarifying-question answer; during execution (queued/active/frozen) and for completed tasks it is hidden, and stopped tasks show Restart in its place. The dark theme gained a matching `:disabled` rule for the chat's streaming state. Microphone, paperclip and the 🔬 Deep analysis toggle follow the same two states. Mobile relocation moves Restart with the other input controls, and closing the document preview no longer reveals the hidden Restart button. Tests: `tests/test_tasks_ui.py`.

- **The repair step still showed its English prompt, and illustrations carried gibberish lettering** — two distinct causes. (1) `_enqueue_subtask` re-read the step row **before** the enqueue update, then merged that stale copy into `extra` after `add_request`, reverting `current_kind` and restoring `pending_action: "repair"`; the result was consumed as a generation and its English repair prompt became the step body. The post-add merge now re-reads the row and keeps `current_kind`/`pending_action` cleared. (2) Scene descriptions carried quoted dialogue (for example, `"I will…"`); the prompt builder passed it as `saying '…'` and the diffusion model painted it as unreadable mixed-script text. `strip_speech_for_image()` now removes quoted dialogue (and the `saying …` clause) unless the request explicitly asks for an inscription/sign/text, `wants_text_in_image()` guards that exception, and the final SD/edit prompt gets a positive `clean illustration without any text, letters, numbers, captions or watermarks` clause; both image templates state the rule. Docs: `docs/IMAGE_GENERATION.md`, `docs/IMAGE_GENERATION-ru.md`.

- **A repair step no longer shows the technical English prompt, and a best-effort pick no longer looks like a skipped check** — the `api_image_edit` envelope echoes its `text`, and the executor put the English repair instruction there, so the step body displayed «Repair this illustration. Defect to fix: …» in a Russian task. The step now keeps its localized plan goal as the body (the technical prompt stays in `backend_prompt`). The best-effort fallback also wrote `artifact_note = "best effort"`, which the task view renders as «Not verified / Check skipped: could not describe the image»; it now sets `best_effort` + `best_effort_count`, rendered as a «🏅 Best of N attempts» chip. The candidate kind is re-read from the row before recording, so a repair edit is no longer stored as a generation.

- **A rejected illustration is now repaired by an edit before it is regenerated, and the closest attempt is kept** — a live task drew two clocks instead of one and a wrong time on every clock face; a full regeneration threw away a mostly correct picture. The verifier now returns `repairable` (a local defect: an extra/duplicated object, wrong text/time, colour, a small detail) and `score` (0–100). A repairable rejection edits the **same** artifact first (`image_edit` on the step's current file, `strength` clamped to 0.35–0.5, the defect in `edit_prompt`, the scene/style/entities in `preserve`; no negative prompt — neither Z-Image Turbo nor Flux.2 Klein accepts one) and a non-repairable one goes straight to the next generation. The cycle is generation → edit → generation → edit → generation → edit (`TASK_STEP_MAX_REPAIRS` = 3; an unsuccessful edit does not spend a generation attempt). When all attempts fail, the 3–6 candidates are ranked by `score` (tie: fewer critical, then fewer minor mismatches, then the later attempt) and the closest becomes the step artifact with a «best effort» note — the last attempt no longer wins by default; losing files are deleted. All candidates and verdicts are kept in `extra.candidates`. Docs/env: `TASK_STEP_MAX_REPAIRS`, `docs/TASKS.md`, `docs/TASKS-ru.md`, `docs/CONFIGURATION.md`, `docs/CONFIGURATION-ru.md`.

- **Token totals now cover every LLM call** — the task-list header summed only `task_steps.extra.usage`, so the planner, each plan review and every checkpoint verifier were missing (one review alone reported more tokens than the whole «task total»), and the admin Users tab counted chat messages only. The task header now adds `checkpoint_usage`, `plan_meta` and `revision_meta` to the step sum, a corrective retry accumulates into `usage_total` / `checkpoint_usage_total` (rejected generations are kept), and the Users tab adds task + planner spend to the chat totals. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **Plan reviews no longer grow the plan without bound, and image verification stopped regenerating the same picture** — a long task kept appending steps and redrawing the same scenes. **Plan side:** a review now runs after an information-producing step (`llm`/`rlm`/`rag`/`search`/`crawl`/`history`), a failed/skipped step, a fresh user answer or an exhausted plan, and only every `TASK_REPLAN_EVERY_N` (3) ordinary media steps; growth is capped by `TASK_MAX_REVISIONS` (8 accepted rewrites) and `TASK_MAX_STEPS` (40). A candidate step that repeats an executed step (same tool + goal lemma set) is dropped, duplicates inside the tail are dropped, and the tail comparison is lemma-based, so a paraphrase is «no change»; a rewrite that leaves no new steps adds no revision notice. The reviewer must name a `reason` (a missing one is logged as `unspecified`), the planner/reviewer reject unknown tools (including `continuity`, which was removed from both plan templates — the sheet is an internal guard again), and `_parse_plan` now validates tool ids like `_parse_replan` does. **Image side:** the verifier receives only the source fragment named by the step's goal and criterion instead of the whole multi-part result, describes the picture through the structured `task_describe_image.template` (objects/counts/actions/setting/style/text) instead of the RLM corpus prompt, classifies mismatches as `critical` (characters, objects, count, action, setting) or `minor` (style, lighting, small details) and fails only on critical ones; the generation prompt is supporting context, not a reference. A rejection repeated with the same reason after a corrective retry is accepted instead of regenerating, and the final SD prompt is checked against the continuity sheet before diffusion (a dropped entity's look is appended). The continuity sheet is rendered grouped (`Characters:` / `Places:` / `Props:`) instead of one flat list. Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`, `docs/CONFIGURATION.md`, `docs/CONFIGURATION-ru.md`.

- **The «Plan updated (N steps).» notice now renders like a step line, with a real header** — it used to appear as plain body text under an empty header («📅 🗣️ 📋 …»). It is now an italic service line marked with 🔄 (the same font as «⚙️ Step N of M:»), and its header carries the review call's real timestamp, reasoning model, token counts and duration. The metadata is stored per rewrite (`step_plan.revision_meta`, keyed by the rewrite position) so a plan review is auditable after the fact; a task from before this change falls back to the task's last-update time.

- **Visual continuity no longer leaks into the task UI, and image steps stopped failing with an English NameError** — the internal continuity sheet (one style plus the fixed look of every character, place and prop, used to keep a multi-image task visually consistent) was exposed to the user: a «📐 Rebuild» button in the task header, a read-only sheet block under the status banner, and — because the planner was offered `continuity` as an ordinary capability — a «Step N of M: 📐 Visual continuity» row whose body was the raw JSON sheet. The planner no longer sees the capability, existing continuity rows are hidden from the conversation (the visible «Step N of M» numbering stays gapless, and the plan message/list totals skip them), and the task summary no longer ships `visual_bible`. The extraction now runs only as the invisible guard before the first `image_gen` step. In the same round: every `image_gen` step failed with «name 'request_data' is not defined» — the queue read the sheet from a variable that does not exist in that scope; the sheet now travels in the queued request's `data` (rendered by `_enqueue_subtask`, injected by both the image-generation and image-edit handlers), and the previous-step context («Context so far») is restored in the generation prompt. Tests: `tests/test_tasks_continuity.py` (the UI-structure test now asserts the rebuild button, the sheet block and its CSS are absent). Docs: `docs/TASKS.md`, `docs/TASKS-ru.md`.

- **A deleted chat or a stopped task no longer keeps the GPU, and stop/delete now work in the public API too (v12.6 live-test round)** — five defects behind one user report ("Check whether deleting a chat or task frees resources immediately") and one follow-up ("In the FLAI API, stopping and deleting must work too"). (1) **Deleting a chat cancelled NOTHING.** A live run deleted a session while its `rlm_analysis` was already running: the request held the GPU and `_gpu_lock` for another 85 s, the FLAI task created right after could not start (its gate requires a free GPU and an idle queue) and the answer was written into the deleted session as an orphan `messages` row. `RedisRequestQueue.cancel_session_tasks()` now flags every queued/in-flight request of the session and sets a `session:cancelled:<id>` marker for the children a running request requeues AFTER the delete; `_process_single_task` drops a cancelled request **before it starts** (the old flag was only polled inside a stream, so a request cancelled while waiting ran to completion) and stores a localized cancellation envelope, and both the web `POST /api/sessions/<id>/delete` and the new API delete call the same best-effort helper (`app/utils.py:cancel_session_requests`). (2) **The ■ button could not stop a request that was still in a queue list** — `cancel_task()` looked only at the processing hashes and answered «Task not found» while the request waited in `request_queue`/`slow_request_queue`/`background_queue`/`crawl`; it now scans the four queue lists too (and the background processing hash, which it also skipped). (3) **A crashed SD/video transaction froze the queue for the life of the process**: `mark_sd_busy()`/`mark_video_busy()` sat BEFORE the `try:` block in `modules/sd_cpp.py` and `modules/video.py`, so an exception in between (payload build, resolution capping, source-image resize) left `is_gpu_busy()` permanently true and no task ever started; both flags are now raised inside the guarded block, and `ResourceManager.is_gpu_busy()` self-heals a flag older than its module's own timeout (`SD_CPP_TIMEOUT`/`LTX_VIDEO_TIMEOUT` + 120 s). (4) **A failed media step wrote an orphan chat message under the task id** (15 found in a live database): `_build_error_response` skips persistence when the session belongs to a task (the task view renders steps, and the executor reads the error from the envelope), and `delete_task` now removes the rows written under its own id. (5) **API parity:** `DELETE /v1/flai/tasks/<id>` (cancel while active, then drop the registry entry), `DELETE /v1/flai/sessions/<id>` (cancel the session's requests, then delete it with its messages and files), and `POST /v1/flai/tasks/<id>/cancel` now cancels a **queued** job instead of answering `409` (the worker drops it before it starts). Docs/spec: `docs/API.md`, `docs/API-ru.md`, `docs/openapi-v1.yaml` (`tests/test_api_docs.py` fails the build on an undocumented `/v1` route). Tests: `tests/test_queue.py` (`TestCancellationOfChatRequests`, `TestErrorMessagePersistence`), `tests/test_routes.py::TestSessionDeleteCancelsRequests`, `tests/test_resource_manager.py::TestStaleBusyFlags`, `tests/test_tasks_db.py::test_delete_task_removes_messages_written_under_its_id`, `tests/test_api_tasks.py`, `tests/test_api_sessions.py`.

- **Tasks failing with «the planner returned an unreadable plan», and any streamed JSON answer arriving garbled** — the plain-text reasoning strip treated a perfectly good JSON plan as leaked chain-of-thought and cut it, so the planner's reply never reached `json.loads`, the single retry produced the same result, and the task died. `_strip_generic_reasoning()` (`app/llamacpp_client.py`) now returns a structured reply untouched — a JSON object/array or a fenced code block, the exact shape the planner and the checkpoint verifier are asked for: a plan whose title reads «Analyze attached images…» or whose goals start with «Identify commonalities…» carries marker phrases but is not chain-of-thought. The streaming twin `_ReasoningStreamFilter` is now lossless: a marker is only ever stripped from the not-yet-emitted head, so one appearing later inside the answer can no longer splice out text already buffered for emission — the plan used to reach the parser as `{"title": "Analyze atimages for simiand differences…`. The JS mirror `_stripGenericReasoning()` (`app/static/js/events.js`) got the same structured-reply exemption, and the executor now logs the head of an unparseable planner reply (`app/tasks/executor.py`) — the only way to tell a genuinely unusable answer from one mangled by the output filters. Tests: `tests/test_llamacpp_client.py`, `tests/test_tasks_executor.py`, `tests/test_tasks_runner.py`, `tests/test_reasoning_strip_js.py` (new).

- **Chat audio attachments: one voice message plus audio files (up to four items) are all transcribed, in order, and an audio message is always answered** — a chat message with several audio files kept only the FIRST one (the legacy single slot) and dropped the rest without a word: not on disk, not in the content JSON, never transcribed. The route (`app/routes/messages.py`) now collects every audio `file` part plus the separate `voice` recording (the recording first, then the files in attachment order), stores every part on disk with its `file_path` in the content JSON and refuses the excess with the localized `max_audio_reached` message instead of silently dropping a file. Audio wins the request type now, so a document attached to the same message rides along (`doc_file_*`) instead of swallowing the audio, and the image pairing takes the image from the legacy slot or the first queued image — the audio bytes were previously handed to the multimodal call as `image_data` whenever a recording and an audio file travelled together. `_process_transcribe_task()` (`app/queue.py`) transcribes every item in order, writes one assistant message per audio (`🎤 Transcribed (name): ` when several items ride the message, the plain `🎤 Transcribed: ` for a lone one) and always re-queues the answer — `doc_chat` when a document is attached, `image` when an image is, otherwise `text` — with the typed text followed by every transcript as the question. The old handler gated the whole answer on `voice_record`, which only a microphone recording sets, so a plain audio file next to a typed question was transcribed and then left unanswered. The cap is mirrored in the UI (a toast when a fifth audio item is attached or recorded: `chat-init.js`, `chat-recording.js`, the `max_audio_reached` msgid in both catalogs) and in tasks (`_save_task_audio()` refuses more than `MAX_CHAT_AUDIO` per submit with the same localized message); `MAX_CHAT_AUDIO` (4) is a new env key alongside `MAX_CHAT_IMAGES`. Tests: `tests/test_multi_audio_chat.py` (new), `tests/test_multi_attachment_ui.py`, `tests/test_tasks_ui.py`, `tests/test_voice_image_pairing.py`.

- **Task defects, eighth live-test round: each vision step reads only the image its goal names** — a live task ("What do these images have in common and how do they differ?", 4 PNGs attached) planned ONE vision step per image — the goal and the checkpoint criteria name the file, the camera's «one step per room» pattern — but every step re-read ALL four attachments: 7148 identical prompt tokens in each of the four steps (4×1024 vision tokens + prompt), four `=== IMAGE FILE NAME ===` blocks in every step body, and 16 multimodal calls where 4 were planned. The verifier passed each step, so nothing surfaced the duplication, and the repeated descriptions crowded the 12000-char step digest (3000 chars per prior step) that feeds the comparing `llm` step. `_process_vision_subtask` now resolves the step goal's file names against the task's own attachments (`_images_named_in_goal`: case-insensitive, whole-name match — `1.png` never matches inside `11.png`) and reads only the named image, in attachment order; a goal that names no attached file keeps the previous behaviour and reads them all, so a single step covering the whole set still works. The rule is now explicit for the planner instead of implied: the `vision` capability states «plan ONE step per image with that image's file name in the goal» (mirroring the camera wording) and both plan templates (`prompts/{ru,en}/task_plan.template`) repeat it. **The same binding now applies to `image_edit`**, whose step edited `parts[0]` — the FIRST attached image — no matter what its goal named (its capability already asked the planner to name the source), so every edit step of a multi-image task edited the same picture; the shared resolver `images_named_in_goal` (module-level in `app/tasks/executor.py`, also used by the queue's vision handler through the lazy-import pattern the module already uses) picks the named image and falls back to the first attachment when the goal names none. Attachments of the other types were audited at the same time and needed no change: every attached document scopes the `rag` search and joins the RLM corpus as a set, indexing is awaited for all of them, and every audio attachment is transcribed in order into the request text read by the planner and each step. Tests: `tests/test_tasks_vision_subtask.py` (only the named image is read, the match ignores case, a goal naming no file reads them all), `tests/test_tasks_executor.py` (the capability carries the rule; the edit step takes the named image, falls back to the first, and the resolver matches whole names only).

- **Task English service lines on a Russian task profile** — the executor's daemon thread ran every cycle outside the Flask app context. `force_locale` + `gettext` resolve a translated msgid only with a context pushed; outside it they either return the English msgid or — for `_tr` (which wraps gettext in a try/except) — the original key. Every `⚠️` error sentence, every media note and every subtask-expired message leaked through in English. The `_loop` body now wraps the whole cycle in `with self.app.app_context():`. Also fixed: the artifact sentence was a translatable `Media artifact saved: {name} ({type}).` which was always in English outside the context; the line is now the bare file name. Tests: `test_executor_loop_runs_every_cycle_inside_app_context`, `test_subtask_artifact_line_is_the_bare_file_name`.

- **Task image_edit failed with «no source image attached» when step 1 had just generated one** — a live two-step task had no attached images (the first step generated one), so the attached-image lookup returned empty and the step died. `_enqueue_subtask` for `image_edit` now falls back to a prior step's artifact (`_prior_step_media`); if neither exists, the step fails with a LOCALIZED `⚠️` message (msgid `_MSG_NO_EDIT_SOURCE` in both `.po`). Tests: `test_enqueue_subtask_image_edit_falls_back_to_prior_step_artifact`, `test_enqueue_subtask_image_edit_without_any_source_fails_localized`.

- **Task video steps could not name their source image — a task with two producer steps made both videos from the same (latest) image** — a live task could not bind a video step to a specific earlier image; the only rule was «latest prior image». The planner may now emit an optional `source_step` field (producer step seq, validated `1 ≤ v < own_seq`) stored by `_parse_plan` and passed to `_prior_step_media`/`_prior_step_media_image` — the video and edit steps read the named step's artifact. The JSON schema line of both plan templates (now includes `"source_step": null`), the planning rules and the capabilities registry were updated. Tests: `test_parse_plan_keeps_valid_source_step`, `test_video_gen_source_step_yields_that_steps_artifact`, `test_enqueue_subtask_image_edit_source_step_binds_the_artifact`, `test_prior_step_media_resolves_the_named_source_step`, `test_plan_template_binds_media_steps_to_their_source_step`.

- **Obsolete msgids for executor error fallbacks broke translation** — `pybabel update` obsoleted the manually-maintained entries (`#~`) for `_MSG_PLAN_TEMPLATE_UNAVAILABLE`, `_MSG_PLAN_UNREADABLE`, `_FALLBACK_NO_FINAL`, `_FALLBACK_BUDGET_NO_SUMMARY` because the extractor cannot see module-level constant strings. All four were restored as active entries in both `.po` and recompiled.

- **A task's `video_gen` step can animate the image a prior step produced** — `_prior_step_media_image` handed the queue a `data:image/jpeg;base64,…` URL, while every consumer of that value decodes the payload itself and no one on the video path strips a prefix: the LTX wrapper calls `base64.b64decode` (services/ltx_video/ltx_wrapper.py → `Incorrect padding` → `ValueError: Invalid image data`), and the aspect-ratio probe in `generate_video_params_from_image` (the same decode, exceptions swallowed) silently fell back to a square 512×512 video. The helper now returns the payload alone — what its docstring always claimed and what the queue convention expects (the `image_edit` branch strips a prefix the same way) — while the multimodal params call adds its own data-URL prefix. The hardcoded JPEG label went with it: the artifact's real type is irrelevant to that call because stb_image sniffs the bytes. Test: `tests/test_tasks_executor.py::test_prior_step_media_image_is_raw_base64`.

- **Task attachments carry their real image type** — the vision step built every part as `data:image/jpeg;base64,…` regardless of the file, so a PNG went to llama-server labelled JPEG. `_task_image_parts` now takes the type from the stored `file_type` (the MIME recorded at upload), falls back to the file name's type, and only an image whose type stays unknown keeps the JPEG label; the file is untouched (stb_image sniffs the bytes, so decoding never failed — the label was simply wrong for anything downstream that trusts it). Test: `tests/test_tasks_executor.py::test_task_image_parts_label_the_real_image_type`.

- **Task defects, seventh live-test round: every attached image is recognized, and each description carries its file name** — two user-reported gaps from one live task ("What do these images have in common and how do they differ?" with 4 PNGs attached: only the first picture was described, then the planner asked the user for the other three). (1) **The vision step read several images with ONE joint call while its extraction prompt is single-image.** `_process_vision_subtask` passed all images to `process_images_with_text` with empty user text, i.e. to `image.template`, whose whole contract is «exactly two blocks» for THE image — so the model obeyed and returned one description (the call itself was fine: all 4 images were delivered, 4865 prompt tokens = 4×1024 vision tokens + prompt; the checkpoint verifier correctly rejected the half-read step and the plan asked for images it already had). The step now makes **one multimodal call per image** with the same extraction prompt and joins the extractions; an image that cannot be read fails the step with a localized ⚠️ error instead of letting a partial body reach the verifier. The joint call, its per-image fallback (`_extract_images_fallback`) and the now-unused code around them are gone — the vision step is a pure reader, and the comparison of the images belongs to the following `llm` step. (2) **The descriptions carried no file name**, so the texts could not be attributed to their images. Every extraction is now preceded by a caller-written file-name block — `=== IMAGE FILE NAME ===` → `=== IMAGE FILE NAME ===` (msgid in both catalogs, guarded by a test on the compiled `.mo`), with the file name taken from the task attachment and never generated by the model. (3) The 📎 attachment service lines now put their label on its own line and start the names on the next one («Attached images: …», «Attached documents: …», «Attached audio recordings: …»), so the label never shares its line with the first file name. Tests: `tests/test_tasks_vision_subtask.py` (one call per image, every block labelled, a nameless image still labelled, no partial body on failure, the marker resolves in en and ru), `tests/test_tasks_ui.py` (the service-line newline separator).

- **Task defects, sixth live-test round** — four user-reported gaps. (1) **Documents attached with the paperclip were silently DROPPED, and the task searched every document the user owns** — a live task "What are these documents about?" with three attachments had `doc_ids = []` and answered from an unrelated PDF found by the chat's fallback RAG rule. `sendMessage()` routes a send from the task view into `sendTaskInput()`, which forwarded only `taskImageFiles()` (`attachedFiles.filter(isImageFile)`); the chips in the task view are the chat's own chips, so a document — and the very first non-image file, which the chip handler parks in the legacy `attachedFile` slot — was discarded without a word. `taskDocumentFiles()` now collects both sources and posts them as multipart `files`; `POST /api/tasks/<id>/request` and `/answer` save each upload as a **full user document** through the exact Documents-panel chain (`validate_file`, `MAX_DOCUMENT_SIZE_MB`, `check_document_quota`, `DOCUMENTS_FOLDER/<login>/<id><ext>`, a `documents` row, `index_document` enqueued — only ids persist) and merge them **first** into `tasks.doc_ids` before the panel selection, so a submit that attached files can never fall back to «all documents». On `/answer` the intake sits past the de-duplication guard, so a resent form cannot create the same documents twice. (2) **A `rag` step ran before the freshly attached documents were indexed** → an empty or unrelated search: the step now waits (bounded by `OCR_TIME_BUDGET_S`, 2 s polls) until every attached document leaves the indexing states — a `failed` document counts as settled — and aborts instantly when a chat request closes the gate (the step dies `interrupted` and re-executes on resume, so chat never waits). An `rlm` step waits the same way before its corpus is read: the corpus text of a scanned PDF does not exist on disk until its OCR finished. (3) **Attachments now render as their own service lines** — «Attached images: …» and «Attached documents: …» with the plan line's font, a 📎 marker and one file name per line (the localized strings are built server-side, `_document_names()` resolves ids through the user's documents and skips deleted ones; the names never ride inside the request text). (4) **Deleting the task that was open in the main window dropped the user back into the chat session** — `replaceClosedTask()` opens the next task of the list (or the «no task selected» empty state) and is wired into all three paths where the open task disappears: the 🗑️ button, the SSE `deleted` event and a list reload after a deletion in another tab. Tests: `tests/test_tasks_runner.py` (the wait polls until indexed, is preempted by chat inside the wait, survives a failing status check, and never queries the document table without attachments), `tests/test_tasks_executor.py` (the rlm sub-task waits for attached documents before enqueueing; a preempted wait freezes the task and enqueues nothing), `tests/test_tasks_ui.py` (documents ride both submits, the `📎` service line, no `closeTaskView(false)` on the vanished-task paths), `tests/test_tasks_api.py` (the new msgid is in both catalogs).

- **Tasks: the vision step extracts instead of answering, and tool badges are localized again** — two user-reported defects from a live run. (1) **A «solve the problem in the image» task returned only the transcribed text of the photo, never a description of it.** `_process_vision_subtask` passed the task question/goal to the multimodal model, which selected the image-request classifier (`image_text.template`) instead of the extraction prompt; the step now hands the model EMPTY user text, so `image.template` runs and the step returns its two-section extraction — a detailed description of everything visible plus all text on the image. The step is a pure reader and never answers the planner goal, so the planner is redirected to pair it with a following `llm` step that composes the answer: the `vision` capability description (`app/tasks/tools.py`) now matches the `rag`/`history` wording and `task_plan.template` (ru+en) gained an explicit rule (mirroring the existing `rag` rule). Several images keep ONE joint call; the failure fallback now joins per-image extractions (`_extract_images_fallback`) instead of running an answering call over them, and the single-image text-only retry (built for the answering flow, meaningless for extraction) is gone. (2) **Tool badges rendered in English on a Russian profile** («🖼️ Image analysis:», «📷 Camera:», …). `TOOL_BADGES` stores literal msgids in a module-level dict, so `pybabel extract` never saw them and a catalog update moved them to the obsolete pool — they then fell back to English. The labels are now wrapped in the Babel `N_()` marker (identity at runtime, extracted at build time) and both catalogs were rebuilt; `tests/test_tasks_ui.py::test_tool_badges_localized_in_both_catalogs` now guards every badge in both languages. Tests: `tests/test_tasks_vision_subtask.py` (new), `tests/test_tasks_ui.py`.

- **Task defects, fifth live-test round** — two more user-reported gaps. (1) **The clarifying question and its answer could render at the TAIL of the task conversation**, after all steps and the final answer, instead of at the plan position where the question was asked. The runtime question step (`needs_user_input` verdict) and the answer step (`user_input`) are appended with `MAX(seq)+1` — numerically last — while the `final` step also lives at the end; `_render_messages` (`app/routes/tasks.py`) now sorts step messages by a **chronological key**: a question anchors at its `parent_step_id`'s plan `seq` (runtime question → the direct step that asked it), the answer anchors at the question's anchor and renders right after it, and the re-run result of a step that asked a question renders AFTER the Q&A pair (both cases: runtime question pointed at the direct step which re-runs with the answer). The visual order is now `step → question → answer → re-run result → final` in every Q&A task instead of `step → step → final → question → answer`. The DB `seq` column is untouched (a render-time concern). (2) **Question message headers stayed empty in the task view.** Plan-typed questions (`user_input_expected` plan step) and runtime questions (`needs_user_input`) are produced by real model calls (the planner and the checkpoint verifier), so the question row now carries their `extra` metadata — `model_name`/`model_type: "reasoning"`/`usage`/`exec_seconds` — and the message renders the same chat-style header (model + ▲▼ tokens + time) as every other task message: `_create_plan_step_rows` borrows the planner's `plan_meta` for its question steps, and the runtime question step copies the verifier's `checkpoint` metadata (`needs_user_input` branch of `_execute_direct`). Tests: `tests/test_tasks_api.py` (`test_question_answer_render_at_parent_plan_position`), `tests/test_tasks_executor.py` (verifier question carries meta, plan question carries planner meta).

- **Unspecific error: group: model unloaded / group is shutting down** — two transient llama-swap errors (model evicted by TTL mid-request / config reload killing running groups) appeared in English even on Russian profiles. Both errors are now translated (`_translate_llama_swap_error`, `.po` files) and retried once on both code paths that produce them — the chat reasoning stream (`_process_reasoning_request`) and the task-step reasoning calls (`_call_reasoning`), including both raw English and the translated variants so Russian-profile retries work. Root cause: the reasoning model's TTL was 1 s, creating a race between `ensure_vram_for_reasoning` and the actual llama-swap call; increased to 10 s. `_call_reasoning` (task steps / checkpoints) had no retry at all — now one retry pass for the same transient conditions. Changes: `app/llama_swap_config.py` (TTL 1→10), `app/llamacpp_client.py`, `app/queue.py`, `app/tasks/runner.py`, `translations/*/LC_MESSAGES/messages.{po,mo}`.

- **Task defects, fourth live-test round** — the task view still showed bare step headers on failed camera/vision steps and a dry «tool error» on calculator steps. (1) **Failed steps now keep their full header.** `_consume_subtask_result` collected the media/meta before the error check — a checked-in rejected camera step (a correct snapshot whose answer the verifier flagged) used to lose its image, model name and token totals; it now keeps `media` + `model_name`/`model_type`/`usage` in `extra` in the error branch too, so the conversation shows the snapshot with its chat-style header even when the step failed. (2) **Error envelopes carry the analyzing model.** `_process_camera_subtask` and `_process_vision_subtask` attach the multimodal model metadata (`_subtask_model_meta`) to their `error` envelopes, so even a camera that never returned a snapshot ("Failed to get an image from the camera…") renders the step with the model name (tokens only when the model actually ran) instead of a bare error text — per the live-test note that the model answers even error messages. (3) **No orphan style emoji:** the task view draws the 🤖-style glyph only when the header has a model name (`m.model_name && task.response_style`), so an empty error header no longer looks like a robot reply. (4) **`calculate` reports why it failed.** A planner-drifting goal like `(rate_eur + rate_usd) / 2` now fails with a readable `calculator: Unknown variable: rate_eur` instead of the bare «tool error» (the runner wraps `safe_eval` `ValueError`s and `run_direct_step` surfaces the message), and the plan templates (ru+en) forbid variable names in `calculate` goals — numbers/constants only; computations over search result numbers go to an `llm` step. Tests: `tests/test_tasks_executor.py` (error envelope keeps media+meta), `tests/test_tasks_runner.py` (calculate readable errors), `tests/test_tasks_ui.py` (style emoji needs a model). (5) **Task answers stopped working ("⚠️ The answer is empty").** `sendTaskInput` posted every submit — draft creation AND the clarifying-question answer — through the same helper with the `request` field, while `POST /api/tasks/<id>/answer` reads `answer`; the server answered "The answer is empty" to any real answer. The answer branch now posts the `answer` field (`formDataFor(field)`), and the route accepts `request` as a fallback so a cached pre-fix page keeps working; an empty answer logs the form keys it received. Tests: `tests/test_tasks_api.py` (`test_answer_accepts_draft_field_fallback`), `tests/test_tasks_ui.py` (the answer branch posts `answer`).

- **Task defects, third live-test round** — three user-reported gaps. (1) **Token-arrow semantics are user-perspective EVERYWHERE (chat, tasks, sessions, admin):** the header counters used to render ▲ = completion (model output) first, ▼ = prompt (input) second; the arrows now read as the user experiences the conversation — **▲ first = the user's OUTGOING requests** (everything billed on the way in: prompt text, images, video frames, documents), **▼ second = the model's INCOMING answers** (completion). The single format source `tokenStatsHTML()`/`sessionTokenStatsHTML()` (`chat-utils.js`) flipped its glyph mapping (callers unchanged), and the admin Users table aggregates were inverted to match (`outgoing_tokens` now sums `messages.prompt_tokens`, `incoming_tokens` sums `messages.completion_tokens` — the "Outgoing/Incoming tokens" columns stay, their data was swapped). Storage/API field names (`prompt_tokens`/`completion_tokens`, OpenAI-compatible `/v1` usage) are untouched. Accounting for documents/images/video was verified already present: vision tokens ride `usage.prompt_tokens` (camera/vision step headers show them since round 2), RAG/doc contexts bill through the same per-request account; diffusion models (SD/LTX) report no token usage by nature. (2) **User messages got 🗣️ TTS and 📋 copy buttons** in the chat (they had only the date/time) and the task view (which had only 📋 on user rows): both branches of `displayMessage` now render the two buttons (whisper transcriptions and system/error rows keep none — service artifacts, not composed text), and `renderTaskMessage` gates the pair on a non-empty body for both roles. (3) **The plan message carried no model/tokens/time header** — the executor now stores `plan_meta` (planner model name, `model_type: "reasoning"`, wall-clock `exec_seconds`, real planner-call usage) inside the plan (`step_plan.plan_meta`, no schema change) and `_render_messages` exposes it, so the plan message renders the same chat-style header as every other message (older tasks without `plan_meta` show the plain header). The planner retry usage is read from the last call (`_LAST_PLANNER_USAGE`), not overwritten. Tests: `tests/test_tasks_ui.py` (arrow order guards, user buttons), `tests/test_tasks_api.py` (plan meta empty + populated), `tests/test_admin_routes.py` (inverted aggregates), `tests/conftest.py`.

- **Task defects, second live-test round** — three user-reported gaps from a follow-up run. (1) **Media/RLM step headers had no model or tokens:** the camera/vision analysis runs on the multimodal model and image/video/RLM steps on their own models, yet the task-view header showed nothing — sub-task result envelopes now carry chat-style header metadata (`_subtask_envelope(meta=…)`: camera/vision add the real multimodal model name + the real token totals via `peek_usage_account()` (`app/utils.py`), image_gen `SD_MODEL_TYPE`, image_edit `flux-2-klein-4b`, video `LTX_VIDEO_MODEL`, rlm the reasoning model; no tokens for the media generators); `TaskExecutor._consume_subtask_result` merges it into the step's `extra`, `_step_message` exposes `model_type`, and the task view renders `getModelEmoji(m.model_type)` (🖼️ multimodal, 🖌️ image_gen, 🎨 image_edit, 🎥 video, 🔬🧠 rlm) instead of the hardcoded 🧠️. (2) **The long silent pause before the plan appeared** (cold JIT load of the 13.7 GB reasoning model + planning, ~35–40 s on a live run) was invisible — the plan phase now publishes live `task_stage` events on the per-user SSE stream (`app/tasks/events.py:publish_task_stage`, «Loading reasoning model...» → "Making the plan..." fired by the client's `status_callback("generating")`, threaded through `_run_planner → _run_planner_full → runner._call_reasoning → _reasoning_chat → chat_stream`); the task view renders the stage in the status banner with a per-second counter (`chat-tasks.js` `startStageTimer`/`onTaskStage`), cleared in a `finally` (plan success, plan failure and stop alike). (3) **The quiet period before a task starts was too long:** `TASK_QUIET_PERIOD_S` default 60 s → **15 s** (config, executor fallback, `.env`/`.env.example`, docs). Tests: `tests/test_tasks_media_subtask.py` (meta helpers + envelope merge), `tests/test_tasks_executor.py` (meta → step extra, stage publish/clear/failure), `tests/test_tasks_runner.py`, `tests/test_tasks_config.py`, `tests/test_tasks_ui.py` (task_stage dispatch + catalog msgid).
- **Task defects, media round (live-test round)** — four user-reported failures on the Tasks subsystem. (1) **No stop button on a running task:** the button's markup carried the `hidden` class, whose `display: none !important` (base.css) silently beat `setTaskMode`'s inline style — the button existed but never appeared; the markup no longer carries the class and the mode switch drives an inline `display` (the shared `cancel-stream-header` rule keeps it hidden in chat mode). (2) **The next task hung after a running task was deleted:** stop/delete only raised the executor's cancel flag, so a media sub-task the worker had ALREADY dequeued kept running as an orphan, holding the slow worker, the GPU lock and (for RLM) `is_gpu_busy()`; `POST /api/tasks/<id>/stop` and `/delete` now cancel the step's in-flight queue sub-task explicitly (`_cancel_inflight_subtasks`), the slow/crawl worker drops any tagged request whose step is gone or is no longer queued/running (`_drop_orphan_subtask`, fail-open), and a stop arriving while the planner streamed no longer killed the whole cycle with an unhandled `StepAborted` («TaskExecutor cycle failed») — the plan phase catches it and cancels the task cleanly. (3) **Every step appeared at once after the plan:** step updates were published only when the cycle ended — a media step is now published when it is queued, when its status flips to running and when its result is consumed. (4) **Camera/media steps showed file names but no images:** the sub-task ran with the queue session `task:<id>` — rejected by `save_uploaded_file` (not a UUID) and unresolvable by `/api/files` (no such chat session) — while the queue types sent (`image`, `image_edit`) have no dispatch branch in `_process_request` (the worker answered «Unknown request type») and the handlers read the instruction from `data["text"]`, which the executor never set. `_enqueue_subtask` now sends the dispatched types (`image_gen` / `video` / `api_image_edit`), puts the step goal into `text` (plus `prompt` for the tools that look for it), uses the TASK id as the queue session (so media lands in `<UPLOAD_FOLDER>/<task_id>/…`, ownership resolved through the `tasks` table), feeds `image_edit` the task's first attached image as raw base64 (no attachment ⇒ the step fails at once without spending the GPU), and media sub-tasks return their artifact in the result envelope instead of writing a chat message into a non-existent session (the camera/vision/crawl pattern). Tests: `tests/test_tasks_media_subtask.py` (new), `tests/test_tasks_executor.py`, `tests/test_tasks_api.py`, `tests/test_tasks_ui.py`.
- **Camera task defects (live-test round)** — four user-reported failures on a real «which room is the cat in» task: (1) steps with declined room names ("Take a snapshot of the kitchen…") could not resolve the room (exact/substring matching missed the genitive) — `get_room_code()` gained a token-level longest-common-prefix ≥ 4 fallback verified against all nine room goals; (2) the raw imperative goal passed to the multimodal model read as an image-generation request and the classifier echoed `[-IMAGE-EDIT-]` as the step answer — the analysis QUESTION now travels from the task title (`request_data["task_question"]`), is framed «Camera snapshot analysis: …», and a marker echo gets one pure-analysis retry («Describe what the camera snapshot of {room} shows.») with a second echo surfacing as a real error; (3) the snapshot itself was never returned — the envelope now carries `file_path/file_name/file_type/file_size` (saved to `<UPLOAD_FOLDER>/<task_id>/…`, merged into the step's `extra.media` by the executor) and the task view renders it chat-style (`.image-container` + zoom modal, video for video steps); `/api/files` ownership checks the `tasks` table as a second source (the task id IS the folder name); (4) failed steps with empty results rendered as blank bubbles — `_step_message` appends the step's `last_error` so the ⚠️ reason is visible. The `vision` sub-task strips a router-marker echo from its answer too. Tests: `tests/test_tasks_camera_subtask.py` (new), `tests/test_cam.py`, `tests/test_tasks_api.py`, `tests/test_tasks_ui.py`.
- **RLM «model returned an empty answer» (live-test round)** — a deep analysis that read all 26 documents spent its step budget before `final()` and died with «empty final answer»: an empty `final()` call (or an empty `final` returned by `python(final(...))`) is now nudged ONCE per run with an explicit localized «compose a substantive answer from the gathered data» message (the model is loaded and the corpus work is done — a retry is cheap), and the second empty final fails the run as before. The actor templates (ru+en) additionally instruct reading files in LARGE BATCHES — one `python` call can loop over 8+ files of `context` instead of one file per call, and re-reading already-read files is forbidden — so the step budget reaches the final answer. Tests: `tests/test_rlm_module.py` (`test_run_empty_final_answer_nudged_once`, `test_run_empty_final_answer_twice_fails`).

- **Tasks: the plan no longer grows with redos, and every step explains its validation state** — live-test round findings. (1) **Plan bloat and attempt-budget bypass:** a plan-review redo used to append a NEW plan position with the same goal and a fresh attempt counter, so the plan carried a duplicate and one scene could be generated six times through two «steps». The reviewer now repeats a failed step's goal verbatim; `_apply_replan` detects the repeat (same goal + tool), re-opens the existing row (`attempts=0`, `extra.redos+1`, the reviewer's refined criterion applied in place) and resumes at the same position; `TASK_STEP_REDO_MAX` (new, default 1) caps the re-opens, and a spent budget drops the duplicate, leaving the step failed. `update_step` now accepts `goal`/`checkpoint_criteria`, so the refinement lands on the row. (2) **Nothing explained a redrawn step:** `_step_message` now exposes `attempts`, `attempts_max`, `attempts_log` (every verdict, newest ten), `failure_reason` and `artifact_note`; the task view renders a chip (`✅ checked automatically`, `🔁 redone ×N`, `🔁 retrying N/M`, `✖️ not delivered`, `skipped`, `interrupted`, `⚠️ not verified`), the last rejection reason and a collapsed per-attempt log. (3) **The final answer listed rejected attempts among the results:** the summary digest now describes only passed steps and appends the not-delivered items separately; the final step carries `extra.final_items` (a passed step with a file becomes a card captioned by its goal, with a `🔁` badge when it took retries; a passed text step becomes a row) and `extra.final_failures` (one footnote), rendered under the answer. The rule is «a passed step that produced something», never «a scene has an image», so any task shape gets the same section. The final prompt forbids enumerating accepted results and describing rejected attempts as delivered. Env: `TASK_STEP_REDO_MAX` (1). Tests: `tests/test_tasks_executor.py` (attempts log, redo re-open / different step / spent budget, final extras, digest), `tests/test_tasks_ui.py` (wiring, CSS, compiled catalogs).
- **Task step failures are reported in the user's language** — a step that never produces a file (a text step) was closed with the media fallback's English marker «all image attempts failed», because the best-effort branch is shared by every step type while only a media step has candidates. The failure wording now depends on the step kind, the verifier's internal markers (an unreadable verdict, a verifier that could not start) are translated before they reach the step row, and the last rejection is written to the attempt log and the attempt counter (the view showed one attempt fewer than were actually made).

- **Media step goals keep the profile language** — the plan reviewer opened a Russian scene with an English action phrase («Generate illustration for scene 1: …»), so the step title and the image query carried English in a Russian profile. A leading foreign instruction before the scene is now stripped when a plan is created or rewritten (URLs, paths, mixed lines and wholly foreign goals stay intact), and both planning prompts forbid the prefix explicitly.

## [v12.5] — 2026-10-11

### Added

- **Document folders** — single-level folders in the Documents panel. Create via the 📁 button, rename with ✏️ (prompt pre-filled), delete with 🗑️ through a two-step confirm that shows how many documents and bytes are about to be removed; deletion cascades exactly like removing the documents one by one (RAG entry + file + DB row + quota). Folders collapse/expand (📂/📁) and the per-user state is remembered in `localStorage`. Documents move into a folder via the 📂 button (a picker lists the root and every folder — works on mobile) or by drag-and-drop onto a folder header (desktop). Uploads go through a folder-target menu when any folder exists (root + each folder); `POST /api/documents/upload` accepts an optional owned `folder_id`. Bulk operations: per-document checkboxes, folder checkboxes with the all/partial/none tristate, and a «Selected N · Move to… · Clear selection» bar backed by `POST /api/documents/move`. `GET /api/documents` now returns `{folders, documents}` (each folder carries `count`/`size`); plus `POST`/`PATCH`/`DELETE /api/document-folders/[<id>]` and `PATCH /api/documents/<id>/folder`. DB: `document_folders` table + `documents.folder_id` (migration runs in `init_db`, no manual step). The per-user folder count is capped at `MAX_DOCUMENTS_PER_USER` — the same 250-document limit (409 «Folder limit reached» on overflow; deleting a folder frees a slot). Tests: `tests/test_document_folders.py`, `tests/test_document_folders_ui.py`.

- **Document folder dialog, dark theme and bulk-bar polish** — the folder name is entered in a dedicated dialog instead of the native `prompt()`: the title switches between «Create folder» / «Rename folder», Enter confirms, Esc/✕/backdrop closes, duplicate or invalid names show an inline error under the field, and renaming to the same name closes the dialog without a server call. Folder rows, the bulk bar and the picker gained dark-theme styles (the previous white-on-dark folder widgets were unreadable). The per-document move button and the bulk buttons now use icons instead of text — **➤ 📂** for moves, **✖** for clearing the selection (tooltips keep the labels) — and the two glyphs no longer wrap inside the narrow per-document button (`white-space: nowrap`). The bulk bar label now includes the summed size of the selected documents — «Selected N · SIZE» — computed from the live selection like the folder metadata.

- **Bulk delete of selected documents** — a 🗑️ button at the end of the bulk bar deletes every selected document after a confirmation that names the count and the total size («Delete N selected documents (SIZE)?»). The deletion issues one `DELETE /api/documents/<id>` per document (same pipeline as single deletion: RAG entry + file + DB row + quota), then reloads the list; partial failures surface a localized notice. The bulk «move» button is hidden while the Deep Analysis toggle is on, where moving makes no sense.

- **One checkbox selection for moves and Deep Analysis** — the checkboxes are the single document picker, and the RLM corpus always mirrors them. With the 🔬 toggle on, checking a document marks it for Deep Analysis (green frame + check mark, counter next to the toggle); with the toggle off the same checkboxes drive the move bar. Clicking a document name no longer toggles the analysis selection (the dedicated click handler is gone), and un-checking a folder also clears the analysis highlight of its documents. Switching the toggle off resets the corpus instantly (green highlight and counter clear); switching it back on re-derives the corpus from the current checkboxes. The checkbox tooltip follows the mode («Select for moving» / «Select for deep analysis»). The redundant «Select all / Clear all» shortcuts that were briefly added to the Documents header were removed again — per-folder and bulk-✖ selection covers the same ground. Tests: `tests/test_document_folders_ui.py`.

- **Desktop header order: voice and theme before the user name** — the two round switchers lived in the second header row, so the first row ended with the logout button separated from the name by the language switcher, and the layout wasted a whole row for two small buttons. The switchers now sit in the FIRST row before the user name (voice 👨/👩, then theme 🌙/☀️), and the logout button is the rightmost control in the header — same order in the admin panel (where the voice switcher stays hidden via `body.admin-page`, so only the theme button appears before «Administrator»). On mobile nothing changes: the relocation to the footer corners (voice left, theme right) is kept, and the desktop restore path re-inserts both switchers before `#api-keys-btn` in `.header-row.row1` (guests, who have no rows, get the theme switcher straight back into `<header>`). Tests: `tests/test_mobile_header_ui.py::TestDesktopHeaderOrder`.

- **Mobile chat: full-screen Documents/Sessions panels and a 38 px header** — the collapsible sidebars (a chevron button that squeezed the lists to a narrow strip and kept their content behind an extra tap) are replaced by real full-screen panels: on mobile the Documents and Sessions lists are hidden by default, open over the chat as a full-height column (`.panel-open`), and close when you pick a session, create a new one or tap the active tab again. The slim header (~38 px, was 75 px) puts the compact language dropdown ("Ru ▾" / «En ▾» custom toggle with the full names in the menu) and a small square ⇥ logout icon button into a single row; the voice-gender and theme buttons live in the footer corners (voice left, theme right) via DOM relocation in `header.js`, and the admin panel offset formulas follow the new heights. Tests: `tests/test_mobile_header_ui.py`, `tests/test_mobile_panel_ui.py`.

### Fixed

- **Deep analysis no longer answers with the model's internal dialogue** — a real incident (Qwen3.6, "What did the two speakers talk about?" over an exported chat): the model burned steps 2–10 repeating forbidden sandbox constructs (`import re`, `lambda`) without correcting errors, and on the final step the runner withheld ALL tools — the template lost the tool format, the model printed its `python` call as plain text in Claude-style `<function=…><parameter=…>` blocks, llama.cpp could not parse it into a structured tool_call, and the RLM actor returned that raw internal text to the user as the "answer". Three-part fix in `modules/rlm.py`: (1) the final step now offers ONLY the `final` tool — the template stays tool-aware so the model calls `final(answer)` structurally, while `python`/`llm`/`web_fetch` remain unreachable; (2) a leak guard (`parse_leaked_tool_calls()`) parses printed tool-call blocks back into structured calls and executes them mid-run (a leaked `final` yields the answer, a leaked `python` runs and the analysis continues); (3) a non-final tool executed on the last step (including a leaked one) grants ONE bounded finalize call — final-only, so the gathered observation still reaches the answer instead of dying with «step limit reached». The prompt templates (`prompts/{ru,en}/rlm.template`) now state explicitly that `re`/`math` are ALREADY available inside python, `lambda` is blocked (plain functions/loops instead), and a failing python call must be FIXED — repeating the same failing code wastes steps. The non-streaming `LlamaSwapBackend.chat()` now also sends `reasoning_budget` for the reasoning model (previously only `chat_stream` did). Tests: `tests/test_rlm_module.py` (final-only last step, leaked `final` parsed on the last step, leaked `python` executed mid-run, plain text mentioning `final(answer)` untouched, prompt documents the available helpers).

- **A chat «draw something similar» request with attached images now reaches SD generation** — before, an image-attached request like that was answered in text, because the image-chat routing only knew the `[-IMAGE-EDIT-]` and `[-VIDEO-]` markers and had no branch for creating a NEW similar image. The multimodal divider now has a fourth option (`[-IMAGE-] <original request>`) clearly separated from edit, both image-chat handlers (streaming and sync) buffer that marker and call `_process_image_gen_task` with the attached examples, each example is described by the vision model, its real width×height is appended to the description, and the generation template gives the example's aspect ratio priority over the subject-based format rule. Tests: `tests/test_image_draw_similar.py`.

- **The profile popup close button sits in the panel corner again** — the ✕ lived inside the «FLAI API keys» header row, so it rendered opposite that label instead of in the top-right corner of the popup. The button is now absolutely positioned against the panel (already `position: absolute`), matching the About dialog close pattern. No HTML or JS change; `color: inherit` keeps it themed, dark mode included.

- **Voice + attached image is transcribed with the image in sight** — a real incident (2026-10-08): a voice question recorded over an attached image got "Your message has no image to analyze", because the v12.4 multi-attachment flow had silently broken the pairing. The server matched a voice to an image only when the voice arrived in the dedicated `voice` field, but the recording now travels in the legacy `file` slot with the image queued among the multi-parts, so `img_data` resolved to `None` and `_process_transcribe_task` re-queued the answer as a plain TEXT task the router sent to reasoning. Three fixes: `messages.py` pairs the voice with the image in BOTH layouts (voice in `voice` → image from `file_data`; voice in the legacy slot → first image from the extra parts) and passes the full image list on; `_process_transcribe_task` re-queues `type: "image"` carrying `images` so the vision model gets every attached picture; `chat-init.js` takes the RLM voice+image pairing from the multi-queue too. Tests: `tests/test_voice_image_pairing.py` (6).

- **Equal spacing between the mobile input controls** — on the mobile input row both the 🎤 voice button and the 📎 attach button carried `margin-left: auto`, so each stuck to its own right-edge position and the gaps between 🎤/📎/Send were visibly unequal. Only the first button in the relocated group keeps the auto margin now; the row's `gap` distributes the rest evenly.

- **Multi-image streaming chat no longer fails with «request too long» on a small context** — a real incident (2026-10-09, CPU deployment with a Qwen3VL-4B multimodal context of 8192): a question over TWO attached images always answered "⚠️ The request is too long", even with an empty text, because `_validate_prompt` charges a flat 4096 estimated tokens per `image_url` part and the two images alone (8192) exceeded the 95 % hard limit of the 8192-token window (7782) before a single token was generated. The streaming image handler `_process_image_chat_task_stream` had no per-image fallback (only the non-streaming `_process_image_chat_task` degraded to `_describe_images_fallback`), so the LLM error string — detected via `_is_llm_error_string` — reached the user verbatim. The streaming handler now mirrors the non-streaming path: when several images (`len(images) > 1`) hit an LLM error, the collected error buffer is NOT published and `_stream_multi_image_fallback` describes each image one by one (single-image calls always fit the window) and answers over the corpus via `_save_and_respond` with `model_type="multimodal"` — the client renders it as a regular completed result because no stream tokens arrived. The fallback never runs on cancellation; on fallback failure the original error is still surfaced through `_build_error_response`. Tests: `tests/test_image_streaming.py::TestMultiImageStreamFallback` (fallback with text, without text, fallback failure).

- **The multi-image fallback no longer answers with a raw English HTTP 400** — the same multi-image path, but a second real incident the same day (2026-10-09): the fallback finishes by calling `process_image_with_text("")`, and the empty `image_data` was turned into a `data:image/jpeg;base64,` part, so llama-server rejected the final call with HTTP 400 «Failed to load image or audio file» and `_format_user_error` surfaced the untranslated English text. `process_image_with_text` now answers a completely empty image with a text-only multimodal call (`_call_multimodal`, no image part at all), and `_translate_llama_swap_error` maps «Failed to load image or audio file» to a localized message (ru: "Failed to load the image or audio file. Check the image file and try again.") instead of passing the raw English phrase through. Tests: `tests/test_multimodal.py::TestImageAutoConvert::test_process_image_with_text_empty_image_is_text_only`, `tests/test_llamacpp_client.py::TestFormatUserError::test_failed_to_load_image_is_translated`.

- **CI: the real-PostgreSQL teardown now truncates every new table** — the per-test `TRUNCATE` in `tests/conftest.py` only covered `users, user_sessions, chat_sessions, messages, session_visits, model_configs, user_storage`, so the tables added after v12.0 (`documents`, `document_folders`, `api_tokens`, `branding_settings`, `camera_rooms`, `gguf_models_cache`, `model_vram_estimates`, `slm_import_progress`) kept their rows between tests and the CI suite (which runs against a real PostgreSQL) failed with `UniqueViolation` on every suite that reused a primary key (`document_folders` `f1`, documents `doc-mine`/`doc-foreign`/`doc-alias`). The teardown now truncates all 15 tables. Tests: `tests/test_document_folders.py`, `tests/test_api_documents.py`, `tests/test_api_rlm.py`.

- **CI: the multi-attachment storage redesign left four API-bridge tests on the old format** — `enqueue_chat` v12.4 saves images to disk before enqueueing, so its unit tests call `current_app.config["UPLOAD_FOLDER"]` without an app context (`RuntimeError`), and the persisted content now carries `file_path` instead of the raw `file_data` for stored parts. The three `TestEnqueueChat` image tests wrap the call in an app context and stub `save_uploaded_file`; `test_image_edit_persists_image_and_enqueues_api_image_edit` expects the new `file_path` part. The image mutability bug that leaked `file_path` into the shared `PARSED_IMAGE` constant is covered by passing per-test dict copies. Tests: `tests/test_api_bridge.py`.

- **The watchdog never swaps a model, and dry-load rolls back to the previous admin-chosen model only** — a real incident (2026-10-09, CPU-only lenovo deployment): the crash-loop watchdog hit 3 health-check failures for `multimodal` (a long multimodal chat — over 84 s on CPU — had no GPU-lock coordination with the watchdog, so checks fired into a busy, warm model), and `_auto_rollback` switched the module to the hardcoded `_FALLBACK_MODELS["multimodal"]` = `Qwen3VL-8B-Instruct-Q4_K_M`. That model is **not present on disk**, so llama-swap dropped multimodal from the generated config entirely and every image question came back «⚠️ no router for requested model» in raw English (a Russian profile). Fixes: (A) the watchdog now skips its whole tick while `ResourceManager.is_gpu_busy()` is active **or a worker holds `_gpu_lock`** (`RedisRequestQueue.is_gpu_task_active()`, `app/queue.py`) — a check fired mid-wait no longer starves a VRAM wait or fails a warm model; (B) on 3 failures the watchdog **marks the module unhealthy** for `WATCHDOG_UNHEALTHY_COOLDOWN_S` (600 s) instead of swapping anything — a successful check after the cooldown clears the mark, model choice stays with the admin; `get_unhealthy_modules()` exposes the marks; (C) `_FALLBACK_MODELS` is **deleted** (`app/tasks/dry_load.py`) and `_rollback()` restores the model the admin actually had selected before the change (`rollback_model`; context-only changes still restore `context_length` via `rollback_ctx`). With neither target present the rollback refuses (`return False`) and leaves the config untouched — a hardcoded fallback that is absent on disk silently breaks the module on a deployment, so no fallback is ever synthesized; (D) `_translate_llama_swap_error` maps «no router for requested model» to a localized message (ru: "The requested model is unavailable on the model server. Check the selected model in the admin panel."). `update_model_config()` collects `old_model` for every module (embedding included) before the UPDATE and passes it to `schedule_dry_load`. Tests: `tests/test_health_monitor.py` (queue-busy guard, unhealthy marking/cooldown/recovery), `tests/test_dry_load.py` (rollback to admin model, refusal without target, model forwarding), `tests/test_llamacpp_client.py` (no-router translation).

- **CI: `_swap_running_models` tests no longer depend on the local `.env`** — the parsing tests only passed locally because `load_dotenv()` in `app/config.py` reads `LLAMACP_BACKEND=llama-swap` from the repo `.env` (absent in CI), so `_swap_running_models()` returned `[]` on the runner. Both tests now pin the backend via `monkeypatch.setenv`. Tests: `tests/test_vram_estimate_module.py`.

- **A valid Tavily key can no longer be reported as invalid** — a real incident (2026-10-10): Tavily's `/usage` WAF throttles per client, so a valid key intermittently answered with an HTML `403` (sometimes `429`), and that `403` was cached in Redis as `invalid` — the popup and the admin Users tab showed «invalid key» and search stopped trying Tavily until the stale cache entry expired. The usage probe now sends a browser-like `User-Agent` (`REQUEST_USER_AGENT`, Chrome 126), retries `403`/`429` up to `USAGE_MAX_ATTEMPTS` (4) with a 0.5 s backoff and a 20 s wall-clock ceiling (`USAGE_TOTAL_TIMEOUT`), classifies only a `401` JSON body as `invalid`, and caches only `ok`/`exhausted` results — a throttled or unreachable service degrades to `unavailable` instead of poisoning the cache. The Tavily client itself (`modules/search.py`) also retries a `403`/`429` response once before degrading to the local SearXNG path. Tests: `tests/test_tavily_keys.py` (429 retried then unavailable, 503 not retried, WAF 403 unavailable and retried — the suite pins `time.sleep` via an autouse monkeypatch), `tests/test_tavily_search.py`.

- **CI: test modules run in isolated subprocesses** — Flakes were caused by state leaking between `pytest` files (each one builds its own Flask apps), so the CI now runs `pytest --forked` (per-module isolation via `pytest-forked`, declared in the dev extras) and the Docker image build is gated on the whole suite passing: a red test run no longer produces a new `flai-web` image. `.github/workflows/ci.yml`, `pyproject.toml`.

- **Session list unread marks follow session switches** — starting a new session no longer leaves the previous one marked unread: `api_new_session` marks the leaving session as read before switching, and a message SSE event that lands while its session is the active one clears that session's unread badge immediately. Tests: `tests/test_routes.py`, `tests/test_js_signatures.py`.

### Changed

- **Mobile header offsets are uniform, the admin name fits, and the Hardware table compacts** — on mobile (≤768 px) the header horizontal padding is `0.25rem` (4 px), the logo→site-name gap uses the same `0.25rem`, and the username's `max-width` grew `26vw → 40vw` (with `min-width: 0`), so "Administrator ▾" renders whole instead of losing its last letter; the shared padding keeps the left→logo, logo→name and right→logout offsets equal to the guest (login) page's right→language-dropdown offset. The admin "Hardware" table gets a mobile-only compact layout where the label column's left inset, the gap to the value column and the value text's right inset are all one ~5 px offset (half of the desktop 10 px), and long values wrap (`white-space: normal`, `overflow-wrap: anywhere`) — overriding the nowrap CPU row — so long GPU/CPU names never overflow past the right edge. Tests: `tests/test_mobile_header_ui.py`, `tests/test_js_signatures.py`.

- **VRAM/RAM in the admin Hardware card read «available of total» instead of «total/available»** — the values now render as "VRAM 7.6 GB of 15.9 GB" / "RAM 19.4 GB of 31.0 GB" (available first, then the total): the `t('total')`/`t('available')` fragment keys are gone and replaced by one `of` connector (Russian "iz", English "of") in `app/static/js/admin.js` and both catalogs. `docs/ADMINISTRATION.md`/-ru updated to the new wording.

- **The admin header shows a plain «Administrator» label instead of the profile popup** — the admin manages the instance instead of chatting, so the Tavily and FLAI API-key blocks (useless for an admin) no longer render: `<button id="api-keys-btn">` becomes an inert `<span class="user-name user-label">` (no `▾`, no hover/pointer cursor) and the whole `#api-keys-panel` markup is omitted for admin sessions. The span keeps `id="api-keys-btn"` so the desktop control relocation in `header.js` stays correct (voice/theme before the label, logout rightmost). Regular users keep the popup unchanged. Tests: `tests/test_api_keys_ui.py`.

## [v12.4] — 2026-10-07

### Added

- **Multi-attachment chat** — up to `MAX_CHAT_IMAGES` (4) images per message and a document attached through chat. Attachments render as chips in the input: a thumbnail (≈ the Send button height) for images, 🎤 for voice, 🎵 for audio, 📄 for documents. Several images go to the multimodal model in ONE call (verified: llama-server b10991 renders several `image_url` parts); on a VRAM/context failure the batch falls back to per-image descriptions answered as text. With several images attached the per-image long side drops to `MAX_IMAGE_SIZE_MULTI` (1024 px) to protect the context budget. Voice/audio semantics unchanged (one audio file, or voice + one image). Frontend: `attachedFiles[]` queue with per-chip remove, clipboard paste adds to the queue, `multiple` file input; display renders extra attachments from the content JSON (every attachment is stored on disk, see the storage redesign below). Backend: `messages.py` reads `getlist("file")` (cap → localized 400), `queue.py` `_process_image_chat_task[_stream]` accept an image list with the fallback helper `_describe_images_fallback`, `llamacpp_client` gained `chat_with_images[_stream]()`. Tests: `tests/test_multi_attachment.py`, `tests/test_multi_attachment_ui.py`.
- **Documents attached in chat become full user documents** — a PDF/DOCX/... attached to a chat message is saved to `DOCUMENTS_FOLDER/<login>/`, registered in the Documents panel with quotas (`MAX_DOCUMENT_SIZE_MB` 25 MB, `MAX_DOCUMENTS_PER_USER` 50, `MAX_DOCUMENTS_STORAGE_MB` 250 MB), then indexed through the shared pipeline (text extraction; scanned PDFs → page OCR with SSE-style progress and the new `OCR_TIME_BUDGET_S` (1800 s) after which the recognized pages are indexed and the user gets a localized «recognized the first N of M pages» notice). The question is then re-queued as a normal text task with `doc_ids`, so the router serves it through RAG. Previously a document attached in chat was displayed but never reached the model. Images may accompany the document (visual context). Tests: `tests/test_multi_attachment.py::TestDocChatTask`.
- **Deep analysis with several images** — `POST /api/rlm/analyze` accepts `files[]` (≤4 images; the legacy single `file` field still works), each image is described by the multimodal model (sequential, one GPU session) and joins the corpus as a `"Image (name)"` document; the toggle can start with attachments only (no Documents-panel selection needed). Images may be combined with selected documents in the same analysis. `add_rlm_task()` carries `images=[{data,type,name}, …]`. Tests: `tests/test_rlm_routes.py`, `tests/test_api_rlm.py`.
- **«Draw something similar» with example images** — an `[-IMAGE-]` request may carry example images: each example is described by the multimodal model and the descriptions are prepended to the SD prompt as reference examples (`Reference examples (draw something similar):`), SD still receives text only. `_requeue_image_task(..., images=...)` carries the examples into the `image_gen` task.
- **Quota changes** — document size 10 → 25 MB, per-user documents storage 50 → 250 MB, request body 50 → 75 MB (`MAX_CONTENT_LENGTH_MB`) so a 25 MB document + 4 images + voice fit into one message. Env defaults updated in `app/config.py`, `.env`, `.env.example`; the limits table lives in `docs/DOCUMENTS.md` / `docs/DOCUMENTS-ru.md`.
- **API multi-attachment parity** — the public `/v1` endpoints now accept the same multi-attachment payloads as the web chat: `POST /v1/chat/completions` (and `/v1/flai/chat/async`) keep up to `MAX_CHAT_IMAGES` `image_url` parts instead of dropping all but the first (cap exceeded → localized `400`), and the queued image task carries the full list so the joint vision call with per-image fallback runs for API callers too; `POST /v1/flai/rlm` accepts multipart `files[]` and a JSON `images` array of OpenAI-style parts, each image joins the corpus as an «Image (name)» document; `POST /v1/images/generations` accepts optional `image_references` (inline `data:` URLs) that steer the SD prompt like the web «draw something similar» flow. `docs/openapi-v1.yaml` documents all three. Tests: `tests/test_api_bridge.py`, `tests/test_api_rlm.py`, `tests/test_api_v1_media.py`.

- Tavily-first web search: every user can add a free personal Tavily API key (1000 credits/month) in the profile popup, and search tries Tavily before the local SearXNG engine, falling back automatically when the key is missing, rejected, the service is down or the monthly quota is spent. The popup shows the plan limit, usage and remaining credits; the admin Users tab lists each user's remaining credits and FLAI API key count. One key per user: a second `POST /api-keys/tavily` returns `409` with a localized message before any Tavily call is made (no credit spent). Admin quotas are fetched in a 4-thread pool and cached in Redis for `TAVILY_ADMIN_CACHE_TTL` (300 s). Tests: `tests/test_tavily_keys.py`, `tests/test_tavily_search.py`, `tests/test_tavily_key_routes.py`, `tests/test_tavily_popup_ui.py`, `tests/test_admin_users_columns.py`.

- Web crawler (Crawl4AI): an optional sidecar (compose profile `with-crawler`) gives FLAI a real-browser reader. A pasted URL can be opened and read as a native chat tool (`read_page`), and an explicit "study this site" request routes to the new `[-CRAWL-]` category: FLAI crawls the site (≤50 pages, depth ≤3, 5-minute budget), replaces the per-domain document in your Documents panel, indexes it through the same RAG pipeline as uploads, and answers from it — including in Deep analysis mode. Every URL passes an SSRF guard before leaving the app; light search (Tavily → SearXNG) is unchanged.

- **Attachments always live on disk (`file_path` in every content part)** — a storage redesign makes base64 variant payloads a thing of the past while keeping old rows renderable. Write path (`messages.py` `send_message`, `api_bridge.enqueue_chat`/`enqueue_image_gen`/`enqueue_image_edit`, web `POST /api/rlm/analyze`, `/v1/flai/rlm`): every uploaded file — the first image, each extra image, an audio file in the file field, a chat-attached document, an RLM analysis image — is saved to disk via `save_uploaded_file` and every content part carries a plain `file_path`; the JSON `file_data` key is never written to new rows. Read path (`db.py` `get_session_messages` / `_publish_message_event`): parts without their own path abort per part — the primary attachment inherits the row-level `file_path`, older parts keep their base64 — so nothing is dropped or forced through megabytes of transport. Migration: `flask backfill-attachment-paths [--dry-run]` (in `app/cli.py`) loads every message whose content still contains `file_data`, saves each such part to `UPLOAD_FOLDER` (primary part reuses the row-level path), replaces the payload with the saved relative path, clears the column `file_data` only where a `file_path` exists, and commits per row; idempotent (a re-run updates 0 rows). A legacy heavy message whose content alone reached ~3.9 MB (one session with several attachments) now reloads as a few kilobytes. Tests: `tests/test_multi_attachment.py`, `tests/test_rlm_routes.py`, `tests/test_api_rlm.py`, `tests/test_api_v1_chat.py`, `tests/test_cli.py`.

### Fixed

- Web crawler deployment and runtime (post-integration pass): the compose service uses the real `unclecode/crawl4ai:0.9.4` image (the fictional `crawl4ai/crawl4ai` tag made every `with-crawler` launch fail on pull) and binds the network interface only when `CRAWL4AI_API_TOKEN` is set (token wired through compose and `.env(.example)`); the client talks the 0.9.4 API (`/md` top-level markdown, client-side BFS because the sidecar forbids deep-crawl strategies on untrusted requests); a start URL deeper than the domain root is confined to its path prefix; the crawl context is capped at the real search-context budget (a 50k-char first page no longer overflows the reasoning prompt with «Request too long»); anti-bot blocks (DNS-Shop-style 403/502 pages) raise a distinct error and fall back to ordinary web search instead of dead-ending the user; single-link content questions ("what is this project <URL>?") are excluded from categories 6 and 11 so `read_page` opens them (the classifier flipped 2 of 4 runs to search before); crawl stage labels and the `read_page` tool label carry the 🕸️ emoji and localized text in both profiles; `docker compose config` validates, deploy scripts initialize `WITH_CRAWLER` before use, and UI tests assert behaviour instead of string presence. Tests: `tests/test_crawler_module.py`, `tests/test_crawl_task.py`, `tests/test_crawl_ui.py` (+152 crawler tests total).

- **Legacy sessions load fast again — content no longer carries the attachment bytes** — messages written before the storage redesign kept their attachment payloads as base64 inside the content JSON, and opening a heavy session shipped megabytes to the browser on every history reload (one real message reached ~3.9 MB of content). New rows never store base64 in parts, the read path falls back gracefully for old rows, and `flask backfill-attachment-paths` moves the remaining payloads to disk so even untouched sessions reload as plain text edges. See the Added entry above for the write/read/migration design. Tests: `tests/test_multi_attachment.py::TestMultiAttachmentPersistence`, `tests/test_cli.py`.

- **Multi-image attachments are now visible in the chat bubble** — two defects made attached images disappear after sending: the optimistic render (before the POST returns) never included the multi-queue images, so a multi-image message showed text only until F5; and history reload rendered images 2..N as broken `<img>`, because only the first image was saved to disk while the rest existed as base64 inside the content JSON that `get_session_messages` strips wholesale for messages with a `file_path`. `send_message` now saves EVERY extra image to disk and stores its `file_path` in the content JSON (the first image part too); the history loader strips `file_data` only for parts that have their own `file_path` (older rows keep their base64); the optimistic render reads the queued images as base64 so they are visible immediately; and the extra-attachment renderer skips parts with neither `file_path` nor `file_data` instead of building a broken `data:` URL. Tests: `tests/test_multi_attachment.py::TestMultiAttachmentPersistence`, `tests/test_multi_attachment_ui.py`.

- **The first attached image is no longer dropped from the chat bubble** — `displayMessage()` split the content attachments into the legacy first one (rendered from the `fileData`/`filePath` parameters) plus inline extras and unconditionally skipped index 0, but the optimistic multi-image send passes no parameters (queued images never occupy the legacy slot), so nothing rendered that first attachment: a message with 4 attached images showed 3 in the chat and 3 in the exported HTML (the export mirrors the live DOM), and a single attached image showed none at all until F5. The extras are now gated on those parameters actually being present, so a content-only attachment list renders in full, while history reload (which carries the row-level `file_path`) keeps its previous first-image + extras layout. Tests: `tests/test_multi_attachment_ui.py::TestAttachmentChips::test_first_content_attachment_skipped_only_when_legacy_renders_it`.

- **Session deletion frees the space of every attached image and no longer orphans live files** — `delete_session_and_messages` removed only the file referenced by the `messages.file_path` column (the first image), so extra multi-attachment images (whose paths live inside the content JSON) stayed on disk forever and the user's storage quota was never reduced for them; conversely, `flask cleanup-uploads` collected references only from the same column, so it would have deleted the on-disk extra images of LIVE sessions as "orphans". The deletion routine now parses the content JSON and unlinks every referenced file (deduplicated, each size subtracted from the quota), and `cleanup-uploads` builds its reference set from the `file_path` column AND the content JSON. Tests: `tests/test_db.py::TestMessages::test_delete_session_removes_extra_image_files`.

- **«Save as HTML» and voice recording work again** — the multi-attachment commit removed the legacy `#remove-file-button` markup from `chat.html` but left its click-handler registration in `chat-init.js`, so `getElementById(...).addEventListener` threw a TypeError that silently killed every later init binding: the Save-as-HTML button, the voice-record button and the Escape-key handler never got their listeners (the buttons simply did nothing). The stale registration is gone, and `sendVoiceMessage()` (chat-recording.js) no longer touches the removed `#file-preview-name`/`#file-preview-size` spans — the voice+image preview now renders through the same attachment chips as every other attachment. Tests: `tests/test_multi_attachment_ui.py`.

- **Exported chat footer mirrors the live site (About dialog included)** — the saved HTML kept the retired two-line footer (full name + copyright) while the live site shows a single clickable brand label that opens the About dialog. The export now renders the same one-line footer brand (`FLAI v12.4` / `FLAI v12.4`, localized via `footer_short_name`) plus an embedded copy of the About dialog — full name, version, GitHub link and copyright — with the same markup classes, the same `about-*` styles from `header-footer.css` (dark theme follows the export's theme), and ~30 lines of inline JS for open/close/Escape. The custom admin logo is embedded both in the exported header and in the About dialog (the header logo's `alt` now reuses the site name instead of a hardcoded «FLAI Logo»). Tests: `tests/test_multi_attachment_ui.py::TestExportAllAttachments`.

- **Voice or document plus images no longer wait for F5** — the legacy-slot send branch (`sendMessage()` in `app/static/js/chat-init.js`) called `displayUserMessage()` without the queued images, so with a voice recording or a document in the legacy slot AND images in the multi-queue the optimistic message carried only the legacy file: the images were uploaded and appeared after a page reload, but the tempId relabel (and the user-message SSE echo guard) never re-renders from server content, so they stayed invisible for the rest of the session. The branch now reads the queued images as base64 and passes them as `extraParts`, exactly like the image-only branch. Verified with a Node harness running the real `sendMessage()`: old code doc+3 images → 0 images and audio+3 images → 0, new code → 3, 3 and 4 (image-only). Tests: `tests/test_multi_attachment_ui.py::TestAttachmentChips::test_legacy_slot_send_renders_queued_images_too`.

### Changed

- **CPU timeouts scaled for slower media generation** — CPU-only image generation/editing gets 1.5× and video 2× the headroom: `SD_CPP_TIMEOUT` 1800 → 2700 s, the CPU client `LTX_VIDEO_TIMEOUT` pinned to 7200 s in `docker-compose.cpu.yml` (the shared `.env` value stays GPU-tuned), and the LTX container's `LTX_GUNICORN_TIMEOUT` raised 7300 → 14600 s so long runs surface as a localized timeout error instead of a dropped connection. The video CPU planner's auto time-budget (85% of the timeout) and the queue processing TTL follow automatically.

- **The version has a single source and the About dialog spells the project out** — the footer label, the About dialog and the exported chat each carried their own copy of the version string, and the dialog itself showed only the full name and the copyright. `APP_VERSION` in `app/config.py` is now the only place the version is defined (the Prometheus `flai_web_info` metric and `window.FLAI_VERSION` read it from there; the Docker image installs `requirements.txt` only, so package metadata could not be used), the dialog renders four lines — full name, `v12.4`, `https://github.com/barval/flai` and the copyright — and the footer label and chat export reuse the same constant. Tests: `tests/test_app_version.py`, `tests/test_branding.py`.

## [v12.3] — 2026-10-02

### Added

- **Interactive API reference at `/v1/docs`** — the public API was documented as prose only: `docs/API.md` for the contract and a separate `docs/openapi.yaml` that had been frozen at the internal web/admin API of v8.2 and never covered `/v1` or served anywhere. flasgger (`flasgger==0.9.7.1`) now renders a Swagger UI over the new hand-written `docs/openapi-v1.yaml` (OpenAPI 3.0.3, 24 paths / 29 operations, every `/v1` route with request and response schemas, examples and the localized OpenAI error envelope) at `/v1/docs`, with the machine-readable document at `/v1/openapi.json`. Both endpoints are deliberately public — a spec is not data — while every operation they document still requires a Bearer key. The UI assets are bundled with the package, so the page works fully offline with no CDN: the upstream template's Google Fonts stylesheet link is dropped by a local `app/templates/flasgger/head.html` override, and `rule_filter` is disabled so a view docstring can never leak into the served document. `tests/test_api_docs.py` fails the build when a registered `/v1` route has no spec entry (and vice versa), which keeps the reference from drifting from the implementation.
- **OpenAI Files-compatible document endpoints** — `GET/POST /v1/files`, `GET/DELETE /v1/files/{file_id}`, `GET /v1/files/{file_id}/content` plus FLAI aliases under `/v1/flai/documents*` share the same owner-scoped handlers: listing and metadata serialize only OpenAI fields (`id`, `filename`, `bytes`, `created_at`, `purpose`, FLAI `index_status`) and never expose filesystem paths; uploads reuse the web validation chain (`validate_file` magic/extension check, `MAX_DOCUMENT_SIZE_MB` → 413, document quota → 413, image auto-resize/conversion, UUID storage names under `DOCUMENTS_FOLDER/<login>/` with realpath containment) and enqueue the existing `index_document`/`describe_document_image` queue tasks; download resolves the stored relative path with realpath containment; deletion removes the RAG index entry, the file and the DB record for the owner only; foreign/unknown ids return the same `404 file_not_found` without a filesystem oracle. Tests: `tests/test_api_documents.py`.
- **Owner-scoped RLM deep analysis, `POST /v1/flai/rlm`** — validates `RLM_ENABLED` (otherwise `403 rlm_disabled` and `GET /v1/flai/me` reports `rlm: false`), session ownership and document ownership (foreign session or document id returns `404` without existence disclosure), requires a question plus at least one owned document or an uploaded image (JSON or multipart), applies the chat image quota/resize pipeline, persists the user turn into the API session history, enqueues through the existing `add_rlm_task()` and registers the task in the owner index, so the standard `/v1/flai/tasks` polling flow works. Tests: `tests/test_api_rlm.py`.
- **Session and history endpoints** — `GET/POST /v1/flai/sessions` and `GET /v1/flai/sessions/{session_id}/messages` (limit clamped to 1–200, `offset >= 0`, `has_more` pagination, message shape identical to the web API) give API clients durable conversation storage; creation uses the key owner's language for the default localized title and never touches the web last-session pointer; foreign sessions return `404 session_not_found`; all `/v1` responses stay cookie-free. Tests: `tests/test_api_sessions.py`.
- **OpenAI-compatible image and video generation, async** — `POST /v1/images/generations`, `POST /v1/images/edits` and `POST /v1/videos` enqueue the same GPU-queue tasks the web chat uses and return `202 Accepted` with a poll URL; no model generation ever runs inside the HTTP request. Image edits go through a dedicated top-level `api_image_edit` queue type (slow worker, GPU serialization) while ordinary `type=image` chat keeps its existing multimodal path; uploads pass the same validation (`magic`, quota, resize cap, base64 file data) and path-like file references are never accepted. Video options are validated against the configured `VideoModule` instead of being passed through. `response_format` supports `url` only — `b64_json` is rejected because media is stored server-side and downloaded via the new owner-checked `GET /v1/flai/tasks/{task_id}/content` endpoint, which resolves the task's session/message with an owner join and serves the file with `realpath` containment under `UPLOAD_FOLDER`. Completed image/video task responses carry `content_url` (video tasks also mirror it as `url`), the prompt/media turn is persisted into the API session history, `/v1/flai/me` reports `images`/`videos` capability flags, and all new endpoints share the per-owner `API_RATE_LIMIT` budget. Tests: `tests/test_api_v1_media.py`, `tests/test_api_bridge.py`, `tests/test_api_tasks.py`, `tests/test_queue.py`.
- **Browser clients can call `/v1` once an origin is allowlisted** — a page in a browser cannot read a cross-origin response at all without `Access-Control-Allow-Origin`, so the API was usable only from curl or from a server. The new `API_CORS_ORIGINS` variable takes a comma-separated list of origins; it is empty by default, which keeps the API closed to browsers. Origins are matched **exactly** and never by prefix (`https://home.example` does not admit `https://home.example.evil.example`), headers are added only to `/v1/*` so the allowlist can never be used to read the web UI cross-origin, and a preflight is cached for 600 s. Credentials are allowed because `/v1` is Bearer-authenticated and never relies on a cookie. Tests: `tests/test_api_limits.py`.
- **`/v1` bounds how many requests may wait for a queued task** — every synchronous request parked a request thread and a Redis subscription for up to `API_SYNC_MAX_WAIT` (600 s by default), so a burst of clients piled those up on a single-worker server with nothing to shed the excess. The new `API_MAX_CONCURRENT_WAITS` (default `64`) caps concurrent waiters: a full set answers `429` with `Retry-After: 1` and `code: too_many_requests` **before** the task is enqueued, so nothing is left running in the background. A slot is returned immediately when a request is rejected, times out or completes, and asynchronous media jobs do not hold one after they are enqueued. Both numbers are reported by `GET /v1/flai/me`. Tests: `tests/test_api_limits.py`.
- **OpenAI-compatible audio, `POST /v1/audio/speech` and `/v1/audio/transcriptions`** — speech synthesis returns the TTS service's actual MIME type (Kokoro WAV or Piper MP3) and rejects unsupported format requests instead of mislabeled output; transcription accepts a multipart audio file and returns JSON or plain text. Transcription uses a dedicated `api_transcribe` queue task (fast worker, no model VRAM, usage account, chat session or persisted message), and its transcript is not broadcast on the shared web SSE channel. Both endpoints are rate-limited per API key owner; language and gender default to the key owner's profile, and invalid language/gender values are rejected before calling a service. Files above `MAX_CONTENT_LENGTH` return a localized OpenAI 413 envelope. Capability flags become true only when the corresponding module is available. Tests: `tests/test_api_v1_media.py`, `tests/test_api_v1_ratelimit.py`.
- **Owner-scoped asynchronous task status and cancellation** — `/v1/flai/tasks`, `/v1/flai/tasks/{task_id}` and `/v1/flai/tasks/{task_id}/cancel` let clients list and poll API jobs without treating an unguessable UUID as authorization. A Redis registry records each task's owner/session/endpoint with the same TTL as queue results and caps the per-owner sorted-set index at its newest 500 IDs; requeued chat children inherit ownership only when complete metadata matches. Foreign or unknown IDs return 404, result serialization excludes paths and uploaded bytes, raw queue exceptions are replaced with safe errors, and cancel only reports success for active processing jobs because queued items cannot be removed safely by the existing queue API. Tests: `tests/test_api_tasks.py`, `tests/test_api_bridge.py`.
- **API foundation:** self-service per-user API keys are stored as SHA-256 digests and can be revoked. A Bearer-authenticated `/v1` blueprint exposes `GET /v1/models` and `GET /v1/flai/me`. API identity is request-local and does not create a browser session cookie. API keys are managed from the shared authenticated header.
- **OpenAI-compatible chat, `POST /v1/chat/completions`** — synchronous and SSE streaming (`"stream": true`, optional `stream_options.include_usage`). The request is persisted and queued exactly like a web message, so the LLM router — not the endpoint — decides whether the prompt needs reasoning, document search, web search or the vision model; the `model` field is accepted and ignored and `tools` / `response_format` / sampling parameters are accepted without effect. `usage` reports the real token counts recorded by the model that produced the answer. A task that requeues itself from the fast CPU worker onto the slow GPU worker is followed silently, so the client sees one continuous stream with a single `finish_reason`; `stream_token` events from other tasks and stage events (`reasoning_thinking`, `routing`, …) never reach the caller as assistant text, and a 15 s keep-alive comment protects idle connections. A client disconnect closes the subscription without cancelling the task, so the answer still lands in the web chat. New module `app/api_bridge.py` owns session resolution, enqueue, wait and stream; `docs/API.md` documents the contract.
- **API session continuity** — a stable `user` value maps `(login, user)` to one internal chat session through a Redis `api_conv:<login>:<sha1(user)>` pointer, `metadata.session_id` pins an exact session, and every response returns `flai_session_id`. A session that does not belong to the key owner is rejected with `404 session_not_found`. API turns are saved as normal message pairs under the API user's login, so they appear in the web chat and mark it unread.
- **API images** — OpenAI `image_url` content parts with inline `data:` URLs are accepted (first image wins, rest dropped), run through the same `resize_image_if_needed` cap as the web upload path, and are stored with their file fields so the image renders in the web chat. Remote URLs are rejected: FLAI is offline and will not fetch an image for a caller.
- **OpenAI-compatible embeddings, `POST /v1/embeddings`** — a single string or a batch is embedded with the RAG model through the new `api_embedding` queue task (classified `fast`, model `embedding`, excluded from the per-request usage account) and returned as an indexed `list` body. `encoding_format` supports `float` and `base64` (little-endian float32). No chat session is created and no message is stored. The request still takes the GPU lock, so a batch queues behind a running generation instead of competing with it.
- **API error envelope** — every `/v1` failure returns `{"error": {"message", "type", "param", "code"}}` with a message that starts with `⚠️ ` and is localized to the key owner's language. A handler failure without an answer (`is_error` with no `response`) is reported as an error instead of an empty success; a chat error that carries a persisted response stays `200` so the caller sees the same text the web chat shows. A wrong HTTP method on `/v1` returns the same envelope as JSON instead of the Flask HTML page, while web routes keep their default response. New `API_SYNC_MAX_WAIT` (default `600`) bounds a synchronous or streaming wait and returns `408` with the still-running task id — the task is not cancelled.
- **Asynchronous chat, `POST /v1/flai/chat/async`** — fire-and-poll chat for clients that cannot hold a request open while the GPU queue works: the same body as `/v1/chat/completions` (including `user` / `metadata.session_id` continuity and `image_url` parts), the same `enqueue_chat()` call and the same persisted web-shaped task, so the LLM router still decides which subsystem answers. The route answers `202 Accepted` with `{id, object, status, poll_url}` and the answer is read from `result.response` by polling `GET /v1/flai/tasks/{id}`; `usage` reports the real token counts. The task is registered in the per-owner Redis index, so it is listed, polled and cancelled like any other async job, and the user turn lands in the web thread. No `API_MAX_CONCURRENT_WAITS` slot is taken, because the request returns before the model runs. Chat session resolution is now shared by both chat routes (`_resolve_chat_session`). Tests: `tests/test_api_chat_async.py`.

### Changed

- **Site personalization (admin tab) and a single-line footer** — the admin panel gains a "Personalization" tab: a custom header logo (PNG/JPEG/WebP ≤ 2 MB, magic-byte validated, ≥ 16×16, downscaled to 128 px with alpha preserved and converted to PNG, served admin-only with a `?v=` cache-buster and realpath containment under `data/branding/`) and localized site names. Names are all-or-nothing: both `site_name_ru` and `site_name_en` (≤ 40 chars) are required, saving one empty is refused, saving both empty resets to the default brand (`FLAI` / `FLAI`); the resolved name is rendered in the header, the browser tab title and exported chats per session language, with a clamp()+ellipsis header rule for long names on narrow screens. Until a custom pair is set (or after a delete) the built-in logo/name render. The two-line footer became one short clickable line ("FLAI v12.3" / «FLAI v12.3», 30 px bar) that opens an About dialog with the built-in logo, the full name and the copyright — reclaiming chat viewport space on mobile; the dialog and the Personalization tab follow the light/dark theme, and all layout height formulas (admin/chat/login containers, table wrappers) were recalculated for the 30 px footer with `100dvh` (px fallback) on the mobile admin container, fixing bottom-clipped tab content on mobile Chrome. Full backups now include `data/branding/` and the `branding_settings` table. Tests: `tests/test_branding.py` (20).
- **The header shows one button less: the username opens API key management** — the authenticated header carried a plain username label *and* a separate `🔑 API keys` button that both meant "who you are" and "manage keys", so the second row ran out of room on narrow mobile screens. The username label is now the panel trigger (`<button id="api-keys-btn" class="user-name">` with a `▾` affordance, `aria-haspopup` / `aria-controls`), the standalone key button and its `api-keys-button` message id are gone, and the panel itself is unchanged — it is anchored to the viewport, so it does not follow its trigger. Long names are ellipsized instead of pushing the language switcher off-screen, the trigger is reachable by keyboard (`focus-visible` outline) and the panel closes exactly as before; `app/static/js/api-keys.js` needed no change because the element id was kept. Tests: `tests/test_api_keys_ui.py`.

### Fixed

- **`get_user_documents` no longer crashes on string timestamps** — the datetime-detection branch used `hasattr(dt, "replace")`, which is also true for plain strings (`str.replace` exists), so a document row whose `uploaded_at` arrived as the formatted string produced by `get_current_time_for_db()` raised `AttributeError: 'str' object has no attribute 'tzinfo'` instead of being parsed. All three timestamp branches (`uploaded_at`, `indexed_at`, `indexing_started_at`) now check `isinstance(dt, datetime)`. Surfaced by the new API document-listing tests against the mock database.
- **`/v1` now enforces the rate limit it advertises** — `GET /v1/flai/me` reported `rate_limit: 60 per minute;1000 per hour`, but nothing limited the endpoints and no `API_RATE_LIMIT` variable existed, so a single client could queue expensive work without bound. The new `API_RATE_LIMIT` variable (default `60 per minute;1000 per hour`) is enforced on chat, embeddings, speech and transcription, and is counted **per API key owner**, so several keys of one user share a budget while one noisy client cannot spend another user's quota. A spent budget returns `429 rate_limit_exceeded` in the OpenAI envelope, localized to the key owner's language, **before** any task is queued; the response includes `Retry-After`. The introspection endpoints (`GET /v1/models`, `GET /v1/flai/me`) stay unlimited, and the web login limiter keeps its own HTML page. Tests: `tests/test_api_v1_ratelimit.py`.
- **Per-app background threads are now stoppable** — every `create_app()` starts an SLM merge watcher and (with the llama-swap backend) a crash-loop watchdog. Both loops ran `while True: time.sleep(...)` with no way to stop them, so a test suite that builds hundreds of apps accumulated hundreds of live threads, each holding an app context and a Redis client: `tests/test_api_v1_embeddings.py` left **43** live threads after 21 tests and `tests/test_api_v1_chat.py` left **63** after 31. Both loops now wait on a per-app stop event instead of sleeping, so a stop request is honoured immediately rather than after the current poll interval, and `stop_watchdog()` / `stop_slm_merge_watcher()` end the thread. The `test_app` teardown calls them through the new `stop_app_background_threads()`. The same two files now leave **1** unrelated thread. The GPU-busy guard of the watchdog is unchanged — the loop still skips its whole tick while `ResourceManager.is_gpu_busy()` is active. Tests: `tests/test_health_monitor.py`, `tests/test_slm_merge_watcher.py`.
- **Translation catalogs: stale entries no longer fall back to English** — `pybabel update` keeps a changed source string as a *fuzzy* entry and `gettext` ignores fuzzy translations, so after earlier wording changes Russian users saw English for the conversation-search errors, for «Message not found» (it showed «Session not found»), for the VRAM notice (`CPU` was translated as `GPU`), for the invalid-response notice and for the empty multimodal description. All 8 such entries are retranslated and un-fuzzied in both catalogs, 3 VRAM/quota strings that had no Russian text at all are translated, and the English `secure_context_required` string no longer starts with its own msgid glued in front of the real sentence.

## [v12.2] — 2026-09-29

### Added

- **Model Hub (admin):** search Hugging Face for GGUF models directly from a new admin tab, see a VRAM/RAM fit badge for each model file before download, and download models with resume, progress, cancel and sha256 verification. Fit estimation reuses the tier classifier extracted into `app/vram_estimate.py`.
- **Model Hub: delete downloaded models from disk** — a successful download writes a persistent `<file>.hubmeta` marker (`model_hub.py:_write_hubmeta`): repo, main file, companion names, installed time. Already-downloaded files show a **✓ Downloaded** badge + **Delete** button in the Hub tab, and a new **«Downloaded models»** panel on the Models tab lists every `.gguf` in `/models` with size and a Hub flag (`GET /admin/api/hub/installed`). `POST /admin/api/hub/delete {filename}` removes the model **and its companions** (from the marker; files without a marker fall back to the single file — a manually-placed model is removed alone and its companion files stay untracked, to be deleted by hand) and drops the matching `gguf_models_cache` rows via `remove_gguf_cache_entries()` (`app/utils.py`). Only basenames are accepted and a `realpath` check keeps every target inside `/models`; a file currently selected as the base model of a module is refused with 409 `in_use`. Deleting works fully offline.
- **Model Hub offline detection** — `GET /admin/api/hub/reachability` probes Hugging Face with a short 5 s timeout; when HF is unreachable the Hub tab shows a localised banner («No access to Hugging Face…») and offers the manual path: drop `.gguf` files into `/models` then press «Update model list» in the Models tab.
- **Model Hub service files and progress** — multi-part model sizes sum all shards; draft/MTP and FastMTP files are treated as companions, not separate model choices. Supported noMTP models offer one selectable Q4_0/Q8_0 draft head (Q8_0 default). Progress stays visible when searches change and is restored after same-tab reloads; sizes use grouped whole MB rounded up. Progress job state is readable across web processes through Redis.
- **Mobile admin layout** — Model Hub filters and result tables, plus the Downloaded models list, scroll horizontally on narrow screens instead of wrapping labels or compressing rows.
- **CPU image degradation** — SD generation and editing in CPU-only mode halve **both sides** of the resolution (`1024×1024` → `512×512`, ~4× fewer pixels ≈ ~4× faster) so the diffusion run finishes inside the request timeout — it used to die with «Image generation timeout (1800 s)» around step 3/10. The edit path additionally downsizes the source image and its target size. The user gets a localised notice "CPU mode: reduced resolution …" via the existing `resize_notice` channel (saved assistant message). Tests: `tests/test_sd_cpp_module.py`.

## [v12.1] — 2026-09-26

### Added

- **Conversation history search** — the router's `[-HISTORY-]` category searches messages across the user's previous chat sessions and supplies ranked matches to the reasoning model. Broad “what have we discussed?” requests get an overview from stored session summaries or representative messages. Native chat tool calling exposes the same capability as `history_search`. Search handles Russian and English queries, excludes the current message/session for router-driven lookups, and extracts text from serialized multimodal messages without indexing attached media payloads.
- **Router: action-time principle, "decide by intended result", and micro session context** — three coordinated router improvements (ideas 1+2+3):
  - *Action-time principle.* `prompts/{ru,en}/base_text.template` opens with an **ACTION TIME** section that decides first whether the request is about a **past** action (past-tense verbs in the user's language: "we watched", "we discussed", "you sent", "there was", "yesterday's footage") → `[-HISTORY-]`, or an action to perform now/in the future → the normal category. Categories 2-6 and 10 (including camera and other snapshot/media categories) never capture questions about the past.
  - *Result-based wording.* Camera category now reads «show me the **current** picture from the camera», «camera — only a request to see the room state **right now**»; the router system prompt adds «CAMERA/snapshot of a room NOW → [-CAMERA-]. QUESTIONS ABOUT THE PAST (what was viewed/discussed/sent earlier, including camera snapshots and other media) → [-HISTORY-]».
  - *Micro session context.* `BaseModule.build_router_context()` feeds the router the last `ROUTER_CONTEXT_MESSAGES` (default 6, ≤`ROUTER_CONTEXT_MSG_CHARS`=240 chars each) real text messages plus up to `ROUTER_SLM_FACTS` (default 2) SLM long-term-memory facts, so "did we look at the camera snapshots?" right after a camera look at a corridor routes to `history` instead of firing the camera again. `app/db.py:get_session_recent_history()` returns the **newest** messages (id DESC tail) with the same generation-marker pair filter as `get_session_text_history`, excluding the just-sent message (`exclude_message_id`). The queue passes the freshly saved message id into `process_message(recent_context=...)` via `build_router_context` in `_route_text_action`. New env vars `ROUTER_CONTEXT_MESSAGES` / `ROUTER_CONTEXT_MSG_CHARS` / `ROUTER_SLM_FACTS` (defaults in `app/config.py`). Tests: `tests/test_base_module.py`, `tests/test_db.py`.

### Fixed

- **Swapped admin panel token columns** — the «Outgoing tokens» and «Incoming tokens» columns in the admin Users table showed the opposite totals: outgoing displayed the user-prompt sum (`prompt_tokens`) and incoming the model-reply sum (`completion_tokens`), while the headers imply the reverse. The SQL aliases in `/admin/api/users` now bind `outgoing_tokens` to `completion_tokens` (model replies, what the server sends out) and `incoming_tokens` to `prompt_tokens` (user prompts, what the server receives). Sorting and the JSON API are fixed by the same change.
- **SLM hybrid recall returned 500 on every keyword hit** — `_recency_boost()` compared `created_at` with `<= 0`, but the daemon stores ISO-8601 strings in `atomic_facts.created_at`, so any `/recall` that matched a fact written through the daemon raised `TypeError` and returned 500 — the extracted facts silently vanished from the prompt context on those queries. `_recency_boost()` now parses ISO timestamps (and epoch ints) and yields a neutral 1.0 for unparseable values. Regression tests: ISO-string recency and ISO-created_at hybrid recall (`tests/test_slm_recall.py`).
- **SLM profile deleted together with its user account** — `delete_user()` in `app/userdb.py` now also permanently removes the user's SuperLocalMemory profile through the new `POST /delete-profile` wrapper route (`services/superlocalmemory/slm_http.py`): temporary daemon switch to the target profile → GDPR erase (confirm-guarded, only operates on the active profile) → restore the previously active profile → remove the profile row (the daemon refuses to delete the active row). The erasure verdict is validated against the per-table **user-data counters** rather than the daemon's `success` flag (`_erasure_user_data_clean()`), because `write_commits`/`erasure_receipts` are intentionally immutable system/journal artifacts — profiles with a write history still wipe cleanly. A failure is logged and never blocks the account deletion. `default`, unknown, blank and currently active profiles are refused (400/404). On this host the leftover test profiles (`probe_zz`, `test`) and the E2E scratch profile were removed; the daemon's active profile had pointed at a non-existent profile row and was reset to `default`.
- **RAG context dropped whole documents that scored low on the query** — the reasoning context was built purely from the semantic top-k (`rag.search(..., top_k=20)` → 15 chunks), so a contract whose chunks all scored below a competing document never reached the model; queries like «in which cities does the user own property» answered only about one city and silently missed another purchase (both were in the user's index). `rag.search()` now supports `file_coverage=True`: for each indexed document of the user missing from the semantic top, its best chunk is fetched with a per-`doc_id` filter and appended to the results (`limit` bounded by `coverage_max_files`, default 6) marked with `payload['coverage']=True`. The three reasoning-context builders (`_process_reasoning_request`, `_process_rag_task`, `_process_rag_task_stream`) pass `file_coverage=True`, let coverage chunks bypass the relevance threshold filter, and keep the top-15 semantic cap separate from coverage so the context cannot be flooded. Tests: `tests/test_rag_module.py` (default no-query, appended-missing-docs, skipped-when-too-many-missing).
- **RLM answered in the wrong language and finished before reading all documents** — the actor's user prompt and the `llm()` sub-model system prompt were hardcoded English, and the template told the model to «call final(response) immediately once you have enough information», so a Russian analysis sometimes returned an English reply (~3724) or a single-document answer that missed the other contract (~3720). `prompts/{ru,en}/rlm.template` now injects `{response_language}` (via `response_language_name(lang)` in `build_system_prompt`), `build_user_prompt()` is localized and instructs the actor to examine every corpus file, and `broker_llm()` uses a language-matched system prompt. The «call final immediately» rule is replaced with «do not call final until EVERY corpus file has been examined», and an **anti-premature-final guard** rejects a `final()` call for a multi-file corpus before any `python` corpus inspection (`sandbox.python_exec_count`) with a corrective tool message — the run continues instead of returning the premature answer. Tests: `tests/test_rlm_module.py`.
- **Reasoning model returned 502 under llama-swap JIT loading** — with `DEFAULT_TTL["reasoning"]=1s` the 35B reasoning model is unloaded between requests; a follow-up request that hits the ~30-40 s reload window got a transient 502 and, because the message body is non-empty, the queue's empty-output retry never ran. `chat_stream()` now retries 502 up to **3 attempts** for the reasoning model (was 1), and `_process_reasoning_request()` retries once when the collected stream is an HTTP error marker (502 / «HTTP error») and logs the failure body — `TTL` was deliberately not raised to keep VRAM headroom for the resident multimodal model.

## [v12.0] — 2026-09-24

### Added

- **Per-user token totals in admin panel** — the Users table now shows sortable outgoing-token totals (user prompts, `prompt_tokens`) and incoming-token totals (assistant replies, `completion_tokens`) after Sessions. Full backups already include `chat_sessions` and `messages`, so restored totals are recalculated from the restored messages; users-only backups remain limited to the `users` table and do not contain token history.
- **Per-request token usage counters in the message header** — every chat response (fast chat, reasoning, RLM, requeued reasoning, and history reloads) now shows its real input/output token totals between the ⏱️ duration and the 🚀 tokens-per-second segments of the header: `…| ⏱️ 12.4 s | 🔢 (↑45 ↓1 234) tok | 🚀 0.8 tok/s |`. Backend: a thread-local per-request usage account in `app/utils.py` (`begin_usage_account()` / `record_usage_for_current()` / `finish_usage_account()`); every LLM call in a request accumulates `prompt_tokens` + `completion_tokens` through `_record_prompt_tokens()` in `app/llamacpp_client.py`. The account is opened centrally in `_process_request()` for **every** LLM task type (text, image chat, image gen/edit, video, camera, audio, reasoning, RLM) — bookkeeping-only tasks (indexing, fact extraction/merge) are excluded and their accounts dropped by the worker finally clause. Because reasoning/image/video run on a different worker than the chat fast-path, the half-account is carried across the requeue inside `request_data` (`request_id`, `submitted_at`, `usage_accum`; `_requeue_reasoning_task()` / `_requeue_image_task()` / `_requeue_video_task()`), reopened on the slow worker with the already-accumulated totals as a bias, and consumed at respond time (`_save_and_respond()`); the result dict and `messages.prompt_tokens` (new `INTEGER` column via `app/database.py` migration + `save_message()` in `app/db.py`) both carry the real numbers. Camera produces a snapshot + description message pair — `_save_and_respond(consume_usage=False)` keeps the account open for the description, which consumes the merged totals. Unknown/absent values (legacy rows with `prompt_tokens=NULL`) render only the known side (`🔢 (↑45) tok`) instead of a misleading `↓0`. The header tps now uses the **real** completion tokens divided by the full request duration (`submitted_at` → finish). Frontend: `tokenStatsHTML()` helper (`app/static/js/chat-utils.js`), new `promptTokens` parameter on `displayMessage()` (`chat-messages.js`), rendered in the live finalize path of `events.js` and the history reload; the section is omitted when there is no token data (e.g. system-message surrogates). Tests: `tests/test_usage_account.py`, `tests/test_request_usage_flow.py`, `test_save_message_with_token_counts` in `tests/test_db.py`; JS helper covered by `node -c` in `tests/test_js_syntax.py`.
- Recursive Language Models (RLM) deep-analysis mode: an explicit "Deep analysis" toggle routes large documents through a reasoning actor that programmatically inspects the corpus with an isolated Python sandbox, an `llm()` sub-call, and optional web fetches. One GPU task holds the resident reasoning model for the whole analysis; progress streams via localised stages and a collapsible trace.
- Documents for RLM are picked by clicking them in the chat documents panel (green `.rlm-selected` frame + `✓`, live counter next to the toggle; `rlmSelectedDocs` in `chat-documents.js` syncs the hidden `#rlm-docs` multi-select).
- An attached image can join an RLM analysis: the multimodal model produces a detailed text description (`describe_image_for_rlm()` in `modules/multimodal.py`, new `prompts/{ru,en}/rlm_image.template`) that becomes a `"Image (file_name)"` corpus document; a failed description surfaces a localised error. The route now accepts `multipart/form-data` (quota check, `resize_image_if_needed` with a notice, `save_uploaded_file`, user message with the image persisted). If the toggle cannot start (no documents and no image, or an image without a question) it is auto-unchecked and the request falls through to the normal send flow.
- The image description prompt was split into two parts — a factual description and a verbatim transcription of readable text (`6884880`) — so tables, captions, and labels in the image survive into the corpus.
- **Resource-adaptive RLM budgets:** the per-host actor step allowance now comes from a hardware resource ladder — `_resource_step_budget()` (`modules/rlm.py`): 24 GB+ VRAM→18, 16 GB→12, 12 GB→10, 8 GB→8, CPU/<8 GB→6; `RLM_MAX_STEPS` (18) is only a hard ceiling. The context window never cuts steps — `_obs_trunc_for_context()` compresses per-step observations instead (down to an 800-char floor) so the trajectory fits 95% of the reasoning window; a window too small even for a minimal one-observation-per-step trajectory still degrades to 1 step instead of dying with «Request too long». `RLM_TASK_TIMEOUT` (0) auto-derives the wall-clock deadline from the step budget and platform via `_auto_task_timeout()` (GPU 120+90×steps, CPU 240+300×steps seconds — CPU hosts get a ~3× per-step budget so slow generation is never cut short); `-1` disables it, positive values are used as-is; on expiry the run ends with the localised «task exceeded the time limit» error and the partial trace is saved to Redis. The **final step is called with no tools at all** (previously the model could ignore the finalize nudge, burn the last step on another tool call and the run died at «step limit reached» — observed in production), and the sandbox import refusal now explains the alternative (`'re' and 'math' are already available`) instead of a bare «Forbidden syntax: Import» that the model repeated (2 steps burned). Plus an OOM guard: the total corpus size is capped at `RLM_MAX_CORPUS_CHARS` (default 50 000 000, `app/config.py`) — an oversized corpus is rejected with a localised error **before** any GPU/VRAM work or model load. 22 tests across `tests/test_rlm_module.py` / `tests/test_rlm_sandbox.py`.
- **llama-swap config rewrite storm killed:** `write_config()` (`app/llama_swap_config.py`) now compares the generated YAML with the on-disk file and skips the write when identical — every `docker exec … flask`/`create_app()` invocation used to rewrite the config unconditionally, and llama-swap (`-watch-config`) reloads on every write, shutting down running model groups mid-request (a user's RAG query died with 500 «group is shutting down» on the embeddings call between the router response and the search, silently degrading the route to context-less reasoning). 2 tests in `tests/test_llama_swap_config.py`.
- **RAG query embedding retried once:** `_get_embedding()` (`modules/rag.py`) retries a failed embeddings call after 2 s — a transient llama-swap failure (config reload, group shutdown) no longer silently converts a RAG route into context-less reasoning. Mirrors the existing `_get_batch_embeddings()` retry pattern. 2 tests in `tests/test_rag_module.py`.

- **Image processing in chat documents** — image files join the document corpus: the upload route (`app/routes/documents.py`) accepts the same `image/*` set as chat uploads (jpeg/png/bmp/webp/tiff/gif/heic), auto-resizes and converts them to a normalized JPEG with a localised notice (`resize_image_if_needed`), persists an `image/*` row, and enqueues a `describe_document_image` task. The multimodal model then produces a text description that becomes a `"Image (file_name)"` corpus document for RAG/RLM — so a document corpus can include scanned pages and diagrams whose text is not extractable. Corpus budget: `MAX_DOCUMENT_SIZE_MB` (default 10, `app/config.py`; precedent was 5) — the config value is the single source of truth for both the upload check and the frontend hint. Tests: `tests/test_documents_routes.py`.
- **OCR for scanned PDF documents** — when normal text extraction finds no text in a PDF, indexing queues a page-OCR task instead of failing. `pdfinfo` gets the page count, `pdftoppm` renders pages to bounded-size JPEGs, and the multimodal model transcribes/describes each page. The result is saved as a companion `.recognized_text` file and fed back through normal RAG indexing. Poppler utilities are included in the web image.
### Fixed

- **HTML preview of freshly generated code always failed** — clicking ▶ on a just-generated HTML answer always alerted "Preview for this message is unavailable", and the preview only worked after a page refresh. Root cause: `save_message()` (`app/db.py`) returned `cursor.lastrowid` — which is **always 0 on PostgreSQL/psycopg2** (a SQLite-ism; the real id is generated by the column sequence, so the DB row itself was always correct). Every consumer of the return value silently got 0: `_save_and_respond()` put `message_id: 0` into the result dict, `finalizeStreamedMessage()` skips `streamMsg.dataset.messageId` for the falsy id → the live message element had no `data-message-id` → `handleOpenHtmlClick()` alerted. `message_new` SSE events also carried `message_id: 0`, so `onMessageNew()` bailed at its own falsy-guard and the inline render path was dead code. Fixed with `INSERT … RETURNING id` + `fetchone()["id"]` (the `_MockDatabase` test cursor already emitted `{"id": …}`). Two follow-up defects surfaced once real ids started flowing: `onMessageNew()` pre-added the message id to `displayedMessageIds` **before** calling `displayMessage()`, which then refused to render ("already in displayedMessageIds set") — non-streamed answers (RLM, camera) would never render live (only after F5); the pre-adds are removed (displayMessage owns dedup via DOM query + set) and message_new skips rendering while a stream is active for the session (the finalize path renders the same message — no duplicates). Reproduced end-to-end with headless Chrome against the live server: before the fix the fresh message rendered with `data-message-id: null` and clicking ▶ alerted; after the fix the same flow renders a real id and the preview opens with zero alerts.
- **Input token counter invisible in every rendered message** — the live header showed `🔢 (↑96) tok` with the input side silently missing although the DB row held both numbers, and the values flip-flopped after a page reload/language switch. Root cause: the `window.displayMessage` wrapper in `chat-init.js` declared **18** positional parameters while the wrapped `displayMessage` in `chat-messages.js` has **19** (`promptTokens` was added by the token-counter feature) — the wrapper dropped the 19th argument, every UI path that goes through `window.displayMessage` (history reload, `result_completed`, `message_new`, camera pair) rendered `parseInt(undefined)` → NaN → the ↓ segment hidden, while paths calling the function directly (e.g. `chat-messages.js` internal history loop) kept working — explaining the "works in one profile, gone in the other" behaviour. The wrapper now forwards all 19 parameters. Guard rail: new `tests/test_js_signatures.py` asserts the wrapper's parameter list equals the wrapped function's and that it forwards every parameter positionally (verified to catch the regression when the 19th arg is removed again).
- **HTML preview rendered a blank screen** — the chat ▶ button opened generated HTML via a `blob:` URL, and blob documents inherit the creator page's CSP: the strict chat policy (`script-src 'self'`, `connect-src 'self'`) blocked CDN imports, so any generated page loading e.g. Three.js from jsdelivr produced an empty tab while the same file opened from disk worked. The button now opens `GET /api/html-preview/<message_id>` (login + session-ownership validated): the endpoint extracts the message's first ```html code block and serves it with its own relaxed CSP (inline scripts/styles + whitelisted CDN origins jsdelivr/unpkg/cdnjs, `frame-ancestors 'none'` preserved; the `X-Own-CSP` marker skips the global `after_request` CSP override). `handleOpenHtmlClick()` uses the endpoint when the message has a `data-message-id` and alerts otherwise (the blob fallback is gone). **Three.js pages that skipped their import map are repaired server-side** (`_ensure_three_importmap()` in `app/routes/messages.py`): the model sometimes emits absolute CDN addon imports (`import { OrbitControls } from 'https://unpkg.com/three@0.160.0/examples/jsm/...'`) instead of the canonical `importmap` + bare-`three`/`three/addons/` pattern, and three r160+ addon modules internally import the bare `three` specifier — without the map the whole module graph fails to link and the preview (or a saved file) renders a blank screen. The helper detects a missing map, injects one (version taken from the first CDN URL, default 0.160.0) and rewrites unpkg/jsdelivr build+addons imports to the bare aliases; pages that already use an import map are untouched. Verified headless-Chrome end-to-end with the real generated Earth globe (canvas renders, zero resolve errors). 6 + 6 tests in `tests/test_html_preview.py`.
- **CLI exit traceback after `flask admin-password`** — every CLI command (`flask admin-password`, `flask cleanup-uploads`, …) crashed at interpreter exit with `AttributeError: 'RedisRequestQueue' object has no attribute '_shutdown_event'` (captured by the `atexit` handler in `wsgi.py`). Root cause: `_shutdown_event` was created in `start_worker()`, but CLI processes run `create_app()` with `start_workers=False` and the atexit path unconditionally called `stop_workers()`. The event is now created in `RedisRequestQueue.__init__` (so it always exists) and `stop_workers()` returns early when workers were never started (no misleading log noise). Works for server and CLI alike; regression test in `test_queue.py`.
- **English "Loading" flashed in the chat counter on refresh** — `base-translations.js` loads at the END of `base.html`, *after* a template's inline `window.TRANSLATIONS` block injected the localized values, but assigned its English defaults unconditionally (`window.TRANSLATIONS['loading'] = 'Loading...'`). On every chat page refresh the counter briefly showed "⏳ Loading..." even in a Russian profile (and the same affected `male_voice`/`female_voice`/`toggle_voice_gender`/`toggle_theme`). The file's own comment said these are *defaults to be overridden*; the load order did the opposite. Defaults are now applied only when a key is still missing (`window.TRANSLATIONS['x'] = window.TRANSLATIONS['x'] || '...'`), which is also load-order-independent. Verified in headless Chrome with the chat page's exact script order; source-level regression test in `tests/test_translations.py`.
- **HTML preview blanked every rescued Three.js page: injected import map was invalid JSON** — `_ensure_three_importmap()` built the import map by string concatenation in an f-string whose trailing `}}` collapsed to a single literal `}` (f-strings treat `}}` as an escaped brace). The result was `{"imports":{...}}` with one missing close brace, so the browser rejected it ("Failed to parse import map: invalid JSON") and the entire module graph failed to link — any generated page that imports Three.js addons by absolute CDN URL rendered a blank tab. The map is now serialized with `json.dumps()` (guaranteed-valid JSON, no manual brace bookkeeping). Regression test asserts the injected map parses (fails on the old code).
- **HTML preview blanked legacy-UMD Three.js pages under CSP** — generated pages that load a pre-module Three.js build from CDN (e.g. `cdnjs ...three.min.js` r126) self-execute through `Function()`/`eval`, which the preview's `script-src` did not allow (`'unsafe-eval'` missing). The bundle aborted before `THREE.Scene` existed (`Uncaught EvalError` → `THREE.Scene is not a constructor` → blank tab). The preview CSP now includes `'unsafe-eval'` — relaxed only on the preview response, the chat page keeps `script-src 'self'`. Regression assertion added to `test_preview_serves_html_with_relaxed_csp` (fails on the old CSP).
- **RLM corpus path (2df1f70)** — `_process_rlm_task()` passed the relative `doc["file_path"]` to `extract_text_from_file()`; the indexer joins `DOCUMENTS_FOLDER`, so users got the misleading «No extractable text» error for valid PDFs. The extractor now receives the same absolute path as the indexer. The per-step trace is also written to Redis (`rlm_trace:<task_id>`) when the run ends in an error (previously success-only), and the actor terminates within its step limit: `web_fetch` results are deduplicated (a repeated query returns a finalize instruction instead of new data) and a finalize nudge is injected when `step >= max_steps - 1`.
- **RLM sandbox under gevent (45cab73)** — the sandbox child now starts cleanly under the gunicorn gevent worker (previous fork+gevent combination produced empty answers); empty model output is retried inside the step loop.
- **RLM UX polish (5b1db04)** — the analysis title is derived from user-role messages only (a resize notice no longer defeats the auto-title); a plain string answer from `chat()` is treated as the final answer unless `_is_llm_error_string()` flags it, and success saves `model_type="rlm"` (🔬🧠 header emoji) with the full end-to-end `response_time`; stage labels carry the microscope wording («Deep analysis: …»).
- **Emoji consistency (06aaf71)** — the trace summary and toggle use the 🔬 microscope; the short-lived 🧩 puzzle glyph was dropped from the UI.
- **Queue workers leaked from tests (db5d328)** — `tests/test_rlm_module.py` constructed `RedisRequestQueue(app)` directly, starting real worker threads inside pytest; the test now passes `start_workers=False`.

## [v11.5] — 2026-09-18

### ✨ Features

- **Reasoning with fresh web data (`[-REASONING-WEB-]`)** — the router gains a 9th category for a complex query that also needs up-to-date internet data (analysis/comparison/essay over current events, statistics, trends). Previously such a follow-up landed in `[-REASONING-]`, which runs with `skip_rag` and no internet, so the model reasoned from stale weights — the earlier `[-SEARCH-]` turn's results were not carried over (the router is stateless and classifies the current utterance alone). `_parse_router_response()` (`modules/base.py`) now maps `[-REASONING-WEB-]` → `reasoning_web` (`needs_reasoning` includes both actions). `_route_text_action()` (`app/queue.py`) collects SearXNG results on the fast worker via `_process_search_task()` and re-queues the reasoning model with the `rag_context` (`rag_source="web_search"`), preserving the session history. A degraded/empty search falls back to plain reasoning instead of a hard error: `_process_search_task(graceful=True)` returns `{"status": "no_search"}` **without** persisting an error message to the conversation. `_get_model_for_task()` maps `reasoning_web` to `none` (CPU-only search phase) so the fast worker does not take the GPU lock. Both `prompts/{ru,en}/base_text.template` gained category 9, and the inline classifier hint in `process_message()` was updated. 2 tests in `TestReasoningWebRouting`, 2 in `test_base_module.py`.

## [v11.4] — 2026-09-17

### ✨ Features

- **Auto-fit context window at deployment (GPU seed)** — instead of one hardcoded context size for every GPU, `app/database.py` now auto-fits each model's `context_length` to the actual hardware. `_autofit_context()` reads the real GGUF metadata straight from disk (`arch_max_ctx`, file size, `expert_count`, `supports_mtp`, mmproj size) plus measured system RAM and GPU VRAM, then picks the largest tier goal (24 GB → 32768/32768, 16 GB → 32768/24576, 8–12 GB → 16384/16384, unknown VRAM → 32768/24576) that fits the model body + KV cache + mmproj inside the 85% VRAM / 70% RAM budget, stepping down through 32768→24576→16384→8192. If even the smallest step cannot fit fully (the model body itself is already bigger than VRAM), the goal context is returned unchanged and the existing per-layer `n_gpu_layers` degradation handles offload. Context migrations in `init_db` are now VRAM-aware too: they only raise a module's window when the auto-fit target is larger than the current value, so a smaller GPU never gets a window it cannot hold. 16 tests in `tests/test_autofit_context.py`.
- **CPU-only stack switched to lightweight models** — `deploy.sh` / `deploy-ru.sh` CPU branch now downloads gpt-oss-20b-mxfp4 (native MXFP4, CPU-friendly per llama.cpp) as the reasoning model instead of Qwen3.6-35B, and Qwen3VL-4B (~2.5 GB + mmproj) as the multimodal model instead of Qwen3VL-8B, with the CPU context window set to 8192. Vision, RAG, and SLM capabilities are preserved; the largest resident model on CPU drops to ~11 GB. `app/llama_swap_config.py` sets `--reasoning-format auto` only for gpt-oss architectures (the codeless thinking split), keeping the explicit format for Qwen/DeepSeek and avoiding server startup warnings.
- **Clipboard image paste in chat** — images can now be attached by pasting directly into the message input (Ctrl+V / mobile "Paste"). Clipboard priority: text-only → normal text paste; image-only → attached as a file; both text and image → the image wins (copying a picture from a browser often carries an HTML/text snippet alongside the bitmap). Pasted blobs (which have no filename) are wrapped into a generated `File` named `pasted_YYYYMMDD_HHMMSS.<ext>` (extension from MIME type, `jpeg` → `jpg`) and flow through the existing file-attach preview and `FormData` upload path — no backend changes. Handler in `app/static/js/chat-init.js`.
- **Fresh GPU deployments failed: llama-swap rejected the deploy.sh seed config** — `generate_llama_swap_config()` in `deploy.sh`/`deploy-ru.sh` wrote the bootstrap `llama-swap.yaml` in the old list format (`models: \n  - model: ...`), but llama-swap ≥ v243 (the floating `:cuda` tag now resolves to v255) requires `models` to be a map — llama-swap died on startup with `cannot unmarshal !!seq into map[string]config.modelMacroConfig`, and since the web app had not started yet nothing regenerated the file. Fixes: the seed config now uses the current map format (`logLevel` / `startPort` / `models.multimodal.cmd`, verified against llama-swap v255 in a container); the llama-swap image is pinned (`v255-cuda-b10991`, `v255-cuda13-b10991`, `v255-cpu-b10991`) in `deploy.sh`, `deploy-ru.sh` and both compose files so upstream format changes no longer break deployments silently.
- **`flask` CLI commands became a second invisible queue consumer** — any `docker exec flai-web flask <cmd> ...` invocation (e.g. `flask admin-password`) loads `create_app()`, which started the fast/slow queue worker threads; the threads are `daemon=False`, so after the command finished the CLI process hung forever, kept blpop-ing task queues from Redis in parallel with gunicorn, and processed tasks with its own (possibly stale) app state while its logs went to the lost docker-exec stdout. Observed on lenovo-book: chat web-search requests returned "⚠️ Search services are temporarily unavailable" while docker logs showed no worker/router/search output at all — the "0 results" verdict was produced by the CLI twin process with a stale module state. Fixes: `RedisRequestQueue(app, start_workers=False)` for CLI processes (`_is_cli_process()` detects `flask` in `sys.argv[0]` inside `create_app()`), `start_worker()` is now idempotent (`_workers_started` guard) so a second call can never spawn a duplicate worker set. 3 tests in `TestWorkerStartGuard`. To clean up an already-orphaned twin process on a running host: `docker restart flai-web`.
- **Whisper crashed on hardened hosts: "cannot enable executable stack"** — `libctranslate2` in the `onerahmet/openai-whisper-asr-webservice:v1.9.1` image is built with an executable-stack (`PT_GNU_STACK`) flag; hosts with a hardened AppArmor policy (Ubuntu 23.10+/24.04) deny execstack and the container dies on import (`Permission denied`), leaving ASR unavailable (AudioModule retries 5× then gives up per request). Fixed by adding `security_opt: [apparmor=unconfined]` to the whisper service in both compose files.
- **Fresh clones had no translations (footer, labels, language switch)** — `.mo` files are gitignored, the `./translations:/app/translations` bind-mount hides the ones compiled into the image, and the old deploy step compiled them only after the web app had already started (Flask-Babel reads catalogs at startup, so the restart was still required). `deploy.sh`/`deploy-ru.sh` now compile `.mo` before the first `up -d` (host `pybabel` when available, otherwise inside the container followed by a `flai-web` restart).
- **Reasoning stream buffers the whole answer on CPU (adaptive hold-back)** — the repetition-loop `_LoopGuard` (v11.4) holds back the last 1500 chars of a reasoning stream so a detected loop can be retracted, but on a CPU box (~1.6 tok/s on lenovo-book) a typical 600–1400 char answer never exceeded that window during generation: zero tokens were emitted mid-stream and the entire answer appeared as one block after generation finished (verified in DB: message id=60, 1395 chars / 543 tokens / 5.8 min). Fix: `_LoopGuard` and `_ReasoningStreamFilter` now shrink their hold adaptively on slow streams — after 40 `feed()` calls (many small feeds = slow generation) the hold linearly shrinks by 30 chars per extra feed, flooring at 300 chars (`_HOLD_FLOOR`). Fast GPU streams (few large chunks) keep the full 1500-char hold; loop detection still requires ≥600 chars of history and the post-stream safety net (`strip_repetition_loop()`) cuts anything the smaller hold-back lets through. On the CPU box the first visible token now appears ~320 chars into the answer and the rest streams progressively. 5 tests in `TestAdaptiveHold`.
- **Multimodal-stream task progress stages** — image chat and simple chat answered directly by the multimodal model now publish `task_progress` stages instead of staying silent until the first token: `analyzing_image` ("🔍 Analyzing the image...") at the start of `_process_image_chat_task_stream()` (covers both image-only and image+text requests) and `reasoning_thinking` («🤔 Thinking...») before the first model call in `_process_chat_with_tools()` on the streaming path (`stream and task`). Both reuse existing labels and the seconds counter; the frontend auto-removes the indicator on the first `stream_token`, and `[-IMAGE-EDIT-]`/`[-VIDEO-]` marker redirects continue with their own edit/preparing-generating stages. Non-streaming (legacy) paths deliberately emit nothing — they have no token event to clear the indicator (guarded by the `stream and task` condition). 4 tests in `TestMultimodalStageProgress`.

### 🔧 Fixes (since v11.3 release)

- **Watchdog health checks raced the GPU queue and failed reasoning tasks** — "Create an HTML file with an animation — a spinning ball" returned "⚠️ The reasoning model is unavailable: the GPU memory check failed". Timeline (from logs): `ensure_vram_for [reasoning]` unloaded all llama models (needs 13736 MB) and started a 15 s VRAM wait; inside that window the flai-watchdog (`app/tasks/health_monitor.py`, 60 s tick, no queue coordination) sent its periodic health check and llama-swap respawned the multimodal model (~8.5 GB) — free VRAM stayed at 7709 MB until the timeout. The watchdog is the only component sending tiny `max_tokens=1` completions, and the llama-swap log shows the cold multimodal load (651 bytes, 2.67 s) exactly between the wait polls, so roughly one reasoning request in four could hit the race. Fixes: (A) `ResourceManager` now tracks GPU transactions — a new `_vram_wait_busy` flag is raised for the whole `ensure_vram_for` unload+wait section and exposed via `is_gpu_busy()` (together with the existing `_sd_busy`/`_video_busy`) — and the watchdog skips its entire tick while a transaction is active; (B) the `ensure_vram_for` poll loop is self-healing: a model present in `/running` at that point was respawned externally and never goes away on its own, so the loop re-issues the (idempotent) unload POST on every poll instead of sleeping until the timeout; a model reappearing after a clean poll is WARNING-logged with its name. 7 tests in `test_ensure_vram_guard.py` + 4 in `TestWatchdogGpuBusyGuard`.

- **Currency conversions landed in offline reasoning** — "convert to rubles at the current rate £ 3,293.31" was classified as `[-REASONING-]` (category 7), which runs with `skip_rag=True` and never searches, so the reasoning model answered "the provided context has no data on the current rate" even after the decimal-amount search fix. The router was unstable on the mix of conversion + arithmetic (the same phrasing had once landed in `[-SEARCH-]`). Fixed in the prompt only (no hardcoded routing): both `prompts/{ru,en}/base_text.template` gained a SPECIAL CONVERSION RULE — converting an amount at a current rate/price is ALWAYS category 6, even when it involves arithmetic; the search query is the rate/price lookup without the amount — category 7 explicitly excludes such conversions, and the router's system hint in `modules/base.py:process_message()` mirrors the rule. Live check: the query is classified `search` 5/5 with the query "the pound sterling to ruble rate", and SearXNG returns 20 rate-bearing results (GBP/RUB ≈ 113–115).
- **Web search failed on conversions with a decimal amount** — "convert to rubles at the current rate £ 3,293.31" returned the soft "Search services are temporarily unavailable" error. The router rewrote the query as `convert £3293.31 to rubles at the current rate`, and engines answer any query containing a fractional amount with an interactive converter widget and **zero organic links** (reproduced live against SearXNG: 0 results with the amount, 20 without; integer amounts are unaffected). The retry reused the identical query, so both attempts returned nothing. Fixes: (1) `simplify_search_query()` in `modules/search.py` strips decimal amounts (`£3293.31`, `3,293.31`, with optional currency symbol/grouping separator) for the **retry only**, and `_process_search_task()` now retries with that normalized query; (2) the search string and the reasoning question are decoupled — `_process_search_task(..., reasoning_query=...)` receives the user's original wording (`message_text`) from `_route_text_action()`, so the reasoning model still sees the amount and can compute while engines get a plain rate lookup; (3) a router rule was added to category 6 in `prompts/{ru,en}/base_text.template` (for conversions/calculations, ask for the rate/price, not the arithmetic). The misleading diagnostic (`all engines failed`) was corrected to `engines without a response` — some engines had answered with zero, not failed. Live verification: `convert £3293.31 to rubles at the current rate` → 0; normalized `convert to rubles at the current rate` → 20. 7 tests in `TestSimplifySearchQuery`, 1 in `TestSearchQueryNormalization`.

- **searxng/ host directory ownership broke git writes to settings.yml** — the searxng image entrypoint `chown`s the bind-mounted `./searxng` directory to the container uid 977 on every start (`FORCE_OWNERSHIP` defaults to true), so a subsequent `git pull`/`checkout`/`merge` failed with `unable to unlink old 'searxng/settings.yml': Permission denied`. Fixed with `FORCE_OWNERSHIP=false` on the searxng service in both `docker-compose.gpu.yml` and `docker-compose.cpu.yml`; existing deployments only need a one-time `chown UID:GID` (keeping group 977) of the directory.
- **Web search returned junk instead of world news when Bing degraded** — a "What is the news today in the world?" query came back with «no world news in the materials» because the results given to the reasoning model were all one story (Dancing with the Stars) / decoy pages. Root cause (reproduced live): the `bing` engine, when rate-limited, fed SearXNG a top of decoy Google help pages in random languages (8 of the top 12 merged results), while 7 other engines were down (duckduckgo/qwant/startpage CAPTCHA, brave 429, presearch HTTP, yahoo protocol, yandex parsing); the top-`max_results` (7) unique selection in `modules/search.py` then kept only that junk/single story and real news aggregators (Lenta.RU, Interfax, Rossiyskaya Gazeta — present in the raw pool) never reached the model. Fix: the general `bing` engine is disabled in `searxng/settings.yml` (`bing news` stays enabled); after the change the same live query returns Lenta.RU/Interfax/RG/Kommersant/Vedomosti news aggregates for the normalized date.
- **Uniform task progress for all chat tool calls** — the `tool_call` indicator is now complemented by a real `task_progress` stage for every tool the chat model invokes: `get_current_time` → `getting_time` ("🕐 Getting the time..."), `calculator` → `calculating` ("🔢 Calculating..."), `time_calc` → `calculating_date` ("📅 Calculating the date..."), `web_search` → `searching_web` («🌐 Searching web...»), `rag_search` → `searching_documents` («📚 Searching documents...»), `camera_snapshot` → `capturing_snapshot` ("📹 Taking a snapshot..."). Previously only router-dispatched search paths published `task_progress` stages, so a weather/news question classified as a simple chat query showed no «Searching web...» status even when the model decided to call the `web_search` tool. Stage labels were added to `events.js` `STAGE_LABEL_KEYS`, `chat.html` translations, and both `.po` catalogs.
- **Informative task progress stages** — between request submission and the first answer token the user previously saw only «Loading reasoning model...» (which actually covered VRAM cleanup, model load, prompt build AND the model's entire silent `reasoning_content` thinking phase — up to 60+ s with a ticking counter). New stages published through the existing `task_progress` SSE channel: `routing` («🔍 Analyzing request...», emitted in `_route_text_action()` and covering the possible multimodal cold start), `searching_documents` («📚 Searching documents...», emitted before `rag.search()` in both RAG requeue paths and the reasoning-request fallback), `searching_web` («🌐 Searching web...», emitted in `_process_search_task()`), and `reasoning_thinking` («🤔 Thinking...», emitted via a new `status_callback` that both LLM backends fire right after `POST /v1/chat/completions` returns — i.e. when the model is loaded and generation starts). Found-count labels ("Found %s results/fragments, preparing the answer...") are published with `results`/`chunks` counters; each progress indicator ticks elapsed seconds per phase ("Searching web... (7 s)") and the frontend keeps exactly one progress element per session (phase chains cross task ids: fast-worker routing/search → requeued reasoning task). Stages are only published for real tasks (legacy non-streaming path keeps silence to avoid stale synthetic-task indicators).
- **Streaming repetition-loop detector** — reasoning models under a high `repeat_penalty` (see below) or on long web-search contexts can loop in `content` or emit empty/truncated answers. New `app/llamacpp_client.py` machinery: `_repetition_cutoff(text)` detects textual loops (scan window 4096 chars, block = last 200 chars, cycle = ≥3 equal-gap repetitions) and `_LoopGuard` (hold-back 1500 chars) delays stream tail emission so a detected loop can be cut before it reaches the user; both streaming backends feed their content through it, `_LoopGuard` is shared/attached per client. Safety net `strip_repetition_loop()` also runs on the assembled non-streaming response in `_process_reasoning_task()` (loops detected there retry once, mirroring the empty-output retry).
- **Loop-guard hold-back tail was silently dropped in `LlamaSwapBackend.chat_stream`** — on a clean stream end the reasoning-filter flush ran but `_loop_guard.flush()` was missing (the direct backend had it), so the up-to-1500-char hold-back tail never reached the user; for answers shorter than the hold-back the *entire* answer was lost (observed symptom: a 30-char fragment "data from the provided context:" stored as the full assistant message). Additionally, the end-of-stream `_stream_buffer` remainder was yielded **bypassing** the loop guard in both backends, which reordered/lost content for short answers. Both flush paths now route through `_loop_guard.feed()` before yielding, mirroring the in-loop path; regression tests in `TestChatStreamReasoningTailFlush` (short answer arrives in full, long answer keeps its tail).
- **Web search: relative date words are normalized to absolute dates** — search engines have no notion of "yesterday", so "What IT news was there in the world yesterday?" returned landing pages of news sections instead of dated articles. New `enhance_query_with_date()` in `modules/search.py` appends the resolved date in the user's timezone (from `app.config["TIMEZONE"]`) after the relative word — "yesterday (14 September 2026)" / "yesterday (September 14, 2026)" — handling "day before yesterday" / "yesterday" / "today" and English equivalents; queries without relative date words are untouched (query normalization, not routing). 8 tests in `TestEnhanceQueryWithDate`.
- **Reasoning model can burn the whole context on thinking and never answer** — llama-server build 10603 ignores the per-request `reasoning_budget` field in `/v1/chat/completions` (verified directly: `reasoning_budget=0` still emitted ~500 chars of `reasoning_content` and empty `content`), so on long threads the Qwen3.6 reasoning model could generate 80–97K chars of thinking and still run out of budget before starting the answer, ending with "⚠️ Failed to get an answer from the reasoning model". Fixed: the reasoning model's llama-server command now passes the budget via the CLI flag `--reasoning-budget max(1024, ctx_size*0.4)` (e.g. 9830 for the 24576 window) in `app/llama_swap_config.py`, which the server does honor (verified: `--reasoning-budget 8` → 21 chars thinking, then a real answer).
- **Plain-text chain-of-thought leaking into reasoning streams** — `app/llamacpp_client.py` now strips generic chain-of-thought leaked into `content` from reasoning streams (mirrors the queue-level `_strip_generic_reasoning()` safety net for non-streaming paths).
- **CPU video estimate now includes VAE decode time** — the first E2E run (lenovo-book, 256×192×57) completed denoising in 16:31 (matching the 24 000 voxels/s calibration) but spent ~43 min on VAE decode + mp4 assembly — the 300 s fixed overhead underestimated this by ~9×, so the smallest format still exceeded the 3600 s client timeout. `estimate_cpu_generation_time_s()` now adds `CPU_VAE_SECONDS_PER_FRAME=45` per frame; with the default 3060 s budget the planner now honestly refuses micro-formats that cannot finish in time (test `test_plan_time_budget_refuses_when_smallest_exceeds`), and `LTX_VIDEO_TIMEOUT` was raised to 7200 s on the test rig so a 57-frame clip completes end-to-end.
- **CPU video planner reports the binding constraint** — when no CPU format fits both the RAM and wall-clock budgets, the error now names which constraint failed and by how much (instead of a generic "does not fit").
- **CPU compose: ltxvideo gunicorn timeout** — raised above the 7200 s client timeout so a full-length 57-frame CPU clip is not killed mid-generation by the web worker.
- **Reasoning stream debug log** — `chat_stream` logs the streamed `reasoning_content` length for post-incident analysis.

### 🚧 In Progress

- **CUDA driver flexibility** — run the full GPU stack (chat, reasoning, image + LTX-Video generation, sd.cpp) on any host driver from CUDA 12.2 up. `detect_cuda()` in `deploy.sh`/`deploy-ru.sh` auto-detects the driver and maps it to matching build images; when the host driver is older than a prebuilt image's `NVIDIA_REQUIRE_CUDA` label (llama-swap `:cuda` = 12.8, PyTorch base = 12.4), the scripts set `NVIDIA_DISABLE_REQUIRE=1` for the affected services (12.6–12.7: llama-swap; 12.4–12.5: llama-swap; 12.2–12.3: llama-swap + LTX-Video + sd.cpp) — CUDA minor-version compatibility keeps the bundled 12.x runtimes working on older 12.x drivers (verified by users on RTX 3090 + CUDA 12.2), warnings are printed for non-standard tiers. GPU mode requires CUDA ≥ 12.2; only a missing NVIDIA GPU, missing `nvidia-smi`, or CUDA < 12.2 falls back to CPU mode.

## [v11.3] — 2026-09-14

### ✨ Context & retrieval quality

- **Context & retrieval quality** — smarter context-budgeting for message history, higher-quality RAG and web search, tighter SLM long-term memory. Goal: sharp retrieval results and long chat sessions that keep the thread without losing the meaning of earlier exchanges.

### 🧠 Context window & conversation thread

- **Larger context windows**: multimodal model `context_length` raised 16384→**32768**, reasoning 16384→**24576** (with the current re-quantized reasoning GGUF both windows now fit fully on the GPU, no layer offload). New seed defaults in `app/database.py`.
- **Real tokenizer calibration**: `usage.prompt_tokens` from llama-server/llama-swap responses now feeds a per-model char/token calibrator (`app/utils.py`), converging `estimate_tokens()` onto the real tokenizer instead of the static heuristic. `estimate_tokens()` prefers the calibrated median when available (min 3 samples). Enabled both backends, streaming (via `stream_options.include_usage`) and non-streaming.
- **Rolling session summaries**: when the token budget trims old history, the trimmed prefix is folded into a compact per-session summary (multimodal model, new `prompts/{ru,en}/summarize.template`) stored in `chat_sessions.summary`/`summary_upto_id`. Stored summaries are injected into the context, so long sessions keep the thread. Regeneration is guarded per session and cached (no repeat GPU work).

### 🔧 Fixes (v11.3)

- **Session summarization call signature**: `_summarize_session_history()` called the `LlamaCppClient` facade with the backend signature, failing with "got multiple values for argument 'temperature'". Now uses `chat(messages, model_type=..., lang=..., temperature=0.3)`. Error strings (e.g. prompt-too-long) are rejected instead of being stored as summary text.
- **History no longer capped by message count** — trimmed strictly by the real token budget (`SESSION_SUMMARY_MAX_FETCH` window, default 120).
- **Timestamps removed from history** in `build_context_prompt` (~5 tokens of junk per message gone; current time is already in the system prompt).
- **Margins rebalanced** via `.env`: `CONTEXT_HISTORY_PERCENT` 75→85, `CONTEXT_SAFETY_MARGIN` 0.85→0.88 (usable ≈ 75% of window vs 63.75%) — safe because the estimate now tracks the real tokenizer.
- New env keys: `SESSION_SUMMARY_MIN_MESSAGES=6`, `SESSION_SUMMARY_MAX_FETCH=120`, `SESSION_SUMMARY_MAX_CHARS=1500`; `MAX_HISTORY_MESSAGES` default raised to 90.
- **Admin model config: context-only changes are now validated** — `update_model_config()` ran the RAM/VRAM fit check (`_classify_model_fit`) only when the model name changed, so bumping just `context_length` past what the machine can fit was saved without any check (on CPU-only deployments this could OOM the first request instead of being rejected at save time). The fit check now also runs for context-only changes. Dry-load is scheduled for context-only changes as well, and its auto-rollback is context-aware: a failed config reverts `context_length` (not the fallback model), so a context bump that fails to load never silently swaps the model.
- **CPU video generation is now time-budgeted** — on CPU-only deployments `plan_cpu_generation()` picked parameters by RAM alone, so a RAM-fitting 384×256×120 clip could still take ~66+ min on a 12-core host and die on the client timeout (`LTX_VIDEO_TIMEOUT`) mid-generation (observed on lenovo-book: 3600 s timeout hit at step ~4/8, then gunicorn `WORKER TIMEOUT`). The planner now also respects a wall-clock budget — `LTX_VIDEO_CPU_TIME_BUDGET_S` (default 85% of `LTX_VIDEO_TIMEOUT`) — predicted via a calibrated per-voxel CPU throughput (`estimate_cpu_generation_time_s()`; ~495 s/step measured for 384×256×120, `CPU_VOXELS_PER_STEP_S=24_000`, fixed `CPU_TIME_OVERHEAD_S=300`) and picks the largest of 768×512×240 → 384×256×120 @ 12 fps → 256×192×57 @ 6 fps that finishes within BOTH the RAM and time budgets, notifying the user of the chosen format (or a clear "too slow" error instead of a mid-generation timeout).

## [v11.2] — 2026-09-11

### ✨ TTS: Piper → Kokoro-82M

- **New `services/kokoro/`** — Flask-based HTTP API wrapping Kokoro-82M (82M params, ElevenLabs-level quality). Dockerfile uses python:3.11-slim + torch CPU + `kokoro>=0.9.0`. Endpoints: `POST /tts`, `GET /health`, `GET /voices`.
- **Russian voices** — 2 studio-actor voices from `zaakirio/kokoro-ru`: female `sveta` (flagship, WER 2.50% vs Piper 4.38%) and male `dima` (separate checkpoint).
- **English voices** — `af_heart` (A-grade US female), `am_liam` (US male) from `hexgrad/Kokoro-82M`.
- **Russian G2P with correct stress** — `ru_g2p.py` via `RUAccent` + acute-aware espeak-ng data resolves lexical stress ("zámok" castle vs "zamók" lock), yo restoration, vowel reduction (akanye), orthoepic rules (solntse→sonce, final –ogo→-ovo).
- **`docker-compose.gpu.yml` / `.cpu.yml`** — `kokoro` service (profile `with-voice-kokoro`, 2 CPU, 6 GB RAM) and `piper` service (profile `with-voice-piper`, 1 GB RAM); exactly one TTS backend is selected at deploy time.
- **`modules/tts.py`** — Kokoro as primary backend (`KOKORO_URL`), Piper as fallback (`PIPER_URL`). Voice name resolution via `GENDER_VOICE_MAP` (lang+gender → voice).
- **`app/routes/tts.py`** — supports optional `voice` parameter alongside `lang`/`gender`.
- **`deploy.sh` / `deploy-ru.sh`** — `download_tts_models()` downloads Kokoro weights + Piper fallback. `enable_env_features()` toggles `KOKORO_URL`.
- **Tests** — 37 tests pass, all adapted for Kokoro/Piper dual backend.

### 🔧 Fixes

- **Kokoro cold-start warmup** — background thread runs one full ru synthesis right after container start (`KOKORO_WARMUP_G2P=1`, default on), so the first Russian phrase takes ~2 s instead of ~56 s under host load. Port is up immediately; an early user request races the warmup on the regular cold path. G2P idle timeout is configurable via `KOKORO_G2P_IDLE_TIMEOUT` (default 300, `0` = never unload RUAccent); `KOKORO_TIMEOUT` raised 60 → 120 (a cold start was within seconds of the old limit).
- **TTS voice gender race** — the frontend now sends the current voice gender explicitly in every `/api/tts/synthesize` payload (read from the header toggle) instead of relying on the session cookie: right after `/set-voice-gender` a stale cookie could make the new playback use the previous gender.
- **Version bump** — all Python files, docs, deploy scripts, CHANGELOG updated to v11.2.
- **`app/routes/backups.py`** — backup metadata version `11.0` → `11.2`.
- **`app/__init__.py`** — Prometheus metric `flai_web_info{version="11.2"}`.
- **`app/llama_swap_config.py`** — generated config header `FLAI v11.2`.

## [v11.0] — 2026-09-06

### 🔄 Instant GPU ↔ CPU Switching (No Rebuild)

- **Backend-tagged images** — each compose file now pins its own image tag, so GPU and CPU builds of the same service **coexist** and no rebuild is needed to switch stacks:
  - `docker-compose.gpu.yml` → `flai-sd_cpp:cuda` / `flai-ltxvideo:cuda` (explicit `SD_BACKEND=cuda` / `LTX_BACKEND=cuda` build args)
  - `docker-compose.cpu.yml` → `flai-sd_cpp:cpu` / `flai-ltxvideo:cpu`
- **Why**: before this change both stacks wrote into the shared `flai-sd_cpp:latest` / `flai-ltxvideo:latest` tags — switching CPU↔GPU silently reused the wrong (CPU-built) binary, e.g. image edit running on CPU despite a pass-through GPU.
- **Docs & scripts** — README.md/README-ru.md (CPU-only mode + build sections), Dockerfile headers, and `deploy.sh`/`deploy-ru.sh` usage now document instant switching via `./deploy.sh`/`./deploy.sh --cpu`.

### 🏗️ Multi-Platform GPU Support (In Progress)

- **Hardware detection abstraction** — new `app/platform_detect.py` detects the compute platform in order: environment override (`FLAI_PLATFORM`), CUDA (`nvidia-smi`), ROCm (AMD), then CPU fallback. Each probe returns VRAM, VRAM used, PCI bus, and driver version. The selected platform is exposed in the `/api/hardware` admin endpoint. AMD/Intel platforms return VRAM=0 and `cuda_detected=False`, which automatically switches the resource manager into CPU-planning mode.
- **NVML dependency removed** — `nvidia-ml-py` replaced by direct `nvidia-smi` parsing in `platform_detect.py` (`_nvidia_probe`).

### ✨ CPU-Only Mode

- **New `docker-compose.cpu.yml`** — identical service stack to the GPU version (web, redis, postgres, llama-swap, SD, LTX, Whisper, Piper, SearXNG, SLM, Qdrant) without NVIDIA runtime, using CPU builds of all models. All timeouts are increased (`SD_CPP_TIMEOUT=1800`, `LLM_TIMEOUT=600`, `SD_CLI_TIMEOUT=3600`).
- **SD (stable-diffusion.cpp) CPU/Vulkan builds** — `Dockerfile.sd_cpp` now has `SD_BACKEND` build arg (`cuda`|`vulkan`|`cpu`), multi-stage build/runtime bases, `ca-certificates` for git clone. `sd_wrapper.py` is backend-aware: uses `--rng std_default` on non-CUDA, skips `--diffusion-fa` and offload flags, applies `SD_CLI_TIMEOUT` (defaults: generate 1800 s, edit 5400 s on CPU).
- **LTX-Video CPU build** — `Dockerfile.ltx_video` now has `LTX_BACKEND` and `LTX_BASE_IMAGE` build args (`python:3.11-slim` + official CPU wheels for CPU, nightly cu128 for CUDA). `ltx_wrapper.py` guards all `torch.cuda.*` calls, uses `LTX_DEVICE=cpu` defaults (256×384, 49 frames, 16 fps — the CUDA defaults are 512×768, 240, 24), reports `device` in metadata.
- **LLM CPU config** — `LlamaSwapConfigGenerator.build_cmd()` now treats `n_gpu_layers=0` as CPU: skips `--flash-attn`, `--kv-offload`, `--cache-type-k/v`, and MTP speculative decoding. Uses `ghcr.io/mostlygeek/llama-swap:cpu` image.
- **Deploy scripts** — `deploy.sh`/`deploy-ru.sh` accept `--cpu` and auto-select `docker-compose.cpu.yml` when NVIDIA is not detected.

### 🎬 Adaptive Video Resolution on CPU (Memory-First)

- **Pre-flight RAM planning for video** — new `plan_cpu_generation()` + `estimate_peak_ram_mb()` in `modules/video.py` estimate the peak LTX memory footprint (`peak_mb ≈ 17400 + units × 3.0`, `units = (w//32)·(h//32)·(frames//8+1)`, +1024 MB safety). The video worker checks free RAM (`MemAvailable`) and, when the requested 768×512×240 clip does not fit, degrades it through a fixed cascade: **384×256×120 @ 12 fps → 256×192×57 @ 6 fps**. The user is notified with the exact chosen format (SSE `notice` + saved assistant message with `system` model name), and generation stops with a clear ⚠️ message when even the smallest step is impossible — nothing ever attempts to run out of memory.
- **Source-image pre-resize for image→video** — `resize_video_source_image()` in `modules/video.py` (max side 768 px, alpha-flattening) is applied in the worker *before* the RAM plan so the resize notice is emitted before the degradation notice; the inline logic previously living in `generate_video()` is now shared.
- **Cascade units** — frame rate is reduced together with resolution (12/6 fps) so the generated clips stay readable, and a `fps`→«fps» translation key was added.

### 🖥️ Admin Hardware Tab

- **First admin tab "Hardware"** — a new tab (before «Users») in the admin panel showing the compute platform (`nvidia`/`amd`/`intel`/`cpu`), GPU, VRAM, CPU cores, RAM, and CPU model. Backed by `/admin/api/hardware`, which now also exposes `cpu_count` and `cpu_name` (CPU model read from `/proc/cpuinfo` in `ResourceManager._detect_cpu_name()`). Rendered client-side by `loadHardware()` in `app/static/js/admin.js`; styled in `admin.css` with light/dark theme support. All labels are localized (`.po` updated and `.mo` recompiled).
- **Tab header replaced by a refresh button** — the static «Hardware» heading was replaced with an «Update hardware list» / "Update hardware list" button (same style as «Update model list»), which re-fetches `/admin/api/hardware`.
- **CPU-only presentation** — when the platform is `cpu` (or no GPU is detected), the GPU and VRAM rows show «—»; a dedicated CPU row (below RAM) displays the CPU model name and core count.

### 🌐 Web Search Improvements

- **Expanded SearXNG engine roster** — new engines enabled in `searxng/settings.yml`: `google news`, `bing news`, `yahoo news`, `yahoo`, `bing`, `mojeek`, `marginalia`, `presearch`, `qwant`, `yandex`, and `swisscows news` (each with `disabled: false`), alongside the default `google cse` and `duckduckgo`. The broader roster makes search results far more resilient when individual engines are down, CAPTCHA-gated, or rate-limited.
- **Automatic retry on empty results** — `_process_search_task()` in `app/queue.py` (lines ~2360–2376) now retries the SearXNG query once when the first attempt returns 0 results. The retry is cheap because no model is loaded on the fast worker (CPU-only HTTP call).
- **Soft notification instead of hard error** — when both attempts return empty, the user gets a gentle «Search services are temporarily unavailable. Please try again in a few minutes.» message (new `msgid` added to both `translations/{ru,en}/LC_MESSAGES/messages.po` and recompiled to `.mo`) instead of the previous abrupt «No web search results found» error.

### 🧪 Tests

- **`tests/test_platform_detect.py`** — 14 tests covering NVIDIA, AMD, Intel, and CPU detect paths, including the AMD heuristic that treats values ≤ 1e9 as MB.
- **`tests/test_admin_routes.py::TestAdminHardware`** — 3 tests: full hardware payload (platform, GPU, VRAM, RAM, `cpu_count`), CPU-platform defaults, and that the Hardware tab renders as the first admin tab before «Users».

## [v10.0] — 2026-09-04

### 🏗️ Architecture

- **Two-model architecture: multimodal (always resident) + reasoning (on-demand)** — the standalone "chat" model (Qwen3-4B-Instruct-2507) was removed. The multimodal model (Qwen3VL-8B-Instruct-Q4_K_M) is now the single chat model serving all three roles: LLM router, text chat, and vision (image analysis + image editing). It stays resident in VRAM indefinitely (`ttl=0`, `preload: on_startup`). When a reasoning task runs, the multimodal model is temporarily evicted; after the reasoning response, multimodal is reloaded synchronously before the response is returned to the user. Reasoning model (gpt-oss-20b or user-configurable) uses `ttl=1` and is unloaded 1 second after the last response. Embedding model (bge-m3) unchanged.
- **Model config `module` types reduced to 3: `multimodal`, `reasoning`, `embedding`** — `chat` removed from `MODULE_TYPES` in `app/validators.py`. Database self-healing: `DELETE FROM model_configs WHERE module = 'chat'` runs at startup to clean stale rows from pre-v10.0 backups.
- **Admin panel simplified** — removed the separate "Chat Model" card from the models page (`app/static/js/admin-models.js`). The multimodal model card shows the combined chat/router/vision role.

### ✨ Features

- **Synchronous multimodal reload after reasoning** — after a reasoning task completes, `_preload_multimodal_sync()` in `app/queue.py` sends a completion request to llama-swap and waits (up to 60 s) for the multimodal model to reach running state, ensuring the next router call is instant (no cold start). Replaces the previous background-thread preload.
- **Multimodal model is always resident (`ttl=0`, preload on startup)** — `app/llama_swap_config.py` generates `on_startup` hook that preloads the multimodal model into VRAM at container start, so the first user request gets an instant response.

### 🔧 Improvements

- **Removed VRAM unload/reload from camera and image-chat paths** — `_process_camera_task()`, `_process_camera_task_stream()`, `_process_image_chat_task()`, and `_process_image_chat_task_stream()` in `app/queue.py` no longer unload/reload the multimodal model before/after processing, since multimodal is always resident.
- **Removed measured-VRAM inflation from `get_vram_needed_mb()`** — `app/resource_manager.py` no longer adds 1000 MB safety margin on top of measured VRAM, which caused stale `measured_vram_mb` values to exceed free VRAM and trigger infinite unload/reload loops. Now uses only estimated VRAM (file_size × 1.2).
- **Deploy scripts updated** — `deploy.sh` and `deploy-ru.sh` no longer download the standalone Qwen3-4B chat model. Minimal llama-swap config generates multimodal as `default_model: multimodal` with `ttl: 0`. SD text encoder (Qwen3-4B) still downloaded separately for stable-diffusion.cpp.

### 🐛 Bug Fixes

- **Router proximity block (`-PROXIMITY-`) silently broken** — after the v9.3 release, the proximity detection (contact list matching in `_proximity_router.py`) was not being called because the base module's `_call_router()` method had an incorrect module lookup path. Fixed: corrected the proximity router invocation chain.
- **Tool-service text sanitization** — raw LLM output containing tool-call artifacts was displayed to users. Added `_sanitize_tool_text()` in `app/queue.py` to strip orphaned tool markers from user-facing text.

### 🔧 VRAM Accounting Improvements (mmproj + KV calibration)

- **mmproj (vision encoder) now counted in all VRAM formulas for the multimodal module** — llama-server loads the mmproj file fully into VRAM (`--n-gpu-layers-mmproj` is not configured), so it is a fixed constant independent of `n_gpu_layers`. Previously the multimodal VRAM estimate was ~751 MB short (≈ the Qwen3VL mmproj size), degrading n_gpu_layers on 8 GB GPUs more than needed and under-reserving VRAM elsewhere. `get_mmproj_size_mb()` in `app/utils.py` resolves the mmproj path via `LlamaSwapConfigGenerator` and returns its size. Added to `compute_llamacpp_config()` (budget, "needs more VRAM" and 16 GB branch checks, degradation loop) and `get_vram_needed_mb()`, and threaded through the admin `_estimate_model_vram()` → `_classify_model_fit()` → `model_vram_estimate()` chain (`module` parameter).
- **Per-module KV cache calibration** — `KV_PER_TOKEN_MB` in `app/resource_manager.py` replaces the single generic 0.12 MB/token constant: multimodal 0.10, reasoning 0.08, embedding 0.05 (derived from empirical measurements under the single-resident-model architecture, matching model sizes + overhead). Old constant: multimodal underestimated (−751 MB, missed mmproj) and reasoning overestimated (+636 MB, double-counting the reasoning model's own weight size). Verification on RTX 5060 Ti: multimodal formula ≈ 7938 vs 7912 measured (−0.3%), reasoning ≈ 13065 vs 13084 (+0.15%). `modules/base.py` `context_length` and admin estimates use the same map so the config-time and runtime numbers agree.
- **`.gguf` key lookup bug (n_gpu_layers degradation broken)** — GGUF metadata is cached under model names **without** the `.gguf` suffix (`get_gguf_models_cached`), but `model_configs.model_name` keeps it (e.g. `Qwen3-8B-Instruct-Q4_K_M.gguf`). Pre-fix, `compute_llamacpp_config()` and `_get_original_ngl()` looked up `cache[model_name]` and always missed → `file_size_mb`/`block_count` fell back to hardcoded defaults and `_get_original_ngl()` returned n_gpu_layers=-1 in the degraded (0%) scenario, so the degradation step in llama-swap never applied a concrete layer count. Fixed: strip `.gguf` (`model_name.replace(".gguf", "")`) before cache lookups in `app/resource_manager.py` and `app/llama_swap_config.py`.
- **Multimodality validation for the multimodal module** — the multimodal module requires a vision model (with mmproj). Previously assigning a plain chat model silently broke vision/image-handling. Added server-side validation in `update_model_config()` (`admin.py`) rejecting models without an mmproj file *and* without vision hints from filename/GGUF architecture (`_validate_multimodal_model()`), plus a client-side check in `admin-models.js` `validateModelConfig()` for models classified as `text`. New i18n key `multimodal_model_must_be_vision` added to both `translations/{ru,en}`.

### 🧪 Tests

- **Date-dependent tool tests made deterministic** — `test_time_calc_days_until_end_of_{year,quarter,spring,summer}` in `tests/test_tools.py` asserted `int(result) > 0`, which breaks after the period ends (e.g. "summer" mid-September returned `-5`) and fails on the last day of a period (`0`). They now freeze `pendulum.now` on a fixed date (2026-04-15) via `patch` and assert exact expected day counts (260/76/46/138).
- **Image-chat-stream VRAM test aligned with v10.0 architecture** — `test_gpu_memory_unavailable_uses_system` in `tests/test_image_streaming.py` tested a v9.x path (VRAM wait timeout → reply with `model_name='system'`) that no longer exists: v10.0 keeps the multimodal model always resident and removed `_wait_for_vram()` from `_process_image_chat_task_stream()`. Rewritten as `test_gpu_memory_unavailable_uses_system` verifying the stream path does NOT call `_wait_for_vram` / `_unload_*` and streams a successful reply straight to `_save_and_respond`.

## [v9.3] — 2026-08-19

### 🔒 Security

- **`requests` 2.31.0 → ≥2.33.0** — CVE-2026-25645 fix (HTTP request smuggling via `decode_content`).
- **`pytest` 7.4.3 → ≥9.0.3** — CVE-2025-71176 fix (remote code execution via `--co` option).

### 🔧 Improvements

- **`gunicorn` 21.2.0 → 26.1.0** — eventlet worker removed; gevent worker fully compatible. Config uses `worker_class = "gevent"`.
- **`redis` 5.0.1 → ≥7.0,<9** — redis-py 7.x fully compatible with current API usage (`from_url()`, `pipeline()`, pub/sub). RESP3 remains optional (default RESP2). Redis server 8.4.2 unchanged.
- **`qdrant-client` 1.9.1 → 1.19.0 + Qdrant server v1.12.1 → v1.19.0** — client and server versions synchronized. Standalone deployment compose updated in `services/qdrant/`.
- **`pytest-cov` 4.1.0 → ≥6.0** — latest compatible with pytest 9.x.
- **`pytest-flask` 1.3.0 → ≥1.3.0** — relaxed pin for forward compatibility.
- **mypy clean: 0 errors across `app/` and `modules/`** — added explicit `AbstractLlamaBackend` type annotation for `LlamaCppClient.backend` and removed 5 redundant `# type: ignore[no-any-return]` suppressions in `app/llamacpp_client.py`.
- **`--reasoning-budget` considered** — evaluated `--reasoning_format auto/deepseek` and `--reasoning-budget 2000` for the reasoning model during diagnosis. Not adopted: the prompt fix removes the root cause, and the current `--reasoning_format none` config stays unchanged.
- **Cleaned debug instrumentation from `app/static/js/events.js`** — removed temporary `window.__st`/`window.__rc` counters, title-bar probes, and extra `dlog()` calls added during streaming diagnosis.

### 🐛 Bug Fixes

- **Streaming output freezes during generation (answer appears all at once)** — the server was publishing tokens correctly (Redis pub/sub), but the client main thread was the bottleneck: `onStreamToken()` in `app/static/js/events.js` performed a synchronous sessionStorage write and a full-buffer regex strip + `scrollToBottom` on every token. With ~330 KB of combined output (thinking attempt + answer) this was O(n²), freezing the browser tab and keeping the "⚡ Generating..." indicator stuck. Fixed: rendering is throttled to 120 ms and sessionStorage writes to 500 ms (capped to the last 16 KB) via `STREAM_RENDER_INTERVAL` / `STREAM_SAVE_INTERVAL` / `STREAM_SAVE_MAX_LEN`.
- **Reasoning retry reloads the model (dead time between attempts)** — the empty-output retry in `_process_reasoning_task()` (`app/queue.py`) called `chat_stream()` which re-ran `_ensure_vram()`, unloading and reloading the reasoning model (~20 s dead time). Fixed: `ensure_vram=False` is passed on the retry attempt (model already loaded), added the flag to `chat_stream()` in `app/llamacpp_client.py` and `generate_reasoning_response_stream()` in `modules/base.py`.
- **Reasoning model returns only thinking (root cause found)** — gpt-oss-20b-mxfp4 is a tool-use-trained reasoning model. When the reasoning prompt mentioned web search (the "The context may contain search results" rule plus the skills section listing web search), the model entered a tool-call path during its `analysis` channel, and generation was cut off at the `analysis→commentary` channel switch (`finish_reason: stop` right after `<|end|><|channel|>commentary to=`) — leaving only an `analysis` block, which `_strip_thinking_tags()` removes → «No response from reasoning model». Reproduced directly against llama-swap: 25% empty without a trigger, 75% empty with a realistic prompt (history + skills mentioning search), and 0% empty after adding an explicit «do NOT search the web or use tools» rule. Fixed: `prompts/{ru,en}/reasoning.template` now state that web search is performed automatically and its results are already in the context, and that the model must not search or use tools itself. Verified: 12/12 OK without search context and 6/6 OK with search results in context (answers still correctly use the provided results).
- **Camera snapshot returns "GPU memory unavailable" instead of image description** — after a successful camera snapshot, `chat_stream()` re-ran `_ensure_vram("multimodal")` → `ensure_vram_for()`. If llama-swap reloaded a model (preload/TTL) during the 15 s poll loop, `ensure_vram_for()` saw `len(models) > 0` and did `sleep(2); continue` **without re-unloading**, never reaching the VRAM check — timing out with False. Fixed: `chat_with_image_stream()` in `app/llamacpp_client.py` now passes `ensure_vram=False` to `chat_stream()`, eliminating the redundant VRAM check when the caller (queue.py) has already guaranteed VRAM availability via `_wait_for_vram()`.
- **All requests fail with "GPU memory unavailable" (VRAM regression)** — `ensure_vram_for()` timed out when the chat model was already loaded because `get_vram_needed_mb("chat")` returned an inflated value (10467 MB from stale `measured_vram_mb` = 9467 in `model_vram_estimates` + 1000 MB safety margin) exceeding free VRAM (~2600 MB). The function would unload the already-loaded model, llama-swap would immediately reload it via `on_startup` preload, and the poll loop could never reach the threshold. Fixed: (1) `ensure_vram_for()` now returns `True` immediately when the needed model is already loaded — skipping the VRAM threshold check, (2) removed re-unload from the poll loop which caused an infinite unload/reload cycle, (3) reset stale `measured_vram_mb` for the chat model in DB. An external orphaned `llama-server` process (Unsloth Studio, consuming ~13 GB VRAM) was also found and killed as a contributing factor.
- **Router category numbering mismatch (document search unreachable)** — the camera section was dynamically injected as `## 5`, but the document search section in `prompts/{ru,en}/base_text.template` was also `## 5`, creating a duplicate. The MAIN RULE priority references used numbers 5–8 for cameras, documents, internet, and code, while the actual section headers had cameras and documents both at 5. Fixed: camera section now injects as `## 4` (`modules/base.py`), and MAIN RULE references in `prompts/ru/base_text.template` updated from 5–8 to 4–7 to match. The router no longer sees duplicate category numbers, so document search queries (e.g., "Who is Ivan Petrov?") are correctly classified as `[-RAG-]` instead of falling through to simple chat.
- **RAG module never reconnects after startup failure** — `RagModule.init_app()` attempted a single connection to Qdrant; if Qdrant was not yet running (container startup order), `self.available` was permanently set to `False` with no retry. Fixed: (1) `init_app()` now retries 3× with 5s delay at startup, (2) added `check_availability()` method that attempts per-request reconnection when Qdrant was previously unavailable, (3) `search()`, `index_document()`, and `delete_document()` now call `check_availability()` instead of silently returning empty results when Qdrant is down.
- **SLM recall uses two sequential network calls (39s cold start)** — `_get_context_for_model()` in `modules/base.py` called `slm.recall()` twice: once for session-specific facts, then again for general facts. On cold start (after container restart), each call triggered a subprocess init taking ~25s+14s = 39s total, even when returning 0 facts. Fixed: merged into a single `slm.recall(limit*2)` call with local filtering by `fact_type`, cutting cold start penalty in half (~25s vs ~39s). Additionally, semantic recall timeout reduced from 30s to 15s to fail faster on cold starts.
- **RAG search broken after qdrant-client upgrade (1.9.1 → 1.19.0)** — `QdrantClient.search()` method was removed in qdrant-client 1.19.0, replaced with `query_points()`. This caused all RAG searches to fail with `'QdrantClient' object has no attribute 'search'`, falling back to reasoning without document context. Fixed: replaced `search()` with `query_points()` in `modules/rag.py` (search method) and `app/routes/debug.py` (debug endpoint). Parameter `query_vector` renamed to `query`; result accessed via `.points` attribute.
- **Router misclassifies person-name queries as web search instead of document search** — queries like "Who is Ivan Petrov?" with first+last name were inconsistently routed to `[-SEARCH-]` (web) instead of `[-RAG-]` (documents) by the LLM router. The router had no knowledge that user documents might contain information about specific people, so it defaulted to the more general web search category. Fixed: added explicit name rule to `prompts/{ru,en}/base_text.template` MAIN RULE section ("if query contains PERSON'S FIRST + LAST NAME → ALWAYS category 5, NOT category 6"), strengthened category 5 examples with name-based queries, and added exclusion note to category 6.
- **Tool calls with single-quoted JSON not parsed** — small LLM models (e.g. Qwen3-4B) sometimes output tool calls as Python-style dicts with single quotes (`{'name': 'get_current_time', 'arguments': {}}`) instead of valid JSON with double quotes. `json.loads()` in `_try_parse_text_tool_call()` rejected these, causing raw dict text to be shown to the user instead of executing the tool and generating a response. Fixed: added `ast.literal_eval()` fallback when `json.loads()` fails in `app/queue.py`.
- **Image generation shows double progress bar (OOM retry)** — sd-wrapper always starts with `offload_level=0` (all models on GPU). On RTX 5060 Ti (16 GB), this always OOMs: model weights (~10 GB) + VAE decode buffer (~6.5 GB for 1024×1024) = 16.6 GB > 16.3 GB VRAM. The retry with `offload_level=1` (clip on CPU, ~13 GB) succeeds, but each attempt sends its own sd_step callbacks → client renders two progress bars. Root cause: VAE decode buffer scales with output resolution and was not accounted for in the VRAM budget. Fixed: (1) added `_estimate_total_sd_vram()` in `modules/sd_cpp.py` that computes model weights + VAE decode buffer (empirically measured at 6657 MB for 1024×1024, scales linearly with pixel area), (2) added `_choose_start_offload_level()` that selects the lowest offload level fitting in available VRAM, (3) sd-wrapper now accepts `start_offload_level` parameter, skipping levels guaranteed to OOM. On RTX 5060 Ti: starts at level 1 (~70s, one clean progress bar). On 24 GB+ GPUs: starts at level 0 (maximum speed). (4) Client-side safety net in `onImageStep()` ignores backward step resets as a fallback.

## [v9.2] — 2026-07-31

### 🐛 Bug Fixes

- **Reasoning model returns empty output (thinking-only) → retry once** — gpt-oss-20b occasionally generates only an `analysis` reasoning block (`<|channel|>analysis<|message|>…<|end|>`) without a final `commentary` answer. This happened especially on cold model loads (first generation right after just-in-time model load), producing ~1s of pure reasoning with no answer. After `_strip_thinking_tags()` the response was empty → immediate «No response from reasoning model» error (message 3193, 2026-07-31 11:58:11). Fixed: `_process_reasoning_task()` in `app/queue.py` now retries the generation once when the stripped output is empty. The retry is fast because the first attempt already loaded the model. No retry on task cancellation or on genuine LLM error strings; a second empty result still returns the error (now with a `Reasoning model returned empty output (attempt 1), retrying once` warning in logs).

## [v9.1] — 2026-07-06

### ✨ Features

- **Web search page content extraction** — When SearXNG returns search results with empty `content` (no snippet), the system now downloads each page via HTTP and extracts readable text using `trafilatura`. Previously, the reasoning model received only URLs and titles, causing it to answer "I don't have access to current information". Now real article text is extracted and passed as context. Added `_fetch_page_content()` method in `modules/search.py`, `trafilatura>=2.0.0` dependency.
- **Blackwell-aware model deployment** — Chat and reasoning models are now auto-selected based on GPU architecture. MXFP4 variants (`Qwen3-4B-Instruct-2507-MXFP4_MOE`, `gpt-oss-20b-mxfp4`) are downloaded/configured on Blackwell GPUs (RTX 5060+, native FP4 tensor cores). Standard Q4_0/Q4_K_M quantizations are used on other NVIDIA GPUs (Ampere, Ada Lovelace) for optimal prefill performance. Detection via `nvidia-smi --query-gpu=name`. Covers: deploy scripts (`deploy.sh`, `deploy-ru.sh`), seed DB (`app/database.py`), fallback models (`app/tasks/dry_load.py`), and `is_blackwell_gpu()` utility (`app/utils.py`).

### 🐛 Bug Fixes

- **RAG search context discarded when budget exceeded** — `_get_context_for_model()` in `modules/base.py` returned only `slm_facts_str` (or empty string) when `remaining_for_history <= 0`, silently dropping the entire search context. With `categories=general,news`, 7 results could total 36 456 chars / 10 330 tokens, exceeding the 10 444 token budget. The reasoning model received NO search results and generated only thinking tags → `_strip_thinking_tags()` → empty string → «No response from reasoning model». Fixed: `format_results_context()` now truncates per-result to 2 000 chars and caps total dynamically via `get_search_context_limit()` (~30% of effective budget, ~11 K chars for 16 K context); `_get_context_for_model()` now returns RAG+SLM (without history) instead of empty when budget is exceeded.

- **`<|channel|>` thinking tokens: `analysis` stripped, `commentary` unwrapped** — gpt-oss-20b uses two channel types: `analysis<|message|>` for reasoning (strip entirely) and `commentary<|message|>` for the actual answer (unwrap — keep content, remove tags). Previous fix stripped all `<|channel|>` blocks, killing search results that gpt-oss-20b delivers via `commentary`. Now `_THINK_OPEN_RE` is specific to `analysis<|message|>` only; `_strip_thinking_tags()` unwraps `commentary` blocks and strips malformed `<|channel|>...` without `<|message|>`. `<|channel|>` is intentionally **not** a stop token — gpt-oss-20b always starts generation with it.
- **`_strip_thinking_tags()` dangerous regex in `app/queue.py`** — Second regex `r"<\|channel\|>analysis<\|message\|>[\s\S]*$"` deleted the entire response when gpt-oss-20b produced an `analysis` block without a closing `<|end|>` tag (happens with large search contexts, ~600+ tokens). Replaced with `r"<\|channel\|>analysis<\|message\|>(?:[\s\S]*?<\|end\|>)?"` — non-greedy, optional `<|end|>`, never deletes beyond the tag boundary.
- **Buﬀer ﬂush in `app/llamacpp_client.py`** — `_process_stream_chunk` deferred output when `_thinking_active=True`, discarding tokens that arrived after the `analysis` block ended but before the `commentary` block began. Now performs unconditional buffer flush when `_thinking_active` transitions from `True` to `False`.
- **Router URL→SEARCH misclassification** — Router (Qwen3-4B) classified queries containing URLs (e.g. `example.com`, `github.com`) as `[-RAG-]` instead of `[-SEARCH-]`. Added explicit URL examples in SEARCH category and exclusion in RAG category in `prompts/{ru,en}/base_text.template`.
- **Ruff false positives on JS files** — `ruff check .` reported 3177 errors in `events.js` (ruff cannot parse modern JS). Excluded `"*.js"` from ruff. Replaced non-ASCII dashes (`─`, `—`) with ASCII `-` in `events.js`.
- **`_strip_generic_reasoning()` returning empty string** — When a small model (Qwen3-4B) produced reasoning markers followed by a short answer (<100 chars), the function returned `""` instead of the answer. Now returns original `text` if parsed answer is empty, never discarding valid responses.
- **Tool invocation instruction without tools** — System prompt contained "use tools when necessary — do not make up an answer, call a tool instead" but tools were `null`, causing models to cite skills instead of answering directly. Both the tool invocation instruction and `time_calc` examples are now conditional on `include_tools=True`.
- **`expose_tools` parameter** — Separates tool definitions from system prompt content. Category 1 (fast chat) now uses `include_tools=False` (short prompt without time/tool sections) + `expose_tools=True` (model can still call tools). Fixes date calculations like "when does the next 16th of the month fall on a Thursday?" returning wrong year.
- **Emoji missing from stage messages** — Transition from hardcoded emoji in `STAGE_LABELS` (v9.0) to i18n via `t()` lost emoji in all 9 stage messages (⏳ 🔍 🎬 🎨 ✏️ 🧠 📹). Restored in `.po` files for both RU and EN locales. Added bind mount `./translations:/app/translations` in `docker-compose.gpu.yml` so `.mo` changes persist through container restarts.
- **Router system message missing 3 categories** — System message in `modules/base.py:369` only listed SIMPLE/REASONING/IMAGE/VIDEO/CAMERA but omitted SEARCH, RAG, and REMEMBER. Router (Qwen3-4B) frequently misclassified search queries (e.g., "Find the description and price of the Poco X8 Pro smartphone in DNS") as category 1, causing chat model to hallucinate answers instead of performing web search. Updated to explicitly list all 8 categories from `base_text.template`.
- **`_strip_generic_reasoning()` false positives on Russian text** — `Need`, `Should`, `Must`, `Analysis`, `Check`, `Formulation`, `Identification`, `Consideration`, `Plan`, `Comment`, `Correction`, `Clarification` were regex patterns matching ordinary Russian words in informative responses, causing the function to strip actual answer content. Removed overbroad Russian patterns, kept only clearly reasoning-specific markers (`I need to`, `User asked`, `Final answer generation`, etc.). Raised threshold from `>=1` to `>=2` markers to match JS client. Removed redundant server-side `_strip_generic_reasoning()` call from `queue.py` — filtering now happens only at display time.
- **Reasoning model hallucinates web search results** — When web search was used ([-SEARCH-] route), the search context (2115 chars of real results) was correctly injected into `conversation_history` via `_get_context_for_model()`, but: (1) the heading always said "Found information from documents" regardless of source — the reasoning model treated search results as irrelevant document context; (2) `reasoning.template` had a dead `{rag_context}` placeholder that was always empty string; (3) no anti-hallucination instruction told the model to base its answer on provided context. Result: model generated 13K tokens of completely fabricated news ("Siri AI Core", "PaLM-3", "Medical-Data-X") while ignoring real search data. Fixed: web search context now gets a prominent heading ("Web search results — USE ONLY THIS DATA"), anti-hallucination rules added to `reasoning.template` (ru + en), dead `{rag_context}` removed from template and `format_prompt()` calls.
- **TTS reads markdown formatting aloud** — `**bold**` and `*italic*` in chat responses were sent verbatim to Piper TTS, causing asterisks to be spoken ("star-star"). Added `clean_markdown_for_tts()` in `app/utils.py` that strips bold, italic, code, links, images, headings, quotes, lists, HTML tags, and orphaned `**` fragments (from sentence-split at `.` inside URLs like `**NN.RU**`). Called in `modules/tts.py:synthesize()` before sending to Piper. Added `modules/tts.py` bind mount to `docker-compose.gpu.yml`. 22 tests in `TestCleanMarkdownForTTS`.
- **SLM stores model responses as user facts** — `slm_rules.py` extracted facts from the model's response (`response`) instead of the user's query (`query`). Pattern `I work` matched the model's "How can I help?" (contains "I" + verb), and `score >= 0.40` threshold was too low for typical assistant outputs. `slm_import.py` imported `role='assistant'` messages into SLM, causing 289 junk facts for the affected user (~5 real). Fixed: extract from `query` not `response`, added `_MODEL_RESPONSE_PATTERNS` filter for typical assistant outputs, raised threshold to `0.50`, removed bonus for "I+verb". Import now skips `role='assistant'` (except direct user quotes). Merge pipeline got step 0: `_is_model_response()` cleanup. Added `flask cleanup-slm --user <id>` CLI command.
- **SLM facts not deleted when session deleted** — Three bugs: (1) `fact["id"]` in sessions.py used wrong key (SLM facts use `fact_id`), causing `KeyError` silently caught; (2) SLM daemon does not store `session_id` in `atomic_facts` (all empty), so filtering by metadata was a no-op; (3) `clear_history` did not touch SLM at all. Fixed: new `_delete_session_facts_from_slm()` matches facts against session's user message contents (exact match or substring), works regardless of metadata. Both `delete_session` and `clear_history` now clean up SLM facts. Added bind mounts for `cli.py`, `slm_rules.py`, `slm_import.py`, `slm_merge.py`, `routes/sessions.py`.

### 🔧 Improvements

- **Docker volumes simplified** — Replaced 35 individual file bind mounts (`app/*.py`, `modules/*.py`, `prompts/*.template`, `app/static/js/*.js`, `app/static/css/*.css`) with 3 directory mounts (`./app:/app/app`, `./modules:/app/modules`, `./prompts:/app/prompts`). All source code is now hot-reloaded without rebuild. Added `PYTHONDONTWRITEBYTECODE=1` to prevent `__pycache__` pollution on the host. Volumes section reduced from 36 to 11 lines in `docker-compose.gpu.yml`.
- **Enhanced web search results quality** — Three fixes to make news queries actually return useful content: (1) `_fetch_page_content()` runs via `ThreadPoolExecutor` (max 3 concurrent) for all results with short snippets (<300 chars), not just empty ones; (2) Instructions softened from «USE ONLY THIS DATA» to «use this data as your primary source» in both `modules/base.py` heading and `prompts/{ru,en}/reasoning.template`, allowing the model to supplement with its own knowledge when search data is insufficient; (3) SearXNG initially used `categories=general,news` for article-level results, but this was later removed as it caused DuckDuckGo rate limiting on SearXNG (CAPTCHA errors).

## [v9.0] — 2026-06-16

### ✨ New Features

- **Video frame policy** — Default 240 frames (10 sec @ 24 fps), full 768×512 landscape. Capped to 120 frames at 512×512 when VRAM < 10GB or available VRAM < 6GB.
- **Streaming reasoning** — `generate_reasoning_response_stream()` yields tokens one-by-one. Server-side `_strip_thinking_tags()` and client-side `_stripThinkingTags()` remove thinking blocks.
- **Camera rooms CRUD** — `app/cameradb.py` + `app/morph.py` (pymorphy3 Russian morphological analysis). Admin UI in `admin-cameras.js`. DB table `camera_rooms` with declension forms.
- **Generation progress bars** — SSE events `task_progress`, `video_step`, `image_step`, `image_preview`. Progress persisted in Redis with 30 min TTL. Client restores on reconnect.
- **Task cancellation** — Cancel button in streaming messages. Redis flag `task:cancel:{task_id}`. SSE event `stream_cancelled`.
- **Combined voice + image recording** — Voice stored as `attachedVoiceBlob` when image already attached. Server creates `type: "image"` task.
- **DOMPurify XSS protection** — All `marked.parse()` output goes through `DOMPurify.sanitize()` before DOM insertion.
- **Lazy loading** — All `<img>` and `<video>` elements with `loading = 'lazy'`.
- **Run HTML button** — `handleOpenHtmlClick()` opens HTML code blocks in new tab.
- **Copy message text** — `copyToClipboard(text)` with `execCommand('copy')` fallback.
- **MTP factor in VRAM estimation** — `mtp_factor = 1.15 if supports_mtp else 1.0`.
- **GGUF fallback reading** — Reads `block_count` and `expert_count` directly from GGUF file if not in cache.

### 🐛 Bug Fixes

- **Chat temperature too low for style sensitivity** — DB default for chat model was `temperature=0.1, top_p=0.1` (inherited from router classification values), making style instructions ineffective. Updated DB defaults to `temperature=0.7, top_p=0.9` (matching reasoning model). Router now uses explicit `temperature=0.1` hardcoded in `process_message()` calls. SLM `remember` task also uses explicit `temperature=0.1` for deterministic fact extraction.
- **STYLE_INSTRUCTIONS duplicated in 3 modules** — Identical style maps existed in `modules/base.py`, `modules/rag.py`, and `modules/multimodal.py`. Removed duplicates from `rag.py` and `multimodal.py`; both now import `STYLE_INSTRUCTIONS` from `base.py`.
- **Context window overflow risk with SLM** — `_get_context_for_model()` reserved a hardcoded 490 tokens (7 × 70) for SLM facts, but actual fact sizes could exceed this, stealing space from conversation history. Now fetches SLM facts first, measures real token cost, then calculates history budget with the actual SLM size subtracted.
- **Translation system** — Removed `.mo` volume mounts that were overriding correct compiled translations. Docker now properly compiles all translations at build time.
- **Queue position** — Removed `pendingRequestIds` race guard from `chat-queue.js`. Queue positions now come exclusively from server data.
- **Multi-tab session** — Client now sends `session_id` in request body. Server validates (UUID v4 + user ownership). Fixes race conditions between browser tabs.
- **Error message prefix** — All error messages now start with `"⚠️ "`. Added `_is_llm_error_string()` helper.
- **Error header missing "⚠️ system"** — `_build_error_response()` did not include `model_used`/`model_type` in the returned dict, so `finalizeStreamedMessage()` on the client could not render the "⚠️ system" label in the message header. Added both fields to the error response dict.
- **Multimodal context overflow** — Vision models tokenize images into far more tokens than the 1000-token estimate in `_validate_prompt()`. Updated estimate to 4096. Also increased multimodal model `context_length` from 8192 to 16384 (safe since multimodal and video pipelines never share VRAM). Migration updates existing deployments.
- **SLM fact merge never executed** — `_start_slm_merge_watcher()` imported `get_all_user_ids` from `app.userdb` but the function did not exist, causing `ImportError` on every watcher tick. Added the function and deduplication guard (`_merge_last_queued`) to prevent duplicate merge tasks during prolonged idle.
- **SLM fact quality** — Updated `slm_extract.template` (RU/EN): max 200 chars per fact, skip user commands and full LLM responses. Updated `slm_merge.template`: merge semantically similar facts, delete command fragments. Added pre-filter in `slm_extract.py` to skip extraction for commands/greetings. Cleaned 80 garbage facts for the affected user (188→108 active).
- **SLM memories cleanup** — Admin panel now counts active SLM facts via `atomic_facts WHERE lifecycle='active'` instead of raw `memories` table count. Added `_cleanup_memories_for_user()` to remove orphaned `memories` rows (where no `atomic_facts` has `lifecycle='active'`). Added `/cleanup-memories` POST endpoint for manual cleanup. Added `_periodic_cleanup()` daemon thread that runs every hour to clean orphaned memories automatically.
- **Web search config** — Removed hardcoded `max_results=5` and `MAX_WEB_SEARCH_RESULTS=5000` from tool executor. Both are now configurable via `SEARXNG_MAX_RESULTS` (default 7) and `SEARXNG_MAX_RESULTS_CHARS` (default 7000). RAG char limit configurable via `RAG_MAX_RESULTS_CHARS` (default 5000).
- **RAG architecture** — RAG on fast worker now does ONLY search (`rag.search()`). Answer generation via reasoning model happens EXCLUSIVELY on slow worker. Prevents GPU contention with LTX-Video.
- **.env sync rule** — Added explicit documentation that `.env` and `.env.example` must be kept in sync (same sections, same variables; `.env` has real values, `.env.example` has placeholders). Updated AGENTS.md, RELEASE_GUIDE.md, ARCHITECTURE.md.
- **userdb.py schema mismatch** — `delete_user()` used `user_id = user["id"]` (INTEGER) against TEXT columns. Fixed to `user_id = login` (TEXT).
- **test_backups.py** — Added `Babel(flask_app)` to fixture. Fixed `shutil.copytree FileExistsError` via `dirs_exist_ok=True`.
- **mypy app/utils.py** — 19 → 0 errors via `_gguf_scalar()` helper.
- **`call_llamacpp()` missing `temperature` parameter** — `BaseModule.call_llamacpp()` and `LlamaClient.call()` did not propagate `temperature` to `chat()`. Fact extraction, SLM extract, and SLM merge functions passed `temperature=0.1` which raised `TypeError`. Added parameter to both methods with proper passthrough.
- **`KeyError('text')` in fact extraction** — `_process_fact_extraction()` accessed `f["text"]` on SLM facts that may lack the key. Changed to `f.get("text", "")` with filtering. Same fix applied in `slm_extract.py`.
- **Background task errors leaking to users** — `_process_fact_extraction()` and `_process_fact_merge()` were not wrapped in try/except. Any exception (network error, parse error, LLM failure) was caught by `_process_single_task` and published as an SSE error event, causing `⚠️ Error: ...` messages to appear in the user's chat after a successful response.
- **Phantom ⚡ after chat response** — `fact_extraction_task` (enqueued on slow worker after every chat response >20 chars) had the same `session_id` as the main task. `get_user_requests_status()` reported it as `processing`, causing the lightning bolt to reappear. Background tasks are now excluded from queue status display.
- **Negative queue counter** — `fact_extraction_task` was added directly to slow queue via `redis.rpush()` without `add_request()`, but `_process_single_task()` always called `_decrement_user_queue_count()` in its `finally` block. After N responses, `user_counts[user_id]` drifted to -N (e.g. `-9`), causing displays like `📊 -9/0`. Fixed by skipping decrement for background tasks and adding `max(0, ...)` guard in `get_user_queue_counts()`.
- **flash-attn SIGABRT on Blackwell GPUs** — `--flash-attn on` with `--n-gpu-layers > 0` (partial offloading) caused SIGABRT on Blackwell sm_120 GPUs (llama.cpp build 9294). Flash-attn is now disabled when partial offloading (ngl > 0). Effective ngl is computed before the flash-attn logic to ensure correct decision.
- **500 errors causing unnecessary model degradation** — `LlamaSwapBackend.call()` only retried on 502 but not 500, causing transient llama-swap errors to trigger `degrade_and_reload()` on the first failure. Now retries on both 500 and 502 (`response.status_code in (500, 502)`).
- **Gunicorn workers 2→1** — `threading.Lock()` (`_gpu_lock`) only works within a single process. With 2 gunicorn gevent workers, GPU tasks could run concurrently across processes. Reduced to 1 worker. Single worker is optimal for GPU-bound workloads.
- **Preload after fresh YAML** — `generate_and_write()` now accepts `include_preload` parameter. On initial startup: `include_preload=False` (prevents crash from stale on-disk YAML). On admin reload and dry_load: `include_preload=True` (preloads model before first request).
- **Merge watcher queue flooding** — SLM merge watcher now checks `llen(slow_queue_key) > len(user_ids)` before enqueueing, preventing redundant merge tasks from flooding the queue during prolonged idle.
- **Generic reasoning output visible to user** — Some models (gemma-4-E2B, gpt-oss-20b) output chain-of-thought as plain text without `<thinking>` tags. `_strip_generic_reasoning()` detects common reasoning markers (e.g. "Analyze Persona:", "Final Answer Generation:") and strips everything up to the actual answer. Applied to ALL model types server-side (queue.py, llamacpp_client.py) and client-side (events.js). Chat and reasoning templates (RU/EN) updated with explicit instruction: "Write ONLY the final answer. Do NOT write reasoning, analysis, thinking steps."
- **Double ⚠️ error prefix** — Server `_build_error_response()` and client `events.js` both prepended "⚠️ " to error messages, resulting in "⚠️ ⚠️ ..." display. Removed redundant prefix from client-side `onError()` and `onStreamCancelled()` handlers.
- **llama-swap errors not translated** — Raw llama-swap error messages (e.g. "model not found", "context size exceeded") were displayed to users in English. Added `_translate_llama_swap_error()` in `llamacpp_client.py` with RU/EN translations for common errors.
- **Database migration .gguf suffix** — `database.py:327` migration for chat model name update didn't include `.gguf` suffix variant, causing old Gemma model names to persist in some deployments.
- **Chat auto-scroll broken** — `_isLoadingMessages` flag added to `chat-messages.js` to prevent N competing async scroll callbacks. `isNearBottom()` threshold increased to 200px. `scrollToBottom()` simplified. `overflow-anchor: none` added to chat container CSS.
- **Cancel button missing for image/video** — Cancel button (■) only appeared for streaming text tasks. Added cancel support for image generation, image editing, and video generation tasks. Backend: `_is_task_cancelled()` polls Redis `EXISTS task:cancel:{id}`. Frontend: `_showHeaderCancelButton()` in `onTaskProgress()`, `onVideoStep()`, `onImageStep()`. Video cancel uses background checker thread + container restart to interrupt mid-generation.

### 🔧 Improvements

- **Stronger style instructions** — All 5 response styles (`neutral`, `academic`, `professional`, `friendly`, `funny`) now include explicit prohibitions (`Do NOT use...`) to improve style adherence by small local models.
- **Context logging enhanced** — `_get_context_for_model()` now logs SLM fact count and token cost separately: `Context loaded: 12 history msgs, 5 SLM facts (387 tokens), 8421 tokens (25.6% of 32768)`.
- **Dead code cleanup** — Removed `get_gguf_model_info()`, `find_gguf_file()`, `chunk_text_by_sentences()`, `clear_camera_rooms()`, `get_database_type()`, `is_postgresql()`, `close_db()`, `generate_chat_response_stream()`. Removed CSS classes `.capabilities`, `.capability`.
- **Chat video export** — `saveChatAsHTML()` collects `<video>` elements, fetches video files, converts to base64. Video rendered as `<video controls preload="metadata">`.
- **Dead torch code cleanup** — Removed all `torch.cuda.empty_cache()` and `torch.cuda.synchronize()` calls (~60 lines). `flai-web` has no CUDA context.
- **SLM orphaned memories cleanup** — Daemon's `memories` table grows indefinitely but is never read by the system (only `atomic_facts` is used). Added `_cleanup_memories_for_user()` that removes `memories` rows with no active `atomic_facts` (safe via FK CASCADE). Added `/cleanup-memories` POST endpoint and `_periodic_cleanup()` daemon thread (hourly). For that user: 270→70 memories (200 orphaned removed).
- **SLM rule-based fact extraction** — Replaced LLM-based extraction with pattern matching (`app/slm_rules.py`). Scoring by category patterns (preferences, facts, instructions, personality). No GPU usage, ~50-200ms CPU. Semantic deduplication via new `/similarity` endpoint.
- **SLM rule-based fact merge** — Replaced LLM merge with edit-distance + semantic similarity + temporal decay pipeline. No CPU LLM usage, ~100-500ms. Auto-archives facts older than 90 days with low confidence.
- **Fact extraction moved to background thread** — `_extract_facts_bg()` runs as `threading.Thread(daemon=True)` instead of enqueueing to slow worker. Eliminates GPU lock contention for fact extraction.
- **Skills list centralized** — All skills/capabilities text extracted to `prompts/{ru,en}/skills.txt` as single source of truth. `format_prompt()` auto-injects `{skills_section}` when the template contains the placeholder. Previously skills were duplicated (and inconsistent) across `chat.template`, `reasoning.template`, `rag.template`, `image_text.template`, and inline Python code in `queue.py`. Now 10 files (8 templates + 2 master copies) always show the same 10 skills.
- **`_process_chat_with_tools()` skills from master file** — Inline system prompt in `_process_chat_with_tools()` now loads skills via `_load_skills_section()` instead of a hardcoded list that could drift from the templates.

### 📦 Dependencies

- Added `pymorphy3>=2.0.6` for Russian morphological analysis.

### 📝 Migration Notes

- `camera_rooms` table added. Migration `migrate_name_forms()` regenerates existing room forms with pymorphy3 on startup.
- `model_vram_estimates` table PK changed from `(module)` to `(module, model_name)`. Idempotent migration in `init_db()`.
- Admin panel SLM facts count now reflects `atomic_facts WHERE lifecycle='active'` instead of total `memories` rows — may show different numbers for existing deployments.
- New env vars: `SLM_SIMILARITY_THRESHOLD` (0.85), `SLM_TEMPORAL_DECAY_DAYS` (90), `SLM_MIN_CONFIDENCE_FOR_DECAY` (0.5). `MERGE_CONTEXT_SIZE` and `MERGE_MAX_FIT_FACTS` no longer used (kept for backward compat).

---

## [v8.8] — 2026-05-20

### ✨ New Features

- **3-tier model protection** — Admin panel classifies models as `good`, `cpu_offload`, `impossible`, or `unknown` based on VRAM/RAM fit. Prevents OOM when saving model configs.
- **Dynamic VRAM estimation** — Computes VRAM from GGUF metadata (file_size, block_count), DB config (context_length), and n_gpu_layers. No hardcoded constants.
- **Real VRAM measurement** — `measure_model_vram()` captures actual VRAM consumption after each successful model load. Stored in `model_vram_estimates` table.
- **Per-model-type circuit breakers** — Separate CB for chat, reasoning, multimodal, embedding. One model's failures don't block another.

### 🐛 Bug Fixes

- **CUDA OOM on video generation** — `_wait_for_vram()` redesigned: changed from `≥80% GPU threshold` to `video_needed + 3GB buffer`. Timeout increased 30→60s.
- **HTTP 502 on reasoning queries** — `ensure_vram_for_reasoning()` now returns error on timeout instead of proceeding into OOM.
- **Video OOM persisted** — Multimodal unloads (TTL=1s) before LTX-Video loads.
- **Hardcoded VRAM constants** — Replaced with dynamic estimation via GGUF metadata.
- **Buffer increase +500→+3000MB** — In `_resolve_use_gpu()` for safety margin against CUDA fragmentation.
- **Phantom measurement fix** — `model_vram_estimates` PK changed to `(module, model_name)`. Each model gets its own row.
- **LTX-Video unload optimization** — Pre-flight check, 30s result cache, reachable success condition, Docker restart on 3 consecutive timeouts.
- **Retry for reasoning on 502** — LlamaSwapBackend retries reasoning requests once on 502, with automatic model degradation on first failure.

### 🔧 Improvements

- **RAG improvements**:
  - Router template updated: added category 5 for document/person/age/biography queries → `[-RAG-]`
  - RAG call added to streaming reasoning path
  - Strict threshold lowered 0.7→0.5 (higher recall)
  - RAG context in reasoning prompt
  - RAG retry in `_process_reasoning_request`
  - RAG prompt fixed: "use ONLY the provided context. If context doesn't contain the answer — honestly say you cannot find it."
  - Raw chunks passed to reasoning model on RAG failure
- **Dead torch code cleanup** — Removed ~60 lines of no-op `torch.cuda.*` calls.

### 📝 Migration Notes

- `model_vram_estimates` table PK changed. Idempotent migration in `init_db()` via `DO $migrate$` block.
- RAG on fast worker now does ONLY search. Answer generation moved to slow worker.

---

## [v8.0] — 2026-04-01

### ✨ Initial Release

- Multimodal AI assistant on single consumer GPU
- Flask + PostgreSQL + Redis
- llama.cpp with llama-swap proxy
- RAG with Qdrant
- SLM (SuperLocalMemory) for long-term memory
- Tool calling (6 tools)
- Web search (SearXNG)
- TTS (Piper) + STT (Whisper)
- SD image generation + LTX-Video
- Admin panel for model management
- i18n (English + Russian)
