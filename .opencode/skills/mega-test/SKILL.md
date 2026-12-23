---
name: mega-test
description: "Use when the whole FLAI installation must be verified end to end — both interface languages, every request path, and every file type it can generate, accept or process — before a release, after a routing/document/media change, or when the user asks for the mega test."
---

# Mega test

## What this is

A live acceptance sweep of one FLAI installation against a synthetic world: every
request path, both interface languages, every file type the project can produce and
every type it can accept and analyse.

It complements `pytest`; it does not replace it. The unit suites judge the code, this
sweep judges the assembled installation — routing, tools, the document pipeline, media
sidecars, localisation and the UI — the way a person meets it.

## Hard rules

- **Synthetic data only.** Every name, company, contract, address, number and file in
  the sweep is invented (see the fixture in `cases.md`). A real user's document, session,
  message or account is never opened, renamed, shared or deleted.
- **Every artifact is removed at the end.** Generated documents, uploaded files, the test
  API key, the test folders — all gone, with the lexical statistics rebuilt once.
- **One case, one verdict.** A case passes only when the route, the artifact (name,
  format, content), the answer language and the error text all match. "It answered
  something" is not a pass.
- **Evidence, not impressions.** Read `docker logs flai-web` for the kernel decision and
  the tool calls; read the database read-only for the created rows. A verdict without a
  log line or a file listing is a guess.
- **An answer is not evidence.** The model says "saved as `X.svg`" whether or not anything
  was written — measured 2026-11-28: four refused writes, a confident confirmation, and no
  file in the library. Every artifact claim is checked in the `documents` row and on disk,
  never in the sentence.
- **Read a malformed tool call in the log, not in the answer.** Measured 2026-12-09:
  `write_document` arrived as `name="index.html<parameter=format>txt<parameter=content>…"`
  with no closing tag and a leaked `<function=list_documents>` key, so the writer refused
  with "the body goes in `content`" while the page sat inside `name`. The argument repair
  splits on the opening tags now; a turn that still ends on that refusal for a call that
  carried the body is a finding.
- **Progress is part of the result.** A long request is judged on what the chat shows while
  it runs, not only on what it finally answers. A queued task announces `waiting_for_gpu`
  before it takes the card, and a media task its own stage. Read the live stage from Redis
  (`hget task_progress:<task_id> stage`), never from the final sentence — measured
  2026-11-29: a video left the chat silent for 68 s, and a song spent minutes on one
  "Preparing resources..." because no later stage existed.
- **Three runs when the model decides the outcome.** A case whose result depends on what
  the model composes (a drawing, the wording of a refusal, the answer language) is run
  three times before it is filed. One bad run is reported as `Repro: 1/3`, not as a broken
  feature; three of three is a defect of the installation.
- **Check the test before blaming the product.** A finding is void when the fixture itself
  produces what was observed: `example.org` and `example.com` really do serve the same
  IANA paragraph, so "the comparison is identical" was correct and the case was wrong.
- **Do not fix code mid-sweep.** Record the failure and continue; a half-fixed install
  makes every later case unreadable.
- **No heavy test runs.** The host kills the agent when memory passes 90 %; the sweep is
  HTTP requests and log reads, not `pytest`.

## Before the first request

1. `docker ps` — which sidecars are up (sd, ltx, wemm, music, stems, whisper, piper,
   isolator, svg-trace, crawler, netdiag, searxng, memory-embed, camera, docling,
   code-interpreter). A case whose service is down is `blocked`, not `failed`.
2. `/health` returns 200; `/v1/models` answers.
3. Note the switches that change routing: `KERNEL_ENABLED`, `NET_TOOLS_ENABLED`,
   `MCP_ENABLED`, `GRAPH_RAG_ENABLED`, `RLM_ENABLED`, the active video backend.
4. Record the user whose language and libraries will be used, and their current
   language — it must be restored at the end.
5. Confirm which model actually serves chat: `/v1/models` lists `universal`, and the
   running command in llama-swap's `/running` matches the tier. Since v13.9 the default
   is **Qwen4 GSQ-RCO IQ3_XXS** (3.25 bpw, 14.5 GiB transformer) wherever the host
   brings 32 GB of RAM: 24+ GB VRAM → 262 144 tokens with **every layer on the GPU**;
   16 GB VRAM → 131 072 tokens with `--n-cpu-moe 12` (measured 15 392 MiB, 102.5 t/s);
   the command carries `-ot per_layer_token_embd.weight=CPU`, `--spec-type draft-mtp`
   and the 10.7 GiB n-gram table (second GGUF shard) in RAM. Without 32 GB: 24+ GB →
   Qwen3.6 `UD-Q4_K_M` at 131 072; 16 GB → `UD-IQ3_XXS` at 131 072; 12 GB → `UD-Q2_K_XL`
   at 24 576 with ~10 % of the layers in RAM (`--offload-kqv`); 8 GB → the pair
   (Qwen3VL-4B + Qwen3.6 Q2); CPU → `UD-Q2_K_XL` with an 8 192 / 16 384 / 32 768 window
   by RAM (15 / 22 / 30 GB). `VRAM_FIT_PERCENT` must be 95, otherwise a 131 072 or
   262 144 window is judged an offload; a missing `-ot` on Qwen4 means the fitter
   offloaded transformer layers and every timing in the report is wrong. A model or
   window that does not match the seed is a finding, not a fixture
   detail.
6. Help routing inputs: `KERNEL_ENABLED`, and whether the bundled `flai-help` skill is
   enabled (a disabled skill still routes help to `flai_check`; see block N). A
   sidecar that is already down at this point is the input for N04; with every sidecar
   up, N04's failure branch is `N/A`.

## The fixture

`cases.md` defines the synthetic world once (company, employee, contract, access
register, domain, cities, image) and then the cases:

| Block | What it covers | Depth |
|-------|----------------|-------|
| A | chat, routing only | 0 actions |
| B | chat, one tool | 1 action |
| C | chat, two tools | 2 actions |
| D | chat, three tools (the chat limit) | 3 actions |
| E | generated files — every format, edit, restore, append | ≤ 2 |
| F | file intake — every accepted type, analysis and processing | 1–2 |
| G | background tasks | ≤ 5 steps |
| H | API surface | — |
| I | negative and boundary cases | — |
| J | router parity and languages | — |
| K | media handover and visible progress | — |
| L | notifications, audio quality and measurement | — |
| M | long-term memory — PostgreSQL store, typed facts, adaptive recall, optional embedding sidecar | — |
| N | smart help and diagnostics — help route, no actions, self-check, failure `🩺` block | 0 actions |
| O | UI, PWA, observability and release surfaces (v14.2) | — |
| P | Voice dialog, Docling, code interpreter, image follow-ups, citation links (v14.3) | 0–2 |

Keep the counts: a chat request may spend at most **3** tool actions, a task at most
**5** plan steps. A case that needs a sixth step is split into two tasks — that is the
limit being tested, not a suggestion.

## Phases

### 0. Inventory

List the enabled capabilities and the reachable sidecars. Anything a case needs but the
installation does not have is marked `blocked` up front.

### 0.5 Resource baseline

Pooling, batching and idle-unload changes have no functional case of their own, so record
this cheap baseline before the first case and again after cleanup:

- `docker stats --no-stream` for `flai-web`, `flai-postgres`, `flai-redis` plus
  `SELECT state, count(*) FROM pg_stat_activity WHERE datname='flai' GROUP BY state`:
  idle PostgreSQL connections stay bounded (the pool holds at most 16) and do not grow
  with the number of requests; `/health` still answers 200.
- Document indexing (the F cases as a group) ends `indexed` and the facts are retrievable
  through RAG; a re-upload of the same synthetic file also ends `indexed` with the same
  answers.
- Runtime and pin baseline: `docker exec flai-web python --version` reports 3.13.x and its `pip freeze` matches `requirements.lock`; `flai-llamaswap` reports `v284` and its `/app/llama-server --version` reports build `b13499` (or the repository pin); `docker inspect --format '{{.Config.Image}}'` for `flai-postgres`, `flai-redis`, `flai-searxng` and `flai-whisper` reports `postgres:19.0-alpine`, `redis:8.12.2-alpine`, `searxng/searxng:2026.12.19-d32e8c0b9@…` and `onerahmet/openai-whisper-asr-webservice:v2.0.1`; `flai-sd` `sd-cli --version` reports commit `da36a8e`; the served static assets carry DOMPurify `3.5.1`, marked `v18.4.2`, 3d-force-graph `1.81.2` and force-graph `1.52.1`. `flai-kokoro` and `flai-wemm` are optional profiles, so absence from a standard stack is `N/A`, not `blocked`.
- If the `flai-kokoro` profile is running: one RU phrase synthesizes from the baked `/app/hf-cache` cache (no runtime download of RUAccent into `/tmp`), one English phrase succeeds too; after
  `KOKORO_WORKER_IDLE_TIMEOUT` (set it short for the sweep, or skip and mark not run)
  `/health` reports `worker_alive: false` and the next phrase returns audio after the
  cold reload; with Piper active this block is `N/A`.
- `/metrics` exposes `flai_open_fds`; record it with the baseline and after cleanup —
  a value that climbs between requests is a finding. `/metrics` also carries
  `flai_web_info{version="..."}`.
- v14.2 surfaces baseline: `/manifest.webmanifest` answers 200 as
  `application/manifest+json` with `display: standalone` and 192/512 icons; `/sw.js`
  answers 200 with `Service-Worker-Allowed: /`; PostgreSQL has `session_groups`,
  `chat_sessions.group_id`/`pinned`, `chat_sessions.active_leaf_id`, `messages.parent_id`
  and `push_subscriptions` (legacy `session_folders`/`folder_id` are already migrated);
  both files under `monitoring/` exist and every `flai_*` series
  they name is declared/served by `/metrics` (including `flai_stage_duration_seconds` and
  `flai_gpu_lock_wait_seconds` after a completed chat turn).
- Gzip and logging: `curl -s -D - -o /dev/null -H 'Accept-Encoding: gzip'
  http://127.0.0.1:5000/static/js/events.js` answers `Content-Encoding: gzip` and
  `Vary: Accept-Encoding`, while the same request without the header is plain;
  `docker logs flai-web` shows each application record once (no duplicate
  `INFO in ...` + root-format pair for the same line).
- Idle sidecars: `flai-svg-trace`, `flai-whisper` and `flai-crawler` stop after
  `SVG_TRACE_IDLE_TIMEOUT_S` / `WHISPER_IDLE_TIMEOUT_S` / `CRAWLER_IDLE_TIMEOUT_S`
  (shorten them for the sweep if needed) with a `sidecar-idle: stopped` line; a stopped
  sidecar is not `blocked`: its first real use wakes it (`sidecar-idle: starting`), so
  the case succeeds after the cold start. A sidecar that does not wake is a finding.
- Deployment-script readiness: `bash -n deploy.sh deploy-ru.sh`, `./deploy.sh --help` and
  `./deploy-ru.sh --help` list every documented `--with-*`, `--down`, `--rollback`,
  `--strict-stack` and `--without-slm` flag; `docker compose -f <file> config` exits 0
  for the GPU, CPU, AMD and Intel entry files; `tests/test_deploy_scripts.py` passes
  (fresh install `.env` + tokens, additive update keeps existing optional keys and
  profiles). On a live update without flags, `.env` and previous optional profiles
  survive and only explicitly requested flags change the stack.
- Long-term memory baseline: `/health` reports `services.slm: ok` (the PostgreSQL store
  is always enabled) and, when `--with-slm` was deployed, `services.memory_embed: ok`;
  `flai-memory-embed` is `Up (healthy)`, no `flai-slm` container exists. Read-only
  checks: `flask memory-report --user <login> --limit 5` and
  `SELECT count(*) FROM memory_entries` / `memory_facts` in production PostgreSQL. The
  old SQLite `atomic_facts` volume is legacy only, not the live store.
- Legacy attachment hygiene: `flask backfill-attachment-paths --dry-run` reports only
  reversible work — `WOULD CLEAR` when the file exists, `WOULD RESTORE` when the path is
  missing — and after cleanup `SELECT COUNT(*) FROM messages WHERE file_data IS NOT NULL`
  is 0. Never clear a blob whose file is missing: the column is the last copy.
- Prebuilt deployment images: `deploy.sh` pulls the release images from
  `ghcr.io/barval/flai-*` (Docker Hub mirror `docker.io/barval/flai-*` as fallback) and
  builds locally only with `--build` or when both registries are unreachable. Check the
  running images with `docker inspect --format '{{.Config.Image}}' flai-web` (and a
  sidecar such as `flai-piper`) — they must carry the release tag; report which path
  (GHCR, mirror or local build) the installation actually used.

### 1. Language matrix (first, always)

For **each** language (`ru`, `en`), run the same eight probes: a greeting, a time
question, a calculation, a search, a document question, a generated file, an uploaded
file and one refused request. Check:

- the answer is in that language (not the other one, not mixed);
- ordinary answers contain no CJK/Kana/Hangul runs glued directly to Cyrillic or Latin
  letters outside code; requested or quoted foreign-script text stays intact (J08);
- UI labels and status stages are localised;
- an error message is localised and starts with the warning sign;
- a Cyrillic PDF renders text, not boxes;
- a generated file keeps its name in that language.

Restore the original language when the matrix is done.

### 2. Chat depth 0–3

Blocks A–D of `cases.md`. For each case record: kernel intent (or marker when the
kernel is off), tools called, answer language, artifact, duration.

### 3. Generated files

Block E. Every format the writer supports — `md`, `csv`, `json`, `txt`, `svg`, `docx`,
`xlsx`, `pdf` — plus a `.doc` request (must become `.docx`), `edit_document`,
`restore_document_version`, `append`, and a refusal of an unsupported format. The library
tools are part of the block: `list_documents` must return the exact display names (newest
first, filter and cap), `read_document` must return the stored body before an edit, and a
short name ("the report") must resolve by the base of the file. Open each file with a real
reader: a file nobody can open is a failed case even if the tool said "written".

Two paths sit beside the writer. A drawing the model prints in the answer is rendered
inline and must **not** create a library row (E19) — the library grows only from
`write_document`. An **uploaded** file is readable: `read_document` returns its text
(indexed chunks, or extracted on demand) while every write path still refuses it (F55).

A generated page also has to survive the next turn. Ask a new one-line question in the same
session right after a large `html` answer (the snow-globe case, 2026-12-07): the answer must
arrive, the previous page must still be intact in the chat, and the log must show the folded
history note rather than a 24 046-token prompt refused at 23 347. "Request too long" here is a
context-allocation defect, not a request to shorten the question.

### 4. File intake

Block F. Upload one file of every accepted type (documents and images), ask a question
whose answer is inside it, and check: the upload is accepted, the preview opens, the
index reaches `indexed`, the answer quotes the synthetic fact, and the card shows the
right badge. Include a scanned PDF (OCR), a legacy `.doc`, a password-protected file
(refused) and an oversized file (refused before writing).

**An attached audio file is not a voice note** (F38–F53). A microphone recording is
always transcribed; a file is a soundtrack only when the text (or the attachments, when
there is no text) asks for video or music. Judge three mux routes on the artifact, not
the sentence: `ffprobe` must show `h264` + `aac`, the length must follow the rule (still =
audio capped by `MEDIA_STILL_MAX_SECONDS`, clip = the clip's own length, generated clip =
the clip), and the chat name must be readable (`clip-audio-<date>.mp4`, `music-<date>.mp3`),
never a UUID — including in the browser's "Save link as…" dialog.

**An uploaded clip is stored at a usable size, not at the size the phone recorded.**
Wider than `VIDEO_UPLOAD_MAX_WIDTH` (768 px) or heavier than
`VIDEO_UPLOAD_TARGET_MB` (25 MB) and the stored copy must be a 768 px mp4 (CRF 30,
mono 16 kHz audio); longer than `VIDEO_UPLOAD_MAX_SECONDS` (1800 s) and it must be
cut there, with the system line «Видео уменьшено до W×H…» **after** the user's
message and before the answer (a notice above the message is a finding — measured
2026-12-14: it was written first). A lone small narrow clip must be stored
untouched (no second lossy pass). The 768 px width matches the hybrid still cap;
1080/1920 px stored copies would give the model the same stills (F56/F63).

**Uploaded images and audio have explicit ceilings.** A single photo larger than
`MAX_IMAGE_SIZE` (2048 px on the longest side) is resized proportionally to 2048 px
with the localized reduction notice; a multi-image message resizes every image to
`MAX_IMAGE_SIZE_MULTI` (1024 px). Audio longer than `MAX_AUDIO_DURATION_SECONDS`
(1800 s / 30 min; `0` disables) is refused **before** Whisper is woken, with a
localized `⚠️` sentence naming the duration and the limit; a 15 MB low-bitrate MP3
is not automatically short enough. A clip used as a soundtrack is not transcribed
and is governed by the video/mux limits, not this transcription ceiling.

A clip over 24 MB goes up in 8 MB pieces
(`/api/uploads/init`, `.chunk?index=N`, then a JSON message with `upload_id`): the
bubble with the player must appear before the pieces finish, the percentage ticks on
the send button, and after `send_message` the `<upload folder>/.chunks` directory
must be gone and the quota charged for the re-encoded size (F56–F62). The type of
the first render is the client's: a `.mp4` must draw `<video>`, never `<audio>`
(the audio-container list is webm/ogg/oga/m4a only).

What a part **is** comes from its streams, not its MIME type: a browser may send an
`.mp4` as `audio/mp4`. A **video-first file** (`.mp4`, `.mov`, `.mkv`, …) that arrives
alone is a clip: the stills path (or WeMM) must transcribe the sound **and** describe the
frames (F35). Only a browser recording (`webm`/`ogg`, or a container with no video
stream) is a voice note. Measured 2026-12-14: a 19 MB `.mp4` cartoon came as
`audio/mp4`, was demoted to a voice note and only transcribed — a transcribe-only turn
for a video-first file is a finding. A clip that arrives with an audio file is the visual
half of a mux (F39, F48) — check that the song was not transcribed (`🎤 Распознано`
absent) and that no LTX generation ran. A
typed request that is not about video must answer the question, transcribe the file and
build nothing (F41, F49). Check `docker logs flai-web` for `media_mux` on the fast
lane — a mux that loaded a model or waited for `_gpu_lock` is a finding — and for
`Missing variable in template create_video_music.template`, which silences the
soundtrack of a generated clip (F51).

### 5. Tasks

Block G. A task is judged on its plan too: the number of steps, the order (a document
step saves a composed text, never a raw search dump), the file name and format, the
final answer, and the budget. Exercise stop, retry, delete and one clarifying question.

### 6. Router parity

Repeat five representative chat cases with the kernel on and off. The route must not
change; a difference is a finding, not noise.

### 6.5 Long-term memory (block M)

The PostgreSQL store is part of `flai-web`; the sidecar is only the optional embedding
model. Read every verdict from PostgreSQL, CLI output or `/health`, never from the
model's sentence.

- **Remember/profile:** explicit remember creates a `memory_entries` row for the
  user and a fresh session recalls it; `flask memory-report --user <login>` shows the
  row and an injected query; the old `flai-slm` container is absent.
- **Typed facts:** on a GPU host (or with `SLM_AUTO_EXTRACT=on` for the case) a personal
  statement produces `memory_facts` rows with open/closed `valid_until` intervals as
  described in M02; extraction is still lowest priority and never blocks chat.
- **Adaptive recall and sidecar:** `SLM_ADAPTIVE_*` values are visible in
  `/admin/api/settings`; a paraphrase query retrieves the remembered note and an
  unrelated probe injects no non-profile note; with `--with-slm`, `/health`
  `memory_embed` is `ok`. M04 proves that stopping the sidecar degrades recall to
  lexical instead of breaking memory or making `web` unhealthy.
- **Migration/cleanup:** `memory-migrate-slm --dry-run` reports without writing;
  startup creates no automatic history import. Remove the synthetic memory rows during
  Phase 9 or delete the synthetic account (account deletion erases both tables).
- **Private context on identity turns:** with a stored profile fact, a fresh "who are
  you?" turn describes the assistant only — the kernel marks it as needing no memory
  and the personal-fact block is not injected — while an explicit "what do you know
  about me?" question still recalls the stored facts (M06).

### 7. API

Block H. The OpenAI-compatible surface: chat (sync and streaming), async chat with
polling, embeddings, speech, transcription, isolation, images, video, files, documents,
sessions, tasks, and the documented refusals.

### 7.5 Media handover and progress

A media task changes the card state for every request after it, and the person watches the
chat while it runs. Each media case gets three more verdicts, all from evidence:

- **Time to first status.** Start the media request, then read the chat: an indicator must
  appear within seconds, not when the GPU is finally free. Read the stage from Redis
  (`hget task_progress:<task_id> stage`): `waiting_for_gpu` while another task holds the
  card, then the task's own stage. A request silent until it acquires `_gpu_lock` is a
  finding (measured 2026-11-29: 68 s of nothing behind a video task).
- **The next request after the artifact.** Ask an ordinary question immediately after the
  video or song lands, and time it. Two minutes with
  `ensure_vram_for ... TIMEOUT after 120s` in `docker logs flai-web` means the sidecar kept
  its CUDA context; a `Force-restarting LTX-Video` line in the same window means the
  normal release path failed and a container restart covered for it. Both are findings even
  when the artifact itself is correct.
- **A song announces its render.** `generating_music` must appear; a single
  "Preparing resources..." followed by minutes of silence is the same defect in another
  task.
- **The sidecar is not evicted under the render.** Read `docker logs flai-music` for the
  window between the request and the artifact: a `POST /v1/unload` there, or a
  `Model not fully initialized` answer, means the card manager and the background preload
  fought over the sidecar (measured 2026-12-03, K05). A song that needs a second try
  because the sidecar had been unloaded is a finding even when the artifact arrives.

A media artifact that arrives is not a pass for the requests behind it.

### 8. Negatives
Block I. Every limit: too many images, too large a file, a private address for the
network tools, a forbidden camera room, a missing corpus for deep analysis, an SVG with
a script, a malformed tool call, two uploads with one name, a cancelled task.

### 8.5 Smart help and diagnostics (block N)

Help questions about FLAI itself are routed to the chat loop with the tool selection
narrowed to `flai_check` (plus the always-kept narrowing-exempt tools: skill loader,
document tools, voice isolation, image-to-SVG and scheduler; no action is performed)
and the bundled `flai-help` skill body loaded
ahead of the question when that skill is enabled. If `flai-help` is disabled by the
administrator, the help route still keeps `flai_check` and runs without the skill
body. For the help turns N01–N03 and N05 (not N04's failure diagnosis) read
`docker logs flai-web` for `Request kernel: intent=help` (or the marker fallback when
the kernel is off), `Request kernel: skills=['flai-help'] -> chat loop`,
`skill 'flai-help' loaded for this request` and `Tool call: flai_check(…)`; when
`flai-help` is disabled, expect `flai_check` to be offered and called without the
skill-loaded lines. The topic id is chosen by the model from the list offered by
`flai_check`; record the id it passed and judge the answer against the returned check.
The answer is judged on its content: verdict first, short numbered steps that name only
real controls of this installation, the profile language, and no hostnames, ports,
secrets, container names or admin-panel paths. `flai_check(topic="all")` for a
self-diagnostic request returns problems and warnings with advice first and a
"Works: …" summary after, or states that nothing failed.

**A help turn performs nothing.** No `documents` row or file, no media artifact, no
`tasks`/`task_steps` row, no `scheduler_items` row, no action tool call other than
`flai_check` and no extra queued action task may appear for a help request — including
one phrased with an action verb (N02). A help turn that creates anything is a finding
even when its explanation is good. N06 checks the `chat_interface` answer for message
buttons, latest-answer-only regeneration, variant switching that keeps later messages
visible, session groups and the `➕` new-group button. N07–N12 check that every new
v14.3 surface is consultable: targeted edits (`file_writing`), the voice dialog
(`voice_dialog`), session filters/search highlighting (`chat_interface`), citation and
source links (`document_search`), the code interpreter (`code_interpreter`) and Docling
(`docling`). Do not pass a feature that has no `flai_check` topic: record it as a
documentation/help coverage finding, not as a model limitation.

**N04 needs a sidecar that is down at the time of the sweep.** With one down, a
web-chat request whose failure is wired to a topic (for example a song/`music`, video,
images, transcription/`voice`, voice isolation or stem separation/`voice`, or an
explicit crawl task/`page_reading`) ends in the usual localized `⚠️` error followed in
the same message by the `🩺` cause and next-step block. The diagnosis is deterministic
from the error handler: there is no help routing, skill load or `flai_check` call
behind it, and N04 is judged on the saved message and the error log, not on a kernel
decision. The TTS button route, the `read_page` tool (not offered while the crawler is
down), the svg-trace, netdiag and optional memory-embed sidecars do not add the `🩺`
block by design; a page-reading diagnosis needs the explicit crawl task. A healthy
state, a user-input validation error, a cancelled request, an API request (`/v1`, sync
or async) and a background-task session never get the block and their error text is
unchanged. If no sidecar is down, mark the N04 failure branch `N/A` rather than failed;
mark the healthy control `N/A` too when no healthy-path failure can be reproduced.

**Cleanup for block N:** no artifacts are expected, so confirm the count of generated
documents, tasks and media files did not change during the block. If N02 produced an
artifact, record the finding and delete the file through the normal delete path.

### 8.6 UI, PWA, observability and release surfaces (block O)

Block O covers the v14.2 user surfaces that do not ride the chat pipeline: RAG citation
links, the Sessions panel search/groups/pinning (`➕` new-group button), answer
regeneration (last answer only), variant switching that keeps the follow-up tail
visible, targeted document edits, the installable PWA with local and optional
background Web Push notifications, the admin update check, the metrics/dashboard pack and
deploy rollback preconditions.
Read evidence from the DOM/network log, the API response or the generated files — not
from a visual impression. Notifications and Web Push require permission and a secure context
(HTTPS or localhost); mark the permission branch `blocked` when the browser refuses it
and record the popup fallback instead. Never run a destructive `--rollback` against the
user's live installation: O08 only verifies the help text, the recorded state file and
the backup-first safety path unless a disposable host is explicitly provided. For O12 clean up
the synthetic push subscription/unsubscription and the generated branch/edited documents too.

### 8.7 Voice dialog, Docling, code interpreter and v14.3 UI surfaces (block P)

Block P covers the v14.3 additions. Read the evidence from the DOM, Redis, the database,
the sidecar logs and the generated files; the answer alone is never evidence.

- **Voice dialog UI (P01):** on desktop the input row shows `🎤` and `🗣️`; on mobile one
  `🎤` opens the choice sheet. Opening 🗣️ starts listen-on-pause immediately with no Talk
  button, VAD toggle, collapse or info details; the single primary control is red
  **Stop recording** while listening and dark-yellow **Stop / Interrupt** while busy. The
  currently spoken sentence is highlighted via `::highlight(voice-reading)` (and in regular
  per-message TTS via `::highlight(tts-reading)`).
- **Voice dialog layers (P02–P05):** turns post to `POST /api/voice/dialog/turn` and run as
  a `voice_dialog` task on the shared queue. Layer 1 saves the combined triage reply without
  a second LLM call; time and scheduler reminders execute locally (the reminder row appears
  in `scheduler_items`, without a second queue task); FLAI help is answered in plain
  language from `app/voice_help.py`; search/RAG/reasoning/media publish a localized prelude
  from `prompts/{ru,en}/voice_preludes_by_style.json` and hand the transcript to the normal
  chat pipeline. Video and background tasks use the `long_handoff` pool and close the panel
  while the chat continues.
- **Docling (P06):** with `with-docling` running, a complex PDF/DOCX upload produces
  structured Markdown from the sidecar (headings/tables/formulas) and the document is
  indexed; stopping the sidecar falls back to the built-in extractor without a failed upload.
  `GET /health` reports the sidecar, and its token exists in `.env` only as a secret.
- **Code interpreter (P07):** with `with-code-interpreter` running, `run_python` is offered
  only while `/health` answers; a data request over `access.csv` returns computed numbers and
  saves charts/tables as generated documents; `code:audit` records the run and the daily
  quota is charged. With the sidecar stopped the tool disappears from the catalogue.
- **Image follow-ups (P08):** after `plan.png` is in the session, a follow-up question about
  it routes to ordinary chat with `view_image` (never history/RAG/camera/generation), calls
  the tool without re-uploading, and answers about the image.
- **Citation links, new tabs and saved export (P09):** a RAG answer opens the preview on the
  **Extracted text** tab with chunk N highlighted; a bare `[/api/documents/<id>?chunk=N]`
  renders as a numbered **Source N** / **Источник N** link (same URL keeps the same number);
  external links in answers carry `target="_blank"` and `rel="noopener noreferrer"`; a saved
  HTML chat turns internal `/api/...` links into plain text while external ones stay links.
- **Session search highlight (P10):** opening a session found by search highlights every
  occurrence in the chat, scrolls to the first match and shows the compact match bar.
- **Translations/UI (P11):** new tool labels and stages (`tool_view_image`,
  `viewing_image`, voice dialog states, source labels) are localized in both RU and EN and
  the RU profile shows no raw tool identifiers.

Cleanup for block P: delete generated documents through the delete path, remove the
synthetic reminder and test sessions/groups, and verify no uploads or `data/documents/<login>`
files created by the sweep remain. Restore the account language.

### 9. Cleanup and report

Delete every generated document through the application's own delete path, remove the
uploaded files **by the exact paths this sweep created**, rebuild the lexical statistics
once, revoke the test API key, restore the language. Delete the synthetic session groups
and unpin any synthetic sessions created by block O; delete synthetic sessions through the
normal session delete route. Then produce the report.

**Before deleting anything: back up.** `docker exec flai-postgres pg_dump -U flai -d flai >
backups/pre-work_<ts>.sql` and `tar czf backups/uploads_<ts>.tar.gz -C data uploads`. Never run
`find … | rm -rf` over `data/uploads` or any user-data root: the pattern matches the root
itself (incident 2026-12-13, the whole uploads directory was lost). Enumerate the paths from
the sweep's own results and delete those only, after printing and checking each one.

The document delete path is not complete: on 2026-12-10 a deletion left its
`<stem>.recognized_text` companion on disk (a session deletion was checked and did remove
the picture a chat turn had attached). Check with `find data/documents/<login>
data/uploads -newermt "<sweep start>" -type f` and remove what is left by hand; report
the leftovers as a finding when they appear.

## From a failure to the cause

A failed case has four layers between the prompt and the file. Read them in order — the
first layer that disagrees with the expectation is the finding, and everything below it is
a consequence:

1. **The decision.** The kernel line in the log: `intent=… skills=[…] tools=[…]` (or the
   marker in the answer when the kernel is off). A wrong route explains every later
   symptom; do not diagnose further.
2. **The calls.** `Tool call: <name>(…)` and `Tool result: …` lines: whether the tool ran,
   with which arguments, and what it answered.
3. **The plan.** For a task: `step_plan` in the `tasks` row (the executable plan) and the
   `task_steps` rows (`status`, `last_error`, `attempts_log`). The executable arguments are
   the **plan's** `extra`, merged into the row at run time; `task_steps.extra` holds runtime
   bookkeeping (usage, attempts log), so judge a step's tool and arguments in `step_plan`.
   A step that says one thing and a plan that says another is a pipeline defect, not a model
   one; a `chat_tool` step without `extra.tool` is rejected before execution since v13.7.
4. **The storage.** The `documents` row, the file on disk, the `messages` row, the
   `task_steps.result`. This is what the person actually receives.

Two shortcuts that cost a sweep:

- Reading only the answer, when the answer is written by the model and can describe work
  that never happened.
- Fixing the first failure and re-running later cases against a half-restarted install.

## After a fix

A fixed finding is re-run as the same case, in the same language, and the verdict quotes
the line that changed:

```
P21 — was: question instead of diagnosis, 2/2 runs
      now: net_ping + net_http called, report written, 2/2 runs
      evidence: "Tool call: write_document({'name': 'report.txt'…", documents row <id>
```

If the first run after a fix passes, that is `1/1`; say so. "Fixed" is earned by the case
that failed, not by a neighbouring one that never did.

## Report — the deliverable

Two lists, in this order, plus the reason for anything that was not run:

### 1. Passed checks

| Case | Lang | Depth | Route | Artifact | Evidence |
|------|------|-------|-------|----------|----------|

`Evidence` is the log line, the file listing or the response id. Close the table with a
one-line summary per block (`A`–`O`): "A — 6/6 routes correct in both languages", "E —
9/9 formats open in a real reader", and so on. A block with a failure is summarised as
the count that actually passed — never rounded up.

### 2. Problems to fix

One numbered entry per finding, most severe first:

```
P1 [blocker] [ru, en] E09 — a requested .doc arrives as markdown
   Expected: "weather.docx", a Word document that opens.
   Actual:   "weather.md"; the answer claims a Word file was written.
   Repro:    2/3 runs
   Class:    pipeline | model | test design (see "From a failure to the cause")
   Evidence: document row <id>; log "document written ... .md (14 335 bytes)".
   Cause:    <file:function> if known, otherwise "unknown".
   Next:     fix / investigate / accept (say which and why).
```

A finding whose `Class` is `model` is still a finding — the person meets the same answer —
but its `Next` names the guard or the prompt that should cover it, not a code path that was
never supposed to work. A finding whose `Class` is `test design` is deleted, with one line
saying what the fixture got wrong.

Severity: `blocker` — the user cannot get the asked result; `major` — the result is
wrong but usable; `minor` — wording, layout, a cosmetic mismatch; `blocked` — not run
because a service was down. Every problem names the case, the language(s), the expected
and the actual, and at least one concrete evidence item. "It felt slow" without a
duration is not a finding.

### 3. Not run

Each case that was skipped, with the reason (service down, missing permission, needs a
human decision). Never leave a case silently absent.

The report must be actionable by a person who did not run the sweep: no real user data,
no secrets, no paths outside the project, and no softened wording — an accepted defect
is listed as a problem with `Next: accept`, not omitted.

## Common mistakes

- Running the sweep in one language and declaring both covered.
- Reading the tool's own "saved" message instead of opening the file.
- Reading the model's answer instead of the `documents` row — the answer can confirm a save
  that never happened.
- Filing an answer that announces the action ("Now I'll ping the first one") as a result:
  the action did not run, and the turn is a finding even without an error line.
- Looking for a step's tool in `task_steps.extra`: the arguments live in `tasks.step_plan`
  and are merged into the row only at run time.
- Filing a model hesitation ("I will try to simplify…") without the `last_error` of the
  call behind it, so the finding cannot be traced to a layer.
- Concluding "fixed" from a different case, or "not reproduced" from a single run of a
  case whose outcome the model decides.
- Leaving the test documents, folders and API key behind.
- Judging a media case by its artifact and not by the request that follows it: a video can
  be perfect while the next chat waits two minutes for VRAM the sidecar never returned.
- Reading the final sentence of a long task instead of the stage timeline
  (`task_progress:<task_id>` in Redis).
- Treating a `Force-restarting ...` log line as normal cleanup: it means the release path
  that should have freed the memory did not work.
- Opening the saved HTML file instead of the ▶ preview URL. The preview runs through
  `_ensure_three_importmap`, and it once rewrote a CDN URL in a classic loader's string
  array to the bare specifier `three`, so the page requested `/api/html-preview/three`
  (404 JSON) and reported the CDN unreachable while the saved file worked (measured
  2026-12-06). Open the preview and read its network log — the saved bytes are not the
  served page.
- Filing a cut answer as a network or model failure. Two replies cut mid-code reported
  `17 050 + 11 192` and `23 140 + 5 205` tokens against a `24 576` window (measured
  2026-12-06): read the `messages` token columns and the prompt size before blaming the
  model. A turn whose two counters exceed the window is a context-allocation defect.
- Calling a silent tool round a hang. Tool-call arguments are not streamed: the model
  composes the whole call and the server delivers it at the end, so a document round can
  be quiet for a minute or two. The indicator must keep counting elapsed time on its own
  interval (`events.js:_updateStreamIndicators`); a frozen "Generating… (0.2 tok/s)" is a
  UI defect, and a card that returns `finish_reason: length` on a call means the page was
  cut — read the log for the one hidden repair round, not for a dead model (measured
  2026-12-12: seven minutes, a 24 KB page, three truncated rounds).
- Assuming a code answer reached the person unchecked. `app/code_check.py` compiles
  Python, parses full HTML pages for unbalanced tags, runs `bash -n`, parses JavaScript
  with tree-sitter and compares three.js addon paths with a published version range; a
  broken answer gets ONE hidden repair round and the client repaints the saved answer.
  A page that still ships `ORBIT_CONTROLS.JS` or a draft `three@0.163.2` is a finding.
- Reading "Request too long" as a problem with the typed question. The guard measures the
  assembled prompt; a 43 604-character HTML answer in the session made a 114-character
  question fail before any model call (measured 2026-12-07). Read `Context loaded` and
  `Prompt too large`, and confirm the history copy was folded to a size note.
- Treating a stored page as runnable for everyone. Only the page the caller generated
  themselves runs under the chat preview CSP; an upload or a page shared by another
  account is served `sandbox` with `default-src 'none'` (E27). Reading the owner's tab
  and calling the CSP correct for a shared file is the mistake.
- Treating a disabled sidecar as a failed feature.
- Fixing the first failure and continuing on a half-restarted container.
- Using a real document "just to check retrieval" — the fixture exists for that.
