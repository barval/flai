# Dependency and platform update audit

Audit date: **2026-12-20** (first pass 2026-10-26; the rows below are refreshed after the v14.2 dependency pass). This document records what is out of date in the shipped stack, which
updates carry security fixes, which upstream features are worth adopting, and how the upgrades
should be sequenced. It is an input to the `features/v12.8-dependency-updates` branch, not a
commitment to update everything at once.

## Purpose

FLAI pins a small number of components and floats the rest through version ranges. This audit
answers three questions for one release cycle:

1. Which components have security fixes that cannot wait?
2. Which updates are safe mechanical bumps and which need a compatibility check?
3. Which new upstream capabilities are worth adopting in the product itself?

## How the audit was made

- Installed versions: `pip list --outdated` in the development virtualenv, `pip freeze` inside the
  running `flai-web` container, `docker inspect` and the version commands of the running services.
- Published versions: PyPI JSON, Docker Hub and GHCR tag APIs, GitHub releases, `endoflife.date`
  for Python.
- Vulnerabilities: the OSV database (`/v1/querybatch`) for the installed Python package versions,
  plus the upstream security notes of Redis and Crawl4AI.
- Code impact: `app/platform_detect.py`, `app/resource_manager.py`, `app/llama_swap_config.py`,
  `deploy.sh`, `docker-compose.gpu.yml` and the service Dockerfiles.

The numbers below are a snapshot. Refresh them with the commands listed under
[Keeping this document current](#keeping-this-document-current).

## Runtime and images

| Component | Shipped | Latest available | Note |
|---|---|---|---|
| Python in the image | 3.13.18 (`python:3.13-slim@sha256:608ead88…`, digest-pinned) | 3.13.18 | Base digest refreshed on 2026-12-20; the full 97-package lock installs and imports on 3.13. 3.11 is in security-only support until 2027-10-31 |
| Python in the dev virtualenv | 3.13.5 | 3.13.18 | 3.14.10 and 3.15.2 are also released; evaluation not adopted |
| PostgreSQL | 19.0 | 19.0 | Updated on 2026-12-20 from 18.7 with `pg_dump`/restore into a fresh volume; users=26, sessions=476, messages=1393, memory_entries=7, memory_facts=14 unchanged |
| Redis | 8.12.2 | 8.12.2 | Updated on 2026-12-20 from 8.12.0; AOF loaded 74 keys, DBSIZE 70 unchanged, `flask doctor` passed |
| Qdrant | 1.20.4 | 1.20.4 | Client is 1.20.1; collection point counts matched |
| llama-swap | v284 (`v284-cuda-b13499`, `v284-cuda13-b13499`, `v284-cpu-b13499`, `v284-vulkan-b13499`) | v284 (v285 exists, not adopted in this pass) | Moved on 2026-12-20; v284 carries the client API-key forwarding fix and bundles llama.cpp **b13499**, which loads Qwen4. Compose, deploy scripts, Vulkan Dockerfile and `.env.example` match |
| llama.cpp | b13499 (in llama-swap v284) | b13526 (2026-12-19) | v284 images bundle b13499; the v284 line has b13409/b13449/b13499. **Qwen4:** b12407 rejects the GGUF with `unknown pre-tokenizer type: 'qwen4'`; b13499 loads it. b13526 is absent from v284 images and deferred |
| Whisper ASR | v2.0.1 | v2.0.1 | Updated on 2026-12-20 from v1.11.0; v2 keeps the `text` field in `/asr?output=json` (OpenAI verbose_json), defaults to faster_whisper and decodes with PyAV; a 3.75 s Russian clip took 3.76 s on cached CPU large-v3-turbo. Healthchecks use python/urllib |
| Crawl4AI | 0.9.6 | 0.9.6 | Security release updated on 2026-12-16; live `/md` smoke passed |
| Voice isolator | `inworld-voice-isolation` 1.0.0 (Apache-2.0) on the torch CPU or CUDA wheel; torch 2.16.0 | 1.0.0 | Weights cached in `data/voice-isolator`; CUDA sidecar rebuilt with torch 2.16.0 and healthy |
| SearXNG | `2026.12.19-d32e8c0b9` + digest `fef6fc76…` | 2026.12.19 | Updated on 2026-12-20 from `2026.12.12-24d2ed53d`; live search returned 200 with results |
| stable-diffusion.cpp | `da36a8e` (master-1266) | — | Commit `da36a8e152bca4e6fcf10a9c11af5445082b1067` pinned on 2026-12-20; wrapper uses `--backend te=cpu` and `--attn-type off,diffusion=flash` for the new CLI. 512×512/2-step smoke 79.4 s, peak ~9.6 GB |
| Frontend vendor | DOMPurify 3.5.1, marked 18.4.2, 3d-force-graph 1.81.2, force-graph 1.52.1 | — | Updated on 2026-12-20; DOMPurify closes 24 advisories. Local assets only; demo pages rebuilt UI-only |
| LTX-Video base | CPU image on `python:3.12-slim@sha256:d3483490…` with `torch==2.16.0` + `torchvision==0.29.1` pinned; CUDA base `pytorch/pytorch:2.5.0-cuda12.4` (Python 3.11, kept for the CUDA 12.2 driver floor), with PyTorch pinned to the exact nightly `2.12.0.dev20260408+cu128` (sm_120) | stable `2.11.0+cu128` | LTX pip dependencies pinned on 2026-12-20 (Flask 3.1.3, gunicorn 27.0.1, PyYAML 6.0.2, ImageIO 2.38.2, imageio-ffmpeg 0.8.2, av 18.1.1, redis 8.2.1); CPU torch/torchvision pinned and CPU image rebuilt/verified. Commit 4b2d053 kept because 50f0aef is a legacy redirect. Stable PyTorch remains slower here, so the nightly pin stays |
| Kubernetes-side services | — | — | Not applicable; the project is Compose-only |

## Security findings

| Package / image | Installed | Fixed in | Advisory | Impact for FLAI |
|---|---|---|---|---|
| Pillow | 12.3.0 | 13.0.0 | CVE-2026-112390 (MIC infinite loop), CVE-2026-112396 (TIFF heap use-after-free), CVE-2026-112899 (EPS/Ghostscript limit bypass) and dozens more in the October batch | User-uploaded images, document scans and PDF page renders go through Pillow — highest priority |
| urllib3 | 2.7.0 (the container already has 2.8.0) | 2.8.0 | CVE-2026-97687 (HTTPS proxy TLS settings ignored), CVE-2026-97688 (deflate infinite loop), CVE-2026-97689 (unbounded chunk-size line) | Every outbound HTTP call, including search and crawler requests |
| Werkzeug | 3.1.8 (the container already has 3.1.9) | 3.1.9 | CVE-2026-102598 (`safe_join()` and Windows device names) | Low on Linux, but the patch is trivial |
| python-dotenv | 1.0.0 (pinned) | 1.2.2 | CVE-2026-28684 (symlink following in `set_key()`) | Low attack surface; the unpin is overdue anyway |
| Crawl4AI | 0.9.4 | 0.9.5 | Six coordinated advisories: SSRF in the cache validator, page JavaScript injection through `css_selector` / `wait_for`, ReDoS through caller regexes, unbounded delay fields, Chromium launched with certificate checks off, caller-chosen Hugging Face model | The sidecar parses untrusted pages — upgrade even though FLAI sends its own requests |
| Redis | 8.4.2 | 8.4.8 | Heap buffer overflow when a `PUBLISH`/`SPUBLISH` larger than 4 GB crosses the cluster bus | FLAI runs standalone, so it is not reachable; patch for hygiene |
| PostgreSQL | 18.4 | 18.6 | Bug fixes, no advisory in the release notes | Routine |

**Re-checked 2026-12-20:** the OSV batch query over all **97 packages** in `requirements.lock` returns **no advisories**. The rebuilt `flai-web` image runs Python 3.13.18 and its `pip freeze` matches `requirements.lock` exactly (gunicorn 27.0.1, tree-sitter 0.27.0). Crawl4AI is 0.9.6, PostgreSQL 19.0, Redis 8.12.2, Qdrant server 1.20.4 with client 1.20.1, SearXNG 2026.12.19, Whisper v2.0.1 and llama-swap v284 (llama.cpp b13499). CI now installs `requirements.lock` before the test tooling.

**Re-checked 2026-12-23:** `pip-audit` reports CVE-2026-137940 in Pillow 13.0.0 (an `ImageMath` integer-divide/modulo crash on a crafted mode-`I` TIFF). Pillow 13.0.0 is the latest published release and no fixed version is available; FLAI never calls `ImageMath`, so `.github/workflows/ci.yml` ignores this advisory explicitly until a fixed Pillow is published, then the ignore is removed with the next lock refresh.

## Application dependencies

`requirements.lock` was refreshed on 2026-12-20 on Python 3.13; the meaningful current pins are:

| Package | Installed | Latest | Note |
|---|---|---|---|
| gunicorn | 27.0.1 | 27.0.1 | Updated on 2026-12-20; worker/streaming smoke passed |
| gevent | 26.9.0 | 26.9.0 | Up to date |
| cryptography | 51.0.1 | 51.0.1 | Up to date |
| qdrant-client | 1.20.1 | 1.20.1 | Matches Qdrant server 1.20.4 |
| trafilatura | 2.4.0 | 2.4.0 | Parser update; extraction tests passed |
| python-docx | 1.2.0 | 1.2.0 | Up to date |
| psycopg2-binary | 2.9.13 | 2.9.13 | Up to date |
| pypdfium2 | 5.15.2 | 5.15.2 | Up to date |
| pytz / pendulum | 2026.6 / 3.3.0 | 2026.6 / 3.3.0 | Up to date |
| numpy / pydantic | 2.5.5 / 2.14.4 | 2.5.5 / 2.14.4 | Up to date on Python 3.13 |
| networkx | 3.7 | 3.7 | Pinned to 3.7; requires Python >=3.12 |
| protobuf / regex / xlsxwriter | 7.37.1 / 2026.12.19 / 3.3.7 | same | Patch bumps on 2026-12-20 |
| tree-sitter | 0.27.0 | 0.27.0 | Updated on 2026-12-20; `<0.26` ceiling removed; JS grammar 0.25.0 |
| ruff / mypy | 0.15.12 / 2.1.0 (dev venv) | 0.17.7 / 2.4.1 | Dev tools; local venv still older |

## Capabilities worth evaluating

**llama.cpp (b11898)**

- `--spec-type ngram-simple|ngram-map-k|ngram-map-k4v|ngram-mod|ngram-cache`: speculative decoding
  without a draft model. Promising on CPU and on AMD/Intel cards where a draft model would not fit.
- `--reasoning-budget-message`: text injected before the end-of-thinking tag when the budget runs
  out — a cleaner ending than the current silent stop.
- `--cache-reuse N`: KV shifting for repeated prompt prefixes (the chat system prompt).
- `--metrics`: a Prometheus endpoint on llama-server; could feed the monitoring tab.
- `/v1/responses`, `--models-dir` (router server): not needed, llama-swap already owns this role.
- The per-request `reasoning_budget` field is still not documented in the server API, so the
  project's CLI workaround (`--reasoning-budget max(1024, ctx*0.4)`) must stay and be re-tested.

**llama.cpp 1.0.0 (shipped as build b12407)**

- The **MoE expert cache** (`--moe-cache-mib`, `--moe-cache-cpu-share`) was measured on the live
  installation and is not enabled. With the model already fully resident it has nothing to cache, and
  with the experts of eight layers forced onto the CPU (`--n-cpu-moe 8`) it buys the speed back only
  by spending the VRAM the eviction freed. Measured on a ~4 700-token prompt with 96 generated
  tokens, median of three runs: full GPU 2 757 / 114.4 t/s at 13 604 MiB; `--n-cpu-moe 8` 1 611 /
  82.7 t/s at 11 664 MiB; the same with a 2 048 MiB cache 2 075 / 112.8 t/s at 13 722 MiB, still
  climbing on its third run as the cache warmed. It is a way to trade VRAM for speed continuously
  instead of in whole layers — not a way to run a model the card cannot hold at all.
- A larger quant of the same model now has measured room: of the ~2 535 MiB the card leaves free at
  the current window, `IQ3_XXS` (13.2 GB) and `IQ3_S` (13.7 GB) sit 0.9 and 1.4 GB above the 12.3 GB
  `Q2_K_XL` in use, while `Q3_K_S` at 15.4 GB and everything above it does not fit. Untested.
- **FP8 KV caches** (`-ctk/-ctv f8_e4m3`) cost one byte per value like `q8_0` and run on tensor
  cores; adopting them means teaching `app/vram_probe.py` the type, which knows `q4_0` today. Not
  measured yet. **CUDA only**: `ggml-vulkan.cpp` carries no `F8_E4M3` reference at all (18 in
  `ggml-cuda.cu`), so an AMD or Intel installation does not get this knob.
- **The driver floor did not move.** The `cuda` image is still CUDA 12.8.1 with the same
  `NVIDIA_REQUIRE_CUDA=cuda>=12.8` requirement as v267, and its kernel set still compiles sm_86
  natively, so an Ampere card on an older driver is in exactly the position it was in before:
  `deploy.sh` waives the image requirement below CUDA 12.8 and relies on CUDA 12.x minor-version
  compatibility, with 12.2 as the documented floor.
- A full **`json_schema`** response format is accepted (HTTP 200 with `strict: true`), which the
  previous build refused with HTTP 400. The request kernel can use it behind `KERNEL_STRICT_SCHEMA`;
  measured on the 37-case seed set, JSON mode and the schema both score 1.000 intent accuracy with
  zero fallbacks, so the switch ships off — it buys the guarantee, not a number. On a build that
  rejects the schema the kernel call fails and the marker router takes over, which is why it is not
  the default.

**llama-swap (v260+ / v273)**

- Per-backend images: `cuda`, `cuda13`, `rocm`, `vulkan`, `intel` (SYCL), `musa`, `cpu`, plus
  `-non-root` variants. This removes the "build llama.cpp images ourselves" blocker for AMD and
  Intel.
- The capacity router (v267) is not needed: FLAI serialises GPU work on purpose.
- The non-root images are a cheap security improvement for the model container.

**Qdrant 1.20**

- BM25 scoring directly on the full-text payload index. The hybrid search currently fuses Qdrant
  dense results with PostgreSQL full-text search; native BM25 could remove PostgreSQL from the hot
  path. Measure with the harness from `docs/RAG_EVAL.md`: PostgreSQL uses Russian stemming, while
  BM25 only tokenises, so recall on Russian text may drop.
- `turbo8` / `turbo16` vector types: memory savings for embeddings at some recall cost.
- Per-element payload indexes: faster `doc_id` and metadata filters.
- Audit log to stdout/stderr: easier in containers.

**Other components**

- Crawl4AI 0.9.5 added server-side deep crawling; FLAI deliberately keeps the BFS in the client for
  SSRF control, so this is not adopted.
- Whisper 1.10.0 brings a newer CUDA base and the current whisper/faster-whisper.
- Python 3.13 adds performance and better diagnostics; 3.14 adds t-strings and deferred annotations.
  For FLAI the benefit is modest and dependency support (gevent, psycopg2, qdrant-client) decides
  the timing; 3.13 is the realistic next baseline.
- Redis 8.6+ brings no capability FLAI needs; the reason to move is the security patch.

## Multi-platform status

The roadmap item **Multi-platform GPU support** is partially implemented:

- `app/platform_detect.py` detects `nvidia | amd | intel | cpu`, reads AMD memory through sysfs and the
  Intel card's memory through its Vulkan heap, and honours the `FLAI_PLATFORM` override.
  `GpuInfo.accelerator` (`cuda | vulkan | none`) is the switch that separates "a GPU" from "CUDA", the
  resource manager copies it into `HardwareInfo.accelerator`, and layer planning reads it — a Vulkan card
  now gets its `n_gpu_layers` from its own VRAM instead of being planned as a CPU host.
- The GPU stack is split into a shared base plus `docker-compose.gpu.yml` (NVIDIA),
  `docker-compose.gpu-amd.yml` and `docker-compose.gpu-intel.yml` (Vulkan); `deploy.sh` and `deploy-ru.sh`
  take `--platform=auto|nvidia|amd|intel|cpu`.
- `services/sd_cpp/Dockerfile.sd_cpp` builds `cuda`, `vulkan` or `cpu`. The wrapper resolves the backend to
  `cuda | vulkan | cpu`, confirms a Vulkan device with `sd-cli --list-devices` instead of assuming one, and
  keeps the CUDA-only switches (`--rng cuda`, `--diffusion-fa`, the offload levels) off a Vulkan device;
  the AMD and Intel compose files run `flai-sd_cpp:vulkan`.

**Not verified on hardware.** The project has NVIDIA and CPU only. The Vulkan image-generation path
compiles, its decisions are unit-tested, and `llama-server` on Vulkan has been smoke-tested — but no AMD or
Intel card has generated an image with it, so both stacks stay experimental.

Still missing:

- VRAM polling and the eviction gate stay CUDA-only: `_poll_vram()` and `ensure_vram_for_reasoning()` return
  early without CUDA, so on AMD/Intel the VRAM figure is whatever `platform_detect` read at startup.
- LTX-Video ships a CUDA-only base image; ROCm needs a torch-ROCm base and a test run.
- Whisper has no ROCm image.
- Apple cannot use Metal inside Linux containers: macOS needs a separate native install path
  (llama.cpp Metal, stable-diffusion.cpp Metal, whisper.cpp, CPU services).

What changed upstream: llama-swap now publishes ROCm, Vulkan and Intel images for every release,
and llama.cpp's Vulkan, ROCm, SYCL and Metal backends are mature. The llama.cpp and SD halves of
the roadmap are therefore close; LTX-Video and the deployment layer are the real work.

## Phase 0 baseline (recorded 2026-10-26)

Measured on the reference machine (RTX 5060 Ti, 16 GB VRAM) before any update:

| Measurement | Value |
|---|---|
| Retrieval, 30 generated questions over 29 real documents, `top_k=20`, coverage on | hit@20 **0.900**, recall@20 **0.900**, MRR **0.688**, nDCG@20 **0.765** |
| Retrieval latency | p50 **39 ms**, p95 **63 ms**; 8123 chars of context per query |
| Chat throughput, median over the last 30 days | reasoning **43.4 tok/s** (n=36, 82.6 s per answer), multimodal **28.4 tok/s** (n=12, 3.8 s) |
| Model set | reasoning `Qwen3.6-35B-A3B-UD-Q2_K_XL` ctx 24576, multimodal `Qwen3VL-8B-Instruct-Q4_K_M` ctx 32768, embedding `bge-m3-Q8_0`, reranker `bge-reranker-v2-m3-Q4_K_M` ctx 2048 |
| Idle VRAM with every model evicted | 527 MiB |
| Backups taken first | `pg_dump` of the database (14 MB) and a `tar.gz` of the `qdrant_data` volume (24 MB), stored outside the repository |

Reproduce the retrieval numbers:

```bash
docker exec flai-web flask rag-eval-generate --user <login> --count 30 --out /app/data/rag_eval/dataset.jsonl
docker exec flai-web flask rag-eval --user <login> --dataset /app/data/rag_eval/dataset.jsonl \
  --top-k 20 --coverage --label "baseline" --out /app/data/rag_eval/baseline.json
```

The Phase 2 gate compares its own `rag-eval` run against this table.

## Phase 0 and Phase 1 result (v12.8)

Shipped on 2026-10-26:

| Change | Detail |
|---|---|
| Python packages | Pillow 12.3.0 → **13.0.0**, python-dotenv 1.0.0 → **1.2.4**, urllib3 2.7.0 → **2.8.0**, Werkzeug 3.1.8 → **3.1.9** |
| Lock file | `requirements.lock` (88 pinned packages) is what the image installs; `requirements.txt` stays the human-edited manifest |
| Images | PostgreSQL 18.4 → **18.6**, Crawl4AI 0.9.4 → **0.9.5**, Redis 8.4.2 → **8.4.7** (8.4.8 has no published image), `python:3.11-slim` and `searxng` pinned by digest |
| CI | `pip-audit` audits the locked set; Trivy scans the three pinned images for HIGH/CRITICAL findings that have a fix |

Gate, run against the live instance after the upgrade:

- image upload → multimodal answer: **pass** (a 2400×1600 upload is downscaled and answered);
- PDF page render: **pass** (990×1400 JPEG through `pdftoppm` and Pillow 13);
- document import and retrieval: **pass** (a fresh note is indexed and its secret code answered);
- web search through SearXNG: **pass**;
- Crawl4AI sidecar: **pass** (`/md` returns markdown for `https://example.com`);
- queue run: **pass** (chat, document indexing and a 1024×1024 image generated by `z_image_turbo`).

Corrected during the work: the audit listed Redis **8.4.8** as the image to use, but Docker Hub
publishes only up to **8.4.7** in the 8.4 line, so the image stops there; the 8.4.8 source fix arrives
with the next published image.

### Phase 2, first half (v12.8)

| Change | Detail |
|---|---|
| Qdrant | server and client 1.19.0 → **1.20.0** |
| gunicorn | 26.1.0 → **26.2.0** |
| python-docx | 1.1.0 → **1.2.0** |

The Qdrant volume was backed up before the first start. The collections came up green with every
point in place (`user_<login>` 350 points) and no migration error in the log, and the RAG evaluation
after the upgrade reproduces the Phase 0 baseline exactly: hit@20 0.900, recall@20 0.900, MRR 0.688,
nDCG@20 0.765, p50 39 ms and p95 63 ms once the server is warm (the first run after the restart
showed p95 359 ms while the index was cold). A DOCX built with python-docx 1.2.0 imports, indexes
and previews correctly, and the web service answers under gunicorn 26.2.0.

Because the image installs `requirements.lock`, a version bump is resolved from `requirements.txt` in
a scratch container and then frozen into the lock — see `docs/DEVELOPMENT.md`.

### Phase 2, second half (v12.8)

| Change | Detail |
|---|---|
| llama-swap | v255 → **v267** (`v267-cuda-b11889`; the CPU line moves to `v267-cpu-b11889`) |
| llama.cpp | b10991 → **b11889** |

The audit named b11898, but the published v267 image bundles b11889 — the closest build available,
and therefore where the upgrade stops.

Gate on the new build:

- multimodal answer with an attached image: **pass**;
- reasoning with the CLI thinking budget (`--reasoning-budget 9830`): **pass** — the model answered
  the two-segment arithmetic with the full derivation;
- web-search tool call: **pass**;
- `/v1/chat/completions` with a freshly issued API key: **pass** (200, «pong»); the key was revoked
  afterwards;
- task run: **pass** — plan → direct step → final answer, status `completed`;
- RAG evaluation: identical to the Phase 0 baseline (hit@20 0.900, MRR 0.688, nDCG@20 0.765,
  p50 44 ms), which also proves the embedding model loads and answers under b11889;
- **MTP draft: not applicable** — the active reasoning model (`Qwen3.6-35B-A3B-UD-Q2_K_XL`) has
  `supports_mtp = false` and the generated llama-swap config carries no draft model.

### The llama.cpp 1.0.0 build (v13.4)

| Change | Detail |
|---|---|
| llama-swap | v267 → **v279** (`v279-cuda-b12973` and `v279-cuda13-b12973`; the CPU line moves to `v279-cpu-b12973`) |
| llama.cpp | b11889 → **b12407** |

llama.cpp published `v1.0.0` on 2026-11-13 — the first semantic release, where a major bump now
means a breaking change in the public C API. The tag itself is nightly **b12359**, and no
llama-swap image carries it: v273 bundles **b12407**, the closest published build, so the upgrade
stops there, exactly as the previous step stopped at b11889 instead of the audited b11898.
`llama-server --version` reports `1.0.0-dev (build 12407)` and `llama-swap -version` reports `v273`.

Gate on the new build (2026-11-16):

- **flags**: all 19 switches the generator emits are still in `--help`; `--defrag-thold` is the one
  this release removes, and FLAI has never emitted it;
- **multimodal**: an image with a digit answered correctly, which also proves the projector passes
  the stricter `2x2` spatial-merge check the release adds for Qwen-VL files; a loaded model with an
  image request measured 13 776 MiB;
- **reasoning**: `reasoning_content` and the final answer both arrive, `finish_reason=stop`;
- **tool call**: HTTP 200 with a proper `tool_calls` block;
- **prompt processing**: median 2 300 → **2 747 t/s (+19 %)** on a ~4 700-token prompt;
- **generation**: 116.0 → 114.1 t/s, inside the run-to-run spread of three runs each;
- **`flask doctor`**: ready, 0 failed;
- **Vulkan image**: rebuilt from the new pin — `llama-server --version` reports 12407 and the
  llama-swap binary runs, though its version string is unstamped in a local build because upstream
  stamps it in its own release pipeline.

Two findings the gate produced:

- **b12407 accepts a full `json_schema` response format** with `strict: true` (HTTP 200, exact
  object back), where b11889 rejected it with HTTP 400. The request kernel still asks for
  `json_object` plus the enum check, because constrained decoding is a behaviour change that needs
  its own measurement against the seed set.
- **The two `crawl` seed cases are answered by the shipped `web-research` skill**, so `flask
  kernel-eval` reports them as `crawl → none` (0.946 on 37 cases). Measured on b11889 as well: the
  same two, so the build is not the cause — the skill claims those requests and the route becomes
  the chat loop by design. The 1.000 recorded in the v13.4 changelog was measured before that
  happened.

### Phase 3, started (v12.8)

- **Prometheus metrics** — every generated `llama-server` command now carries `--metrics`, so each backend
  serves `llamacpp:prompt_tokens_total`, `llamacpp:prompt_seconds_total` and the rest on its own port.
  Verified on the live container (`curl http://localhost:10003/metrics` inside `flai-llamaswap`). The
  endpoint is reachable only inside the Docker network; feeding the Monitoring tab is the follow-up.
- **BM25 measured against the current hybrid, four variants** — same 30-question set, same harness, top-20:

  | Retrieval | hit@20 | MRR | nDCG@20 |
  |---|---|---|---|
  | Product hybrid (dense + PostgreSQL full-text, RRF) | 0.900 | 0.688 | 0.765 |
  | Dense only (bge-m3) | 0.900 | 0.787 | 0.847 |
  | BM25, Qdrant-style tokenisation | 0.867 | 0.569 | 0.672 |
  | BM25 with Russian lemmas | 0.933 | 0.702 | 0.791 |
  | RRF(dense + BM25 with lemmas) | **0.933** | **0.802** | **0.872** |

  Native Qdrant BM25 tokenises without stemming, so on this Russian corpus it would regress the
  current hybrid (0.867/0.569) and would also pull in `fastembed`; it is not adopted. The lexical half
  the product uses today is the weaker part: dense alone ranks better than the current fusion, and a
  lemmatized BM25 fused with dense is the best row. The follow-up was implemented: the lexical half is
  now BM25 over pymorphy lemmas, and the second set (paraphrases, mean word overlap 0.46) reproduced the
  result — fused MRR 0.811 and nDCG@20 0.872 there, 0.802 and 0.872 on the generated set.
- **`--cache-reuse` and ngram speculation bring nothing measurable here** — measured from the API `timings` on the reasoning model, three runs each: baseline 110.4 tok/s, `--cache-reuse 256` 110.2, `--spec-type ngram-simple` 109.6. With a ~7k-token shared prefix, prompt processing is already cached by llama.cpp (1738 ms cold, then 54 ms with and 53 ms without `--cache-reuse`), so neither flag is enabled. BM25 in Qdrant is left open: it needs sparse-vector indexing, a re-index and a comparison against the PostgreSQL hybrid on the 30-question set, which is a feature-sized change rather than a flag.
- **A spent thinking budget ends with a sentence** — the reasoning command now carries `--reasoning-budget-message`, so llama-server injects «Thinking budget reached. Stop analysing and answer now.» before the end-of-thinking tag instead of cutting the block silently. The flag is in the generated config and in the live `llama-server` argv (one argument, quotes handled by llama-swap); a full budget exhaustion was not exercised.
- **CUDA 12.x drivers stay supported** — the v267 image still ships the CUDA 12.8.1 runtime and keeps
  `NVIDIA_REQUIRE_CUDA=cuda>=12.8`, exactly like v255, so the existing waiver path is unchanged:
  `deploy.sh` sets `LLAMA_SWAP_DISABLE_REQUIRE=1` for drivers 12.2–12.7 and the container was re-run with
  `NVIDIA_DISABLE_REQUIRE=1` to confirm that the multimodal model still preloads and passes its health
  check. `deploy.sh`, `deploy-ru.sh` and both READMEs now pin v267 instead of v255, so a fresh
  deployment installs the same build the compose files use.

### CI repair (v12.8)

- **The image scans run again** — `aquasecurity/trivy-action@0.28.0` never resolved: the repository
  tags carry a `v` prefix, so `0.28.0` does not exist and all three scans failed in their setup step.
  The jobs now pin `v0.36.0` by commit (`ed142fd0`, published 2026-04-22) — also the safer reference
  after the March 2026 compromise force-pushed 75 of the action's 76 tags. The action pins the Trivy
  binary itself (`v0.70.0`), so one commit covers both.
- **The image scans are report-only** — Trivy now runs for real (see the action pin above) and found
  3 CRITICAL / 26 HIGH in `postgres:18.6-alpine` (gosu's Go stdlib, `libcurl`, `brotli-libs`) and
  49 CRITICAL / 324 HIGH in `unclecode/crawl4ai:0.9.5` (its Python environment and Debian base).
  Both tags are the newest published ones, and neither image is built here, so nothing in this
  repository can close those findings: the job keeps the table in the log and stops failing the
  build (`exit-code: 0`). Redis 8.4.7 scans clean. A finding inside an image FLAI builds itself
  still belongs behind a blocking gate.
- **setuptools 79.0.1 → 84.2.1** — `pip-audit` found PYSEC-2026-3447 (a `MANIFEST.in` exclusion bypass
  on a normalisation-preserving macOS filesystem) and GHSA-xmj3-9gf7-h52w (a Windows wheel creating
  `__init__.py` outside the install directory) in the copy `python:3.11-slim` ships. The base image's
  pip leaves setuptools out of `pip freeze`, so the lock pins it explicitly and the image install
  upgrades it. `pkg_resources` no longer ships with setuptools 84 — nothing in FLAI imports it, and
  flasgger reaches for it only when Flask has no `__version__`, which 3.1.3 still has. Verified: the
  lock installs into the base image, `pip-audit --strict` reports no vulnerabilities, and flasgger and
  the app package import with the upgraded setuptools.

## Proposed update sequence

The phases are grouped into three releases: **v12.8** takes Phase 0 and Phase 1, **v12.9**
takes Phase 2 and Phase 3, and **v13.0** takes Phase 4.

**Phase 0 — baseline (no code changes, v12.8).** Back up PostgreSQL and the Qdrant volume. Record a RAG
evaluation baseline, current throughput figures and a model dry-load log. Add `pip-audit` and a
container scanner to CI.

**Phase 1 — security (v12.8).** Pillow 13, python-dotenv 1.2.4, urllib3 2.8, Werkzeug 3.1.9, Redis 8.4.8,
PostgreSQL 18.6, Crawl4AI 0.9.5. Add a lock file and pin the floating image tags. Gate: image
upload and resize, PDF page render, document import, search and crawl, a full queue run.

**Phase 2 — runtime (v12.9).** Qdrant server and client 1.20.0, gunicorn 26.2.0, gevent 26.9.0,
trafilatura 2.3.1, python-docx 1.2.0, psycopg2 2.9.13. Then llama-swap v267 (or v260 while the v267
images are missing) with llama.cpp b11898. Gate: reasoning with the thinking budget, MTP draft,
multimodal, tool calls, tasks, `/v1` API, RAG evaluation against the Phase 0 baseline.

**Phase 3 — capabilities (v12.9).** Benchmark Qdrant BM25 against the PostgreSQL hybrid; try ngram
speculation and `--cache-reuse`; wire `--metrics`; evaluate `--reasoning-budget-message`.

**Phase 4 — platforms (v13.0).** Compose profiles and `deploy.sh` detection for AMD/Intel, VRAM accounting
for non-NVIDIA GPUs, SD Vulkan, LTX ROCm. macOS stays a separate research task (native install).

## Risks

- **llama.cpp b10991 → b11898** touches chat templates, tool-call parsing, reasoning handling and
  multimodal projectors. The reasoning-budget workaround and the 502 retry logic must be re-tested.
- **Qdrant 1.20** may migrate on-disk data; a volume backup is mandatory before the first start.
- **Pillow 13** is a major release with removed APIs; image generation, editing, OCR and preview
  paths must all be exercised.
- **LTX-Video on a newer PyTorch** can break model loading; treat it as a separate change.
- **No lock file** means "latest at build time"; a lock plus dated image tags is part of the fix,
  not an optional nicety.

## Reproducibility

- `pyproject.toml` uses ranges for almost every dependency; the same commit can produce different
  environments. Introduce a lock file and install from it in the image.
- `postgres:18-alpine`, `searxng/searxng:latest` and `python:3.11-slim` float. Pin exact versions
  or digests.
- stable-diffusion.cpp is cloned from `master` at build time. Pin a commit and record it in the
  image label.

## Service stack audit (2026-10-27)

The application and its libraries were audited in Phase 1-3; this pass covers the
sidecar services, the model runtimes and the models themselves.

| Component | What we ran | Latest upstream | Verdict |
|---|---|---|---|
| Whisper image | `onerahmet/openai-whisper-asr-webservice:v1.9.1` (2025-07) | **v1.10.0** (2026-08) | **updated** |
| Whisper model | `medium` | `large-v3-turbo` | **updated** — faster and more accurate |
| Whisper on GPU | plain image + `ASR_DEVICE=cuda` | `v1.10.0-gpu` | **fixed** — the plain image has no CUDA libraries |
| Piper | `piper-tts==1.2.0` (MIT) | `1.8.0` (**GPL-3.0-or-later**) | **blocked by policy** — copyleft is forbidden; stay on 1.2.0 |
| Piper voices | `ru_RU-dmitri-medium`, `ru_RU-irina-medium` | the same set plus `denis`, `ruslan` (all `medium`) | current |
| Kokoro | `kokoro>=0.9.0` | `0.9.4` | **pinned** `==0.9.4`; models `Kokoro-82M` (2025-04) current |
| Image models | FLUX.2 klein 4B Q8, Z-Image Turbo Q8, Wan 2.2 TI2V 5B, encoders Qwen3-4B / gemma-3-12b / umt5-xxl | the same generation | current |
| Image runtime | stable-diffusion.cpp `master-908-88411ef` | `master-1017-be48649` (2026-10-26) | **109 commits behind**, build unpinned — open |
| Video runtime | `ltx-video 0.1.2` from a floating git URL | `0.1.2` is the latest package | **pinned** to commit `4b2d053` |
| Video models | LTX-Video 0.9.8 2B distilled + spatial upscaler | LTX-2.5 / LTX-2.3 (22B), LTX-Video 0.9.8 13B | 22B needs ~22 GB VRAM — not viable on 16 GB; 13B is a 24 GB option |

Measured effect of the Whisper update (same 12 s Russian clip, six cores):

| Model | Latency | RTF |
|---|---|---|
| `medium` (v1.9.1) | 5.2 s | 0.42 |
| `large-v3-turbo` (v1.10.0) | **4.1–4.3 s** | **0.33** |

Costs: the image grows to 8.19 GB (from 7.56), and the first start downloads
~1.3 GB of extra models (the image pulls pyannote for diarization even though
FLAI never asks for it) — hence the 300 s health start period.

Open items: rebuild stable-diffusion.cpp from a pinned commit (109 commits of
fixes since ours) and, on a 24 GB card, evaluate LTX-Video 0.9.8 13B.

### Video backend: LTX and Wan 2.2 (2026-10-27)

LTX-Video 0.9.8 2B is the weakest tier of the current video models, so two alternatives were checked
against this card and one was shipped.

**WanGP (github.com/deepbeepmeep/WanGP)** — a Gradio super-app (Wan 2.1/2.2, LTX-2/2.3/2.5,
HunyuanVideo, audio, 3D) with MMGP offloading and a Python API. It is **not shippable as a
dependency**: its WanGP Community License 2.0 is not an OSI licence — it forbids
embedding/white-labelling in a paid product and paid API/SaaS access without a commercial licence,
and requires disclosure. Bundling it would put a non-permissive licence on the whole distribution.
It is also a second application with its own updater, Gradio stack and Sage/Triton kernels,
duplicating the image pipeline that already runs in sd.cpp. A "bring your own WanGP endpoint"
connector is possible later; nothing is bundled.

**Wan 2.2 TI2V 5B (Apache-2.0) through the existing sd.cpp** — shipped as `VIDEO_BACKEND=wan`.
Measured on the live card with the pinned engine (`master-1017`, commit `be48649`), turbo Q4_K_M
from `hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF`, 4 steps, CFG 1.0, Euler, flow-shift 3.0:

- **832×480×121 (5 s at 24 fps): 209 s end-to-end, 15 340 MB** of card-wide VRAM — the numbers the
  VRAM formula is calibrated on.
- 704×480×33 took 93.6 s; frames are coherent (stable subject, plausible anatomy and lighting).
- The `-m` flag fails with «get sd version from file failed»; diffusion-only models need
  `--diffusion-model`.
- sd.cpp writes avi/webm only, so the wrapper converts to mp4 with the ffmpeg added to the image.
- **CPU is not viable:** 256×192×17 took 98 s and ~12 GB of RAM, and 512×288×49 exceeded a 12 GB
  container cap while pushing a 30 GB host to 3.3 GB free. Wan is therefore refused on CPU by
  default (`WAN_VIDEO_ALLOW_CPU=1` opts in).

**LTX-2.5 (22B)** is supported by sd.cpp since 2026-08, but the smallest usable quantisation is
Q2/Q3 (7.9–10.5 GB) plus a Gemma-4-12B text encoder (on the CPU) and a conv VAE: it fits 16 GB only
with offloading and runs several times slower than Wan 5B. It is the option for a 24 GB card.

Both backends stay: LTX is the default (fast, up to 10 s), Wan is the quality option (5 s) behind
`VIDEO_BACKEND`, with `--with-video` / `--with-video-wan` as mutually exclusive deploy flags.
Details, parameters and the VRAM tables → `docs/VIDEO.md`.

## v14.2 dependency update (2026-12-20)

- **Web runtime and lock:** base Python/Debian digests refreshed; `requirements.lock` (97 packages) moved protobuf to 7.37.1, regex to 2026.12.19, xlsxwriter to 3.3.7, gunicorn to 27.0.1 and tree-sitter to 0.27.0 (the `<0.26` ceiling was removed; JS grammar stays 0.25.0). Rebuilt `flai-web` matches the lock, OSV reports no findings and `flask doctor` passes.
- **Frontend vendor:** DOMPurify 3.2.4 → 3.5.1 (closes 24 advisories), marked 15.0.12 → 18.4.2, 3d-force-graph 1.79.0 → 1.81.2 and force-graph 1.45.0 → 1.52.1; demo pages were rebuilt UI-only and `demo.build --check` passes.
- **Infrastructure:** Redis 8.12.0 → 8.12.2; SearXNG 2026.12.12 → 2026.12.19 with digest `fef6fc76…`; PostgreSQL 18.7 → 19.0 via `pg_dump`/restore into a fresh volume (counts and 93 indexes unchanged, old volume tar and dump preserved); Whisper v1.11.0 → v2.0.1 (the `/asr` JSON still carries `text`; 3.76 s for a 3.75 s Russian clip). `llama-swap` moved to v284 with build **b13499** (client API-key forwarding fix; live `/v1/models`, chat and MTP draft check passed; b13526 is not in the v284 images and stays deferred). `stable-diffusion.cpp` moved to `da36a8e` (master-1266) and the wrapper migrated to `--backend te=cpu`/`--attn-type off,diffusion=flash`; 512×512/2-step smoke took 79.4 s with ~9.6 GB peak.
- **Sidecars:** soundfile 0.14.0, Demucs 4.1.0 (with explicit sphn/safetensors/huggingface-hub), torch 2.16.0 with torchaudio 2.11.1, Piper Flask 3.1.3, netdiag/wemm gunicorn 27.0.1, LTX dependencies pinned (Flask 3.1.3, gunicorn 27.0.1, PyYAML 6.0.2, ImageIO 2.38.2, imageio-ffmpeg 0.8.2, av 18.1.1, redis 8.2.1, CPU torch 2.16.0/torchvision 0.29.1) with commit 4b2d053 kept (50f0aef is a legacy redirect), ACE-Step commit `2e59c9d00d62c86ddb3d3b779203a20663f001f7`. Stem separation measured 6.8 s post-update vs 7.24 s before. Pre-existing Kokoro Russian G2P 120 s timeout reproduced on the old 14.1 image and is not caused by this update.
- **Heavy live gates (sequential, guarded):** Wan 2.2 512×288×49 (107.2 s, post-load GPU peak ~6.9 GB, peak host used ~19.5 GB, min available ~12.1 GB); LTX 384×256×49 (110.5 s, GPU peak ~8.1 GB, min available ~8.7 GB); ACE-Step 10 s instrumental (24.35 s generation plus load, GPU peak ~6.8 GB, min available ~16.6 GB); WeMM on the Wan clip (11.4 s, GPU peak ~4.8 GB, min available ~20.3 GB); voice isolation on a 3.75 s clip (11.7 s, GPU peak ~5.3 GB, min available ~19.7 GB); z-image 512×512/2 steps after wrapper migration (79.4 s, peak GPU ~9.6 GB).
- **Checked and closed without adoption:** llama.cpp b13526 and llama-swap v285 — the v285 release has no GHCR container tags/images as of 2026-12-20 (only standalone binaries), and b13526 is absent from v284 images; Qdrant native BM25 was measured earlier to regress Russian recall and stays rejected; Python 3.14/3.15 dry-runs resolve but the main image stays on 3.13; llama-server `--metrics` is enabled on every backend but web-side scraping remains a separate feature; real-memory `memory-eval` is blocked by the lack of a labelled dataset (7 memory entries).

## v14.1 dependency update (2026-12-16)

- **Main runtime:** `flai-web` moved from `python:3.11-slim` 3.11.16 to `python:3.13-slim` 3.13.18 (digest-pinned); `requirements.lock` regenerated on 3.13 (97 packages, OSV clean), `networkx` 3.7, `qdrant-client` 1.20.1, `trafilatura` 2.4.0, `reportlab` 5.1.3, `urllib3` 2.8.1, `pdfplumber` 0.11.11; gunicorn 27 deferred.
- **Images and services:** Crawl4AI 0.9.6 (security), PostgreSQL 18.7, Redis 8.12.0, Qdrant 1.20.4, SearXNG 2026.12.12 pinned by digest, Whisper v1.11.0 (healthcheck moved to python because the image no longer ships curl; v2.0.1 deferred).
- **llama-server stack:** llama-swap v283 (`v283-cuda-b13360`, `v283-cuda13-b13360`, `v283-cpu-b13360`, `v283-vulkan-b13360`), llama.cpp b13360; deploy scripts and Vulkan Dockerfile aligned with compose. Upstream v1.2.0 / b13370 was noted but the published v283 images bundle b13360.
- **Sidecars:** Python 3.12 for memory-embed, Kokoro, voice-isolator and stem-separator (base digests pinned); LTX CPU base 3.12; netdiag stays Debian trixie Python 3.13; Piper stays on Python 3.11 because `piper-phonemize` 1.1.0 has no Linux cp312/cp313 wheel and Piper 1.2.0 is pinned for its licence; LTX CUDA stays on Python 3.11 inside the pinned `pytorch/pytorch:2.5.0-cuda12.4` base for the CUDA 12.2 driver floor. Direct sidecar requirements pinned; netdiag and wemm moved to Flask 3.1.3 / gunicorn 26.2.0.
- **CI and local checks:** tests install `requirements.lock` before test tooling; image-scan matrix updated to postgres 18.7, redis 8.12.0, crawl4ai 0.9.6 and qdrant 1.20.4. Live checks recorded in the local ledger: DB/Qdrant counts unchanged, Whisper 3.2 s -> 3.5 s with identical transcript, llama-swap live chat/vision/tool/`/v1/models` gates passed; broad doc and release-script checks passed.
- **Deferred:** gunicorn 27 major, Whisper v2.0.1 API migration, Demucs 4.1.0, LTX/PyTorch stable re-measurement, Qdrant native BM25, llama-server metrics scraping, real-memory `memory-eval` calibration and local SuperLocalMemory image/volume cleanup.

## Keeping this document current

```bash
# Installed vs published
pip list --outdated
docker exec flai-web pip list --outdated

# Known vulnerabilities
pip-audit
# or, without installing anything, query OSV for the installed versions
```

Refresh the tables, bump the audit date, and keep the Russian twin (`UPGRADES-ru.md`) in sync.
