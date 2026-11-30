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

- **SenseNova Loop 9B as a compact universal model** — a 9B checkpoint that executes its middle block
  twice (32 physical layers, 56 executions), accepts text and images, holds 512K tokens and is
  released under Apache 2.0; the 4-bit weights are 4.9 GB. It is a candidate for the `universal` role
  on 8–12 GB cards, where Qwen3.6-35B does not fit. Three things must be answered before integration:
  llama.cpp support for the looped block, the missing `mmproj` artefact, and a measured token rate on
  our cards — an independent probe reported 2.25–3.0 tok/s on an unoptimised loader.

### Candidates from the v13.8 review

Recorded from the backlog review that opened v13.8. Each entry is a candidate, not a commitment; the measurements quoted are the ones already in this repository, and a number that is not here has to be measured before it is written down.

- **Music sidecar: a managed unload instead of a restart** — every song restarts `flai-music`, because the model does not release its CUDA context, so the next song pays the ~170 s cold start while the song itself takes 12–15 s (`MUSIC.md`). LTX solved the same problem in v13.7 with `/v1/unload`, `process_reserved_mb` and a pre-flight check; the music sidecar needs the same contract, verified on the reference card.
- **One lifecycle contract for media sidecars** — LTX answers `/v1/unload`, music and Whisper on a card are evicted by a container restart, and the isolator is cancelled by killing a CLI child. A sidecar should answer "how much do you hold" and "give it back", so the resource manager decides by fact rather than by container type; this also removes most Docker-socket fallbacks.
- **Voice isolator: measure the real footprint before evicting 13 GB** — the task reserves `VOICE_ISOLATION_VRAM_MB` (2500 MB in config, 1800 MB as the caller's fallback) and `ensure_vram_for` unloads the chat model, which then costs ~15 s to reload. The premise that eviction is unconditional is wrong — residents that fit stay, and LRU evicts one at a time — but the arithmetic on a 16 GB card is about 50 MB short of a fit (13 459 + 1 700 + 1 200 against 16 311 MB), so the reservation has to come from a measured card footprint, not from a guess.
- **Voice isolation on the CPU: a queue, a quota and an estimate** — five minutes of audio is 75–100 minutes at the measured 15–20×, the sidecar serves one request and answers `503` to the second, and the caller is told neither position nor time. A per-user daily allowance and a queue position with an ETA belong together. Peak RSS is ~7 GB for a 10.8 s file; 60 s and 300 s are unmeasured, and a long file may become an OOM kill instead of a slow answer.
- **Separation, not denoising** — `isolate_voice` is described as removing music, but on a song it removes the voice too (11–19 % of the level kept). Demucs (MIT) as a separate `separate_stems` tool (vocals / accompaniment) answers what the denoiser cannot; the tool description must state what the model is, and comparing DeepFilterNet with the current denoiser on WER is a cheap experiment before the ASR decision is revisited.
- **Music: a seed, a cache and two takes** — `use_random_seed` is hardcoded, the seed the sidecar returns is dropped, and two runs of one configuration scored 0.04 and 0.50 recall (`MUSIC.md`), so a take is a lottery. Storing the seed makes a result reproducible; generating two candidates and keeping the better one, with the Whisper recall the stack already has, is recorded in `MUSIC.md` as not done.
- **`read_document` for uploads** — the tool reads only documents this assistant wrote; an upload is answered from by RAG and never read back, so "read the contract and fix clause 3" stops at the first step. Reading extracted text is safe and bounded; editing an upload stays refused.
- **Documents: a diff view and version accounting** — ten versions are stored with no way to see what changed between them, and their content is not counted against the quota, so the quota the admin sees is not the disk the volume holds.
- **SVG validation by allowlist** — `svg_safety.py` lists what is forbidden (scripts, handlers, external references) rather than what is permitted; an allowlist of elements, attributes and CSS properties fails closed on constructs nobody has thought of yet.
- **Scheduler: delivery outside the two system chats** — a reminder lands in the 🔔 chat and a run in the 🛠️ chat, and nowhere else; a channel that reaches a person who is not looking at FLAI (e-mail, a webhook, a bot) is the missing half of a scheduler.
- **Tool catalogue budget** — the compact catalogue replaced the full schema block, but every capability still costs tokens in every request (240 → 255 across one release). Loading a body on demand, as skills do, is the pattern to try; kernel accuracy has to be measured with and without it.
- **A kernel evaluation set worth its name** — 47 cases across 15 categories is about three per category; a regression in one branch is caught by eye, not by the suite. Target at least ten per category in both languages and report a confusion matrix.
- **A recorded go/no-go for small-card candidates** — Bonsai 2.5 is measured and documented in `BENCHMARKS.md` (89.8 t/s with the built-in MTP head against 117.4 for the current Qwen3.6-35B-A3B; the head needs the Prism fork, which crashed once mid-sweep), so the numbers are not the gap. What is missing is the verdict and the rule behind it — a candidate is interesting only where Qwen does not fit, which is the 8–12 GB tier, and that sentence is what makes the table a decision instead of a record. SenseNova Loop 9B above has not even reached a measurement.
- **A media pipeline: silence plus music** — LTX and Wan return a mute clip, the music sidecar writes a track and ffmpeg is already in the image, so "a clip with music" is one mux step plus EBU R128 loudness normalisation. It is the cheapest new capability on this list, and it also levels generated and isolated audio for podcasts and archives.
- **Batch audio** — several files in one request, delivered as separate messages or one archive document; the queue already accepts lists for images.
- **An SVG stays in the answer unless a document is asked for** — a fenced ```svg block is stored as a document the moment it appears (`queue._document_from_svg_answer`, v13.6), so a drawing made in passing lands in the library and in `list_documents`. Invert the default: save only when the request names an SVG document or explicitly asks to keep it; otherwise deliver the drawing in the chat (and in a task result) with a viewer. The markup still passes `svg_safety.py` before it is shown, and `SvgBlockFilter` — which now stops the stream at the fence — has to hand the drawing to the renderer instead of to the writer.

- **A GPU budget per user** — three media subsystems and the isolator share one card; without a daily allowance one active person blocks the rest, and the queue cannot say "you have used your share".

## Documented behaviour worth knowing

These are not roadmap items — they are current behaviour that surprises people often enough to be worth stating here:

- **One task at a time on the GPU.** FLAI serializes every GPU task behind a single lock and cleans VRAM between them. Multi-GPU work would need a different serialization model, which is why it sits in Planned rather than In Progress.
- **Context windows are auto-fitted at deployment** from the GGUF metadata on disk plus measured RAM/VRAM. They are not hand-configured. See [CONTEXT.md](CONTEXT.md) and [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md).
- **The router decides, not keywords.** Request classification goes through the LLM router; there are no Python-level query filters. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Tavily is optional.** Without a per-user Tavily key, web search runs entirely on the local SearXNG metasearch engine. See [SEARCH.md](SEARCH.md).