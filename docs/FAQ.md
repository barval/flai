# Frequently Asked Questions

Short answers to the questions that come up most often. For depth, follow the links.

## General

### What is FLAI?

A self-hosted, fully local multimodal AI assistant. It runs chat, reasoning, web search, document search, image generation and editing, video generation, voice transcription and speech synthesis, long-term memory, and camera access — on your own hardware, with no cloud service in the path. See [../README.md](../README.md).

### Does anything leave my machine?

No. All inference runs on your GPU or CPU, and all data stays in your PostgreSQL database and uploads directory. The only outbound traffic is to services *you* configure: the web search engine, and the web pages being fetched when you ask FLAI to search or crawl. Every user-facing URL passes an SSRF guard that rejects private and link-local addresses.

### What license is it?

MIT. See [../LICENSE](../LICENSE).

### Is there a hosted version?

No. FLAI is self-hosted only — that is the point of the project.

---

## Hardware

### Do I need an NVIDIA GPU?

No, but it is strongly recommended. FLAI has two deployment modes with the same feature set:

- **GPU mode (NVIDIA, CUDA 12.2+)** — full speed. Recommended.
- **CPU-only** — everything works, 4–6× slower for media generation. Image and video generation automatically downscale to stay within a wall-clock budget.

On an NVIDIA GPU, 8 GB is the minimum. The 16 GB default is Qwen4 GSQ-RCO IQ3_XXS, which keeps its 14.5 GiB transformer on the card at 128K with twelve expert layers in RAM — and that needs **32 GB of system RAM** for its 10.7 GiB n-gram table; a GPU host with 24 GB of RAM falls back to Qwen3.6 IQ3_XXS. The 24+ GB default is the same Qwen4 at 256K with every layer on the GPU (32 GB of RAM), and the 12 GB tier keeps Qwen3.6 Q2_K_XL at 24 576. See [System Requirements](../README.md#-system-requirements) and [BENCHMARKS.md](BENCHMARKS.md).

### What can I do with 8 GB of VRAM?

Chat, tool calling, reasoning, web search, document search and image generation all fit. Video generation is tight on 8 GB, and large reasoning models will have their context window auto-fitted down. The hardware tier table in the README lists what fits at each size.

### Can I run it on AMD or Intel?

Experimentally, yes. `docker-compose.gpu-amd.yml` and `docker-compose.gpu-intel.yml` (`./deploy.sh --gpu-nvidia` is the default; `--gpu-amd` / `--gpu-intel`) run llama.cpp on Vulkan. Neither has ever been run on real AMD or Intel hardware — this project has NVIDIA and CPU only — and image generation, video and speech recognition stay on CPU there. For a guaranteed result use NVIDIA or CPU-only mode. See [ROADMAP.md](ROADMAP.md).

### Why did my context window change after I restarted?

Context windows are auto-fitted at deployment from the GGUF metadata on disk plus measured RAM/VRAM. They are deliberately not hand-configured, so swapping a model or adding VRAM changes them. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).

---

## Setup

### Do I need an API key to use FLAI?

No. FLAI is fully functional with zero external accounts. A Tavily key is an optional quality upgrade for web search — without one, search runs on the local SearXNG engine. See [SEARCH.md](SEARCH.md).

### Where do model files go?

In the `models/` directory (mounted from `./models` in `docker-compose.gpu.yml`). The seed configuration ships without model files. Download commands, sizes and licenses are in [MODELS.md](MODELS.md); `deploy.sh` can fetch them for you.

### Can I add models without restarting?

Yes. The admin panel has a **Model Hub** that searches Hugging Face for GGUF models, shows a VRAM/RAM fit estimate before you download, downloads with progress and resume, and deletes what you no longer need. See [MODELS.md](MODELS.md).

### Which compose profiles do I need?

`--profile with-image-gen` for images, `--profile with-video` for video, `--profile with-rag` for document search, `--profile with-voice-piper` or `--profile with-voice-kokoro` for voice, `--profile with-slm` for the optional long-term-memory embedding sidecar (the PostgreSQL memory store itself is always enabled), `--profile with-search` for web search, `--profile with-crawler` for site crawling, `--profile with-music` for songs, `--profile with-stems` for stem separation, `--profile with-svg-trace` for image-to-SVG tracing, `--profile with-docling` for structured PDF/DOCX extraction and `--profile with-code-interpreter` for the `run_python` sandbox. Each is optional; the base stack is chat, and every voice profile also starts the `flai-voice-isolator` sidecar behind the "isolate a voice" action. See [CONFIGURATION.md](CONFIGURATION.md).

### How do I become admin?

The first account created by `init_db()` is the administrator (`admin`, with `service_class=0`). Set its password:

```bash
docker exec flai-web flask admin-password <password>
```

---

## Using it

### How does FLAI decide what to do with my message?

An LLM router classifies every message into one of eleven categories — document search, web search, history search, offline reasoning, reasoning with fresh web data, deep site study, camera snapshot, remember-a-fact, image generation, video generation, or ordinary chat with tools. There are no keyword rules. The full table is in the README.

### Why didn't it search the web when I asked about a current topic?

Some questions are deliberately kept offline — code, writing, derivations. Analysis of current events routes to web search instead. If the router classified your message as ordinary chat, rephrase: naming that you want the *latest* information, or asking it to look something up, usually flips the decision.

### I pasted a link and asked what the project is. Why no search?

A single link with a question about that page is ordinary chat by design — the `read_page` tool opens the page directly instead of running a full search or crawl. Deep site study (`[-CRAWL-]`) is for explicit whole-site requests. See [SEARCH.md](SEARCH.md).

### What is Deep Analysis?

A reasoning mode for serious work across multiple documents: comparing contracts, extracting every exception from a policy, building a report over a set of texts. The model works through the material in a loop rather than answering from a single retrieval pass. See [DEEP_ANALYSIS.md](DEEP_ANALYSIS.md).

### How many files can I attach to one chat message?

Up to **4 images** plus one document, or up to **4 audio items** — one voice recording and several audio files (1 voice + 3 files, or 4 files; voice + one image is also allowed). Images attach as thumbnails (no taller than the Send button), documents/audio/voice as emoji chips. A chat-attached document is saved to your Documents and indexed through the normal RAG pipeline, so the model answers questions about it; scanned PDFs are OCR-recognized with a 30-minute budget per document (`OCR_TIME_BUDGET_S`). Every audio item is transcribed in order and the transcripts, together with your typed text, form the question — an audio message is always answered. Limits: image 15 MB (resized to 2048 px on the longest side; 1024 px when several images are attached), audio 15 MB and up to 30 minutes for transcription (`MAX_AUDIO_DURATION_SECONDS`; voice 15 MB), document 50 MB, audio items per message 4 (`MAX_CHAT_AUDIO`), request body 256 MB (a larger clip is sent in pieces, up to 2 GB).

### How do I schedule a reminder or an action?

Ask in plain language — there is no form:

- **Reminder** (a sentence you get later, no model work): "remind me tomorrow at nine about
  the report", "in fifteen minutes remind me about the oven", "every Friday at 16:00 remind me
  to send the timesheet".
- **Action** (real work, using every tool and skill you have): "every morning at eight, check
  the news and save a summary to a file", "on the 1st of each month, collect the invoices from
  my documents and write a report".

Answer with the concrete time — "🔔 Reminder set for 18 November, 09:00" — and check it: that
reply is your only chance to notice a misunderstanding before it fires. Reminders arrive in the
chat **🔔 Scheduler: reminders** and also pop up on screen; actions arrive in
**🛠️ Scheduler: actions** as messages, and a result that finished early waits for its time.
Delete or inspect everything in **your profile popup → Scheduled**; deleting an item also stops
what it already started.

An action is a short run, not a task, so it never appears in the **Tasks** tab. If the goal asks
for real multi-step work — "check every room and write the events to a file" — the run launches
one task for it, titled **🛠️ Scheduler: <name>**, and that task does appear in Tasks with its
result, like any task you started yourself.

Recurrence is a closed set: once, every N minutes (at least 5 for an action on a GPU host and 15
otherwise; reminders stay at 15), daily, weekly and monthly — on
the installation's own clock, so nine stays nine across a daylight-saving change. A firing you
missed while the server was down follows **Admin → Settings → Scheduler** (`all`, `last` or
`none`, separately for reminders and actions). An action refuses to start while its previous run
is still queued or running, and a task that could not start within the lateness limit is
cancelled with a short notice instead of being delivered a day late.
See [SCHEDULER.md](SCHEDULER.md).

### Can I stop a running task?

Yes — press **Cancel**. Cancellation is supported for image generation and editing, video generation (which also restarts the video container), and streaming chat tasks.

### Why does chat stall while a video is generating?

By design. GPU tasks run strictly one at a time, and VRAM is cleaned unconditionally between them, so chat waits for the video task to finish. See [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Data, privacy and users

### Where is my data?

In PostgreSQL (messages, sessions, users, documents metadata) and in bind-mounted directories (`./data`, `./uploads`, `./models`). Full backups are available from the admin panel. See [ADMINISTRATION.md](ADMINISTRATION.md).

### What happens to my data if I delete my account?

Everything. Deleting a user erases their messages, sessions, uploaded documents, SLM memory profile and API keys. It is a GDPR erasure path, not a soft delete. See [ADMINISTRATION.md](ADMINISTRATION.md).

### Can several people share one instance?

Yes, with one caveat: FLAI holds a single GPU queue, so heavy media generation by one user delays everyone. For normal chat and search use, multiple users share an instance comfortably. The router uses session history and long-term facts to disambiguate "you", but sessions are per user.

### Can I use FLAI from my own application?

Yes — a public OpenAI-compatible API. `/v1/chat/completions`, `/v1/embeddings`, image and video generation, audio transcription and speech, file uploads, sessions and task control. Keys are per user. Interactive reference at `/v1/docs`. See [API.md](API.md).

### Is the API rate-limited?

Yes: 120 requests per minute and 5000 per hour, counted per API key owner (all of one user's keys share one budget). See [API.md](docs/API.md).

The web chat has its own per-login budget — 30 messages per minute and 600 per hour — and login attempts allow 5 per minute and 30 per hour; both are editable in Admin → Settings → API (the `.env` defaults are `WEB_SEND_RATE_LIMIT` and `LOGIN_RATE_LIMIT`). See [CONFIGURATION.md](docs/CONFIGURATION.md).

---

## Operations

### How do I back up?

Admin panel → Backups, or the CLI. A full backup includes the database, uploads, and branding. See [ADMINISTRATION.md](ADMINISTRATION.md).

### How do I monitor it?

`/health` returns a JSON status; `/metrics` exposes Prometheus metrics including `flai_web_info`. The admin panel has a monitoring tab and a hardware overview. See [MONITORING.md](MONITORING.md).

### Something is broken

Start with [TROUBLESHOOTING.md](TROUBLESHOOTING.md). If your problem is not there, check [../CHANGELOG.md](../CHANGELOG.md) for a known regression.