# Roadmap

Planned and in-progress work for FLAI. Recent delivered work is recorded in [../CHANGELOG.md](../CHANGELOG.md); what each subsystem does *today* is documented in the file that owns it (see the Documentation Map in [../AGENTS.md](../AGENTS.md)).

This list is not a commitment. Items move when their priority changes, and an item may be dropped if it turns out not to be the right approach.

## 🔄 In Progress

- **Voice Isolator — clean speech before Whisper hears it** (v13.7, in progress). Inworld's 48 kHz
  denoiser (Apache 2.0, 64M offline and 58M realtime, runs on CPU) removes music, traffic and other
  voices while keeping the speaker's timbre, breaths and laughter. Three applications: every voice
  message and every uploaded audio file is isolated before transcription, and a new "isolate voice"
  action returns the cleaned recording as an audio file the person can play and save. The model runs
  as an optional CPU sidecar behind its own profile, like the network tools and the crawler; when the
  sidecar is absent the pipeline falls back to the raw audio.

## 📅 Planned

- **Burn down the mypy backlog** — the check now blocks CI, but 38 modules are still silenced by
  `ignore_errors` (198 errors). Un-silencing one is small work: fix the finding, delete its line
  from `[tool.mypy.overrides]`, and the release gate confirms the entry is gone. The first step
  is shared infrastructure, not a file: a `Protocol` for the two Flask extensions
  (`app.modules`, `app.request_queue`, 331 uses together), because most of the `attr-defined`
  findings are that one missing declaration rather than 331 separate mistakes. The rest is
  `Any` leaking from untyped dependencies and annotations that disagree with the code.

- **Targeted edits inside a document** — replacing a whole document shipped in v13.6
  (`edit_document`, `restore_document_version`, versions and rollback). Changing **one
  paragraph or one cell** is the remaining step, and it waits for a real need: the whole-body
  replacement already answers "rewrite the summary", while a targeted edit needs a locator the
  model can trust (a heading, a row number) and a way to show what changed. An upload stays out
  of scope by the same rule: never edit in place, build a new document from it.

- **Alternative LLM inference engines (research)** — evaluate Strata, PolyStrata and other local
  engines as a possible complement to llama.cpp + llama-swap: OpenAI-compatible serving on Linux and
  in containers, the low-VRAM throughput they claim (8 GB cards), multimodal and embedding support,
  model formats, MIT licensing and maintenance risk. Deliverable: a short report with measurements
  on the reference hardware and a go/no-go for the serving layer.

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
- **Redis 8.4.8** — published without the `-alpine` variant this stack uses. Bump when that tag appears;
  the advisory on that line (PUBLISH larger than 4 GB across the cluster bus) is unreachable for a
  standalone instance.
- **LTX-Video on a stable PyTorch** — the container force-installs a nightly (`2.12.0.dev+cu128`) for
  sm_120 support. Stable `cu128` wheels reach 2.11.0, so moving means a downgrade in exchange for
  reproducible builds; needs a rebuild and one measured clip on the reference card. **The CUDA floor does
  not move:** both builds are `cu128`, so an RTX 3060 on a CUDA 12.2+ driver keeps working exactly as it
  does today (minor-version compatibility plus `NVIDIA_DISABLE_REQUIRE`, the same mechanism the rest of the
  stack already relies on).
- **Video understanding with WeMM-Video** — FLAI generates video but cannot watch it. Tencent's
  WeMM-Video family (Apache 2.0) reads frames and the original soundtrack together and answers in
  text; the 2B and 4B checkpoints ship as GGUF Q4_K_M and run on CPU or a 6–8 GB card. The work is
  a new slow-worker task type, a video attachment in chat, and a two-step answer: the model describes
  in English, the chat model answers in the user's language.

- **SenseNova Loop 9B as a compact universal model** — a 9B checkpoint that executes its middle block
  twice (32 physical layers, 56 executions), accepts text and images, holds 512K tokens and is
  released under Apache 2.0; the 4-bit weights are 4.9 GB. It is a candidate for the `universal` role
  on 8–12 GB cards, where Qwen3.6-35B does not fit. Three things must be answered before integration:
  llama.cpp support for the looped block, the missing `mmproj` artefact, and a measured token rate on
  our cards — an independent probe reported 2.25–3.0 tok/s on an unoptimised loader.

## Documented behaviour worth knowing

These are not roadmap items — they are current behaviour that surprises people often enough to be worth stating here:

- **One task at a time on the GPU.** FLAI serializes every GPU task behind a single lock and cleans VRAM between them. Multi-GPU work would need a different serialization model, which is why it sits in Planned rather than In Progress.
- **Context windows are auto-fitted at deployment** from the GGUF metadata on disk plus measured RAM/VRAM. They are not hand-configured. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).
- **The router decides, not keywords.** Request classification goes through the LLM router; there are no Python-level query filters. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Tavily is optional.** Without a per-user Tavily key, web search runs entirely on the local SearXNG metasearch engine. See [SEARCH.md](SEARCH.md).