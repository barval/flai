<div align="center">
  <img src="docs/logo.png" alt="Fully Local AI (FLAI)" width="200">

  # Fully Local AI (FLAI)

  **A multifunctional, fully local, privacy-first AI platform.**

  [![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)
  [![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
  [![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?logo=docker&logoColor=white)](https://www.docker.com/)

[English](README.md) | [Русский](README-ru.md)
</div>

## TL;DR

- **Everything runs on your hardware.** Chat, reasoning, image and video generation, voice, document search and web search — no cloud service on the processing path (the only exception is optional web search through Tavily).
- **One GPU queue, strictly serialized.** VRAM is cleaned unconditionally between GPU tasks; a model is loaded only after the previous one is gone.
- **An LLM router decides what happens.** Every message is classified into one of fifteen categories — there is no keyword routing anywhere in the code.
- **Multimodal, multilingual, persistent.** Images and scanned PDFs are read by a vision model, the UI is English/Russian, and long-term memory survives across sessions.
- **A public OpenAI-compatible API.** `/v1/chat/completions`, embeddings, media, audio, files and RLM, with per-user keys and an interactive reference at `/v1/docs`. Multi-image chat, deep analysis with images and «draw something similar» references work through the API exactly like in the web chat.
- **GPU or CPU.** 8 GB of VRAM runs the core stack; larger models and full-resolution video need more VRAM. CPU-only mode runs the same features, slower, with automatic downscaling for media.
- **One command to deploy.** `./deploy.sh --download-models --with-image-gen …` builds, downloads models and starts everything.

## 📑 Contents

<!-- TOC:BEGIN -->
- [TL;DR](#tldr)
- [📑 Contents](#-contents)
- [🆕 What's New in v13.8](#-whats-new-in-v138)
- [🖼 Demo](#-demo)
- [✨ Features](#-features)
- [🔎 Working with document search](#-working-with-document-search)
- [🏗 Architecture Overview](#-architecture-overview)
- [🧭 Types of Requests & Search Mechanisms](#-types-of-requests--search-mechanisms)
- [📋 System Requirements](#-system-requirements)
- [🚀 Quick Start](#-quick-start)
- [🛠 Contributing](#-contributing)
- [🙏 Acknowledgments](#-acknowledgments)
- [📄 License](#-license)
<!-- TOC:END -->

### 📚 Full documentation

Every document exists in English and Russian (`X.md` / `X-ru.md`).

| Topic | English | Russian |
|-------|---------|---------|
| Architecture, queue, GPU lock, data flow | [ARCHITECTURE.md](docs/ARCHITECTURE.md) | [ARCHITECTURE-ru.md](docs/ARCHITECTURE-ru.md) |
| VRAM accounting, context auto-fit, hardware | [VRAM_MANAGEMENT.md](docs/VRAM_MANAGEMENT.md) | [VRAM_MANAGEMENT-ru.md](docs/VRAM_MANAGEMENT-ru.md) |
| Context window budget and allocation | [CONTEXT.md](docs/CONTEXT.md) | [CONTEXT-ru.md](docs/CONTEXT-ru.md) |
| Measured model throughput | [BENCHMARKS.md](docs/BENCHMARKS.md) | [BENCHMARKS-ru.md](docs/BENCHMARKS-ru.md) |
| Models, download commands, licenses | [MODELS.md](docs/MODELS.md) | [MODELS-ru.md](docs/MODELS-ru.md) |
| Environment variables, compose profiles | [CONFIGURATION.md](docs/CONFIGURATION.md) | [CONFIGURATION-ru.md](docs/CONFIGURATION-ru.md) |
| Web search, Tavily keys, site crawler | [SEARCH.md](docs/SEARCH.md) | [SEARCH-ru.md](docs/SEARCH-ru.md) |
| Network diagnostics sidecar and tools | [NET_TOOLS.md](docs/NET_TOOLS.md) | [NET_TOOLS-ru.md](docs/NET_TOOLS-ru.md) |
| Deep analysis (RLM) | [DEEP_ANALYSIS.md](docs/DEEP_ANALYSIS.md) | [DEEP_ANALYSIS-ru.md](docs/DEEP_ANALYSIS-ru.md) |
| Background tasks (Tasks) | [TASKS.md](docs/TASKS.md) | [TASKS-ru.md](docs/TASKS-ru.md) |
| Reminders, scheduled actions | [SCHEDULER.md](docs/SCHEDULER.md) | [SCHEDULER-ru.md](docs/SCHEDULER-ru.md) |
| Image generation and editing | [IMAGE_GENERATION.md](docs/IMAGE_GENERATION.md) | [IMAGE_GENERATION-ru.md](docs/IMAGE_GENERATION-ru.md) |
| Video generation (LTX-Video) | [VIDEO.md](docs/VIDEO.md) | [VIDEO-ru.md](docs/VIDEO-ru.md) |
| Voice: Whisper, Piper, Kokoro | [VOICE.md](docs/VOICE.md) | [VOICE-ru.md](docs/VOICE-ru.md) |
| Camera integration | [CAMERA.md](docs/CAMERA.md) | [CAMERA-ru.md](docs/CAMERA-ru.md) |
| Long-term memory (SLM) | [MEMORY.md](docs/MEMORY.md) | [MEMORY-ru.md](docs/MEMORY-ru.md) |
| Documents, RAG, PDF OCR, writing and editing | [DOCUMENTS.md](docs/DOCUMENTS.md) | [DOCUMENTS-ru.md](docs/DOCUMENTS-ru.md) |
| Music generation (ACE-Step 1.5 sidecar) | [MUSIC.md](docs/MUSIC.md) | [MUSIC-ru.md](docs/MUSIC-ru.md) |
| Entities, relations, the knowledge-graph view | [GRAPH.md](docs/GRAPH.md) | [GRAPH-ru.md](docs/GRAPH-ru.md) |
| Skills: format, installation, allowed-tools | [SKILLS.md](docs/SKILLS.md) | [SKILLS-ru.md](docs/SKILLS-ru.md) |
| RAG quality measurement (hit@k, MRR, nDCG, latency) | [RAG_EVAL.md](docs/RAG_EVAL.md) | [RAG_EVAL-ru.md](docs/RAG_EVAL-ru.md) |
| Users, backups, Model Hub, branding | [ADMINISTRATION.md](docs/ADMINISTRATION.md) | [ADMINISTRATION-ru.md](docs/ADMINISTRATION-ru.md) |
| Health endpoint, Prometheus metrics | [MONITORING.md](docs/MONITORING.md) | [MONITORING-ru.md](docs/MONITORING-ru.md) |
| Public `/v1` API | [API.md](docs/API.md) | [API-ru.md](docs/API-ru.md) |
| Code layout, tests, CLI tools | [DEVELOPMENT.md](docs/DEVELOPMENT.md) | [DEVELOPMENT-ru.md](docs/DEVELOPMENT-ru.md) |
| Localization and translations | [LOCALIZATION.md](docs/LOCALIZATION.md) | [LOCALIZATION-ru.md](docs/LOCALIZATION-ru.md) |
| Troubleshooting | [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | [TROUBLESHOOTING-ru.md](docs/TROUBLESHOOTING-ru.md) |
| Frequently asked questions | [FAQ.md](docs/FAQ.md) | [FAQ-ru.md](docs/FAQ-ru.md) |
| Roadmap | [ROADMAP.md](docs/ROADMAP.md) | [ROADMAP-ru.md](docs/ROADMAP-ru.md) |
| Release process | [RELEASE_GUIDE.md](docs/RELEASE_GUIDE.md) | [RELEASE_GUIDE-ru.md](docs/RELEASE_GUIDE-ru.md) |
| How to contribute | [CONTRIBUTING.md](CONTRIBUTING.md) | [CONTRIBUTING-ru.md](CONTRIBUTING-ru.md) |

## 🆕 What's New in v13.8

- **Qwen3.6 Q2_K_XL is the default model on a 16 GB card.** The 16 GB tier now
  seeds `Qwen3.6-35B-A3B UD-Q2_K_XL` with its projector: 11.7 GB of weights stay on
  the card, the window reaches **65 535 tokens**, and generation measures **117 t/s**.
  Qwen4 IQ2_XS stays selectable as the faster option (122 t/s with MTP), but its
  11.5 GB n-gram table lives in RAM and caps the 16 GB window near 32K. A fresh 16 GB
  install downloads `Qwen3.6-35B-A3B-UD-Q2_K_XL` and its projector by default
  (unless `--two-models` is passed); 24 GB gets Qwen3.6 Q4, 12 GB gets gemma and
  8 GB keeps the pair. → [MODELS.md](docs/MODELS.md)

- **A video can carry the sound you attach.** Send a clip together with an audio file and the clip
  becomes the video's soundtrack: `ffmpeg` muxes the two, so nothing is re-rendered and the file is
  never transcribed. A short track is looped to the clip's length, a long one is cut to it, and an
  audio file sent with a still picture becomes a video of that picture. The attachment is classified
  by its streams, so a browser clip stored as `.mp4` is not mistaken for a recording. Attachment
  processing is decided by what the message says: a microphone recording is always transcribed, an
  audio file alone is transcribed, and "make a video with sound" is a mux rather than a generation.
  → [VIDEO.md](docs/VIDEO.md)

- **A generated clip can be scored.** Ask for "a clip with music" or "set it to a song" and the music
  sidecar writes a track of the clip's length, muxed into a single mp4 with normalised loudness; a
  plain clip request stays silent. The soundtrack is planned by its own model call, so it never
  bleeds into the visual prompt, and a failed song still leaves the clip with a localized note.
  → [VIDEO.md](docs/VIDEO.md)

- **`./deploy.sh --down` stops the whole installation.** `docker compose down` without a profile sees
  only the services that have none: on the reference stack it left eleven `flai-*` containers running
  and never touched the camera sidecar, which is its own compose project. The script stops the main
  project with all profiles, stops the sidecar, and lists any container it did not start. It never
  passes `-v`, so the database and the uploads survive. → [Quick Start](#-quick-start)

- **A drawing stays in the answer.** A fenced ```svg block is now rendered in the message as a
  picture — enlarge, download, replay, source — instead of being saved to the library the moment it
  appears, so a diagram made in passing no longer becomes a document. Animation plays inline; the
  markup is sanitised and a drawing is never indexed. A file exists only when the assistant is asked
  to save one. → [DOCUMENTS.md](docs/DOCUMENTS.md)

- **The assistant reads the files you uploaded.** `read_document` resolves an uploaded document from
  its indexed chunks, or extracts it on demand when it was never indexed, so "read the contract and
  fix clause 3" finishes both steps in one turn. Editing an upload is still refused — the answer is a
  new document built from it, and a scanned PDF without a text layer is reported rather than OCRed
  inside a tool call. → [DOCUMENTS.md](docs/DOCUMENTS.md)

- **A song can be split into its parts.** Ask to separate the vocals from the music and the
  `separate_stems` tool returns one archive with `vocals.mp3` and `accompaniment.mp3`. It runs on a
  CPU sidecar (`with-stems`, Demucs `htdemucs`, MIT, ~80 MB of checkpoints on first use), takes no
  GPU slot, refuses a recording over `STEM_MAX_MINUTES`, and is offered only while the sidecar
  answers. → [VOICE.md](docs/VOICE.md)

- **A generated page no longer breaks the next question.** History used to be measured at
  3 characters/token while the final check used the model's 2.0, so a 43 604-character HTML
  answer passed the budget as 14 739 tokens and then made the assembled prompt 24 046 against
  a 23 347 limit — a 114-character follow-up was refused as "Request too long". History is
  measured with the same coefficient as the validator, HTML documents in older answers are
  folded to a size note (a snippet quoted by the person stays intact), one oversized message is
  truncated with a note, the fixed prompt is measured, and the refusal names the real cause.
  The chat tool loop no longer shortens the prompt that carries the history, so a follow-up
  sees the page it has to change. → [CONTEXT.md](docs/CONTEXT.md)

Full history: [CHANGELOG.md](CHANGELOG.md).

## 🖼 Demo

Four self-contained pages show the interface without installing anything — download a file
and open it in a browser; no server and no network are needed:

- [Chat (English)](docs/demo/chat-en.html) · [Chat (Russian)](docs/demo/chat-ru.html)
- [Admin panel (English)](docs/demo/admin-en.html) · [Admin panel (Russian)](docs/demo/admin-ru.html)

Everything is fictional except the interface and the data of the machine the demo was built
on; every button answers with a notice instead of doing anything. → [DEMO.md](docs/DEMO.md)

## ✨ Features

### 💬 Chat & reasoning
- **Intelligent chat** — the request kernel (or the marker router as its fallback) sends simple questions to a fast model and complex ones to a dedicated reasoning model, in one JSON decision.
- **Native tool calling** — calculator, current time, date arithmetic, web search, document search, history search, page reading and camera snapshots, with live progress; every tool result is bounded and a repeated call is refused.
- **Skills** — instruction sets in the portable `SKILL.md` format (Claude Code, opencode, pi). The catalog of names and descriptions enters the prompt, the body loads only when the model asks, and **Admin → Skills** installs, edits, disables and deletes them without touching git; a bundled skill wins a name collision. → [SKILLS.md](docs/SKILLS.md)
- **MCP servers** — connect external Model Context Protocol servers in the admin panel and their tools become callable, namespaced per server; a server that is down costs nothing.
- **Deep analysis (RLM)** — a reasoning model works through your selected documents and an attached image step by step, with a sandboxed Python executor, sub-model calls, live lookups and a collapsible trace. → [DEEP_ANALYSIS.md](docs/DEEP_ANALYSIS.md)
- **Network diagnostics** — DNS, whois, ping, traceroute, open ports, HTTP/TLS and link speed, each a typed tool that runs one program without a shell. The sidecar is optional, access is granted per user, and every call leaves an audit line. → [NET_TOOLS.md](docs/NET_TOOLS.md)
- **Response styles** — neutral, academic, professional, friendly or funny, switchable in the chat header.
- **Sessions and export** — multiple auto-titled conversations, exportable as HTML with embedded media.

### 🎨 Media
- **Image generation** — stable-diffusion.cpp with automatic prompt optimization. → [IMAGE_GENERATION.md](docs/IMAGE_GENERATION.md)
- **Image editing** — upload an image and ask for changes: colors, removed objects, new styles.
- **Video generation — two backends.** LTX-Video 2B (fast, up to 10 s) or Wan 2.2 TI2V 5B (slower, 5 s, better motion; **recommended from 24 GB VRAM**), both from a text or image+text prompt. → [VIDEO.md](docs/VIDEO.md)
- **Music and songs** — ACE-Step 1.5 (MIT) in its own `with-music` container: ask for a song and it writes the lyrics, or hand it your own text; ask for music without words and it renders an instrumental piece. Songs arrive as mp3 with the lyrics under the player, the format and every model parameter are panel settings, and the GPU queue evicts the chat model for the duration. On a CPU host the same `--with-music` flag runs it, with a warning when RAM or disk is tight. → [MUSIC.md](docs/MUSIC.md)
- **Voice isolation** — attach a recording and ask to isolate the voice: music, traffic and other voices go, the speaker's timbre, breaths and laughter stay. The result is an mp3 by default (a panel setting; wav is available) with a player and a download, and the original file is never touched. It is not applied before recognition (measured: the transcript does not improve), is capped at five minutes per request, states how long it will take (seconds on a GPU, about fifteen times the length on the CPU), can be stopped while it runs, and is available through `POST /v1/audio/isolations`. On a song or a dense music mix it can remove part of the voice along with the music. → [VOICE.md](docs/VOICE.md)
- **Stem separation** — attach a song and ask to split it: Demucs returns one archive with `vocals` and `accompaniment`, each an mp3. It is its own optional `with-stems` CPU sidecar (MIT, ~80 MB of checkpoints), takes no GPU lock, and refuses a recording over `STEM_MAX_MINUTES`. → [VOICE.md](docs/VOICE.md)

### 🧩 Background tasks
- **Agentic tasks** — a request is planned as steps and executed with checkpoints: web search, document and history search, camera snapshots, image analysis, site study, deep analysis, image/video generation. The planner records its plan as a `write_plan` tool call, a `research` step can search, open pages and refine its own query before answering, and chat always preempts a task. → [TASKS.md](docs/TASKS.md)
- **Depth profile** — `DEPTH_LEVEL` (min | norm | max) sets how many model calls one request may spend; `norm` is the historical behaviour. Editable in the admin panel.

### ⏰ Reminders & scheduled actions
- **Reminders** — ask in chat ("remind me tomorrow at nine") and the assistant stores the sentence and the moment, answers with the concrete time, and delivers it without a model; it also pops up on screen. The list lives in your profile.
- **Scheduled actions** — "every Friday at 16:00 check the logs": a short service run with your tools that never appears in the Tasks tab, refuses to overlap itself and delivers its result to a system chat. When the work is larger than a few rounds it starts an ordinary task titled 🛠️ Scheduler.
- **Recurrence on the wall clock** — once, every N minutes, daily, weekly or monthly; a weekly schedule can name several days, and nine stays nine across a daylight-saving change. → [SCHEDULER.md](docs/SCHEDULER.md)

### 🔎 Search & knowledge
- **Web search** — self-hosted SearXNG metasearch plus optional Tavily, with page-content extraction when snippets are too thin. → [SEARCH.md](docs/SEARCH.md)
- **Document search (RAG)** — PDF, DOC, DOCX, MD, HTML, ODT, RTF, TXT, CSV, JSON, EPUB, XLSX, XLS, PPTX, FB2, XML, YAML, TOML, INI, LOG, EML and images, indexed in Qdrant; every indexed file is guaranteed a slot in the context. **Hybrid search** (vectors + full-text with reciprocal rank fusion, on by default) and an optional **CPU cross-encoder reranker** handle entity questions the vectors miss. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Document folders** — single-level folders in the Documents panel: create, rename and delete (deleting a folder also deletes the documents inside); move documents by button or drag-and-drop; select several at once to move or delete (the bar shows the total size); upload straight into a folder. The same checkboxes feed the Deep Analysis corpus when the 🔬 toggle is on, and the 🔍 search scope mirrors them live (folder, **Unfiled** root, upload dates) with no separate Apply step. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Document sharing** — give another account read-only access to a document (👥): it appears in their library and is searched by their questions, while rename, move, delete and re-sharing stay with the owner.
- **Files the assistant writes** — a report, a table, a letter or a drawing (`.md`, `.csv`, `.json`, `.txt`, `.docx`, `.xlsx`, `.pdf`, `.svg`): an SVG diagram, chart or icon is validated before it is stored and previewed as an image; it can change what it wrote and roll the change back. The file is not indexed until you tick the switch on its card. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Scanned PDF OCR** — pages with no extractable text are rendered and transcribed by the vision model before indexing.
- **Site reading and deep study** — open one URL or crawl a whole site into a searchable document.
- **Knowledge graph** — every indexed document is mined for entities and typed relations and drawn as a 3D cloud (2D without WebGL): a document's neighbourhood, the whole corpus, paths between entities, and the source document behind each relation. It is a reading instrument, not a retriever: retrieval use is opt-in because measurements show no gain. → [GRAPH.md](docs/GRAPH.md)

## 🔎 Working with document search

Document search has several layers. Which one earns its cost depends on the question:

| Question | Best tool | Why |
|---|---|---|
| Conceptual or paraphrased | **Vector search** (always on) | matches meaning rather than words and adds no latency |
| Exact names, cities, codes, tool names — or one large file floods the results | **Hybrid search** (on by default) | adds PostgreSQL full-text with Russian stemming and fuses it with the vectors through reciprocal rank fusion; the lexical half only fires when the question carries a rare term |
| The right fragment is found but ranked second or third | **Reranker** (off by default) | a CPU cross-encoder reorders the top candidates; it pays off in narrow windows, loses ranking quality in wide ones and adds ~0.3 s |
| "List all…", "how many…", compare every entry of a document | **Deep analysis** (🔬 with documents selected) | walks the whole corpus step by step instead of fitting one fixed context window |
| Only part of the corpus matters | **Search scope** (🔍) | removes competing documents before retrieval — usually the strongest lever |
| Resumes, contracts, logs and other entry-based files | **Structured chunking** | keeps one logical entry in one chunk, so listing and counting stay possible |

How to use them:

1. **Narrow the scope first** — a folder and/or an upload period removes competing documents before
   retrieval, which buys more than any ranking setting. The scope is shown as a chip and applies to the
   messages that follow; a document attached to a message is always visible, even outside the scope.
2. **Keep hybrid search on** — it helps with names, codes and large files for tens of milliseconds.
   Turning it off makes sense only on a tiny corpus where the lexical half adds nothing.
3. **Enable the reranker selectively** — when the right fragment consistently ranks second or third and
   the context window is narrow (few fragments). In a wide window (a couple of dozen fragments) it
   lowers ranking quality and adds ~0.3 s; keep `Candidates to rerank` at 10.
4. **Choose chunking by document shape** — `structured` for resumes, contracts and logs, `recursive` or
   `fixed` for continuous prose; after changing the strategy, re-index (`flask rag-reindex --user <login>`).
5. **Switch to deep analysis when the answer is a list or a count** over a document: ordinary search
   returns the best fragments, not the whole document.

Every layer is measured with the built-in harness instead of being enabled on faith: `flask rag-eval`
reports hit@k, MRR, nDCG and latency, and the decision log lives in [RAG_EVAL.md](docs/RAG_EVAL.md)
together with the layered design in [DOCUMENTS.md](docs/DOCUMENTS.md).

### 🧠 Memory & context
- **Long-term memory (SLM)** — rule-based, CPU-only fact extraction and merging with semantic deduplication; a profile per user, erased with the account. → [MEMORY.md](docs/MEMORY.md)
- **Context budgeting** — real token costs, not guesses: SLM facts first, then search, then a rolling summary, then history. → [CONTEXT.md](docs/CONTEXT.md)
- **Per-request token counts** — every answer header shows the real output and input tokens. → [ARCHITECTURE.md](docs/ARCHITECTURE.md)

### 🗣️ Voice, camera & web UI
- **Voice messages** — Whisper ASR transcription.
- **Speech synthesis** — Piper (lightweight) or Kokoro (higher quality), selectable at deploy time; male or female voice. → [VOICE.md](docs/VOICE.md)
- **Camera snapshots (optional)** — request a frame from an IP camera and analyse it with the vision model, with per-user permissions. → [CAMERA.md](docs/CAMERA.md)
- **Attachments** — up to 4 images, one document or up to 4 audio items (one voice message plus audio files: 1 voice + 3 files, or 4 files) per chat message. Images appear as thumbnails no taller than the Send button; documents, audio and voice appear as emoji chips. A document is indexed into RAG so the model can answer questions about it; several images are analysed together (compare/group questions); every audio item is transcribed in order and answered. Clipboard paste (Ctrl+V) adds to the queue. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Queue visibility** — live position and stage indicators, progress bars, task cancellation, unread markers.
- **HTML blocks** — run generated HTML from a message in a sandboxed preview tab.

### 🔌 API & automation
- **Per-user API keys** — created in the web UI, stored as SHA-256 digests, revocable.
- **OpenAI-compatible `/v1`** — chat completions (sync + SSE), async chat, embeddings, image and video generation, audio speech and transcription, files and documents, RLM, sessions and owner-scoped task polling. Multi-image chat requests, deep-analysis image attachments and image-generation references are accepted (up to 4 images, one joint vision call).
- **Interactive reference** — Swagger UI at `/v1/docs`, OpenAPI document at `/v1/openapi.json`, served offline with bundled assets. → [API.md](docs/API.md)

### ⚙️ Administration
- **Users** — create, edit, delete, service classes, camera permissions, per-user storage limits (enforced on every upload path) and the month-to-date internet-request count.
- **Models** — select and tune GGUF models per module; a context window that would not fit the hardware is rejected.
- **Model Hub** — search Hugging Face for GGUF models, see a VRAM/RAM fit estimate before downloading, download with progress and resume, delete what you no longer need.
- **Backups** — full or per-user backup and restore from the admin panel.
- **Personalization** — your own header logo and localized site names, included in full backups.
- **Monitoring** — hardware and database overview plus a usage tab: storage, sessions, messages, tasks, tokens, files, documents and internet requests per user over 1 h – 30 d. → [MONITORING.md](docs/MONITORING.md)
- **CLI tools** — admin password, upload cleanup, message-format migration, SLM import and cleanup. → [DEVELOPMENT.md](docs/DEVELOPMENT.md)

### 🔒 Privacy & security
- 100% local processing; nothing leaves your network except the search services you configure.
- Session auth with password hashing, HttpOnly/SameSite cookies, CSRF on every form, login rate limiting and audit logging.
- Strict per-user isolation of sessions, messages, documents and camera access.
- Redis queue tasks are HMAC-signed; file paths are validated for traversal; all markdown HTML is sanitized with DOMPurify.
- Every URL that leaves the app passes an SSRF guard (no private, loopback, link-local or CGNAT addresses).

## 🏗 Architecture Overview

```
Browser / API client
        │
        ▼
   Flask app (app/) ──► PostgreSQL   messages, sessions, users, documents
        │              Redis        queue, events (SSE), rate limits, task registry
        │              Qdrant       document vectors
        ▼
  Request queue (app/queue.py)
        │
        ├── fast worker (CPU) ──► routing, tools, RAG search, web search, STT, TTS, embeddings
        └── slow worker (GPU) ──► multimodal · reasoning · image · video      ← one at a time
                                  ▲
                          _gpu_lock (single)
                                  │
   modules/ ── llama.cpp (multimodal, reasoning, embedding) · sd.cpp (+ Wan video) · LTX-Video
          ── Whisper · Piper/Kokoro · SearXNG/Tavily/Crawl4AI · SuperLocalMemory
```

The rules that matter most:

1. **GPU work is strictly serialized.** Every GPU task takes the single `_gpu_lock`; after each one, all llama.cpp models are unloaded, the video pipeline is released and the CUDA cache is flushed.
2. **Degradation happens before loading.** `compute_llamacpp_config()` reduces `n_gpu_layers` until the model fits; if it does not fit even on CPU, the task fails with an error instead of an OOM crash.
3. **Retrieval never generates.** The fast worker only retrieves. Answers are produced by the reasoning model on the slow worker.
4. **Routing is always the LLM.** No keyword lists, no pattern matching, no hardcoded queries.

Details: [ARCHITECTURE.md](docs/ARCHITECTURE.md) · [VRAM_MANAGEMENT.md](docs/VRAM_MANAGEMENT.md).

## 🧭 Types of Requests & Search Mechanisms

Every message is classified by the router model into one of these categories. The category decides what runs before the answer and what context is injected into the prompt.

| Category (marker) | Route | What runs | Injected into the prompt |
|---|---|---|---|
| `[-RAG-]` | **Document search** | Vector search in Qdrant (embeddings + score filter) | RAG chunks + SLM facts + session summary + history |
| `[-SEARCH-]` | **Web search** | Tavily first (per-user key), then SearXNG (parallel fetch, text extraction) | Web results (~30% of the budget) + SLM + summary + history |
| `[-HISTORY-]` | **History search** | Ranked PostgreSQL full-text search across prior sessions | History fragments + SLM + summary + current session |
| `[-REASONING-]` | **Complex reasoning** | The reasoning model directly, no external data | SLM facts + summary + history |
| `[-REASONING-WEB-]` | **Reasoning with fresh data** | Web search → reasoning over the results | Web results + SLM + summary + history |
| `[-CRAWL-]` | **Deep site study** | Crawl4AI crawls the site → replaces the domain document → indexes it → reasons over the corpus | Crawled pages as `## <url>` sections (budget-capped) + SLM + summary + history |
| `[-CAMERA-]` | **Camera snapshot** | Room-snapshot API grabs the current frame; the vision model analyses it | Snapshot description + SLM + history |
| `[-REMEMBER-]` | **Remember a fact** | Rule-based SLM extraction (background, CPU-only) | — (writes to long-term memory) |
| `[-IMAGE-]` / `[-VIDEO-]` | **Media generation** | stable-diffusion.cpp (images, and Wan video) / LTX-Video in their own GPU containers | — (no LLM context) |
| `[-NET-]` | **Network diagnostics** | One typed `net_*` tool through the sidecar (dig, whois, ping, mtr, nmap, iperf3) — no shell | Tool result + SLM + history |
| `[-SCHEDULE-]` | **Reminder or scheduled action** | Ordinary chat with `schedule_reminder` / `schedule_action` | The tool's confirmation naming the stored moment |
| `[-WRITE-]` | **Create a document** | Ordinary chat with `write_document` | The tool's confirmation naming the file |
| `[-VOICE-]` | **Isolate a voice from a recording** | Ordinary chat with `isolate_voice` over the attached audio | Audio message with the cleaned file, a player and a download |
| `[-MUSIC-]` | **Song or instrumental music** | Ordinary chat with `generate_music` (lyrics are optional: empty means instrumental) | Audio message with the player, the lyrics and the file |
| `none` | **Chat with tools** | Multimodal model + native tool calling | Tool results + SLM + history |

**How it behaves in practice:**

- RAG, web and history search are mutually exclusive — one search mechanism runs per request.
- A message with **one** link asking about that page («what is this project <URL>») is ordinary chat: the `read_page` tool opens it. Deep site study is only for explicit whole-site requests.
- The router decides the **action time** first: requests about the past («we watched», «you showed earlier») go to history search, while camera/image/video categories only cover actions to perform now.
- Classification sees a small **session micro-context** — the last few real messages plus up to two long-term facts — so «did we look at the camera images?» is answered from history instead of triggering the camera again.
- Tool calls in `none` mode run on the fast worker and stream their progress live.
- There is no hardcoded keyword routing anywhere in the code.

Full routing prompt and stage labels: [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 📋 System Requirements

### Two deployment modes

- **GPU mode (NVIDIA, CUDA 12.2+)** — the recommended mode. The whole stack runs on CUDA builds with the NVIDIA Container Toolkit.
- **CPU-only mode** — the same feature set with no GPU. Everything is slower, so image and video generation automatically downscale to stay inside their time budget.

> ⚠️ **AMD and Intel GPUs are experimental.** `docker-compose.gpu-amd.yml` and `docker-compose.gpu-intel.yml` (`./deploy.sh --gpu-amd` / `--gpu-intel`) run llama.cpp on Vulkan (`services/llamacpp/Dockerfile.vulkan`). Those two files have never been run on real AMD or Intel hardware — only NVIDIA and CPU are tested in this project — and on them image generation, video and speech recognition stay on CPU, while Wan is refused. For a guaranteed result use GPU mode on NVIDIA or CPU-only mode.

### Hardware tiers

| Component | Minimal | Moderate | Full | CPU-only |
|-----------|---------|----------|------|----------|
| **GPU VRAM** | 8 GB | 12 GB | 16+ GB | — |
| **RAM (minimum)** | 16 GB | 24 GB | 24 GB | 16 GB (24 GB with media) |
| **RAM (recommended)** | 24 GB | 32 GB | 32 GB | 48 GB |
| **CPU** | 4+ cores | 6+ cores | 6+ cores | 8+ cores (12 recommended) |
| **Storage** | 60 GB | 80+ GB SSD | 100+ GB SSD NVMe | 100+ GB SSD NVMe |

> **Qwen4 and RAM (optional).** If you pick Qwen4 IQ2_XS, it keeps its **11.5 GB per-layer n-gram table** in system RAM (`-ot per_layer_token_embd=CPU`), which is why it wants 24 GB of RAM and why the 16 GB tier ships Qwen3.6 Q2_K_XL instead: that table also caps the window near 32K. A host with 16 GB of RAM should keep the 8 GB pair or use the CPU profile.

> **Tip: for long-context and coding tasks use a context window of at least 64K (128K and above recommended).** On a 16 GB card 64K is tight and 128K needs part of the layers (or the KV cache) offloaded to RAM; from 24 GB VRAM 128K is comfortable.

> **Tip: for coding and complex tasks use a model quantization no lower than Q2_K_XL (Q4_K_M and above recommended).** The window can be widened in the panel at any time; a quant cannot be recovered at runtime.

### Operating modes: one model or two

FLAI runs either the historical pair — a small multimodal model plus a large reasoning model — or a
single **universal model** that answers chat, vision and reasoning itself. The mode is a database
setting: **Admin → Models → Universal model**. Switching it needs no deploy flag, no extra compose
file and no restart of anything else; the model list reloads in a few seconds.

A fresh install picks the mode its hardware can run, and the deployment script downloads exactly
that model (the projector included):

| Hardware | Default mode | Model | Measured |
|---|---|---|---|
| 24+ GB VRAM | one model | Qwen3.6-35B-A3B UD-Q4_K_M + mmproj | ~21 GB weights, fits with ~1 GB spare |
| 16 GB VRAM | one model | Qwen3.6-35B-A3B UD-Q2_K_XL + mmproj | 11.7 GB weights on the card, **65 535** tokens, 117 t/s |
| 12 GB VRAM | one model | gemma-4-26B-A4B-it UD-Q2_K_XL + mmproj | 11 124 MiB at 4k ctx, 108–120 t/s |
| 8 GB VRAM | two models | Qwen3VL-4B + Qwen3.6-35B-A3B Q2 | small model alone: 72.6 t/s; unified 31 t/s |
| CPU, 16+ GB RAM | one model | Qwen3.6-35B-A3B UD-Q2_K_XL + mmproj | 17.6 t/s, 11.3 GB RAM |
| CPU, under 16 GB RAM | two models | Qwen3VL-4B + gpt-oss-20b-mxfp4 | 15.4 t/s for the reasoning model |

**Why the split.** A single model removes the swap the pair pays on 16 GB: the two models cannot be
resident together (8 642 + 13 048 MB on a 16 311 MB card), so every reasoning answer reloads 11.7 GB
— measured at 14 s. On 8 GB the unified model has to keep part of its weights in RAM and runs at
31 t/s against 72.6 t/s for the small model, which is why the pair stays there. On CPU the single
35B is faster than both models of the pair (17.6 t/s against 15.4) and uses less RAM (11.3 GB
against 12.9 GB).

**Alternatives.** The panel offers models that both reason and carry a vision projector (`mmproj`):
Qwen3.6/Qwen3.8, gemma-4, and a Qwen3-VL build whose template has a thinking phase. A dense 27B is the slowest of them (32 t/s on GPU, 2.8 t/s on CPU) and
is not recommended. `--two-models` keeps the pair during deployment even where one model would fit.

### What each optional profile costs

Every service is a compose profile. These are measured footprints, not estimates — the numbers
behind the planner in `resource_manager.py`. Add them to the base tier you run.

| Profile | RAM | VRAM | Notes |
|---|---|---|---|
| **Base stack measured here** (web, PostgreSQL, Redis, Qdrant, SearXNG, Crawl4AI, idle llama-swap) | ~2.5 GB | — | one llama.cpp model resident at a time; Qdrant, SearXNG and Crawl4AI are optional profiles, so a stack without them costs less |
| **Piper TTS** (`with-voice-piper`) | **~0.5 GB** | — | measured with all four voices loaded; `with-voice` starts ASR and TTS together, `with-tts-piper` the TTS backend alone |
| **Kokoro TTS** (`with-tts-kokoro`) | **1.6 GB idle / ~4.5 GB warm** | — | the TTS backend alone; `with-voice-kokoro` adds the ASR container. +3.1 GB is the RU G2P worker, released after `KOKORO_G2P_IDLE_TIMEOUT` (300 s) |
| **Whisper ASR** (`with-voice-*`) | ~2 GB | — | `large-v3-turbo`, CPU; `with-whisper-cpu` / `with-whisper-gpu` start ASR alone; the planner budgets `WHISPER_RAM_MB` |
| **Image generation** (`with-image-gen`) | ~1.5 GB | up to ~10 GB | sd.cpp, Z-Image Turbo Q8; SD and video never overlap |
| **LTX-Video** (`with-video`) | ~1 GB resident | **3.1 GB peak** | measured pipeline peak, not the old 8 GB constant |
| **Wan video** (`with-video-wan`) | ~1 GB (GPU) / **~10 GB** when the encoder is offloaded | **15.0 GB** at 832×480×121; **9.0 GB** with `--offload-to-cpu` | measured 209 s per 5-second clip on a 16 GB card; **recommended from 24 GB VRAM** |
| **SuperLocalMemory** (`with-slm`) | ~0.5 GB (planner budget 2 GB) | — | CPU embeddings |
| **Network diagnostics** (`with-net-tools`) | **~11 MiB** | — | the sidecar measured idle; no published port, no route to PostgreSQL or Redis |
| **Reranker** (optional, off by default) | ~0.9 GB | — | `bge-reranker-v2-m3`, `cpu_only` group, never takes a GPU slot |
| **Music** (`with-music`) | GPU: ~6 GB resident (offloaded weights) / CPU: **15 GB** | **6.9 GB peak** (5.5 GB idle) | ACE-Step 1.5 2B turbo + 0.6B LM; 30 s Russian song in 12–15 s on a 16 GB card, 4–5 min on CPU (~8x real time). Image 20.8 GB (GPU) or 11.8 GB (CPU), weights 11 GB |
| **Stem separation** (`with-stems`) | ~1 GB | — | Demucs `htdemucs` on the crawler's CPU lane; measured 951 MB peak RSS and a 6.2 s song in 6.2 s warm |

The TTS profiles are mutually exclusive (Piper is the default, Kokoro the quality option), and so
are the video profiles (LTX is the default, Wan the quality option). Both TTS backends run on the
CPU on every tier — including GPU hosts — so they never compete for VRAM.

Only one llama.cpp model is resident at a time, so the RAM budget covers the OS, PostgreSQL/Redis,
the web app and the layers offloaded to CPU for reasoning on small GPUs. On CPU-only the seed stack
is lightweight: a ~11 GB reasoning model and a ~2.5 GB multimodal model. Video generation needs its
own headroom: on CPU it dominates (LTX planning starts at ~17.4 GB static and downgrades the format
to fit both RAM and a wall-clock budget), and Wan is refused there entirely — a 5-second 480p clip
measured ~98 s for a single 256×192 second and needs more than 12 GB of RAM at any useful size.

### What works at each tier

| Feature | 8 GB | 12 GB | 16+ GB | CPU-only |
|---------|------|-------|--------|----------|
| Chat + vision (Qwen3VL) | ✅ 4B (light) | ✅ 8B | ✅ 8B | ✅ 4B (light) |
| Reasoning | ⚠️ partial CPU offload (~15–20 tok/s) | ✅ ~70–90 tok/s | ✅ ~107 tok/s | ✅ MXFP4 model, slow |
| Image generation | ✅ up to 1024×1024 | ✅ up to 1536×1024 | ✅ up to 1536×1024 | ⚠️ resolution halved |
| Image editing | ✅ up to 768 px | ✅ up to 1024 px | ✅ up to 1024 px | ⚠️ resolution halved |
| Video — LTX (up to 10 s) | ⚠️ 512×512×120 | ✅ 768×512×240 | ✅ 768×512×240 | ⚠️ adaptive downgrade |
| Video — Wan (5 s) | ⚠️ 512×288×121, encoder offloaded | ✅ 832×480×121, encoder offloaded | ✅ 832×480×121 (209 s) | ❌ refused (needs a GPU) |
| Music — songs from lyrics | ⚠️ 2B turbo fits, but the chat model must be evicted | ✅ 2B turbo (6.9 GB peak) | ✅ 2B turbo (12–15 s per 30 s song) | ⚠️ CPU path: ~4 min per song and 15 GB RAM |
| Voice (Whisper + TTS) | ✅ CPU | ✅ CPU | ✅ CPU | ✅ CPU |
| Document search (Qdrant) | ✅ | ✅ | ✅ | ✅ |
| Long-term memory (SLM) | ✅ CPU | ✅ CPU | ✅ CPU | ✅ CPU |

Measured throughput for the default stack and every candidate model: [BENCHMARKS.md](docs/BENCHMARKS.md).

### Software prerequisites

- Linux server, Docker Engine ≥ 20.10, Docker Compose ≥ 2.0
- **GPU mode:** NVIDIA drivers + NVIDIA Container Toolkit, GPU with 8 GB+ VRAM
- **CPU-only mode:** plain Docker, no NVIDIA tooling
- Internet access is needed once, for model downloads — after that FLAI works fully offline

### CUDA driver compatibility

`deploy.sh` reads the host driver and selects matching images. **Minimum supported CUDA version: 12.2 (driver 525.60.13+).**

| CUDA version (driver branch) | Images | Notes |
|------------------------------|--------|-------|
| ≥ 13.0 | CUDA 13.0.1 + `llama-swap:v279-cuda13-b12973` | Standard |
| 12.8 – 12.9 | CUDA 12.8.1 (Ubuntu 24.04) | Standard |
| 12.6 – 12.7 | CUDA 12.6.3 (Ubuntu 24.04) | NVIDIA image requirements disabled (`NVIDIA_DISABLE_REQUIRE=1`) |
| 12.4 – 12.5 | CUDA 12.4.1 (Ubuntu 22.04) | NVIDIA image requirements disabled (`NVIDIA_DISABLE_REQUIRE=1`) |
| **12.2 – 12.3 (min)** | CUDA 12.2.2 (Ubuntu 22.04) | NVIDIA image requirements disabled for all GPU services (`NVIDIA_DISABLE_REQUIRE=1`) |

llama-swap is pinned on purpose: it changed its config format in v243, and a floating tag then breaks fresh deployments. Below 12.2 the script refuses GPU mode and falls back to CPU-only.

Deployment problems: [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) · auto-fit details: [VRAM_MANAGEMENT.md](docs/VRAM_MANAGEMENT.md).

## 🚀 Quick Start

> 💡 GPU deployment requires the **NVIDIA drivers** and the **NVIDIA Container Toolkit**.

### 🤖 Deploy with an AI agent

Point an agent that can read files and run shell commands at this repository and at
your server: it detects the hardware, asks about the optional services, runs
`./deploy.sh`, downloads the models and verifies the result. The procedure is kept
in this repository — [`.opencode/skills/deploying-flai/SKILL.md`](.opencode/skills/deploying-flai/SKILL.md) —
so the same steps work for any agent, not one particular tool.

### Option A — automated (recommended)

One script generates `.env` with secure secrets, downloads the models, builds the images and starts everything.

```bash
git clone https://github.com/barval/flai.git
cd flai

# Core: chat, vision, reasoning, tool calling
./deploy.sh --download-models

# + image generation and editing
./deploy.sh --download-models --with-image-gen

# + voice — pick ONE backend (Piper is the default, --with-voice is an alias)
./deploy.sh --download-models --with-image-gen --with-voice-piper
./deploy.sh --download-models --with-image-gen --with-voice-kokoro

# + document search (Qdrant)
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag

# + video generation — pick ONE backend
#   LTX: fast, clips up to 10 s (default)
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag --with-video
#   Wan: slower, 5 s, better motion (GPU only)
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag --with-video-wan

# + music generation (ACE-Step 1.5, MIT) — ~11 GB of weights on the first start
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-music

# + long-term memory, + web search, + site crawler, + network diagnostics
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-slm --with-search --with-crawler --with-net-tools --with-music

# Run the test suite after deployment
./deploy.sh --download-models --with-image-gen --run-tests
```

No NVIDIA GPU? Add `--cpu`; `docker-compose.cpu.yml` is then selected automatically. Music on CPU is
slow — 4–5 minutes per song and 15 GB of RAM; the script warns when the host is close to that limit. Switching between GPU and CPU needs no rebuild — the images are tagged per backend and coexist locally.

### Stopping the stack

`docker compose -f docker-compose.gpu.yml down` only stops its **own** compose project.
Two things survive it: the camera sidecar (a separate project under
`services/room-snapshot-api`) and any container started by hand. Use the script:

```bash
./deploy.sh --down
```

It stops the main project with `--remove-orphans`, stops the camera sidecar when it is
running, and lists any `flai-*` container it did not start, with the `docker stop`
command for it. `--cpu` and `--platform=` select the compose file the same way a
deployment does; without them the platform comes from `.env`.

Do not add `-v`: `down -v` deletes the volumes, which is the database and every uploaded
document.

### Updating an installation

Repeat the command you installed with — the same flags. `deploy.sh` keeps your `.env`,
runs `docker compose build` for every service in those profiles and then `up -d`, so
services whose code lives in an image (long-term memory, the web app) are rebuilt.
`docker compose up -d` alone is not an update: it restarts the old images.

An existing `.env` is never rewritten, and a run without the original flags no longer
switches the optional services off — pass `--strict-stack` when turning services off
is what you mean.

### Option B — manual

```bash
git clone https://github.com/barval/flai.git
cd flai

sudo mkdir -p data data/uploads data/documents
sudo chown -R 1000:1000 data
cp .env.example .env
```

Generate the two secrets and set your timezone, URLs and preferences:

```bash
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")|" .env
sed -i "s|^QDRANT_API_KEY=.*|QDRANT_API_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")|" .env
nano .env
```

Download the models into `services/*/models/`. The full list of files, sizes, licenses and `wget` commands is in [MODELS.md](docs/MODELS.md); the Model Hub in the admin panel can fetch them for you with progress and resume.

Start the services — each profile is optional:

```bash
# Chat, vision, reasoning, tools (the base stack)
docker compose -f docker-compose.gpu.yml up -d

# Add subsystems
docker compose -f docker-compose.gpu.yml \
  --profile with-image-gen --profile with-voice-piper --profile with-rag \
  --profile with-video --profile with-slm --profile with-search --profile with-crawler \
  --profile with-net-tools --profile with-music up -d

# Music generation: the weights live in services/music/models (~11 GB, fetched on first start)
docker compose -f docker-compose.gpu.yml --profile with-music up -d

# Network diagnostics on its own: the sidecar joins a network shared only with the
# web app, and `--with-net-tools` in the deploy script also generates its token.
docker compose -f docker-compose.gpu.yml --profile with-net-tools up -d

# CPU-only hosts use the other compose file (the profile exists there too)
docker compose -f docker-compose.cpu.yml up -d
```

> ⏱️ The first build compiles stable-diffusion.cpp from source and takes a while; later builds use the cache.

Set the admin password and open the instance:

```bash
docker exec flai-web flask admin-password YourSecurePassword123
```

Then log in as `admin` at `http://localhost:5000`:

1. **Admin Panel → Models** — confirm the multimodal, reasoning and embedding models; adjust parameters if needed. A context window that would not fit the RAM/VRAM budget is rejected on save, and a background test load (dry-load) rolls the configuration back if loading fails.
2. **Admin Panel → Users** — create accounts and assign service classes and camera permissions.
3. **Send your first message** — the router picks the subsystem. Attach a document, an image or a voice message to see the other paths.

### Everything is configured with environment variables

Every service has a profile, and most settings live in `.env`: compose profiles, timeouts, VRAM and memory limits, model URLs, search keys, Tavily and crawler settings, API rate limits, branding. Many runtime settings (models, users, backups, branding, cameras) are managed in the admin panel. The complete reference with defaults is in [CONFIGURATION.md](docs/CONFIGURATION.md).

### You're ready

Chat and reasoning · image analysis · image generation and editing · video generation · voice messages and spoken answers · document search · web search and site reading · deep analysis · long-term memory · camera snapshots · chat export · backups · the `/v1` API.

## 🛠 Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow, the code layout, the test commands and the project's hard rules. In short: fork, branch from the current version branch, keep changes surgical, and open a pull request.

## 🙏 Acknowledgments

- [@Andrey-1](https://github.com/Andrey-1) — extensive testing and valuable feedback
- The llama.cpp, llama-swap, stable-diffusion.cpp, LTX-Video, Qdrant, SearXNG, Tavily, Crawl4AI, Whisper, Piper, Kokoro and SuperLocalMemory projects, and everyone who contributes to them
- Key libraries: Flask, Flask-Babel, Flask-Limiter, Flask-WTF, gunicorn, gevent, requests, python-dotenv, PostgreSQL (psycopg2), Redis, qdrant-client, Pillow, trafilatura, pymorphy3, pendulum, pdfplumber, python-docx, ebooklib, odfpy, striprtf, python-magic, gguf, flasgger (Swagger UI), marked and DOMPurify
- The Qwen, bge-m3, Flux.2 Klein, Z-Image-Turbo, gpt-oss and ruAccent models, hosted on Hugging Face

## 📄 License

MIT License — see [LICENSE](LICENSE).

---

<br>
<div align="center"> Made with ❤️ for the local AI community</div>
