<div align="center">
  <img src="docs/logo.png" alt="Fully Local AI (FLAI)" width="200">

  # Fully Local AI (FLAI)

  **A multifunctional, fully local, privacy-first AI platform.**

  [![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)
  [![Python 3.13+](https://img.shields.io/badge/python-3.13+-blue.svg)](https://www.python.org/downloads/)
  [![Docker](https://img.shields.io/badge/docker-%230db7ed.svg?logo=docker&logoColor=white)](https://www.docker.com/)

[English](README.md) | [Русский](README-ru.md)
</div>

FLAI is a self-hosted AI assistant that runs on your own computer or server. You talk to it in a browser like any chat app: it answers questions, reads your documents, works with images, video, voice and music, and searches the web — while your files stay on your machine.

## TL;DR

- **Everything runs on your computer.** Chat, reasoning, image and video generation, voice, document search and web search work locally; nothing is sent to a cloud service. The only optional exception is web search through Tavily.
- **One model at a time.** Heavy AI models take turns on your graphics card, so even an 8 GB card can run the basics and your computer does not run out of video memory.
- **The assistant decides how to answer.** A language model classifies every message into one of sixteen categories — there are no keyword rules in the code.
- **Understands text, pictures and documents.** Images and scanned PDFs are read by a vision model, the interface is available in English and Russian, and the assistant remembers useful facts between conversations.
- **Works with other programs.** A public OpenAI-compatible API gives scripts and apps access to chat, embeddings, images, video, audio and files, with per-user keys and an interactive reference at `/v1/docs`.
- **Runs with or without a graphics card.** NVIDIA cards with 8 GB of video memory or more are the recommended GPU option. AMD and Intel cards can run the core of FLAI on Vulkan, but that mode is still experimental. Without a graphics card, CPU-only mode runs the same features more slowly and automatically lowers media resolution to finish in time.
- **One command to install.** `./deploy.sh --download-models` pulls prebuilt Docker images, downloads the models for your hardware and starts everything. Add `--build` if you want to build the images locally.

## 📑 Contents

<!-- TOC:BEGIN -->
- [TL;DR](#tldr)
- [📑 Contents](#-contents)
- [🆕 What's New in v14.3](#-whats-new-in-v143)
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
| Video understanding, WeMM-Video sidecar | [VIDEO_UNDERSTANDING.md](docs/VIDEO_UNDERSTANDING.md) | [VIDEO_UNDERSTANDING-ru.md](docs/VIDEO_UNDERSTANDING-ru.md) |
| Voice: Whisper, Piper, Kokoro | [VOICE.md](docs/VOICE.md) | [VOICE-ru.md](docs/VOICE-ru.md) |
| Image to SVG tracing (Unlimited-SVG) | [SVG_TRACE.md](docs/SVG_TRACE.md) | [SVG_TRACE-ru.md](docs/SVG_TRACE-ru.md) |
| Camera integration | [CAMERA.md](docs/CAMERA.md) | [CAMERA-ru.md](docs/CAMERA-ru.md) |
| Long-term memory (PostgreSQL) | [MEMORY.md](docs/MEMORY.md) | [MEMORY-ru.md](docs/MEMORY-ru.md) |
| Documents, RAG, PDF OCR, writing and editing | [DOCUMENTS.md](docs/DOCUMENTS.md) | [DOCUMENTS-ru.md](docs/DOCUMENTS-ru.md) |
| Code interpreter (run_python, optional CPU sandbox) | [CODE_INTERPRETER.md](docs/CODE_INTERPRETER.md) | [CODE_INTERPRETER-ru.md](docs/CODE_INTERPRETER-ru.md) |
| Music generation (ACE-Step 1.5 sidecar) | [MUSIC.md](docs/MUSIC.md) | [MUSIC-ru.md](docs/MUSIC-ru.md) |
| Entities, relations, the knowledge-graph view | [GRAPH.md](docs/GRAPH.md) | [GRAPH-ru.md](docs/GRAPH-ru.md) |
| Skills: format, installation, allowed-tools | [SKILLS.md](docs/SKILLS.md) | [SKILLS-ru.md](docs/SKILLS-ru.md) |
| Smart help and diagnostics (34 topics, live checks, failure diagnosis) | [HELP.md](docs/HELP.md) | [HELP-ru.md](docs/HELP-ru.md) |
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

## 🆕 What's New in v14.3

- **Voice dialog with three-layer triage** — open 🗣️ (one 🎤 on mobile opens a choice sheet) and just speak: the panel listens on pause, starts recording automatically when you begin and sends the phrase after a pause. Ordinary dialog, time and reminders are handled locally, FLAI help answers in plain words, and search/documents/reasoning/media speak a style-matched prelude before continuing through the normal chat queue; video and background tasks close the panel and continue in chat. The sentence being spoken is highlighted, in the dialog and in the regular per-message TTS. → [VOICE.md](docs/VOICE.md)
- **Follow-up questions about earlier images** — ask about a picture already in the conversation; the `view_image` tool resolves it from the active branch without re-uploading. → [ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Docling parsing for complex PDF/DOCX** — the optional `with-docling` CPU sidecar (`--with-docling`) converts PDF and DOCX files to structured Markdown with headings, tables and formulas before chunking, with the built-in extractor as a fallback. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Code interpreter in chat** — the optional `with-code-interpreter` CPU sandbox (`--with-code-interpreter`) runs `run_python` with pandas/matplotlib/openpyxl and saves charts and tables as documents. → [CODE_INTERPRETER.md](docs/CODE_INTERPRETER.md)
- **Citation fragment links and readable source labels** — RAG citations open the preview on the Extracted text tab at the cited chunk highlighted in yellow; bare `[/api/documents/...]` URLs in an answer become numbered «Source N» links, external links in answers open in a new tab, and a saved HTML chat keeps only reachable links clickable. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Session search highlights matches in the chat** — opening a session found by search highlights every occurrence in the conversation and scrolls to the first match. → [DOCUMENTS.md](docs/DOCUMENTS.md)

## 🖼 Demo

Four self-contained pages show the interface without installing anything — download a file
and open it in a browser; no server and no network are needed:

- [Chat (English)](docs/demo/chat-en.html) · [Chat (Russian)](docs/demo/chat-ru.html)
- [Admin panel (English)](docs/demo/admin-en.html) · [Admin panel (Russian)](docs/demo/admin-ru.html)

Everything is fictional except the interface and the data of the machine the demo was built
on; every button answers with a notice instead of doing anything. → [DEMO.md](docs/DEMO.md)

## ✨ Features

You do not need to enable everything: the basic installation already gives you chat, vision, tools, document search and more. Optional extras are added with `--with-...` flags whenever you need them.

### 💬 Chat & reasoning
- **Intelligent chat** — the request kernel (or the marker router as its fallback) sends simple questions to a fast model and complex ones to a dedicated reasoning model, in one JSON decision.
- **Native tool calling** — calculator, current time, date arithmetic, web search, document search, history search, page reading and camera snapshots, with live progress; every tool result is bounded and a repeated call is refused.
- **Skills** — instruction sets in the portable `SKILL.md` format (Claude Code, opencode, pi). The catalog of names and descriptions enters the prompt, the body loads only when the model asks, and **Admin → Skills** installs, edits, disables and deletes them without touching git; a bundled skill wins a name collision. → [SKILLS.md](docs/SKILLS.md)
- **Smart help and diagnostics** — ask how to set up a feature or why something is slow, or request a self-diagnostic: the bundled `flai-help` skill narrows the turn to the read-only `flai_check` tool alongside the always-kept narrowing-exempt tools (skill loader, document tools, voice isolation, image-to-SVG and scheduler; the skill body forbids using them to perform actions), which reports the live state of this installation and user-safe steps across 34 topics — including targeted document edits, the voice dialog, session search filters, citations/links, Docling and the code interpreter — in both languages. When a normal chat request fails, a short `🩺` cause and next step are appended to the same error message; API requests and background tasks are skipped. → [HELP.md](docs/HELP.md)
- **Answer language hygiene and private context** — accidental glued foreign-script inserts are stripped from answers while quoted, code and translated text stay intact; identity or small-talk questions do not recite stored personal facts, which remain available when the question actually needs them.
- **MCP servers** — connect external Model Context Protocol servers in the admin panel and their tools become callable, namespaced per server; a server that is down costs nothing.
- **Deep analysis (RLM)** — a reasoning model works through your selected documents and an attached image step by step, with a sandboxed Python executor, sub-model calls, live lookups and a collapsible trace. → [DEEP_ANALYSIS.md](docs/DEEP_ANALYSIS.md)
- **Network diagnostics** — DNS, whois, ping, traceroute, open ports, HTTP/TLS and link speed, each a typed tool that runs one program without a shell. The sidecar is optional, access is granted per user, and every call leaves an audit line. → [NET_TOOLS.md](docs/NET_TOOLS.md)
- **Response styles** — neutral, academic, professional, friendly or funny, switchable in the chat header.
- **Sessions and export** — multiple auto-titled conversations, instant search over titles and messages, groups and pinning, regenerate only the latest answer (🔄) and switch between answer variants (◀/▶) so later messages stay visible, exportable as HTML with embedded media.

### 🎨 Media
- **Image generation** — stable-diffusion.cpp with automatic prompt optimization. → [IMAGE_GENERATION.md](docs/IMAGE_GENERATION.md)
- **Image editing** — upload an image and ask for changes: colors, removed objects, new styles.
- **Video generation — two backends.** LTX-Video 2B (fast, up to 10 s) or Wan 2.2 TI2V 5B (slower, 5 s, better motion; **recommended from 24 GB VRAM**), both from a text or image+text prompt. → [VIDEO.md](docs/VIDEO.md)
- **Music and songs** — ACE-Step 1.5 (MIT) in its own `with-music` container: ask for a song and it writes the lyrics, or hand it your own text; ask for music without words and it renders an instrumental piece. Songs arrive as mp3 with the lyrics under the player, the format and every model parameter are panel settings, and the GPU queue evicts the chat model for the duration. On a CPU host the same `--with-music` flag runs it, with a warning when RAM or disk is tight. → [MUSIC.md](docs/MUSIC.md)
- **Voice isolation** — attach a recording and ask to isolate the voice: music, traffic and other voices go, the speaker's timbre, breaths and laughter stay. The result is an mp3 by default (a panel setting; wav is available) with a player and a download, and the original file is never touched. It is not applied before recognition (measured: the transcript does not improve), is capped at five minutes per request, states how long it will take (seconds on a GPU, about fifteen times the length on the CPU), can be stopped while it runs, and is available through `POST /v1/audio/isolations`. On a song or a dense music mix it can remove part of the voice along with the music. → [VOICE.md](docs/VOICE.md)
- **Stem separation** — attach a song and ask to split it: Demucs returns one archive with `vocals` and `accompaniment`, each an mp3. It is its own optional `with-stems` CPU sidecar (MIT, ~80 MB of checkpoints), takes no GPU lock, and refuses a recording over `STEM_MAX_MINUTES`. → [VOICE.md](docs/VOICE.md)
- **Image to SVG (Unlimited-SVG)** — attach a diagram, chart, screenshot or photo and ask to trace it: the model redraws it as editable SVG with the text kept as `<text>` elements, and the result is a new SVG document you can preview, read and edit. It is an optional `with-svg-trace` CPU sidecar (MIT, 3.8 GB of GGUF) that takes no GPU lock; a small diagram measured 9.5 s. → [SVG_TRACE.md](docs/SVG_TRACE.md)
- **Code interpreter in chat** — ask to analyze a CSV/XLSX, compute over it or build a chart: `run_python` executes pandas/matplotlib/openpyxl code in an optional `with-code-interpreter` CPU sandbox and saves charts and tables as documents. → [CODE_INTERPRETER.md](docs/CODE_INTERPRETER.md)
- **Voice dialog** — open 🗣️ and speak naturally: the panel listens on pause, answers ordinary dialog, time, reminders and FLAI help locally, speaks a style-matched prelude for heavier work and continues in the normal chat queue; the spoken sentence is highlighted. → [VOICE.md](docs/VOICE.md)
- **Follow-up questions about images** — ask about an image already present in the conversation via `view_image`, without attaching it again. → [ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Docling parsing for complex PDF/DOCX** — an optional `with-docling` CPU sidecar (`--with-docling`) extracts structured Markdown with headings, tables and formulas before chunking, falling back to the built-in extractor. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **The assistant can watch a clip** — attach a video and ask what happens or what is said: WeMM-Video 2B (Apache-2.0) reads the frames and the soundtrack together and answers in text. It is the optional `with-video-understand` sidecar (5 GB of GGUF): a 55 s clip measured 10.6 s on the GPU and 35.3 s on the CPU, with a 120 s ceiling for the sidecar. Without it the stills path answers, and an uploaded clip of up to 2 GB is accepted (sent in pieces and stored re-encoded at 768 px). → [VIDEO_UNDERSTANDING.md](docs/VIDEO_UNDERSTANDING.md)

### 🧩 Background tasks
- **Agentic tasks** — a request is planned as steps and executed with checkpoints: web search, document and history search, camera snapshots, image analysis, site study, deep analysis, image/video generation. The planner records its plan as a `write_plan` tool call, a `research` step can search, open pages and refine its own query before answering, and chat always preempts a task. → [TASKS.md](docs/TASKS.md)
- **Depth profile** — `DEPTH_LEVEL` (min | norm | max) sets how many model calls one request may spend; `norm` is the historical behaviour. Editable in the admin panel.

### ⏰ Reminders & scheduled actions
- **Reminders** — ask in chat ("remind me tomorrow at nine") and the assistant stores the sentence and the moment, answers with the concrete time, and delivers it without a model; it also pops up on screen. The list lives in your profile.
- **Scheduled actions** — "every Friday at 16:00 check the logs": a short service run with your tools that never appears in the Tasks tab, refuses to overlap itself and delivers its result to a system chat. When the work is larger than a few rounds it starts an ordinary task titled 🛠️ Scheduler.
- **Recurrence on the wall clock** — once, every N minutes, daily, weekly or monthly; a weekly schedule can name several days, and nine stays nine across a daylight-saving change. → [SCHEDULER.md](docs/SCHEDULER.md)

### 🔎 Search & knowledge
- **Web search** — self-hosted SearXNG metasearch plus optional Tavily, with page-content extraction when snippets are too thin. → [SEARCH.md](docs/SEARCH.md)
- **Document search (RAG)** — PDF, DOC, DOCX, MD, HTML, ODT, RTF, TXT, CSV, JSON, EPUB, XLSX, XLS, PPTX, FB2, XML, YAML, TOML, INI, LOG, EML and images, indexed in Qdrant; every indexed file is guaranteed a slot in the context. RAG answers cite their sources with numbered clickable links (Источник N / Source N) that open the document preview at the cited chunk. **Hybrid search** (vectors + full-text with reciprocal rank fusion, on by default) and an optional **CPU cross-encoder reranker** handle entity questions the vectors miss. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Document folders** — single-level folders in the Documents panel: create, rename and delete (deleting a folder also deletes the documents inside); move documents by button or drag-and-drop; select several at once to move or delete (the bar shows the total size); upload straight into a folder. The same checkboxes feed the Deep Analysis corpus when the 🔬 toggle is on, and the 🔍 search scope mirrors them live (folder, **Unfiled** root, upload dates) with no separate Apply step. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Document sharing** — give another account read-only access to a document (👥): it appears in their library and is searched by their questions, while rename, move, delete and re-sharing stay with the owner.
- **Files the assistant writes** — a report, a table, a letter or a drawing (`.md`, `.csv`, `.json`, `.txt`, `.docx`, `.xlsx`, `.pdf`, `.svg`): an SVG diagram, chart or icon is validated before it is stored and previewed as an image; it can change what it wrote (including targeted edits inside a document — a section, row or cell) and roll the change back. The file is not indexed until you tick the switch on its card. → [DOCUMENTS.md](docs/DOCUMENTS.md)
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
- **Long-term memory** — PostgreSQL-backed notes and typed facts with validity intervals; model extraction in the background, optional CPU FastEmbed/ONNX embedding sidecar, adaptive recall threshold and per-user erasure. → [MEMORY.md](docs/MEMORY.md)
- **Context budgeting** — real token costs, not guesses: long-term memory facts first, then search, then a rolling summary, then history. → [CONTEXT.md](docs/CONTEXT.md)
- **Per-request token counts** — every answer header shows the real output and input tokens. → [ARCHITECTURE.md](docs/ARCHITECTURE.md)

### 🗣️ Voice, camera & web UI
- **Voice messages** — Whisper ASR transcription.
- **Speech synthesis** — Piper (lightweight) or Kokoro (higher quality), selectable at deploy time; male or female voice. → [VOICE.md](docs/VOICE.md)
- **Camera snapshots (optional)** — request a frame from an IP camera and analyse it with the vision model, with per-user permissions. → [CAMERA.md](docs/CAMERA.md)
- **Attachments** — up to 4 images, one document or up to 4 audio items (one voice message plus audio files: 1 voice + 3 files, or 4 files) per chat message. Images appear as thumbnails no taller than the Send button; documents, audio and voice appear as emoji chips. A document is indexed into RAG so the model can answer questions about it; several images are analysed together (compare/group questions); every audio item is transcribed in order and answered. Clipboard paste (Ctrl+V) adds to the queue. → [DOCUMENTS.md](docs/DOCUMENTS.md)
- **Queue visibility** — live position and stage indicators, progress bars, task cancellation, unread markers.
- **Installable PWA and notifications** — the web UI installs as a standalone app on HTTPS or localhost; delivered reminders and finished tasks can show browser notifications (the profile popup has the permission button and optional background Web Push for closed-browser delivery through the browser push service). → [ARCHITECTURE.md](docs/ARCHITECTURE.md)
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
- **Monitoring** — hardware and database overview plus a usage tab: storage, sessions, messages, tasks, tokens, files, documents and internet requests per user over 1 h – 30 d; the repository also ships an optional Grafana dashboard JSON and Prometheus alert rules under `monitoring/` for existing `/metrics` series plus stage-duration and GPU-lock wait histograms. → [MONITORING.md](docs/MONITORING.md)
- **CLI tools** — admin password, upload cleanup, message-format migration, memory migration and maintenance (PostgreSQL). → [DEVELOPMENT.md](docs/DEVELOPMENT.md)

### 🔒 Privacy & security
- 100% local processing; nothing leaves your network except the search services you configure.
- Session auth with password hashing, HttpOnly/SameSite cookies, CSRF on every form, login rate limiting and audit logging.
- Strict per-user isolation of sessions, messages, documents and camera access.
- Redis queue tasks are HMAC-signed; file paths are validated for traversal; all markdown HTML is sanitized with DOMPurify.
- Every URL that leaves the app passes an SSRF guard (no private, loopback, link-local or CGNAT addresses).

## 🏗 Architecture Overview

This section is for readers who want to know how FLAI works inside; you do not need it for normal use.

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
          ── Whisper · Piper/Kokoro · SearXNG/Tavily/Crawl4AI · FastEmbed
```

The rules that matter most:

1. **GPU work is strictly serialized.** Every GPU task takes the single `_gpu_lock`; after each one, all llama.cpp models are unloaded, the video pipeline is released and the CUDA cache is flushed.
2. **Degradation happens before loading.** `compute_llamacpp_config()` reduces `n_gpu_layers` until the model fits; if it does not fit even on CPU, the task fails with an error instead of an OOM crash.
3. **Retrieval never generates.** The fast worker only retrieves. Answers are produced by the reasoning model on the slow worker.
4. **Routing is always the LLM.** No keyword lists, no pattern matching, no hardcoded queries.

Details: [ARCHITECTURE.md](docs/ARCHITECTURE.md) · [VRAM_MANAGEMENT.md](docs/VRAM_MANAGEMENT.md).

## 🧭 Types of Requests & Search Mechanisms

This is a technical reference for developers and advanced users; for everyday use you can skip it.

Every message is classified by the router model into one of these categories. The category decides what runs before the answer and what context is injected into the prompt.

| Category (marker) | Route | What runs | Injected into the prompt |
|---|---|---|---|
| `[-RAG-]` | **Document search** | Vector search in Qdrant (embeddings + score filter) | RAG chunks + long-term memory facts + session summary + history |
| `[-SEARCH-]` | **Web search** | Tavily first (per-user key), then SearXNG (parallel fetch, text extraction) | Web results (~30% of the budget) + long-term memory + summary + history |
| `[-HISTORY-]` | **History search** | Ranked PostgreSQL full-text search across prior sessions | History fragments + long-term memory + summary + current session |
| `[-REASONING-]` | **Complex reasoning** | The reasoning model directly, no external data | long-term memory facts + summary + history |
| `[-REASONING-WEB-]` | **Reasoning with fresh data** | Web search → reasoning over the results | Web results + long-term memory + summary + history |
| `[-CRAWL-]` | **Deep site study** | Crawl4AI crawls the site → replaces the domain document → indexes it → reasons over the corpus | Crawled pages as `## <url>` sections (budget-capped) + long-term memory + summary + history |
| `[-CAMERA-]` | **Camera snapshot** | Room-snapshot API grabs the current frame; the vision model analyses it | Snapshot description + long-term memory + history |
| `[-REMEMBER-]` | **Remember a fact** | Model extraction in the background into PostgreSQL memory | — (writes to long-term memory) |
| `[-IMAGE-]` / `[-VIDEO-]` | **Media generation** | stable-diffusion.cpp (images, and Wan video) / LTX-Video in their own GPU containers | — (no LLM context) |
| `[-NET-]` | **Network diagnostics** | One typed `net_*` tool through the sidecar (dig, whois, ping, mtr, nmap, iperf3) — no shell | Tool result + long-term memory + history |
| `[-SCHEDULE-]` | **Reminder or scheduled action** | Ordinary chat with `schedule_reminder` / `schedule_action` | The tool's confirmation naming the stored moment |
| `[-WRITE-]` | **Create a document** | Ordinary chat with `write_document` | The tool's confirmation naming the file |
| `[-VOICE-]` | **Isolate a voice from a recording** | Ordinary chat with `isolate_voice` over the attached audio | Audio message with the cleaned file, a player and a download |
| `[-MUSIC-]` | **Song or instrumental music** | Ordinary chat with `generate_music` (lyrics are optional: empty means instrumental) | Audio message with the player, the lyrics and the file |
| `[-HELP-]` | **Smart help** | Ordinary chat with the bundled `flai-help` skill and the read-only `flai_check` tool | The tool's live findings and the localized how-to steps for the topic |
| `none` | **Chat with tools** | Multimodal model + native tool calling | Tool results + long-term memory + history |

**How it behaves in practice:**

- RAG, web and history search are mutually exclusive — one search mechanism runs per request.
- A message with **one** link asking about that page («what is this project <URL>») is ordinary chat: the `read_page` tool opens it. Deep site study is only for explicit whole-site requests.
- The router decides the **action time** first: requests about the past («we watched», «you showed earlier») go to history search, while camera/image/video categories only cover actions to perform now.
- Classification sees a small **session micro-context** — the last few real messages plus up to two long-term facts — so «did we look at the camera images?» is answered from history instead of triggering the camera again.
- Tool calls in `none` mode run on the fast worker and stream their progress live.
- There is no hardcoded keyword routing anywhere in the code.

Full routing prompt and stage labels: [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 📋 System Requirements

Not sure whether your computer is suitable? An NVIDIA graphics card with 8 GB of video memory or more is the recommended way to use GPU mode. AMD and Intel cards are an experimental option (see the note below). Without a supported graphics card, CPU mode works everywhere — it is simply slower.

### Two deployment modes

- **GPU mode (NVIDIA, CUDA 12.2+)** — the recommended and tested GPU path. The whole stack runs on CUDA builds with the NVIDIA Container Toolkit.
- **CPU-only mode** — the same feature set with no GPU. Everything is slower, so image and video generation automatically downscale to stay inside their time budget.
- **AMD and Intel GPUs (Vulkan, experimental)** — the core runs through Vulkan, but this path has not been tested on real AMD or Intel hardware yet; details in the warning below.

> ⚠️ **AMD and Intel GPUs are experimental.** `docker-compose.gpu-amd.yml` and `docker-compose.gpu-intel.yml` (`./deploy.sh --gpu-nvidia`, `--gpu-amd` / `--gpu-intel`) run llama.cpp on Vulkan (`services/llamacpp/Dockerfile.vulkan`). Those two files have never been run on real AMD or Intel hardware — only NVIDIA and CPU are tested in this project — and on them image generation, video and speech recognition stay on CPU, while Wan is refused. For a guaranteed result use GPU mode on NVIDIA or CPU-only mode.

### Hardware tiers

| Component | Minimal | Moderate | Full | Workstation | CPU-only |
|-----------|---------|----------|------|-------------|----------|
| **GPU VRAM** | 8 GB | 12 GB | 16 GB | 24+ GB | — |
| **RAM (minimum)** | 16 GB | 24 GB | 32 GB | 32 GB | 16 GB (24 GB with media) |
| **RAM (recommended)** | 24 GB | 32 GB | 32 GB | 48 GB | 48 GB |
| **CPU** | 4+ cores | 6+ cores | 6+ cores | 8+ cores (12 recommended) |
| **Storage** | 60 GB | 100+ GB SSD | 150+ GB SSD NVMe | 200+ GB SSD NVMe |

> **Qwen4 and RAM.** The default universal model on 16 and 24+ GB cards is Qwen4 GSQ-RCO IQ3_XXS. It keeps its **10.7 GiB per-layer n-gram table** in system RAM (`-ot per_layer_token_embd.weight=CPU`), so those tiers bring **32 GB of RAM**. The 14.5 GiB transformer is what leaves room for 128K on a 16 GB card (twelve expert layers offloaded, measured 15 392 MiB at 102.5 t/s) and 256K on a 24 GB card (every layer on the GPU). A GPU host with only 24 GB of RAM keeps the Qwen3.6 tier; a 12 GB card keeps Qwen3.6 Q2_K_XL at 24K, because Qwen4 there would need nineteen expert layers in RAM plus the table.

> **Tip: for long-context and coding tasks use a context window of at least 64K (128K and above recommended).** The defaults are 256K on 24+ GB cards (Qwen4, every layer on the GPU), 128K on 16 GB (Qwen4 with twelve expert layers in RAM, 15 392 MiB measured), 24K on 12 GB, where about 10 % of the layers stay in RAM, and 4K on 8 GB. `VRAM_FIT_PERCENT=95` is what makes the 128K and 256K windows fit; a host with a desktop on the same card can lower it in Admin → Settings.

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
| 24+ GB VRAM, 32+ GB RAM | one model | Qwen4-35B-A3B GSQ-RCO IQ3_XXS + mmproj | 256K, every layer on the GPU (~21 GB VRAM), ~120 t/s (estimate) |
| 16 GB VRAM, 32 GB RAM | one model | Qwen4-35B-A3B GSQ-RCO IQ3_XXS + mmproj | 15 392 MiB at 131 072 with 12 expert layers in RAM, 102.5 t/s |
| 12 GB VRAM | one model | Qwen3.6-35B-A3B UD-Q2_K_XL + mmproj | 24 576 tokens, ~10 % of the layers in RAM (Qwen4 there needs 32 GB of RAM and 19 layers) |
| 8 GB VRAM | two models | Qwen3VL-4B + Qwen3.6-35B-A3B Q2 | 4 096 tokens (offload-heavy); 72.6 t/s small / 31 t/s unified |
| CPU, 15+ GB RAM | one model | Qwen3.6-35B-A3B UD-Q2_K_XL + mmproj | 17.6 t/s, 8K / 16K / 32K window by RAM (15 / 22 / 30 GB) |
| CPU, under 15 GB RAM | two models | Qwen3VL-4B + gpt-oss-20b-mxfp4 | 15.4 t/s for the reasoning model |

**Why the split.** A single model removes the swap the pair pays on 16 GB: the two models cannot be
resident together (8 642 + 13 048 MB on a 16 311 MB card), so every reasoning answer reloads 11.7 GB
— measured at 14 s. The 16 GB default is Qwen4 GSQ-RCO IQ3_XXS: one 14.5 GiB transformer holds
128K with twelve expert layers in RAM at 102.5 t/s (and 256K on a 24 GB card with every layer on the
GPU), while Qwen3.6 remains the fallback where the 10.7 GiB table does not fit in RAM. On 8 GB the unified model has to keep part of its weights in RAM and runs at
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
| **Memory embeddings** (`with-slm`, on by default) | ~0.6 GB (measured 591 MiB, 1 GiB limit) | — | CPU ONNX embeddings; the PostgreSQL memory store is built in and works lexically without this sidecar. Image ~1 GB; the sidecar adds ~2 GB to the deploy disk estimate (the old SuperLocalMemory image was ~10.6 GB); `--without-slm` omits it |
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
| Long-term memory (PostgreSQL) | ✅ CPU | ✅ CPU | ✅ CPU | ✅ CPU |

Measured throughput for the default stack and every candidate model: [BENCHMARKS.md](docs/BENCHMARKS.md).

### Software prerequisites

- Linux server, Docker Engine ≥ 20.10, Docker Compose ≥ 2.0
- **NVIDIA GPU mode (recommended):** NVIDIA drivers + NVIDIA Container Toolkit, GPU with 8 GB+ VRAM
- **AMD/Intel GPU mode (experimental):** Vulkan drivers, same VRAM tiers; see the warning above
- **CPU-only mode:** plain Docker, no GPU tooling — works on any Linux host
- Internet access is needed once, for model downloads — after that FLAI works fully offline

### CUDA driver compatibility

`deploy.sh` reads the host driver and selects matching images. **Minimum supported CUDA version: 12.2 (driver 525.60.13+).**

| CUDA version (driver branch) | Images | Notes |
|------------------------------|--------|-------|
| ≥ 13.0 | CUDA 13.0.1 + `llama-swap:v284-cuda13-b13499` | Standard |
| 12.8 – 12.9 | CUDA 12.8.1 (Ubuntu 24.04) | Standard |
| 12.6 – 12.7 | CUDA 12.6.3 (Ubuntu 24.04) | NVIDIA image requirements disabled (`NVIDIA_DISABLE_REQUIRE=1`) |
| 12.4 – 12.5 | CUDA 12.4.1 (Ubuntu 22.04) | NVIDIA image requirements disabled (`NVIDIA_DISABLE_REQUIRE=1`) |
| **12.2 – 12.3 (min)** | CUDA 12.2.2 (Ubuntu 22.04) | NVIDIA image requirements disabled for all GPU services (`NVIDIA_DISABLE_REQUIRE=1`) |

llama-swap is pinned on purpose: it changed its config format in v243, and a floating tag then breaks fresh deployments. The pinned v284 images bundle llama.cpp b13499. Below 12.2 the script refuses GPU mode and falls back to CPU-only.

Deployment problems: [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) · auto-fit details: [VRAM_MANAGEMENT.md](docs/VRAM_MANAGEMENT.md).

## 🚀 Quick Start

> 💡 For NVIDIA GPU acceleration you need the **NVIDIA drivers** and the **NVIDIA Container Toolkit**. AMD and Intel cards use an experimental Vulkan mode (see the note in System Requirements); without a supported card, CPU mode works everywhere.

### 🤖 Deploy with an AI agent

Point an agent that can read files and run shell commands at this repository and at
your server: it detects the hardware, asks about the optional services, runs
`./deploy.sh`, downloads the models and verifies the result. The procedure is kept
in this repository — [`.opencode/skills/deploying-flai/SKILL.md`](.opencode/skills/deploying-flai/SKILL.md) —
so the same steps work for any agent, not one particular tool.

### Option A — one command (recommended)

**What you need:** Linux with Docker Engine and Docker Compose (the supported path), at least 60 GB of free disk space for the base installation, and internet access for the first run. GPU acceleration is optional: with an NVIDIA card and the NVIDIA Container Toolkit the script uses GPU mode automatically; AMD and Intel cards use an experimental Vulkan mode; without a supported card add `--cpu`.

You do not need to edit any configuration files. The script checks Docker and your hardware, creates `.env` with secure passwords, pulls the ready-made service images from GHCR (`ghcr.io/barval/...`) or, if they are unavailable, from the Docker Hub mirror (`docker.io/barval/...`), downloads the default models for your hardware and starts FLAI. To build the images locally instead, add `--build`.

Useful options:
- `--download-models` (or `--models=auto`) downloads only the default model set for your hardware. `--models=none` (also accepted as `--no-models`) skips the download and lets you pick models later in **Admin → Model Hub**; a non-interactive run defaults to `none`, an interactive run asks.
- `--with-...` adds optional features; the memory embedding sidecar is on by default and `--without-slm` skips it. You can start with the base command and add more later; the examples below show the combinations that are commonly used.
- `--cpu` is for computers without a graphics card (or when you prefer CPU mode).
- `--skip-disk-check` ignores the disk-space estimate. It is meant for updates that already have most of the files on disk; both numbers are printed either way.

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

# + stem separation (Demucs, MIT) — vocals / accompaniment, CPU
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-music --with-stems

# + image-to-SVG tracing (Unlimited-SVG, MIT) — CPU sidecar, ~4 GB of weights
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-music --with-svg-trace

# + Docling structured PDF/DOCX extraction and the run_python sandbox (CPU sidecars)
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-music --with-svg-trace --with-docling --with-code-interpreter

# + video understanding (WeMM-Video 2B, MIT) — ~5 GB of weights, GPU or CPU
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-music --with-svg-trace --with-video-understand

# + long-term memory, + web search, + site crawler, + network diagnostics
./deploy.sh --download-models --with-image-gen --with-voice-piper --with-rag \
  --with-video --with-slm --with-search --with-crawler --with-net-tools --with-music \
  --with-stems --with-svg-trace --with-video-understand

# Run the test suite after deployment
./deploy.sh --download-models --with-image-gen --run-tests
```

**After installation**, set an administrator password and open `http://localhost:5000`:

```bash
docker exec flai-web flask admin-password 'YourStrongPassword'
```

Log in as `admin` with that password. On first launch you can check the models in **Admin → Models** and create user accounts in **Admin → Users**.

No NVIDIA graphics card, or don't want to try the experimental AMD/Intel mode? Add `--cpu`: the CPU configuration is chosen automatically. Everything works, just slower; music generation on CPU needs about 15 GB of RAM and takes several minutes per song. Switching between GPU and CPU later does not require rebuilding — both image variants are tagged separately and can stay on disk.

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
pulls the prebuilt images for the new version (GHCR, then the Docker Hub mirror, then a
local build as the last fallback) and restarts the stack with `up -d`. With `--build` it
compiles every service image locally instead. `docker compose up -d` alone is not an
update: it restarts the old images.

An existing `.env` is never rewritten, and a run without the original flags no longer
switches the optional services off — pass `--strict-stack` when turning services off
is what you mean.

Each successful update records the previous image tag. `./deploy.sh --rollback` starts
that previous tag again after taking a mandatory pre-rollback PostgreSQL backup; it never
rolls the database back silently, so if the newer schema is unreadable by the previous code,
restore the printed backup explicitly. The admin panel has an explicit **Check for updates**
button (no background polling).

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

> 💡 By default the compose command pulls the ready-made images. If you want to build them from source, add `build` to the command (`docker compose ... build`); the first stable-diffusion.cpp build takes a long time, later builds reuse the cache.

Set the admin password and open the instance:

```bash
docker exec flai-web flask admin-password YourSecurePassword123
```

Then log in as `admin` at `http://localhost:5000`:

1. **Admin Panel → Models** — confirm the multimodal, reasoning and embedding models; adjust parameters if needed. A context window that would not fit the RAM/VRAM budget is rejected on save, and a background test load (dry-load) rolls the configuration back if loading fails.
2. **Admin Panel → Users** — create accounts and assign service classes and camera permissions.
3. **Send your first message** — the router picks the subsystem. Attach a document, an image or a voice message to see the other paths.

### Configuration

Most settings — models, users, backups, branding, cameras and many limits — are changed in the web admin panel, without editing files. Advanced settings live in the `.env` file: timeouts, memory limits, search keys, API limits and optional profiles. The complete reference with defaults is in [CONFIGURATION.md](docs/CONFIGURATION.md).

### You're ready

Chat and reasoning · image analysis · image generation and editing · video generation · voice messages and spoken answers · document search · web search and site reading · deep analysis · long-term memory · camera snapshots · chat export · backups · the `/v1` API.

## 🛠 Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow, the code layout, the test commands and the project's hard rules. In short: fork, branch from the current version branch, keep changes surgical, and open a pull request.

## 🙏 Acknowledgments

- [@Andrey-1](https://github.com/Andrey-1) — extensive testing and valuable feedback
- AI and media projects: llama.cpp, llama-swap, stable-diffusion.cpp, LTX-Video, Wan 2.2, Qdrant, SearXNG, Tavily, Crawl4AI, Whisper, Piper, Kokoro, FastEmbed, ACE-Step 1.5, Demucs, Unlimited-SVG, WeMM-Video 2B and Inworld Voice Isolator — and everyone who contributes to them
- Command-line tools: FFmpeg, Poppler, nmap, mtr, iperf3, BIND (dig), whois, traceroute, netcat, curl and iputils
- Key libraries: Flask, Werkzeug, Flask-Babel, Flask-Limiter, Flask-WTF, gunicorn, gevent, requests, python-dotenv, PostgreSQL (psycopg2), Redis, qdrant-client, Pillow, trafilatura, pymorphy3, pendulum, pytz, pdfplumber, reportlab, python-docx, openpyxl, xlrd, python-pptx, olefile, ebooklib, odfpy, striprtf, python-magic, gguf, networkx, tree-sitter, tree-sitter-javascript, vtracer, flasgger (Swagger UI), marked and DOMPurify
- Models: Qwen (Qwen3VL, Qwen3.6, Qwen4), bge-m3, bge-reranker-v2-m3, Flux.2 Klein, Z-Image-Turbo, LTX-Video, Wan 2.2, gpt-oss and ruAccent, plus the weights of ACE-Step, Demucs, Unlimited-SVG and WeMM-Video — hosted on Hugging Face

## 📄 License

MIT License — see [LICENSE](LICENSE).

---

<br>
<div align="center"> Made with ❤️ for the local AI community</div>
