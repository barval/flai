# Roadmap

Planned and in-progress work for FLAI. Recent delivered work is recorded in [../CHANGELOG.md](../CHANGELOG.md); what each subsystem does *today* is documented in the file that owns it (see the Documentation Map in [../AGENTS.md](../AGENTS.md)).

This list is not a commitment. Items move when their priority changes, and an item may be dropped if it turns out not to be the right approach.

## 🔄 In Progress

Nothing is in progress: v13.8 is open, and the candidates recorded from its review are the subsection below; a candidate moves here when it is picked.

## 📅 Planned

- **Type the module registry as `dict[str, BaseModule]`** — `app/app_types.py` declares
  `FlaiApp.modules` as `dict[str, Any]` deliberately: a stricter type opens findings in files
  that are clean today, so the change needs those call sites typed in the same pass.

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
- **Redis line jump (8.8 / 8.10 / 8.12)** — the 8.4 patch line is current (8.4.8) and `-alpine` images
  now exist for every newer line. Moving means a queue test, not a tag edit: the queue is built on
  sorted sets, processing hashes and leases (the scheduler tick, worker liveness, task cancellation),
  so a line jump must be validated live with an enqueue/dequeue, a chat preemption, a cancel and one
  scheduler firing before it ships.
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

- **SenseNova Loop 9B — parked until upstream llama.cpp merges it** — measured 2026-12-04 (see
  `BENCHMARKS.md`): the file declares `sensenova_loop`, the pinned build b12407 has no such
  architecture, support is an unmerged pull request, and the best published fork number is 18–21 t/s
  on an 8 GB card against 72.6 t/s for the incumbent there. What would unpark it: the architecture
  merged with a CUDA kernel path, plus one `llama-bench` run on this card.

### Candidates from the v13.8 review

Recorded from the backlog review that opened v13.8. Each entry is a candidate, not a commitment; the measurements quoted are the ones already in this repository, and a number that is not here has to be measured before it is written down.

- **Voice isolator: make the ~8 GB working buffer smaller** — measured 2026-12-04 on a 16 GB card: the call holds 8 110-8 137 MB of device memory, flat across an 8 s and a 20 s clip, so it is a fixed buffer and not a cost that follows the recording. `VOICE_ISOLATION_VRAM_MB` now carries that number (8500) instead of the 2500 MB taken from a CUDA OOM message, and eviction of the chat model is the correct behaviour rather than a defect: 13 254 + 8 137 + 1 200 does not fit 16 311 MB. What is still open is whether the buffer is a chunk size the CLI can lower — a smaller working set would let the isolator share a card with the chat model — and whether the CPU image has the same ceiling in RAM.
- **Stem separation on a card** — the CPU sidecar ships in v13.8 (`separate_stems`, Demucs `htdemucs`, one zip of vocals and accompaniment). A CUDA build is one `TORCH_INDEX_URL` overlay away but needs what the isolator already has: `_gpu_lock`, `ensure_vram_for` and the lifecycle contract, because Demucs wants ~7 GB and would otherwise collide with the chat model. Also open: a comparison of DeepFilterNet with the current denoiser on WER.
- **Music: a signal for an instrumental** — two takes and a lyric-recall choice ship in v13.8 (`MUSIC_TAKES=2`), which covers a song with words. An instrumental has nothing to transcribe, so it still renders once and the second take is not attempted: choosing there needs a different signal (a level or spectral check, not Whisper), and that is a separate measurement.
- **Scheduler: an e-mail or bot channel, when there is somewhere to test it** — decided 2026-12-04: the signed webhook is the only external channel in v13.8 and the other two are not half-built. Both need what this machine cannot supply — an SMTP account with a mailbox, or a bot token with a chat — and an untested channel fails silently the first time somebody relies on it. The seam is `app/scheduler_webhook.py:notify()`; picking the work up needs that destination, not just a decision.
- **A kernel evaluation set grown from traffic** — v13.8 replaced the 47-case seed with 276 cases (≥10 per intent in both languages, confusion matrix via `--matrix`, misses via `--misses`; measured intent 0.953, 0 false tools). What is missing is provenance: every case is authored, and one captured conversation is worth ten invented ones. Next: label a week of real requests, especially the boundary between an analysis and a search, and between a drawing that is a document and one that is a picture.
- **One measurement on an 8–12 GB card** — the rule and the Bonsai 2.5 verdict are now written in `BENCHMARKS.md` and the candidate stays unadopted: 44.6 t/s (`Q2_0`) and 89.8 t/s (MTP) were measured on a 16 GB card against 117.4 t/s for Qwen3.6-35B-A3B, while the only tier where the default does not fit is 8–12 GB and no card of that class exists here. What would settle it is the same file with vision, at the tier window, on such a card.

- **GPU budget: name the share in the UI** — the ceiling and the refusal ship in v13.8 (`GPU_BUDGET_MINUTES_PER_DAY`, charged in measured GPU seconds). What is missing is a visible number before the refusal: the profile popup could show what is left today, which today is only discoverable by being refused.

## Documented behaviour worth knowing

These are not roadmap items — they are current behaviour that surprises people often enough to be worth stating here:

- **One task at a time on the GPU.** FLAI serializes every GPU task behind a single lock and cleans VRAM between them. Multi-GPU work would need a different serialization model, which is why it sits in Planned rather than In Progress.
- **Context windows are auto-fitted at deployment** from the GGUF metadata on disk plus measured RAM/VRAM. They are not hand-configured. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).
- **The router decides, not keywords.** Request classification goes through the LLM router; there are no Python-level query filters. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Tavily is optional.** Without a per-user Tavily key, web search runs entirely on the local SearXNG metasearch engine. See [SEARCH.md](SEARCH.md).