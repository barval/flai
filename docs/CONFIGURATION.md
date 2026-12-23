# Configuration

## Environment Variables (.env)

**Required:**
```bash
SECRET_KEY=your_secret_key_here      # Flask session secret
TIMEZONE=Europe/Moscow              # Your timezone
DATABASE_URL=postgresql://flai:flai_password@postgres:5432/flai  # PostgreSQL connection
```

**Backend Mode:**
```bash
LLAMACP_BACKEND=llama-swap    # 'llama-swap' (default, recommended) or 'llamacpp' (direct)
LLAMA_SWAP_URL=http://flai-llamaswap:8080  # llama-swap endpoint
VRAM_WAIT_TIMEOUT_S=120                     # Seconds a busy GPU is waited out (ensure_vram_for / queue / video gate) before it is reported unavailable
VRAM_CO_RESIDENCY=auto                      # 'auto' keeps residents that fit next to the new model, 'off' unloads everything (pre-v12.8 behaviour)
VRAM_HEADROOM_MB=1200                       # VRAM kept free for prefill buffers when a co-residency decision is made
VRAM_FIT_PERCENT=95                         # Share of the card a full-GPU load may use and still count as "fits"
```

**Service URLs:**
```bash
SD_WRAPPER_URL=http://flai-sd:7861          # sd-wrapper HTTP API (sd-cli wrapper)
WHISPER_API_URL=http://flai-whisper:9000/asr
PIPER_URL=http://flai-piper:8888/tts
QDRANT_URL=http://flai-qdrant:6333
QDRANT_API_KEY=your_qdrant_api_key
CAMERA_API_URL=http://flai-room-snapshot-api:5000
 LTX_VIDEO_WRAPPER_URL=http://flai-ltxvideo:7872  # LTX-Video video generation
 MEMORY_EMBED_URL=http://flai-memory-embed:8767    # memory embedding sidecar (on by default; --without-slm omits it)
 ```

**Kokoro TTS (optional backend):**
```bash
KOKORO_URL=http://flai-kokoro:8888/tts  # Kokoro endpoint; Piper is the default backend
KOKORO_TIMEOUT=60                       # Client synthesis timeout (seconds)
KOKORO_WARMUP_G2P=1                     # One background ru synthesis at container start; 0 disables it
KOKORO_G2P_IDLE_TIMEOUT=300             # Seconds without a ru request before the RUAccent G2P worker (~3.1 GB) is killed; 0 = never
KOKORO_WORKER_IDLE_TIMEOUT=600          # Seconds without any TTS request before the torch synthesis worker (~1.5 GB) is killed; the next phrase reloads it (~1.5 s); 0 = never
```

**Image & Video Defaults:**
```bash
SD_CPP_DEFAULT_WIDTH=1024
SD_CPP_DEFAULT_HEIGHT=1024
SD_CPP_DEFAULT_CFG_SCALE=1.0    # 1.0 for flow-matching models (Z_image_turbo)
SD_CPP_DEFAULT_STEPS=10         # 10 for Z_image_turbo
SD_CPP_TIMEOUT=900              # 15 min for editing
MAX_IMAGE_SIZE=2048             # Resize uploaded images to 2048px on longest side
MAX_IMAGE_SIZE_MULTI=1024       # Per-image long side when several images are attached
MAX_CHAT_IMAGES=4               # Max images per chat message (also for deep analysis)
MAX_CHAT_AUDIO=4                # Max audio items per message (1 voice + 3 files, or 4 files)
MAX_IMAGE_SIZE_MB=15            # Max upload size of an attached image
MAX_DOCUMENT_SIZE_MB=50         # Max upload size of a document
MAX_VOICE_SIZE_MB=15            # Max upload size of a voice note
MAX_AUDIO_SIZE_MB=15            # Max upload size of an audio file in chat
MAX_AUDIO_DURATION_SECONDS=1800 # Longest audio accepted for transcription (0 = unlimited)
MAX_SOUNDTRACK_SIZE_MB=25       # Max upload size of an audio file used as a soundtrack
MEDIA_STILL_MAX_SECONDS=300     # Cap for a still image shown with an attached audio file
MEDIA_MUX_TIMEOUT_S=300         # ffmpeg budget for muxing one attached clip
LTX_VIDEO_TIMEOUT=10800         # Max video generation time (seconds)
OCR_TIME_BUDGET_S=1800          # Scanned-PDF OCR budget per document task (0 = unlimited)
INDEX_DAILY_LIMIT=100           # Documents one account may index per day (0 = unlimited)
OCR_DAILY_PAGES=100             # Scanned pages one account may vision-OCR per day (0 = unlimited)
DOCLING_ENABLED=false           # Structured PDF/DOCX extraction with the Docling sidecar
DOCLING_URL=                    # Docling sidecar URL (--with-docling starts it)
DOCLING_API_TOKEN=your_docling_token_here  # Bearer token shared with flai-docling
DOCLING_TIMEOUT_S=300           # One conversion, sidecar side
DOCLING_MAX_FILE_MB=100         # Largest file the sidecar accepts
CODE_INTERPRETER_ENABLED=false  # Offer run_python in chat; enable with --with-code-interpreter
CODE_INTERPRETER_URL=           # Sandbox URL (--with-code-interpreter starts it)
CODE_INTERPRETER_API_TOKEN=your_code_interpreter_token_here  # Bearer token shared with the sandbox
CODE_INTERPRETER_TIMEOUT_S=60   # Wall-clock limit for one Python run
CODE_INTERPRETER_DAILY_RUNS=100 # Runs per account per day (0 = unlimited)
# Sidecar-side ceilings (read by the code-interpreter container):
# CODE_INTERPRETER_MEMORY_MB=1024, CODE_INTERPRETER_MAX_FILES=10,
# CODE_INTERPRETER_MAX_FILE_MB=10, CODE_INTERPRETER_MAX_OUTPUT_MB=25
```

**Video backend:**
```bash
VIDEO_BACKEND=ltx               # ltx (fast, up to 10 s) | wan (quality, 5 s, GPU only)
# LTX-Video (flai-ltxvideo, PyTorch)
LTX_VIDEO_WRAPPER_URL=http://flai-ltxvideo:7872
LTX_VIDEO_MODEL=ltxv-2b-0.9.8-distilled
LTX_VIDEO_CPU_TIME_BUDGET_S=0   # CPU only; 0 = 85 % of LTX_VIDEO_TIMEOUT
# Wan 2.2 TI2V 5B (flai-sd, stable-diffusion.cpp)
WAN_VIDEO_URL=http://flai-sd:7861
WAN_VIDEO_MODEL=wan2.2-ti2v-5b-turbo-Q4_K_M.gguf
WAN_VIDEO_TIMEOUT=1800          # measured 209 s for 832×480×121
WAN_VIDEO_STEPS=4               # Turbo checkpoint
WAN_VIDEO_CFG_SCALE=1.0
WAN_VIDEO_FLOW_SHIFT=3.0
WAN_VIDEO_ALLOW_CPU=0           # 1 = allow Wan on a CPU-only host (very slow)
```

**Music generation (ACE-Step 1.5 sidecar):**
```bash
MUSIC_URL=http://flai-music:8001  # empty keeps the module disabled (profile with-music)
MUSIC_TIMEOUT_S=900               # the first song after a container start takes ~170 s
MUSIC_MODEL=acestep-v15-turbo     # 2B DiT; the XL 4B tier is a separate download
MUSIC_LM_MODEL=acestep-5Hz-lm-0.6B
MUSIC_DEFAULT_DURATION_S=30       # 3-5 seconds of audio per lyric line
MUSIC_MAX_DURATION_S=600          # a longer request is refused, never clamped
MUSIC_FORMAT=mp3                  # mp3 | wav | flac | opus | aac
```

**Voice isolation (Inworld Voice Isolator v1 sidecar):**
```bash
VOICE_ISOLATION_URL=http://flai-voice-isolator:8002  # empty disables the action (voice profiles start it)
VOICE_ISOLATION_ENABLED=1         # master switch
VOICE_ISOLATION_TIMEOUT_S=7200    # one file, sidecar side; CPU work is 12-20x the recording
VOICE_ISOLATION_MAX_MB=100        # largest upload
VOICE_ISOLATION_MAX_MINUTES=30    # hard ceiling of the sidecar
VOICE_ISOLATION_ACTION_MAX_SECONDS=300  # longest recording the action accepts
VOICE_ISOLATION_VRAM_MB=0         # 0 = derive from the render chunk (measured table)
VOICE_ISOLATION_CHUNK_SECONDS=2   # shipped 2 s (3200 MB) — below 2 s is worse; 0 = checkpoint's 8 s (8500 MB)
VOICE_ISOLATION_OVERLAP_SECONDS=0 # 0 = checkpoint's 2 s
VOICE_ISOLATION_FORMAT=mp3        # delivered file: mp3 or wav
VOICE_ISOLATION_HEALTH_TTL_S=60   # how long an availability answer is trusted
VOICE_DIALOG_ENABLED=true         # web voice dialog endpoint and entry points
VOICE_DIALOG_HISTORY_MESSAGES=6   # recent history turns sent to the combined voice triage
VOICE_DIALOG_HISTORY_MSG_CHARS=400 # per-message character cap for that history
VOICE_DIALOG_MAX_TOKENS=300       # spoken reply length ceiling
VOICE_DIALOG_MAX_SECONDS=30       # longest accepted voice-dialog recording
STEM_SEPARATION_URL=               # Demucs sidecar; empty disables separate_stems (--with-stems starts it)
STEM_SEPARATION_ENABLED=1          # master switch
STEM_MAX_MINUTES=15                # longest recording the separator accepts
STEM_SEPARATION_TIMEOUT_S=3600     # one separation, sidecar side; CPU is ~1.5x the recording
SVG_TRACE_URL=                     # Unlimited-SVG sidecar; empty disables image_to_svg (--with-svg-trace starts it)
SVG_TRACE_ENABLED=1                # master switch
SVG_TRACE_TIMEOUT_S=900            # one image trace, sidecar side
SVG_TRACE_MAX_TOKENS=12000         # token ceiling for one traced SVG
SVG_TRACE_DEADLINE_S=180          # wall-clock limit for one trace; a photo stops here
SVG_TRACE_HEALTH_TTL_S=60          # how long an availability answer is trusted
SVG_TRACE_IDLE_TIMEOUT_S=1800      # stop the container after this many idle seconds (0 = never; cold start ~14 s)
WEMM_VIDEO_URL=                    # WeMM-Video sidecar; empty disables video understanding
WEMM_VIDEO_ENABLED=1               # master switch
WEMM_VIDEO_TIMEOUT_S=900           # one analysis, sidecar side
WEMM_VIDEO_MAX_SECONDS=120         # longest accepted clip
WEMM_VIDEO_MAX_FRAMES=32           # frame ceiling (128 maximum)
WEMM_VIDEO_FPS=1                   # frames sampled per second
WEMM_VIDEO_CONTEXT=32768           # context window of the runtime
WEMM_VIDEO_THREADS=0               # CPU threads (0 = runtime default)
WEMM_VIDEO_VRAM_MB=7200            # budget on a GPU host (measured peak 7 171)
WEMM_VIDEO_HEALTH_TTL_S=60         # how long an availability answer is trusted
VIDEO_UNDERSTAND_MODE=auto        # auto | hybrid | wemm | off (auto: WeMM only if the card fits both)
VIDEO_WEMM_MIN_VRAM_MB=24576      # below this card size auto takes stills + a Whisper transcript
VIDEO_FRAMES_COUNT=8              # stills the hybrid path reads, one per scene
VIDEO_UPLOAD_TARGET_MB=25         # an uploaded clip heavier than this is re-encoded
VIDEO_UPLOAD_MAX_WIDTH=768        # ... and so is a clip wider than this (matches the 768 px still cap)
VIDEO_UPLOAD_MAX_SECONDS=1800     # a longer clip is stored cut to this length
VIDEO_TRANSCRIPT_MAX_SECONDS=900  # audio handed to Whisper (a long film is cut here)
MAX_CHUNKED_UPLOAD_MB=2048        # a clip sent in 8 MB pieces may be this large
```
The container peaks at about 7 GB of RSS (one 8-second render chunk) and is limited to 2 CPUs and
8 GB in compose. On the NVIDIA stack it is built with CUDA and the task evicts the chat model
before the call; CPU-only and AMD/Intel installs keep the CPU image. Cleaning is not applied
before recognition: measured, it did not improve Whisper's transcript. See [VOICE.md](VOICE.md).

Container-side limits: `WAN_CLI_TIMEOUT` (1800 s GPU, 7200 s CPU), `WAN_OFFLOAD_BELOW_VRAM_MB`
(12000 — below this the umt5 encoder is streamed from RAM), `SD_CLI_TIMEOUT` (image generation).

**Service Retry Settings:**
```bash
SERVICE_RETRY_ATTEMPTS=5
SERVICE_RETRY_DELAY=2
```

**Session Security:**
```bash
# Set to true ONLY when deployed behind reverse proxy (nginx) with HTTPS enabled
HTTPS_ENABLED=false
# Session lifetime is fixed at 8 hours in code (app/config.py) — no env override.
```

**RLM Deep Analysis:**
```bash
RLM_ENABLED=true                # Enable the deep-analysis toggle
RLM_ACTOR_MODEL=reasoning       # Model used for the actor loop
RLM_MAX_STEPS=18                # Hard ceiling for the actor loop; per-host allowance is hardware-derived (24 GB+→18, 16 GB→12, 12 GB→10, 8 GB→8, CPU/<8 GB→6)
RLM_TASK_TIMEOUT=0              # Wall-clock deadline (seconds): 0 = auto from step budget (CPU ~3x), -1 disables
RLM_CODE_TIMEOUT=15             # Per python-snippet timeout in the sandbox (seconds)
RLM_OBS_TRUNC=4000              # Max chars of one tool observation fed back to the model
RLM_SUB_MAX_TOKENS=1024         # Max tokens of an llm() sub-model call
RLM_WEB_MAX_FETCHES=5           # Hard ceiling for web_fetch callbacks per analysis
RLM_MAX_CORPUS_CHARS=50000000   # Corpus size cap — aborts oversized analyses before they load (OOM guard)
```

**Web Search and Crawling:**
```bash
SEARXNG_URL=http://flai-searxng:8080
SEARXNG_TIMEOUT=10
SEARXNG_MAX_RESULTS=7
SEARXNG_MAX_RESULTS_CHARS=5000
RAG_MAX_RESULTS_CHARS=5000
RAG_CHUNK_SIZE=500             # Characters per chunk
RAG_CHUNK_OVERLAP=50           # Overlap between consecutive chunks
RAG_CHUNK_STRATEGY=fixed       # fixed | recursive | structured
RAG_TOP_K=80                   # Ceiling for the relevance half; the real count is derived from the window
RAG_CONTEXT_PERCENT=0          # 0 = automatic: the documents' share is derived from the corpus and the window
RAG_HYBRID_ENABLED=true        # Merge dense and full-text retrieval with RRF (default on)
RAG_HYBRID_CANDIDATES=30       # Candidates per retriever before fusion
RAG_RRF_K=60                   # RRF constant
RAG_RERANK_ENABLED=false       # Cross-encoder reranking of the top candidates (CPU, no VRAM)
RAG_RERANK_CANDIDATES=10       # How many top candidates the reranker reorders
RAG_RERANK_TIMEOUT=10          # Seconds before reranking is skipped and the original order is kept

# Knowledge graph (see docs/GRAPH.md)
GRAPH_RAG_ENABLED=false        # Use the graph in retrieval; off by measurement, see the doc
GRAPH_AUTO_EXTRACT=auto        # auto = extraction on a GPU host, off on a CPU-only host; on | off
GRAPH_EXTRACT_MODEL=multimodal # Model that performs extraction
GRAPH_HOPS=2                   # Traversal depth from a seed
GRAPH_MAX_SEEDS=8              # Seeds per question
GRAPH_MAX_EDGES=12             # Relations kept per question
GRAPH_SHARE=0.15               # Ceiling on graph fragments as a share of the evidence budget (0 = none)
GRAPH_SECTION_TOKENS=600       # Token cap for the relation block in the prompt
GRAPH_MAX_NODES=1000           # Nodes the view draws
GRAPH_DOC_SIMILARITY=0.75      # Cosine threshold for a document-layer link
GRAPH_DOC_NEIGHBOURS=8         # Neighbours per document in the document layer
TAVILY_ENABLED=true               # Optional per-user Tavily keys; without a key the local SearXNG path is used
TAVILY_API_URL=https://api.tavily.com
TAVILY_TIMEOUT=20
TAVILY_USAGE_TIMEOUT=8
TAVILY_MAX_RESULTS=7
TAVILY_SEARCH_DEPTH=basic
TAVILY_ADMIN_CACHE_TTL=300     # How long an answered quota lookup is reused (Users tab and profile popup)
TAVILY_NEGATIVE_CACHE_TTL=60   # How long an unreachable quota endpoint is remembered before retrying
CRAWL_ENABLED=false               # Crawl4AI sidecar; enable with --with-crawler or this flag
CRAWL4AI_API_TOKEN=flai-crawler-token  # Compose token; the web app receives it as CRAWL_API_TOKEN
CRAWLER_URL=http://flai-crawler:11235
CRAWL_MAX_PAGES=50
CRAWL_MAX_DEPTH=3
CRAWL_TIMEOUT_S=300
CRAWL_PAGE_TIMEOUT_S=30
CRAWL_MAX_PAGE_CHARS=50000
CRAWL_MAX_TOTAL_CHARS=1000000
CRAWL_CONCURRENCY=2
CRAWLER_IDLE_TIMEOUT_S=1800        # stop the container after this many idle seconds (0 = never)
NET_TOOLS_ENABLED=false                  # Network diagnostics sidecar; enable with --with-net-tools
NETDIAG_URL=http://flai-netdiag:8099
NETDIAG_API_TOKEN=your_netdiag_token_here  # Shared with the container; the tools stay per-user in Admin -> Users
```

**Background Tasks:**
```bash
TASKS_ENABLED=1                 # Executor kill switch (0 stops picking up new tasks; running steps finish or abort on cancel flags)
TASK_QUIET_PERIOD_S=15          # Sliding quiet window: a task step is preempted when any chat request arrives after this many quiet seconds
TASK_TOTAL_BUDGET_S=86400       # Pure execution budget per task (seconds); on expiry the task finishes with a final summary
TASK_STEP_MAX_ATTEMPTS=3        # Step attempts including corrective checkpoint retries, then the step is failed
TASK_MAX_REVISIONS=8            # Accepted plan rewrites per task; then the plan is final
TASK_MAX_STEPS=40               # Hard ceiling on the plan length
TASK_REPLAN_EVERY_N=3           # Ordinary passing media steps between plan reviews (failures/answers always review)
TASK_STEP_MAX_REPAIRS=3         # Image edits after generation attempts (local defects); then the best candidate is kept
TASK_CONTINUITY_ENABLED=1       # Visual continuity sheet before the first of 2+ generated images (0 disables)
TASK_CONTINUITY_MAX_CHARS=2000  # Character budget of the sheet (style + entity looks)
TASK_STEP_REDO_MAX=1            # Plan-review re-opens of a failed step (a verbatim repeated goal); 0 disables
TASK_POLL_INTERVAL_S=1          # Executor gate/cancel-flag polling interval
TASK_SUBTASK_POLL_CYCLES=10     # Cycles a task holds at one subtask before the liveness check
TASK_SUBTASK_ALIVE_UNKNOWN_MAX=3 # Cycles a failed liveness probe may hold a step before it is failed anyway
TASK_VRAM_WAIT_S=600            # How long one direct step waits for a busy GPU before it gives up
```

**Router:**
```bash
# Depth profile: how many model calls one task request may spend (min | norm | max).
# norm reproduces the historical budgets. Each TASK_* key below still wins over it.
DEPTH_LEVEL=norm
DEPTH_VERIFY=each            # each step | final (last step only) | off

# External MCP servers (see the MCP tab in the admin panel).
MCP_ENABLED=0                # 1 = offer the configured servers' tools to the chat model
MCP_SERVERS=                 # JSON array: [{"name": "rooms", "url": "https://host/mcp", "token": "...", "allow": ["tool"], "user_scoped": false}]
MCP_TIMEOUT_S=10             # Timeout for one MCP request

ROUTER_CONTEXT_MESSAGES=6    # Recent chat messages fed to the router for context-aware classification
ROUTER_CONTEXT_MSG_CHARS=240 # Max chars of one message in the router's session-context digest
KERNEL_ENABLED=0             # 1 = one JSON decision (intent, phrase, sources, tools) instead of marker classification
KERNEL_CONSTRAINED=1         # Ask the server for a JSON object reply; 0 only for a backend that rejects response_format
KERNEL_STRICT_SCHEMA=0       # Send the kernel's JSON Schema instead of JSON mode: an intent outside the list cannot be emitted. Measured neutral on the seed set, so it is off by default
WHISPER_GPU=false           # Whisper on the GPU: start --profile with-whisper-gpu (with-tts-* for TTS); the model then keeps WHISPER_VRAM_MB of VRAM
WHISPER_API_TIMEOUT=600     # Client timeout for one transcription (seconds)
WHISPER_VRAM_MB=3000        # VRAM budget for the ASR container's CUDA context
WHISPER_IDLE_TIMEOUT_S=1800 # stop the container after this many idle seconds (0 = never; first request reloads the model)
CPU_REASONING_TTL=60          # CPU-only hosts: idle seconds before the reasoning model releases its RAM (unused when it fits next to the chat model)
CPU_RAM_RESERVE_MB=4096       # RAM kept free for the OS when deciding that both CPU models fit
MEMORY_EXTRACT_QUIET_S=45    # Memory extraction is interrupted by any chat/API request and waits this long before resuming
SLM_AUTO_EXTRACT=auto        # 'auto' extracts while the installation is idle on every platform (GPU or CPU); 'off' disables
SLM_MIN_RECALL_SCORE=0.5     # Non-profile facts below this recall score are not injected
SLM_ADAPTIVE_RECALL=0        # experimental adaptive cutoff (0 = fixed SLM_MIN_RECALL_SCORE, default)
SLM_ADAPTIVE_FLOOR=0.40      # absolute minimum score for a semantic recall
SLM_ADAPTIVE_RATIO=0.75      # keep facts within this share of the best candidate
SLM_ADAPTIVE_CONTRAST=0.05   # best candidate must beat the background median by this
SLM_ADAPTIVE_MAX_FACTS=3     # cap on non-profile facts injected per message
ROUTER_SLM_FACTS=2           # Long-term-memory facts added to the router context
```

**Redis Queue:**
```bash
REDIS_RESULT_TTL=3600
QUEUE_MAX_WAIT_TIME=300
GPU_BUDGET_MINUTES_PER_DAY=0    # daily GPU minutes per account, media and isolation (0 disables)
```

**Debug:**
```bash
DEBUG_API_ENABLED=false   # Set to 'true' only for development/testing
```

**Web chat and login rate limits:**
```bash
WEB_SEND_RATE_LIMIT=30 per minute;600 per hour  # Per-login (or IP) web chat message budget
LOGIN_RATE_LIMIT=5 per minute;30 per hour       # Per-login (or IP) POST /login budget
```
Both are editable in **Admin → Settings → API**; a saved panel value overrides the `.env` default.

**Public API (/v1):**
```bash
API_RATE_LIMIT=120 per minute;5000 per hour  # Per-key-owner request budget for chat, embeddings, audio, media, files, RLM, sessions, tasks
API_MAX_CONCURRENT_WAITS=64                 # Max synchronous waiters before 429 with Retry-After
API_CORS_ORIGINS=                           # Comma-separated exact origins allowed to call /v1 from browser (empty = closed)
API_SYNC_MAX_WAIT=600                       # Seconds a sync/streaming request waits for its task (default 600)
```

**Model Hub:**
```bash
MODEL_HUB_MAX_FILE_GB=40              # Max single GGUF file size to allow (GB)
MODEL_HUB_FREE_MARGIN_GB=4            # Required free disk margin for downloads (GB)
MODEL_HUB_SEARCH_LIMIT=20             # Max results per Hugging Face search
MODEL_HUB_TIMEOUT_S=3600              # Download timeout (seconds)
HUGGINGFACE_TOKEN=                    # Optional: for private/gated repos
```

## Admin Panel Overrides

Almost every variable above can also be edited in **Admin Panel → Settings** and is then stored in the
database. The precedence is **database > `.env` > built-in default**: a value saved in the panel overrides
the environment, and the ↺ button next to a field drops the override so the `.env` value applies again.

- A saved value takes effect immediately, without a restart.
- Values are grouped (Search and crawl, Documents and RAG, Tasks, Music generation, Models and context,
  Media generation, Deep analysis, Voice, Memory and history, API, Cameras, Service, Debug) and the search box filters by
  name or environment key.
- **MCP has its own tab**, not a group in the settings list: it holds the enable switch, the request
  timeout and a server table (name, URL, token, allowed tools) with a per-row **Test** that enumerates
  the server's tools. A stored token is never rendered back — an empty field keeps it. Because the three
  keys are saved through the same settings endpoint, their precedence is the same
  (`database > .env > default`), and MCP changes apply immediately.
- The VRAM/RAM policy knobs are in the panel too (`VRAM_CO_RESIDENCY`, `VRAM_HEADROOM_MB`, `VRAM_FIT_PERCENT`,
  `RAM_RESERVE_MB`, `CPU_RAM_RESERVE_MB`, `CPU_REASONING_TTL`, `LTX_VIDEO_VRAM_MB`) and so are the CPU
  video budgets (`LTX_VIDEO_CPU_TIME_BUDGET_S`, `WAN_VIDEO_CPU_TIME_BUDGET_S`). They are read through
  `app.config`, so a saved value reaches the code that uses it.
- The depth profile (`DEPTH_LEVEL`, `DEPTH_VERIFY`) is in the Tasks group and is read at startup, so the
  panel says "applies after a restart".
- Secret values (`QDRANT_API_KEY`, `HUGGINGFACE_TOKEN`, `CRAWL_API_TOKEN`) are never sent back to the
  browser: only a mask is shown, and an empty field means "leave unchanged".
- Every change is written to `settings_audit` (who, when, old → new; secrets are redacted) and pruned
  after 45 days. Both tables are included in full backups.
- `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, the folder paths, `HTTPS_ENABLED`, `FLAI_PLATFORM` and the
  developer `DEBUG_JS` / `DEBUG_TRANSLATIONS` flags stay in `.env` only — they are needed before the
  database is reachable or define process behaviour. The same is true of `MODELS_DIR`, `LTX_MODELS_DIR`,
  `LLAMA_SWAP_CONFIG_DIR`, `LLAMA_SWAP_CONFIG_FILE`, `LLAMA_SWAP_START_PORT`, `LOG_LEVEL`, `LOG_FORMAT`,
  the container memory caps (`LTX_VIDEO_RAM_LIMIT_MB`, `WAN_VIDEO_RAM_LIMIT_MB`) and
  `WAN_OFFLOAD_BELOW_VRAM_MB` (read by the sd container, not by the web app).
  `tests/test_settings_coverage.py` fails when a parameter is read from the environment without being
  listed either in the panel or in this bootstrap set.

## Deployment Script and Stored Overrides

`deploy.sh` (and its Russian twin `deploy-ru.sh`) still edit `.env`: `--with-search`,
`--with-crawler`, `--with-slm` (enabled by default; `--without-slm` opts out) and the voice backend flags comment or uncomment `SEARXNG_URL`,
`CRAWL_ENABLED`, `MEMORY_EMBED_URL`, `KOKORO_URL` and `PIPER_URL`. `--with-crawler` also appends
`CRAWL_ENABLED=true` and the shared `CRAWL4AI_API_TOKEN` when an older `.env` never had them.
On an existing `.env`, `--strict-stack` does the opposite of the additive default: optional services this deployment does not ask for are switched off instead of kept. Without `--strict-stack`, an update also restores the previous optional profiles from `.flai-deploy-state` and active `.env` keys, so a run without flags does not stop Docling, code interpreter, music, stems, SVG trace, video understanding or other configured sidecars.

Those five keys are editable in the admin panel and the database wins over `.env`, so the script
asks the database first (the `flai-postgres` container and its `settings` table):

- a key with no stored override is written to `.env` exactly as before;
- a key saved in the panel is left untouched and the script warns that the panel owns it — change it
  in **Admin Panel → Settings**, not in `.env`.

On a fresh installation the database does not exist yet, so the flags behave as they always did.
On an existing installation, a PostgreSQL major-version bump (for example 18 → 19) is migrated
automatically before the stack is rebuilt: the script dumps the database, archives the old volume,
replaces it with a fresh one, starts the new PostgreSQL and restores the dump. Both backups stay
under `backups/` (`pre-pg-migration_<timestamp>.sql` and `postgres_data_pg<major>_<timestamp>.tar.gz`);
a downgrade or a stopped database with pending data stops the update with an explanatory error.
Bootstrap keys (`SECRET_KEY`, `DATABASE_URL`, `UPLOAD_FOLDER`, `DOCUMENTS_FOLDER`,
`BRANDING_FOLDER`, `WEB_PUSH_VAPID_FILE`, `HTTPS_ENABLED`, `FLAI_PLATFORM`, `DEBUG_JS`, `DEBUG_TRANSLATIONS`) are never
stored in the database, and `REDIS_URL` is supplied by Docker Compose.

To hand a key back to `.env`, press ↺ next to its field.

## Domain Access and HTTPS (Reverse Proxy)

By default the web interface is available at `http://<server-ip>:5000` — the web service publishes port `5000` (`"5000:5000"` in `docker-compose.gpu.yml` / `docker-compose.cpu.yml`) and Gunicorn listens on `0.0.0.0:5000`.

To serve FLAI under your own domain, put a reverse proxy (nginx, Caddy, Traefik) in front of it. The app trusts proxy headers (`ProxyFix`: `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-For`), so redirects and `url_for` automatically pick up your domain and the HTTPS scheme.

**Step 1.** (optional) Close direct access to port 5000: in `docker-compose.gpu.yml` / `docker-compose.cpu.yml` change `"5000:5000"` to `"127.0.0.1:5000:5000"` and restart with `docker compose -f docker-compose.gpu.yml up -d flai-web`.

**Step 2.** In `.env`:
```bash
# Set to 'true' ONLY behind an HTTPS reverse proxy (nginx) — enables the Secure flag for session cookies
HTTPS_ENABLED=true
```

**Step 3.** Example nginx configuration (`/etc/nginx/sites-available/flai`):
```nginx
server {
    listen 80;
    server_name flai.example.com;

    # Must be >= MAX_CONTENT_LENGTH_MB from .env (default 256 MB)
    client_max_body_size 300m;

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;      # required for SSE response streaming
        proxy_read_timeout 900s;  # >= gunicorn timeout (900s)
    }
}
```
```bash
sudo ln -s /etc/nginx/sites-available/flai /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
# HTTPS:
sudo certbot --nginx -d flai.example.com
```

**Step 4.** Alternatively, the same with **Caddy** (`Caddyfile`) — certificates are issued automatically:
```
flai.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

You can now open `https://flai.example.com`.

## Docker Configuration

**Gunicorn Settings (gunicorn_config.py):**

Configuration is loaded from `gunicorn_config.py`, not inline CLI args.

| Setting | Value | Reason |
|---------|-------|--------|
| workers | 1 | Single gunicorn worker — fixes `_gpu_lock` race condition (threading.Lock is per-process) |
| worker_class | gevent | Async I/O-optimized worker for concurrent connections |
| timeout | 900s | Accommodates long operations (image editing up to 15 min) |
| graceful_timeout | 30s | Graceful worker shutdown |
| keepalive | 5s | Connection reuse for health checks |

## Docker Compose Profiles

```bash
# Start all services (multimodal + images + voice + RAG + video + long-term memory + web search)
docker compose -f docker-compose.gpu.yml --profile with-image-gen --profile with-voice-piper --profile with-rag --profile with-video --profile with-slm --profile with-search --profile with-music up -d

# Chat + voice only (Piper backend; use with-voice-kokoro for Kokoro)
docker compose -f docker-compose.gpu.yml --profile with-voice-piper up -d

# Video generation
docker compose -f docker-compose.gpu.yml --profile with-video up -d

# Long-term memory embedding sidecar (the PostgreSQL store is always on)
docker compose -f docker-compose.gpu.yml --profile with-slm up -d

# Network diagnostics (dig, whois, ping, mtr, nmap, iperf3); then grant the tools per user
docker compose -f docker-compose.gpu.yml --profile with-net-tools up -d

# Chat only (no images, no voice, no video)
docker compose -f docker-compose.gpu.yml up -d

# Stop all services
docker compose -f docker-compose.gpu.yml down --remove-orphans

# View logs
docker compose -f docker-compose.gpu.yml logs -f web
```

---
