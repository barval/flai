# Roadmap

Planned and in-progress work for FLAI. Recent delivered work is recorded in [../CHANGELOG.md](../CHANGELOG.md); what each subsystem does *today* is documented in the file that owns it (see the Documentation Map in [../AGENTS.md](../AGENTS.md)).

This list is not a commitment. Items move when their priority changes, and an item may be dropped if it turns out not to be the right approach.

## 🔄 In Progress

**v13.9 is open for development.** The line carries the work of 10–11 December —
video understanding and the hybrid frames path, the public API clip, SVG tracing and
vectorisation, the named-page save rule, the context-fill badge and karaoke lyrics —
and it is not signed off: `CHANGELOG.md` reads `— Unreleased`, `What's New` stays
empty until a date is set, and nothing has been merged into `master`. The delivered
work is in [../CHANGELOG.md](../CHANGELOG.md); the research verdicts recorded during
the line (Ming-Image, WeMM-Video, OmniEVIE, the Qwen4 PLE table) stay in the planned
list below.

## 📅 Planned

- **llama.cpp, llama-swap and the Qwen4 MTP files are behind** — checked
  2026-12-11. The pinned `llama-swap:v279-cuda13-b12973` runs llama.cpp b12973;
  upstream is at b13171 (198 commits), and several of them matter to the models
  this install serves: qwen4exp normalises the MTP hidden input over the full
  `hc*n_embd` width, packs `eh_proj` as one matmul over all streams and tokens,
  fixes fused QKV, reads the QSA selection through K/V row lists, runs the PLE
  conv through `ggml_conv_2d_dw_direct`, and a Qwen3.5 change adds a draft-vocabulary
  trim for MTP speculation; CUDA also gained sparse-FA decode on a `q8_0` K/V cache
  and several fusion fixes. llama-swap is at v281 (2026-12-11) and has moved to
  **nightly unified images** (`unified-cuda13`), so the old `vXXX-cuda13-bYYYY` tag
  is frozen — an upgrade has to pin a digest. Qwen4 moved too: the base repo updated
  its MTP weights on 2026-12-08, and Unsloth rebuilt `UD-IQ2_XS` shard 1 on
  2026-12-07 (current LFS `790e2aa9…`; the local copy is `cce1a248…` from the
  previous commit `d49b0dd6`, while shard 2 `419b9385…` is already current). Unsloth
  states every quant carries an MTP layer, and the updated one measures 2.51 → 3.07
  accepted tokens (1.31× → 1.51× on one B200 with 3 draft tokens); standalone
  `MTP/mtp-*.gguf` (Q4_K, 1.58 GB) is optional, and the DFlash2 drafters are
  Apache-2.0 (Q4_K_M, 240 MB). The build predates the MTP fixes, so the model file
  and the runtime must move together. Next: patch shard 1 with `MTP/graft_mtp.py`
  (it downloads only the MTP bytes and verifies both hashes) or re-download it, move
  the image to a pinned digest, then measure tokens/s and acceptance on the
  reference card.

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

- **Targeted edits inside a document** — replacing a whole document shipped in v13.6
  (`edit_document`, `restore_document_version`, versions and rollback). Changing **one
  paragraph or one cell** is the remaining step, and it waits for a real need: the whole-body
  replacement already answers "rewrite the summary", while a targeted edit needs a locator the
  model can trust (a heading, a row number) and a way to show what changed. An upload stays out
  of scope by the same rule: never edit in place, build a new document from it.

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
- **Video understanding with WeMM-Video** — FLAI generates video but cannot watch it. **Checked 2026-12-09:** the 2B GGUF (`tencent/WeMM-Video-2B-GGUF`, Apache-2.0) is 5.3 GB (`language.gguf` 2.5 GB + `audio.gguf` 2.1 GB + `mmproj` 0.67 GB) with a custom `wemm_audio` architecture, so it needs a sidecar rather than the pinned llama.cpp; the 9B/35B variants are larger. **Delivered on the open v13.9 line:** `--with-video-understand` runs the 2B sidecar; a 55 s clip takes 10.6 s and 7 171 MiB at 32K on the reference card, 35.3 s on six CPU threads. Tencent's
  WeMM-Video family (Apache 2.0) reads frames and the original soundtrack together and answers in
  text; the 2B and 4B checkpoints ship as GGUF Q4_K_M and run on CPU or a 6–8 GB card. The work is
  a new slow-worker task type, a video attachment in chat, and a two-step answer: the model describes
  in English, the chat model answers in the user's language.

- **SenseNova Loop 9B — parked until upstream llama.cpp merges it** — measured 2026-12-04 (see
  `BENCHMARKS.md`): the file declares `sensenova_loop`, the pinned build b12407 has no such
  architecture, support is an unmerged pull request, and the best published fork number is 18–21 t/s
  on an 8 GB card against 72.6 t/s for the incumbent there. What would unpark it: the architecture
  merged with a CUDA kernel path, plus one `llama-bench` run on this card.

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
- **Unlimited-SVG (Baidu)** — a multimodal model that converts raster images (drawings, diagrams, photographs) into editable SVG. What to check: license and weights availability, CPU/GPU cost, the quality of text and repeated shapes, and whether it can turn an uploaded or generated image into an editable document without breaking the current `svg-graphics`/`write_document` policy (a drawing printed in the answer is shown, not stored; a file exists only when asked). Integration point: a new document conversion path or a tool beside `write_document`, with the SVG safety validator (`app/svg_safety.py`) applied to the result.

- **LookAtMyQuant (MIT), a KL-driven quantization compiler with its own runtimes** — checked 2026-12-11 against v0.7.0. The compiler measures what compressing each tensor does to the output (KL against the full-precision model) and then spends a byte budget where it costs least. Two things could serve FLAI, and they carry very different risk. **First, `gguf_compiler.py`:** it runs the same measure → allocate → build cycle over llama.cpp's own tensor types (`prepare` → `measure` → `llama-quantize` with a `--tensor-type` override per tensor), so the result is an ordinary GGUF that runs in the pinned build — a better mixed-type recipe at the same file size, exactly what the 8/12/16 GB tiers need, and no new runtime. **Second, its published checkpoints:** an 11.8/14.0 GB Qwen4-35B-A3B pack claims near-BF16 quality where the 16 GB seed (at the time of this check a 13 GB Q2 file; now Qwen4 GSQ-RCO IQ3_XXS), but it needs the `lamq` runtime and its own pack format, not GGUF. That runtime is OpenAI-shaped (`/v1/chat/completions`, `/v1/models`, `/health`, `/tokenize`, streaming, `reasoning_content`, tool calls `auto|none`) and single-sequence, which suits a serialized GPU queue, but it has no `response_format` (the kernel already falls back to its text parser), no embeddings (those stay on llama.cpp), no `/props`, no hot model switch, and vision only for Qwen4. Against adoption now: the compiler wants `torch==2.14.0` and a CUDA llama.cpp checkout on an H100-class card (5–8 GPU-hours per model); the CUDA kernels are tuned per GPU and this host's RTX 5060 Ti (SM 120) is untested; 67 GB of free disk is tight for the 20 GB Compact editions; the Sentinel monitor runs on the MLX runtime only, so it cannot run on an NVIDIA host at all; and every benchmark number is the author's own. **Next:** one bounded spike — `gguf_compiler.py` on SmolLM2-360M, then the 8 GB seed, comparing KL and perplexity at equal bytes against the shipped mix; only if the gain is real, one `lamq serve` probe of the 11.8 GB Qwen4 pack with tools and streaming on this card. Check each checkpoint's weight licence before anything ships.

Before any of these becomes a plan item: verify the license, measure VRAM and latency on the reference card, run one real request with the real output format, and record the result in `BENCHMARKS.md`/`ROADMAP.md`.

## Documented behaviour worth knowing

These are not roadmap items — they are current behaviour that surprises people often enough to be worth stating here:

- **One task at a time on the GPU.** FLAI serializes every GPU task behind a single lock and cleans VRAM between them. Multi-GPU work would need a different serialization model, which is why it sits in Planned rather than In Progress.
- **Context windows are auto-fitted at deployment** from the GGUF metadata on disk plus measured RAM/VRAM. They are not hand-configured. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).
- **The router decides, not keywords.** Request classification goes through the LLM router; there are no Python-level query filters. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Tavily is optional.** Without a per-user Tavily key, web search runs entirely on the local SearXNG metasearch engine. See [SEARCH.md](SEARCH.md).