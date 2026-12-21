# Roadmap

Planned and in-progress work for FLAI. Recent delivered work is recorded in [../CHANGELOG.md](../CHANGELOG.md); what each subsystem does *today* is documented in the file that owns it (see the Documentation Map in [../AGENTS.md](../AGENTS.md)).

This list is not a commitment. Items move when their priority changes, and an item may be dropped if it turns out not to be the right approach.

## 🔄 In Progress

**v14.3 is open on 2026-12-21.** The line starts with automatic PostgreSQL
major-version migration in `deploy.sh`/`deploy-ru.sh` (backup, old-volume
archive, fresh volume, restore) and a three-row document card layout (name and
delete icon, date/time/size/processing duration, embedding model and share,
graph, versions, move and index controls). It also adds follow-up questions
about images already in the conversation: the `view_image` tool reads user
attachments, camera snapshots and generated images on the active branch by a
stable id, with router/kernel rules that treat image follow-ups as ordinary
chat, localized `view_image` status labels, and a fix that keeps the kernel's
narrowed tool selection on web turns instead of exposing every generator.
Remaining v14.3 plan items — Docling parsing for complex documents and a chat
code interpreter — stay below under Next release plan.

**v14.2 was signed off on 2026-12-20.** The line carries clickable RAG source
citations, instant search with session groups and pinning, the installable PWA with
browser notifications and optional background Web Push, the observability pack with
stage-duration and GPU-lock wait metrics, the admin update check and
`deploy.sh --rollback`, latest-answer regeneration and variant
branches that keep the following tail visible, targeted document edits, and the
answer text hygiene and private-context fixes. The delivered work is in
[../CHANGELOG.md](../CHANGELOG.md); the research verdicts recorded during the line
(Ming-Image, WeMM-Video, OmniEVIE, the Qwen4 PLE table) stay in the planned list
below.

## 📅 Planned

- **llama.cpp, llama-swap and the Qwen4 MTP files** — the runtime pin moved in v14.2 to `llama-swap:v284-cuda13-b13499` (llama.cpp b13499), with deploy scripts and the Vulkan Dockerfile aligned to the same build. Remaining: the updated Qwen4 MTP model weights and a separate measurement of MTP acceptance remain open.

- **A second serving engine: BigMoeOnEdge and the alternatives (research)** — one
  item for every engine that could serve FLAI beside llama.cpp + llama-swap, with
  BigMoeOnEdge as the concrete candidate. It is Apache-2.0, built on llama.cpp's
  public API (the serial streamer needs no fork; only the optional `--overlap` carries
  a ~25-line hook), keeps the weights every token reads and the hottest experts in
  VRAM/RAM and streams the rest from flash, so a MoE model larger than the machine
  still runs; it ships `bmoe-server`, an OpenAI-compatible endpoint with tool calls,
  reasoning, `mmproj` vision and the llama-server routes its clients read (`/health`,
  `/props`, `/tokenize`, `/detokenize`). The same review covers Strata, PolyStrata and
  the rest (OpenAI-compatible serving in containers, the low-VRAM throughput they claim
  on 8 GB cards, multimodal and embedding support, model formats, licensing and
  maintenance risk).

  **Checked 2026-12-06, against v0.52.0 (released 2026-12-04):**
  - Published same-card numbers: Qwen3.6-35B-A3B Q4 at 99–102 t/s on 12 GB + 61 GB
    RAM, Qwen3.8-Flash-Next 125B Q2 (66 GB) at 19–21 t/s on 16 GB + 32 GB RAM, and
    156 t/s with the model whole on a 24 GB card; `--mtp` adds about 25 % on the
    12 GB runs.
  - One model and one turn at a time; no embeddings or reranking, `/infill`, LoRA or
    slot save/restore, so RAG embeddings would stay on llama.cpp.
  - `--auto` plans VRAM/RAM/flash itself, which competes with `ResourceManager` and
    `ensure_vram_for`; the server exposes `/api/session/load|unload` but no `/running`,
    which the current gate reads.
  - Its pinned llama.cpp is from 2026-11-05, before `qwen4` (b12973, 2026-12-03), so
    the shipped binary cannot load the default model; FLAI's previous b12407 refused
    it with `unknown pre-tokenizer type: 'qwen4'`.
  - Its own limitations page names the Qwen4 `per_layer_token_embd` table: it is not
    an expert tensor, stays mmap'd and costs page faults on kilobyte reads — not
    measured on a device, while FLAI already offloads that table to RAM (`-ot`) and
    measures 122 t/s on the reference card.
  - Streaming does not help a model that fits, and on 16 GB most of FLAI's models fit.

  **Verdict:** no-go as the main backend now. A bounded experiment is worth one spike
  only after the pinned llama.cpp passes b12973, and only for a >RAM model (125B Q2 at
  19–21 t/s — background tasks, not chat), with an adapter for the VRAM gate and a
  `/running` shim. What would change the verdict: a release built past b12973, one
  measured run of the default Qwen4 on this card, and evidence that the mmap'd PLE
  table is not the bottleneck.

- **Long-term memory with facts in it** — v13.4 found and fixed the reason typed facts never
  appeared: the parser required a `confidence` field the rules never asked for, so a correct fact
  the model had extracted was dropped four times out of six. With that fixed, the remaining
  obstacle is material, and it is now measured: the installation's 116 user messages contain no
  statement of a durable personal fact — the history is test and demo traffic (weather, camera
  checks, media prompts). Next: a conversation that actually says something about the user, or a
  labelled set built from one; `memory-eval` has nothing to score until then.
- **A classifier that could replace the request kernel** — the zero-shot probe is
  measured and parked: `laya-multilingual` scored 0.31–0.39 on the intent set
  against the kernel's 0.89–1.00, and the vendor's own fine-tune reaches 0.766 on
  its benchmark. Next: a few hundred labelled queries, a trained head or a
  fine-tune, and the hybrid rule (confident → fast path, unsure → kernel) only if
  it clears the kernel on our own cases.
- **Multi-platform GPU support** — first iteration shipped in v13.0: the compose stack is split into a
  shared base plus per-vendor entry files, llama.cpp has a Vulkan image, `GpuInfo.accelerator` separates
  "a GPU" from "CUDA", AMD VRAM is read from sysfs and Intel from its Vulkan heaps, and the deploy scripts
  take `--platform`. Still planned:
  - **Vulkan path for image generation — implemented, NOT VERIFIED on hardware.** `sd_wrapper` now
    resolves the backend to `cuda` / `vulkan` / `cpu`, confirms a Vulkan device with `sd-cli
    --list-devices` instead of assuming one, and keeps the CUDA-only switches (`--rng cuda`,
    `--diffusion-fa`, the offload levels) off a Vulkan device; `modules/sd_cpp.py` gates on
    `GpuInfo.accelerator` instead of `cuda_detected`, and the AMD and Intel compose files build and run
    `flai-sd_cpp:vulkan`. What is left is one measurement on an actual AMD or Intel card: a generated
    image and its VRAM peak. Until then the AMD/Intel stacks are experimental by their own admission.
  - **GPU video and speech recognition on AMD/Intel** — LTX-Video needs a ROCm/SYCL PyTorch base and the
    Whisper `-gpu` image is CUDA-only.
  - **Real-hardware verification** of the AMD and Intel files; this project has NVIDIA and CPU only.

- **SenseNova Loop 9B — parked until upstream llama.cpp merges it** — measured 2026-12-04 (see
  `BENCHMARKS.md`): the file declares `sensenova_loop`, the measured build b12407 has no such
  architecture, support is an unmerged pull request, and the best published fork number is 18–21 t/s
  on an 8 GB card against 72.6 t/s for the incumbent there. What would unpark it: the architecture
  merged with a CUDA kernel path, plus one `llama-bench` run on this card.

### Next release plan (v14.3+)

Ordered development plan for the following release lines. Each item still needs a license check
and a measurement on the reference hardware before implementation; the release numbers are targets,
not commitments.

- **v14.3 — complex documents and a code interpreter.**
  - **Docling document parsing (optional CPU sidecar)** — convert complex PDF and DOCX files into
    Markdown that preserves heading hierarchy, tables and formulas (LaTeX), then feed that into the
    existing structured chunking and Qdrant. Keep the current `pdftotext`/`pdfplumber` and VLM OCR
    path as a fallback. Verify Docling's model licenses and image size, measure CPU/RAM cost, and
    compare retrieval and answer quality before and after on a set of complex PDFs. Marker is not
    adopted until its code and model licences are verified.
  - **Code interpreter in chat** — a separate containerized sandbox (not the RLM AST sandbox, which
    forbids imports and file access) with pandas, matplotlib and openpyxl, a per-user workspace, no
    network and no root, CPU/RAM/time limits, per-user quotas and an audit trail. Run it on the CPU
    lane without `_gpu_lock`; return charts and tables as documents through the existing write
    pipeline. Cover CSV/XLSX analysis, chart generation and verification of generated scripts.

- **v14.4 — streaming voice.**
  - **Voice dialog, stage 1** — client-side VAD and push-to-talk, chunked transcription, reuse of
    sentence-level TTS (`chat-tts.js`), barge-in and cancellation. Full duplex remains a later
    stage after latency and echo measurements.
  - **Voice cloning (optional/research)** — CosyVoice 2 or F5-TTS as an optional sidecar only after
    checking code and weight licences, hardware budget and consent/abuse policy; not part of the
    first voice milestone.

- **v14.5+ — optional media.**
  - **3D asset generation (`with-3d` profile)** — TripoSR (or SPAR3D after its weight licence is
    verified) as a sidecar behind `_gpu_lock` and `ensure_vram_for`, producing `.glb`/`.obj` with a
    locally vendored `model-viewer` preview in chat/documents. On a 16 GB card the task will evict
    the chat model while it runs. TRELLIS.2 stays a research candidate for 24 GB+ cards only.

- **Research candidates (no release commitment).**
  - **ColPali / ColQwen2 page-image retrieval** — late-interaction multi-vector search does not fit
    the current single-vector Qdrant collections without a schema and ranking change. Run a POC
    only after collecting a page-image/diagram test set and comparing it with the existing dense +
    BM25 pipeline.
  - **GraphRAG with community summaries or PPR** — the graph retrieval stage already exists behind
    `GRAPH_RAG_ENABLED=false` and measured neutral on answer quality. Evaluate community summaries
    and Personalized PageRank on a set of cross-document questions before integrating either one.
  - **TalkingHead 3D avatar (MIT, browser JavaScript class)** — study whether a real-time
    lip-syncing 3D avatar fits the voice dialog UI and the optional 3D profile. TalkingHead renders
    through Three.js/WebGL, plays a GLB avatar with a Mixamo-compatible rig and ARKit/Oculus viseme
    blend shapes, and supports moods, gestures and animated emojis; the class repository is MIT,
    but the example avatars and some animations are non-commercial and cannot be redistributed, so
    the prototype needs a project-owned or CC0 rigged avatar. The built-in lip-sync languages do
    not include Russian, and existing Piper/Kokoro MP3 output has no word timestamps, so the study
    must check either a Russian viseme module or audio-driven viseme detection (`HeadAudio`), local
    vendoring of the modules without a CDN, and whether a voice-chat avatar is worth the browser
    WebGL cost. A generated TripoSR mesh is not a rigged humanoid and does not replace a rigged
    avatar asset. Research spike only: a throwaway web prototype on a synthetic reply, then decide.

### Follow-ups from the 2026-12-20 review

The review suggestions and their follow-ups were implemented in v14.2 (see CHANGELOG):
RAG source citations, session search/groups/pinning, the observability pack with
per-stage and GPU-lock metrics, the installable PWA with local and optional background
Web Push notifications, the admin update check plus `deploy.sh --rollback`, latest-answer
regeneration and variant branching, and targeted edits inside a document. Remaining larger
follow-ups:

- **A bundled push relay for offline networks** — the optional Web Push sends through the
  browser vendor's push service (requires outbound internet); a self-hosted relay or Web
  Push transport that works on an isolated LAN remains a separate design.
- **Branch management extras** — renaming/deleting a branch as a unit or comparing two
  variants side by side is not part of the first message-tree cut.

### Candidates from the v13.8 review

Recorded from the backlog review that opened v13.8. Each entry is a candidate, not a commitment; the measurements quoted are the ones already in this repository, and a number that is not here has to be measured before it is written down.

- **Scheduler: an e-mail or bot channel, when there is somewhere to test it** — decided 2026-12-04: the signed webhook is the only external channel in v13.8 and the other two are not half-built. Both need what this machine cannot supply — an SMTP account with a mailbox, or a bot token with a chat — and an untested channel fails silently the first time somebody relies on it. The seam is `app/scheduler_webhook.py:notify()`; picking the work up needs that destination, not just a decision.
- **A kernel evaluation set grown from traffic** — v13.8 replaced the 47-case seed with 276 cases (≥10 per intent in both languages, confusion matrix via `--matrix`, misses via `--misses`; measured intent 0.953, 0 false tools). What is missing is provenance: every case is authored, and one captured conversation is worth ten invented ones. Next: label a week of real requests, especially the boundary between an analysis and a search, and between a drawing that is a document and one that is a picture.
- **One measurement on an 8–12 GB card** — the rule and the Bonsai 2.5 verdict are now written in `BENCHMARKS.md` and the candidate stays unadopted: 44.6 t/s (`Q2_0`) and 89.8 t/s (MTP) were measured on a 16 GB card against 117.4 t/s for Qwen3.6-35B-A3B, while the only tier where the default does not fit is 8–12 GB and no card of that class exists here. What would settle it is the same file with vision, at the tier window, on such a card.

### Integration candidates to investigate (v13.9+)

Recorded 2026-12-06 from the user's list. Each is a research candidate, not a commitment; none has been measured on this hardware, so nothing is described as supported until a benchmark and a live run exist.

- **OmniEVIE-4B (Tencent, Apache-2.0, late November 2026)** — an open multimodal embedding and semantic-retrieval model (Evidence-Vector-Informed Embedding) from the IMA Product Center and Youtu Lab. What to check: whether it can replace or augment the current `bge-m3` embedding half of RAG; its vector dimension and multilingual (Russian) quality; its VRAM at the production window; whether it ships a usable inference path (GGUF, ONNX, or a sidecar) because FLAI's embedding entry is llama.cpp — **checked 2026-12-09:** it is a `sentence-transformers` late-interaction (ColBERT, multi-vector) retriever based on Qwen3.5-4B, and a GGUF exists, but a multi-vector index does not fit FLAI's single-vector Qdrant collections without a schema and ranking change; and how it scores on the existing retrieval set (`docs/RAG_EVAL.md`). Integration point: `modules/rag.py` / `app/llama_swap_config.py` or a new sidecar, keeping the per-user collection layout unchanged.
- **Ming-Image-0.2-Design (InclusionAI / Ant Group, MIT)** — an open image model for graphic design and text inside the image. **Checked 2026-12-09:** the repository is 52.9 GB across an mllm + connector + transformer + vae pipeline, served by custom diffusers code; a 16 GB card cannot hold it and the low-VRAM route is third-party ComfyUI quants FLAI does not run. It needs a 24 GB+ card and a diffusers sidecar before the Cyrillic comparison is worth a run. What to check: Cyrillic and mixed-language text quality, the VRAM footprint against the current SD backend (`z_image_turbo`), output resolution, and whether it runs offline on the reference card. Integration point: `modules/sd_cpp.py` or a sibling sidecar behind the same image task contract; the chat and `/v1/images/generations` surfaces must not change.
- **AlphaAnything (ByteDance and Tsinghua University researchers)** — a framework that adds an alpha channel (transparent background) to existing RGB image models. What to check: how it attaches to the current SD pipeline, whether the alpha is clean enough for logos and icons, its cost, and its license (not stated in the source). Integration point: a post-processing step for `sd_cpp` images or a sidecar; the output should be a PNG with alpha, and the generated-file flow must keep the name/format contract.

- **LookAtMyQuant (MIT), a KL-driven quantization compiler with its own runtimes** — checked 2026-12-11 against v0.7.0. The compiler measures what compressing each tensor does to the output (KL against the full-precision model) and then spends a byte budget where it costs least. Two things could serve FLAI, and they carry very different risk. **First, `gguf_compiler.py`:** it runs the same measure → allocate → build cycle over llama.cpp's own tensor types (`prepare` → `measure` → `llama-quantize` with a `--tensor-type` override per tensor), so the result is an ordinary GGUF that runs in the pinned build — a better mixed-type recipe at the same file size, exactly what the 8/12/16 GB tiers need, and no new runtime. **Second, its published checkpoints:** an 11.8/14.0 GB Qwen4-35B-A3B pack claims near-BF16 quality where the 16 GB seed (at the time of this check a 13 GB Q2 file; now Qwen4 GSQ-RCO IQ3_XXS), but it needs the `lamq` runtime and its own pack format, not GGUF. That runtime is OpenAI-shaped (`/v1/chat/completions`, `/v1/models`, `/health`, `/tokenize`, streaming, `reasoning_content`, tool calls `auto|none`) and single-sequence, which suits a serialized GPU queue, but it has no `response_format` (the kernel already falls back to its text parser), no embeddings (those stay on llama.cpp), no `/props`, no hot model switch, and vision only for Qwen4. Against adoption now: the compiler wants `torch==2.14.0` and a CUDA llama.cpp checkout on an H100-class card (5–8 GPU-hours per model); the CUDA kernels are tuned per GPU and this host's RTX 5060 Ti (SM 120) is untested; 67 GB of free disk is tight for the 20 GB Compact editions; the Sentinel monitor runs on the MLX runtime only, so it cannot run on an NVIDIA host at all; and every benchmark number is the author's own. **Next:** one bounded spike — `gguf_compiler.py` on SmolLM2-360M, then the 8 GB seed, comparing KL and perplexity at equal bytes against the shipped mix; only if the gain is real, one `lamq serve` probe of the 11.8 GB Qwen4 pack with tools and streaming on this card. Check each checkpoint's weight licence before anything ships.

Before any of these becomes a plan item: verify the license, measure VRAM and latency on the reference card, run one real request with the real output format, and record the result in `BENCHMARKS.md`/`ROADMAP.md`.

## Documented behaviour worth knowing

These are not roadmap items — they are current behaviour that surprises people often enough to be worth stating here:

- **One task at a time on the GPU.** FLAI serializes every GPU task behind a single lock and cleans VRAM between them. Multi-GPU work would need a different serialization model, which is why it sits in Planned rather than In Progress.
- **Context windows are auto-fitted at deployment** from the GGUF metadata on disk plus measured RAM/VRAM. They are not hand-configured. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).
- **The router decides, not keywords.** Request classification goes through the LLM router; there are no Python-level query filters. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Tavily is optional.** Without a per-user Tavily key, web search runs entirely on the local SearXNG metasearch engine. See [SEARCH.md](SEARCH.md).