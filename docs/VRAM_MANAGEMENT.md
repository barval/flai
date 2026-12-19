# VRAM Management — FLAI v14.2

This document describes the VRAM management system, GPU queue rules, and model protection mechanisms. Read it when modifying `resource_manager.py`, `queue.py`, video/multimodal pipelines, or admin model configuration.

> **v10.0 change:** Only one llama.cpp model resident at a time (multimodal XOR reasoning, except embedding on CPU/low-VRAM). `get_vram_needed_mb()` no longer adds 1000 MB measured-VRAM inflation — stale `measured_vram_mb` values were causing `ensure_vram_for()` infinite unload/reload loops. `ensure_vram_for_reasoning()` evicts multimodal; after reasoning completes, `_preload_multimodal_sync()` reloads multimodal synchronously. Camera and image-chat paths skip VRAM unload/reload (multimodal always resident). Removed measured-VRAM-based sizing in favor of `file_size × 1.2` conservative estimate.

> **v9.1 change:** Web search page content extraction (`_fetch_page_content()` in `modules/search.py`) runs on CPU only (HTTP requests + trafilatura text extraction). No GPU/VRAM impact.

For critical rules summary, see the root `AGENTS.md`.

## Centralized VRAM Management

`app/resource_manager.py` provides two core methods:

### Where the numbers come from, per vendor

`app/platform_detect.py` reads the card through the vendor's own probe: `nvidia-smi` on NVIDIA, `rocm-smi` on AMD with a fallback to the kernel's `/sys/class/drm/card*/device/mem_info_vram_*` (consumer AMD cards rarely have the ROCm userspace installed), and the largest Vulkan memory heap on Intel. `GpuInfo.accelerator` (`cuda | vulkan | none`) says what the models can be offloaded to: a Vulkan card is a GPU without CUDA, so the CUDA-only services (video, speech recognition) keep reading `cuda_detected`. A card that cannot be measured behaves exactly like an unreadable NVIDIA card — the gate refuses rather than guessing. AMD and Intel are experimental; see [ROADMAP.md](ROADMAP.md).

### `get_vram_needed_mb(model_type)`

Computes VRAM needed from:
- GGUF metadata (`file_size`, `block_count`)
- DB config (`context_length`)
- `n_gpu_layers`
- mmproj size for the multimodal module (vision encoder)

**Formula**: `file_size × (ngl/block_count) × moe × mtp + ctx_size × kv_factor + overhead + mmproj`

**KV cost comes from the model's own shapes.** `blocks × kv_heads × (key + value) × bytes`
(the arithmetic llama.cpp uses when it allocates the cache, `kv_per_token_from_metadata()` in
`app/vram_probe.py`), scaled by the cache type (`q4_0` 0.5625 B/value, `q8_0` 1.0625, f16 2.0).
The per-module constants of `KV_PER_TOKEN_MB` stay only as a fallback for a model whose metadata
carries no shapes. Measured on the live card (RTX 5060 Ti, q4_0): the reasoning model needs
**0.022 MB/token** and the multimodal one **0.0396**, where the old constants said 0.08 and 0.10 —
+1.4 GB and +2.0 GB of phantom VRAM in every fit verdict, enough to turn "fits on the GPU" into
"partial offload" on an 8 or 12 GB card. Parity after the change: reasoning 12 076 vs 12 104 MB
measured (0.2 %), multimodal 7 597 vs 7 699 MB (1.3 %).

**When the card holds everything, nothing unloads.** `_gpu_models_coexist()` checks the three
footprints plus the headroom against the card: on 16 GB it is false (7 648 + 11 577 + 1 209 >
16 311), so the reasoning model keeps its 10 s TTL and yields the card; on a 24 GB card it is true
and the reasoning model's TTL becomes 0 — an answer is no longer followed by an 11.6 GB reload. The
arbiter still evicts it when a video or an image generation needs the whole card, because those
paths unload explicitly.

**On a CPU host with RAM to spare, both big models stay resident.** When
`multimodal + reasoning + CPU_RAM_RESERVE_MB <= total RAM`, the group is emitted with `swap: false`
too, so a reasoning answer no longer evicts the chat model — they alternate without touching the
disk. That is the whole point of the CPU TTL policy: measured reload of the reasoning model is
11+ GB from disk. When they do not fit, the swap stays and llama-swap is the guard.

**Who decides what stays resident.** Exactly one arbiter per platform:

- **GPU** — `ensure_vram_for()`. The `llm_fast` llama-swap group is emitted with `swap: false`, so
  llama-swap does not evict anything on its own request path; it just starts what it is asked to
  start. The resource manager evicts by measurement (footprints, headroom, LRU) and keeps the rest.
  Embeddings go through the same check as chat and reasoning.
- **CPU** — llama-swap. There is no VRAM accounting on a CPU host, so the group keeps its default
  `swap: true` (one model at a time) as the only guard against loading two models into RAM; the
  platform-aware TTLs above decide how long an idle model keeps its memory.

Measured on a 16 GB card: an embedding request now leaves both `embedding` and `multimodal` in
`/running` (`1 209 MB fits next to ['multimodal']`), and a reasoning request evicts only the chat
model, keeping the small embedding model (`11 695 MB fits next to ['embedding']`).

**Model TTLs are platform-aware.** On a GPU the reasoning model unloads after 10 s idle — it
must yield VRAM to the chat model. On a CPU-only host there is no VRAM to free, so the same
TTL only costs the reload: the chat model stays resident, the embedding model stays resident
(it is small and used on every search), and the reasoning model stays resident too **when the
RAM can hold both next to the OS** (`CPU_RAM_RESERVE_MB`, default 4 GB); otherwise it releases
its RAM after `CPU_REASONING_TTL` (60 s). The `llm_fast` llama-swap group already swaps the three models, so the chat model is
never blocked by a resident reasoning model — it only reloads its own small weights when a
reasoning answer evicted it. An admin-set `ttl` in `model_configs` still wins on any platform.

**RAM guard for the services that are not llama models.** Whisper, SLM, Postgres, Kokoro and
the reranker are always resident and llama-swap knows nothing about them. `ensure_ram_for(service)`
checks the host's available RAM against a per-service budget (`WHISPER_RAM_MB`, `SLM_RAM_MB`,
`POSTGRES_RAM_MB`, `KOKORO_RAM_MB`, `RERANKER_RAM_MB`, each with a default), and when the host is
short it unloads the idle llama models first — on a GPU host their weights live in VRAM and they
only hold page cache, so that is the cheapest gigabyte to reclaim. If that is still not enough the
call returns `False` with `last_refusal = {"code": "service_ram_short", ...}`, and the caller shows
a translated sentence instead of starting a swap storm. The transcription path uses it before a
voice message is recognized.

**Whisper on the GPU (opt-in).** `docker-compose.whisper-gpu.yml` switches the ASR container to
`ASR_DEVICE=cuda` with the NVIDIA runtime; `WHISPER_GPU=true` then routes every transcription
through the GPU queue (`_gpu_lock` + `ensure_vram_for("whisper")`, budget `WHISPER_VRAM_MB`) and the
ASR container counts as a resident VRAM consumer in the eviction plan — its "unload" is a container
restart, the only thing that releases its CUDA context.

**Partial offload is a RAM cost, and it is now checked.** When `compute_llamacpp_config()` cannot
fit every layer on the card it leaves the rest on the CPU, where llama.cpp reads those layers
from RAM (mapped from the GGUF) on every forward pass. Two things measure that part:
`estimate_cpu_ram_mb()` (weights left on the CPU + 400 MB buffers, `0` when everything is on the
GPU) adds a warning to the generated config when it exceeds the free RAM minus 1 GB, and
`ensure_vram_for()` refuses the load outright when the CPU part does not fit in the RAM that is
actually available — the alternative is paging from disk (10–100× slower) or an OOM kill on the KV
allocation, with no clean error. A model that is already loaded is never rejected, even if RAM has
tightened since.

**Model Hub before download.** A model that is not on disk has no GGUF cache entry, so the fit verdict
reads the KV shapes from the repo's `config.json` (`num_key_value_heads`, `head_dim`, or
`hidden_size / num_attention_heads`) and, when that is missing, from the GGUF header over a range
request (`attention.head_count_kv`, `attention.key_length`). Without them the estimate fell back to the
module constant and over-reserved 1.4–2 GB before the download even started.

**mmproj accounting:** llama-server loads the mmproj (vision encoder) file fully into VRAM — `--n-gpu-layers-mmproj` is not configured, so it is a fixed constant independent of `n_gpu_layers`. `get_mmproj_size_mb()` in `app/utils.py` resolves the path via `LlamaSwapConfigGenerator` (`get_model_path` + `get_mmproj_path`) and returns the file size; `0` when no mmproj is present. It is subtracted from the model's VRAM budget (`available_for_model`), added to the "needs more VRAM" and 16 GB branch checks, and added to the degradation-loop estimate.

**`.gguf` key fix:** GGUF metadata is cached under model names **without** the `.gguf` suffix, but `model_configs.model_name` keeps it. All cache lookups strip the suffix first; pre-fix the lookup silently missed the entry and `_get_original_ngl()` fell back to default layer counts, defeating n_gpu_layers degradation.

**No hardcoded constants.** Uses actual model file size, layer count, and context window from DB.

### `ensure_vram_for(model_type)`

- **Keeps the residents that still fit.** The decision is made on measured footprints: if
  `sum(resident) + needed + headroom ≤ total_vram`, the new model loads next to them and nothing is
  unloaded. Otherwise the least recently used residents are evicted **one at a time** through
  `POST /api/models/unload/:model_id`, stopping as soon as the new model fits. `VRAM_CO_RESIDENCY=off`
  restores the old all-or-nothing behaviour, `VRAM_HEADROOM_MB` (default 1200) is the room kept for
  the prefill buffers of a long prompt.
- Flushes the video pipeline when it is running (a video transaction needs the whole card)
- Polls `/running` + `nvidia-smi` (default timeout `VRAM_WAIT_TIMEOUT_S` = 120 s, `time.sleep(2)`
  between polls; a model reappearing in `/running` mid-wait is re-unloaded idempotently on every poll,
  except the ones the plan deliberately kept)
- Returns `False` (never proceeds) if VRAM is still insufficient
- Used by ALL model types: chat, reasoning, multimodal, embedding

Why it matters on this card: a RAG search needs the embedding model (1.2 GB). Without co-residency it
evicted the 7.6 GB chat model and the next router call paid a cold start; with it, both stay resident
(7 648 + 1 209 + 1 200 < 16 311). A reasoning answer still needs the whole card (7 648 + 11 577 + 1 200
> 16 311), so the chat model is evicted, exactly as before.

### Measurement

Two commands, both read-only unless asked to store:

```bash
# Measure one model: unloads everything, loads it, samples the peak (optionally with a long prompt)
docker exec flai-web flask vram-probe --module reasoning --peak --peak-chars 16000 --store

# Show the decision for the next load without touching the card
docker exec flai-web flask vram-plan --module embedding
```

`vram-probe` writes `model_vram_estimates` keyed by `(module, model_name, context_length)`, so
switching the model or the window in the admin panel invalidates it and the analytical estimate takes
over until the next measurement. The runtime and the admin verdicts prefer a matching measurement over
the formula. Measurement is card-wide (a container cannot see another container's PIDs); on a
bare-metal install where the server shares the namespace the model server's RSS is used instead.

**CPU-only hosts.** There is no VRAM to fit into: the same numbers are paid out of RAM, so
`_autofit_context()` checks `file + KV + mmproj ≤ 70 % of RAM − 2 GB` and the admin verdict classifies
the model as `cpu_offload` or `impossible` against free RAM. The KV cache still comes from the model's
shapes, which is what makes a large window visibly expensive on a CPU host.

### CPU-only models: no VRAM, no GPU queue slot

Two llama-swap entries never touch VRAM: `merge_cpu` (fact merge) and `reranker` (the cross-encoder).
Both live in the `cpu_only` group (`members:`, `exclusive: false`, `persistent: true`), so llama-swap
keeps them resident and they never evict a GPU model. The app never calls `ensure_vram_for()` for them
and never takes `_gpu_lock`, so a reranked search never waits behind a chat request. The group is
registered only when the GGUF file exists — an installation without the reranker is untouched. Cost:
the reranker holds about **0.9 GB of RAM** while resident (measured RSS) and competes with the reasoning
model for CPU cores on the CPU-only tier.

## Dynamic VRAM Estimation

`_estimate_model_vram()` in `app/routes/admin.py`:
- Accepts `supports_mtp: bool`, `mmproj_size_mb`, and `kv_per_token` (per-module calibrated value; falls back to the old generic q4_0/q8_0/f16 constants when not provided)
- Formula: `mtp_factor = 1.15 if supports_mtp else 1.0`
- MTP draft prediction layers add ~15% overhead to model weights in VRAM
- Return dict includes `mmproj_mb` alongside `model_vram_mb`, `kv_cache_mb`, `compute_mb`, `total_mb`

Tier classification (`_classify_model_fit(..., module="multimodal")`) subtracts `mmproj_mb` from the VRAM budget for GPU weights, and the KV token cost is selected per module via `_kv_per_token_for_module()` (mirrors `KV_PER_TOKEN_MB`). Callers pass the `module` through `model_vram_estimate()` and `update_model_config()`.

### Real VRAM Measurement

`measure_model_vram()` captures actual VRAM consumption after each successful model load and stores it in `model_vram_estimates` table with measurement count and context-length metadata.

Since 2026-12-06 the stored number is the card usage **minus the idle baseline** — card usage with no llama model resident (the desktop and drivers). `ensure_vram_for()` records that baseline before the load. The earlier card-wide number counted the desktop twice: a 16 311 MB card recorded 15 432 MB for Qwen4 at 24 576, and the gate then required 15 432 MB *free*, which cannot exist on that card; the next request failed with `TIMEOUT after 120s` and HTTP 500. A stored row that leaves less than `VRAM_HEADROOM_MB` is ignored by `measured_total_mb()` and the analytical estimate is used instead.

**Admin panel displays**:
- `"✓ VRAM: X MB / Y MB — measured (N measurements)"`
- `"ℹ VRAM: ~X MB — estimated"` with color-coded percentage bars

The actual reading is used only when llama-swap lists the model as `ready` **and** its
`--ctx-size` equals the window being estimated. A model between reloads is not evidence
for the requested window: measured 2026-12-08, saving 65 535 showed "5% — optimal" while
the reload was in flight. The hint reports VRAM only (RAM is not measured per model), and
universal mode includes the vision projector (`mmproj`), exactly like multimodal.

### Phantom Measurement Fix (v8.8+)

`model_vram_estimates` table PK changed from `(module)` to `(module, model_name)`. Each model now gets its own row — switching to a new model in the same module no longer inherits phantom measurements from the old model.

- Idempotent migration in `init_db()` via `DO $migrate$` block.
- `get_vram_estimate(module, model_name=None)` accepts optional `model_name` for exact match.
- `upsert_vram_estimate()` queries by `(module, model_name)`.
- Admin endpoint (`/admin/api/model-estimate`) passes `model_name` to `get_vram_estimate()`.

## 3-Tier Model Classification

`app/routes/admin.py:_classify_model_fit` — three-tier model-fit classification used in the admin panel to prevent OOM when saving a model config.

| Tier | Condition | UI | Server | Result |
|------|-----------|-----|--------|--------|
| 🟢 `good` | `vram_needed ≤ VRAM_FIT_PERCENT × total_vram` (default 95) | Green "Fits in VRAM" | Save OK | Full ngl on GPU |
| 🟡 `cpu_offload` | above that share AND `(file - gpu_weights) ≤ 70% × ram - 2GB` | Yellow "Partial CPU offload, ~5-10× slower" | Save OK with auto-degraded ngl | ngl recomputed to fit VRAM |
| 🔴 `impossible` | `(file - gpu_weights) > 70% × ram - 2GB` | Red "Cannot be loaded" | **400 block** | ngl=0, model can't fit anywhere |
| ⚠ `unknown` | Model not in `gguf_models_cache` | Orange "Run Refresh models first" | **400 block** | No metadata to compute fit |

### Threshold Formula (v8.8+)

```python
VRAM_FIT_PERCENT = 95         # setting: share of total VRAM that is the "good" budget
TIER_RAM_SAFETY_PCT = 0.70    # 70% of system RAM allowed for model + KV
TIER_RAM_HEADROOM_MB = 2048   # 2GB reserved for OS + other processes
```

`arch_max_ctx` from `gguf_models_cache.context_length` is the architectural cap (Qwen3 = 262144, gpt-oss = 131072). Upper limit is dynamic, no hardcoded 32768.

### Auto-fit Context Window at Deployment (v11.4)

The GPU seed config (`init_db()` in `app/database.py`) no longer hardcodes context windows. `_autofit_context()` reads the actual GGUF metadata straight from disk (`_read_gguf_meta()`: `arch_max_ctx`, file size, `block_count`, `expert_count`, `supports_mtp`, plus the mmproj size via `get_mmproj_size_mb()`) and the measured system RAM / GPU VRAM, then picks the largest tier goal that fits:

- Tier goals (`_GPU_CTX_GOALS`, the pair): 24 GB VRAM → 32768/32768, 16 GB → 32768/24576, 8–12 GB → 16384/16384 (multimodal/reasoning); unknown VRAM → `_GPU_CTX_FALLBACK` 32768/24576.
- Universal row (`_UNIVERSAL_CTX_GOALS` / `_QWEN4_CTX_GOALS`): 24+ GB with Qwen4 → 262144, 16 GB → 131072, 12 GB → 24576; CPU by RAM (`_CPU_CTX_BY_RAM`): 15 GB → 8192, 22 GB → 16384, 30 GB+ → 32768. The 131072 and 262144 windows fit because the default share is 95 %; at 85 % they miss the card and a layer is offloaded for nothing.
- Fit check reuses the resource-manager math: `model_body = file_size × moe_factor(0.95 if expert_count) × mtp_factor(1.15 if supports_mtp)`, RAG-less `kv = ctx × KV_PER_TOKEN_MB`, overhead 400 MB, mmproj only for multimodal; VRAM budget = `VRAM_FIT_PERCENT`% of total (default 95), RAM budget = 70% of total − 2048 MB.
- If the goal doesn't fit, the window steps down through `_GPU_CTX_STEPS = (32768, 24576, 16384, 8192)`. The multimodal window has a 16384 floor (vision token counts). If even the smallest step cannot fit fully (the model body is already too large for VRAM — i.e. the model needs CPU offload at any window), the goal window is returned unchanged and the existing `n_gpu_layers` degradation handles the offload.
- Context migrations in `init_db()` are now VRAM-aware: for GPU modules the migration only raises a window when the auto-fit target is larger than the current `context_length`, so a small GPU never gets a window it cannot hold.
- CPU mode seeds 8192 directly; the reasoning window feeds `--reasoning-budget max(1024, ctx_size × 0.4)` in `app/llama_swap_config.py`.

Verified against tier/hardware combinations in `tests/test_autofit_context.py` (16 tests).

## 5-Layer Protection
  1. **UI hint** (`app/static/js/admin-models.js:updateMemoryEstimation`): on model/ctx change, fetches `/admin/api/model-estimate` and displays colored tier indicator. Save button is **disabled** when `can_save=false`.
  2. **Server validation** (`app/routes/admin.py:update_model_config`): before saving, calls `_classify_model_fit()`. If `tier=impossible` or `tier=unknown` → returns 400 with `tier_message`. Defense in depth (UI is bypassable).
  3. **Test load + admin-model rollback** (`app/tasks/dry_load.py`): after successful `signal_reload()`, schedules a background thread that:
    + Sends tiny completion to llama-swap to trigger model load
    + Polls `/running` for 30s waiting for model
    + On success: unloads test instance (next user request reloads)
    + On failure: calls `_rollback()` to restore the **previous admin-chosen model** (`rollback_model`) or the previous `context_length` (`rollback_ctx`). A hardcoded fallback model is never used — a fallback not present on disk silently broke multimodal on a deployment (incident 2026-10-09, `Qwen3VL-8B`). With no `rollback_model` and no `rollback_ctx` the rollback refuses (returns `False`) and leaves the config untouched.
  4. **Crash loop watchdog** (app/tasks/health_monitor.py): 60s polling loop:
    + Reads llama-swap `/running` for active models — `universal` included, because that is what single-model mode runs
    + Sends a tiny request to each: a chat completion, or `/v1/embeddings` for the embedding server, which answers a chat completion with HTTP 500 (the chat form marked a healthy embedding model unhealthy)
    + Records failures in 5-min sliding window
    + On 3 failures in window → **marks the module unhealthy** (skips further checks for 10 min), it never swaps the model — model choice stays with the admin
    + Skips its whole tick while the GPU is busy (`is_gpu_busy()` or a worker holding `_gpu_lock`) so a long multimodal chat is not mistaken for a crash loop
    + A successful check after the cooldown clears the unhealthy mark
  5. **File size + context validation:**
    + `file_size_mb` cached on model scan
    + `arch_max_ctx` from GGUF `context_length` field
    + Server validates `ctx_requested ≤ arch_max_ctx` before save

### API Response
`/admin/api/model-estimate` returns:

```json
{
  "tier": "good | cpu_offload | impossible | unknown",
  "can_save": true | false,
  "ngl_recommended": 28,
  "tier_message": "✓ Fits in VRAM: 3109 MB / 16311 MB",
  "system_ram_mb": 31694,
  "arch_max_ctx": 262144
}
```

### GGUF Fallback Reading
`_classify_model_fit()` and `model_vram_estimate()` in `app/routes/admin.py`: if model not in `gguf_models_cache`, reads `block_count` and `expert_count` directly from GGUF file via `gguf.GGUFReader`. Detects MTP via `{arch}.nextn_predict_layers`.

## VRAM Guards & Timeouts
`_wait_for_vram` (in `queue.py`)
Before any multimodal/SD/Video call, blocks until at least 6 GiB VRAM is free (and no LLM models are running). Polls llama-swap `/running` + free VRAM every 1s, times out after 30s; models reloaded by llama-swap TTL are re-unloaded on each poll.

### Synchronous VRAM Polling (`_poll_vram`)
`_poll_vram()` refreshes the `nvidia-smi` snapshot; the unified `ensure_vram_for()` wait loop (resource_manager.py) polls it between unload attempts — the same loop that re-issues the idempotent unload POST when models reappear in `/running`.

`ensure_vram_for_reasoning`
Delegates to `ensure_vram_for()` with the dynamic VRAM estimate: unloads llama.cpp models and waits (15s default) for SD/Video to free VRAM before loading the reasoning model (Qwen3.6-35B-A3B, ~11.4 GiB on GPU tiers).

RLM analysis is one serialized GPU task. `_process_rlm_task()` marks it busy with `ResourceManager.mark_rlm_busy()` for the full actor loop, so `is_gpu_busy()` also protects the interval between model calls and the health monitor skips its tick until the task completes. If an image is part of the analysis, the multimodal description runs under `ensure_vram_for("multimodal")` before the reasoning phase reacquires its VRAM allocation.

### VRAM Timeout Varies by Context
  - `ensure_vram_for()` (resource_manager.py) — 15-second default
  - `_wait_for_vram()` (queue.py) — 30 seconds
  - `_wait_for_vram_full()` (queue.py) — 60 seconds

**If VRAM isn't freed within the timeout, the task returns an error instead of proceeding into OOM.**

## Wan Video Footprint (v12.8)

Wan 2.2 TI2V 5B runs in the **sd.cpp container**, not in a PyTorch process, so its VRAM model is
different from LTX:

- **Estimate:** `app/vram_estimate.py:wan_video_vram_mb()` — a fixed base (Q4 transformer 3.4 GB +
  Wan VAE 0.4 GB + umt5-xxl encoder 6.0 GB + CUDA context = 9 800 MB) plus **0.1075 MB per latent
  unit**, where a unit is `(width/16) × (height/16) × ((frames-1)/4 + 1)`.
- **Calibration:** measured 15 340 MB of card-wide usage for 832×480×121 at 4 steps (a 16 GB card),
  i.e. ~15.0 GB for the pipeline; the formula returns 14 998 MB.
- **Encoder offload:** below 12 GB of VRAM the wrapper adds `--offload-to-cpu`, and the estimator
  subtracts the 6 GB encoder. A 12 GB card therefore runs 832×480×121 in ~9 GB instead of refusing.
- **Preset chain:** 832×480×121 → 640×384×121 → 512×288×121 → 512×288×49. `_fit_wan_to_vram()`
  walks it from the requested size downwards against the free VRAM; the wrapper repeats the same
  step-down on an out-of-memory error, exactly like image generation does with offload levels.
- **Margin:** the estimate is a measured peak, so Wan uses a **100 MB** safety margin and assumes a
  500 MB desktop context (`total - 500`), where LTX keeps 1 GB on both. With a 1 GB margin the
  measured 15 003 MB clip would be rejected on the 16 GB reference card that runs it.
- **Recommended card: 24 GB or more.** At 832×480×121 the pipeline peaks near 15 GB: a 16 GB card
  runs it only after every other model is unloaded and still leaves ~200 MB of headroom, while 24 GB
  removes that squeeze. The preset chain still keeps smaller cards running at reduced sizes.
- **LTX pipeline is unloaded first:** Wan's own `sd-cli` is one-shot, but `unload_video_pipeline()`
  still releases a resident LTX pipeline before the gate — a back-to-back LTX→Wan run would otherwise
  leave it loaded and starve the fit. The `flai-ltxvideo` base CUDA context survives `/v1/unload` and
  is covered by the margin.
- **CPU:** refused by default. Measured 98 s and ~12 GB of RAM for 256×192×17; 512×288×49 exceeded
  a 12 GB cap. `WAN_VIDEO_ALLOW_CPU=1` re-enables it through the same RAM/time planner.

## LTX-Video Unload Optimization (v8.8+)
Three-part fix in `resource_manager.py:unload_video_pipeline()`:

### A1 — Pre-flight Check
`GET /v1/vram_info` before HTTP unload. The answer carries the worker's own
`process_reserved_mb`: when no pipeline is loaded **and** that reservation is at
or below `IDLE_CUDA_RESERVED_MB` (512 MB), return `True` immediately — skips
3×POST + 8s×8 polling (~28s saved per call). A wrapper too old to report the
field is unloaded anyway, because correctness here costs seconds and the wrong
answer costs two minutes.

### A1b — A dropped pipeline is not a released context (v13.7)
The wrapper drops `_pipeline` after every generation but keeps the gunicorn
worker's torch CUDA context (~3.5–4 GB measured on the 16 GB reference card),
and `torch.cuda.empty_cache()` does not return it — only `/v1/unload`, which
recycles that worker, does. Skipping the unload on `pipeline_loaded=false` alone
therefore left the card short: the video task's synchronous preload waited the
full 120 s `VRAM_WAIT_TIMEOUT_S` for room only the unload could create, and the
next chat request queued behind the held GPU lock (measured 2026-11-29: 68 s of
silence in the chat, then an 11 s container restart). Now the unload runs
whenever the worker still holds memory; `/v1/unload` answers 200 and recycles
the worker on a timer **after** the response (an immediate `os._exit(0)` dropped
the connection, so `requests` raised `RemoteDisconnected` and never saw the
success); and the success check accepts either the VRAM delta or the worker
reporting `process_reserved_mb <= 512`.

### A3 — 30s Result Cache
`_last_ltx_unload_at` timestamp prevents double-call within 30s (queue.py calls unload twice per image request: once explicitly, once via `ensure_vram_for`).

### A2 — Reachable Success Condition
Changed from `free_before + 3000` to `min(total - 1000, free_before + 3000)`. Original condition was unreachable when `free_before > total - 3000` (our case: 15229 > 16311 - 3000).

### A4 — Docker Restart on 3 Consecutive Timeouts
`_maybe_restart_ltx_video()` restarts `flai-ltxvideo` container via Docker socket (`POST /containers/flai-ltxvideo/restart`) after 3 consecutive `ReadTimeout` exceptions. Rate-limited to 1 restart per 5 minutes.

### Tests
`tests/test_resource_manager_ltx_unload.py` — 17 tests across 5 classes (Preflight, Cache, SuccessCondition, DockerRestart, LtxWorkerIdle).

## LTX-Video Restart Is a Fallback (v13.7)
`_force_restart_ltx_video()` is no longer called after every video task. The
video handlers release the wrapper's worker before the synchronous preload and
restart the container only when that release failed (an old wrapper, or an
unresponsive process). Cancelling a running generation still restarts, because
the process itself must die there. Measured after the change: the video task
went from 131 s of dead waiting to 22 s, of which 19 s is the chat model
actually loading.

## Video Cancel Checker
`_start_cancel_checker()` spawns a daemon thread that polls Redis every 2s for `task:cancel:{task_id}`. On detection:
1. Restarts `flai-ltxvideo` container via Docker socket (`POST /containers/flai-ltxvideo/restart`)
2. Container receives SIGTERM → CUDA freed
3. `requests.post()` in `generate_video()` gets ConnectionError
4. Finally block runs VRAM cleanup (`_cleanup_vram_after_task()`)
5. Returns `{"status": "cancelled", "error": "..."}` to client

For image gen/edit: only pre/post checks (tasks are fast, no mid-generation interrupt). `_is_task_cancelled()` checked before `generate_image_params()` and before `image._call_wrapper()` / `image.edit_image()`.

## Dead Torch Code Cleanup
All `torch.cuda.empty_cache()` and `torch.cuda.synchronize()` calls removed from `app/queue.py`, `app/resource_manager.py`, `modules/video.py` (~60 lines). `flai-web` has no CUDA context — all torch calls were silent no-ops. VRAM cleanup is managed entirely by llama-swap TTL and `unload_video_pipeline()`.

## Historical VRAM Problems & Solutions (v8.8+)
### Problems
  - **CUDA OOM on video generation:** `_wait_for_vram()` only polled nvidia-smi without checking if llama.cpp models were unloaded, leading to fragmented memory claims and OOM when loading Qwen3VL-8B (~5GiB).
  - **HTTP 502 on reasoning queries:** `ensure_vram_for_reasoning()` returned False on timeout but code continued execution, attempting to load gpt-oss-20b (~10GiB) into insufficient memory.
  - **Video OOM persisted:** After multimodal generates params (~5GB), LTX-Video pipeline (~8GB) tries to load while multimodal is still in VRAM → total exceeds 15.47GB GPU → OOM.
  - **Hardcoded VRAM constants:** All VRAM estimates were hardcoded (2500/5000/15000/2000 MB), causing 502 errors when model was changed or VRAM was fragmented.

### Solutions Implemented
  1. `_wait_for_vram_full()` **redesign:** Changed from `≥80% GPU threshold` to `video_needed + 3GB buffer` — the 80% threshold was impossible to meet on a 15GB GPU after unloading a 5GB multimodal model (max free was ~10GB, need 12.4GB).
  2. **Timeout increase 30→60s:** Both in queue.py and video.py; CUDA memory deallocation is async and needs more time.
  3. **No "proceeding anyway":** When VRAM wait times out, return error instead of proceeding into OOM.
  4. **Buffer increase +500→+3000MB:** In `_resolve_use_gpu()` for safety margin against CUDA fragmentation.
  5. **Dynamic VRAM estimation via GGUF metadata** (see above).
  6. **Real VRAM measurement & storage** (see above).
  7. **Admin panel displays measured vs estimated VRAM** (see above).
  8. **Per-model-type circuit breakers:** Separate CB for chat, reasoning, multimodal, embedding. One model's failures don't block another.
  9. **Retry for reasoning on 500/502:** LlamaSwapBackend now retries reasoning requests once on 500 or 502, with automatic model degradation on first failure.
  10. **Phantom measurement fix** (see above).
  11. **LTX-Video unload optimization** (see above).

## Video Frame Policy (v9.0)
Replaces v8.8 cap-only approach.
  - **Default: 240 frames** (10 sec @ 24 fps), full 768×512 landscape.
  - **Capped to 120 frames** at 512×512 ONLY when:
    + `total_vram_mb < 10000` (8/10 GB tier GPU), OR
    + `available_vram_mb < 6000` (12+ GB tier with fragmented VRAM after multimodal unload)
  - `prompts/{en,ru}/create_video.template`: JSON default `num_frames: 240`. Instruction text says "use 240 unless user asks for short/5 sec".
  - `modules/video.py:generate_video`: applies cap with logging (`"VRAM tier 8GB: capped..."` or `"VRAM soft-cap (available=X MB): reduced..."`).
  - `modules/multimodal.py`: warning threshold `weight > free * 10` (240 frames = 92 weight, 6000 MB free = no spurious warning; fires only for extreme requests like 1000+ frames at 4K).
  - `ltx_wrapper.py`: `num_frames_padded = ((nf - 2) // 8 + 1) * 8 + 1` — both 120→121 and 240→241 are padded by +1 frame.

## CPU-Only Video: RAM Cascade (v11.0)

In CPU-only mode (`docker-compose.cpu.yml`, no GPU) the video container (`ltxvideo`) is limited by **system RAM, not VRAM**. The worker runs a pre-flight memory plan before any generation:

- `estimate_peak_ram_mb(width, height, num_frames)` in `modules/video.py`: `peak_mb ≈ 17400 + units × 3.0`, with `units = (w//32)·(h//32)·(((frames−2)//8)+1)` and a +1024 MB safety margin. Calibrated against a measured 19.25 GB peak for 384×256×49.
- `_apply_video_limits()` in `app/queue.py` reads `/proc/meminfo` `MemAvailable` (with a hard minimum below swap) and picks the largest step that fits:
  1. requested resolution (default 768×512×240 @ 24 fps),
  2. **384×256×120 @ 12 fps**,
  3. **256×192×57 @ 6 fps**.
  If even the last step doesn't fit, the task fails with a clear ⚠️ message — a model is never allowed to OOM.
- The user is notified of the exact chosen format via an SSE `notice` event plus a saved assistant message (`model_name="system"`), sent *before* generation starts. The `fps` translation key maps to «fps» in Russian.
- Text-to-video and image-to-video paths share the same planner; image sources are pre-resized to ≤768 px before planning (`resize_video_source_image()`), so the resize notice is emitted before the degradation notice.
- `LTX_VIDEO_CPU_TIME_BUDGET_S` optionally limits planner wall-clock estimates as well as RAM: `0` (default) derives the budget as 85% of `LTX_VIDEO_TIMEOUT`; the planner selects the largest format satisfying both constraints.

## A Daily GPU Budget Per Account (v13.8)

One card serves three media subsystems and the voice isolator, and the queue is
strictly sequential: without a ceiling one active person occupies the card while
everybody else waits, and the queue cannot say why. `GPU_BUDGET_MINUTES_PER_DAY`
is that ceiling, per login and per day, `0` (the default) disables it.

- It counts **GPU seconds actually spent**, measured around the task in
  `_process_single_task`, not the file size and not the wait in the queue.
- It is checked **before** the task starts (`app/gpu_budget.py:check`), with a
  per-type reserve so a ten-minute video is refused on the last ten seconds
  rather than after it has already run.
- Types in the budget: image generation and editing, video, music, deep analysis,
  media muxing and voice isolation. Chat and reasoning are deliberately outside
  it — a budget that can block a question would make the installation unusable
  instead of fair.
- The counter lives in Redis for two days (`gpu_budget:seconds:<login>:<day>`),
  so yesterday's number cannot reappear. A refusal names the used and limit
  minutes and says that it resets tomorrow.

## Monitoring Commands
```bash
watch -n 1 nvidia-smi          # Real-time VRAM tracking
docker logs flai-web --tail 50 | grep GPU  # Log GPU-related events
grep "RAG\|reasoning\|router" docker/logs/flai-web.log  # Debug RAG flow
docker logs flai-web --tail 100 | grep -E "watchdog|dry_load"  # Model protection events
curl -s "http://localhost:5000/admin/api/model-estimate?model=Qwen3VL-8B-Instruct-Q4_K_M.gguf&module=multimodal&ctx_size=32768" | jq '{tier, can_save, ngl_recommended, tier_message}'
```

## Configuration

When adding or changing environment variables in `app/config.py`, both `.env` and `.env.example` MUST be updated. `.env` contains real values; `.env.example` has placeholders and comments. Section order must match.

## Qwen4: the n-gram table belongs in RAM

Qwen4-35B-A3B is the first model FLAI supports whose GGUF set is not a plain
split: its **second shard is a 20.5-billion-value per-layer n-gram table**
(`per_layer_token_embd`), 11.5 GB at IQ4_NL. llama.cpp reads it as an embedding
lookup, so it can live in system memory while the transformer stays on the card:

```
-ngl 999 -ot per_layer_token_embd.weight=CPU
```

Measured on the 16 GB reference card: the transformer takes **13 123 MB** and
the table **11.5 GB of RAM**; the same model runs at 1 935 t/s prompt and 122.0 t/s
generation with its built-in MTP head (`--spec-type draft-mtp`; without it 89.1 t/s). Two rules follow from that shape:

- **The table is not weights.** Counting it in the VRAM estimate would make the
  fitter offload transformer layers, which is measurably slower; counting it as
  nothing hides 11.5 GB of RAM. `app/vram_estimate.py` tells them apart
  (`is_qwen4_model`, `ple_table_mb`) and `estimate_cpu_ram_mb()` charges the
  table even when every layer is on the GPU.
- **The table must not be offered as a model.** `available_models()` lists only
  the first shard of a multi-part set, and the Model Hub subtracts the table
  from the VRAM figure it classifies.
- **The admin estimate follows the same shape.** For a Qwen4 model it charges no
  MTP factor (the head is a separate file and is not loaded), counts all 41
  transformer layers, does not apply the 95% MoE discount (the experts are on the
  card), includes the vision projector in universal mode, and subtracts the
  table from the free-RAM budget before it suggests a smaller window. Measured:
  at 32 786 the estimate is 14 349 MB against 14 582 MB measured; the 85%
  "good" line still calls Qwen4 tight (86–89% of the card) even where it runs.

Hosts with 16 GB of RAM should either use a smaller table (`--ple` with IQ4_NL,
Q5_1, Q8_0 or BF16) or read it on demand with `--lazy-mode`.

The sidecars now give the card back **before** the fit decision, not only when a
full unload is chosen: `ensure_vram_for()` calls `release_music_vram()` and
`release_voice_isolation_vram()` on every path, and the voice-isolate task
releases the sidecar in its `finally`. Measured 2026-12-05: the music sidecar
held 5 GB while `ensure_vram_for()` reported "13167MB fits next to []", and
llama.cpp then failed to allocate the Qwen4 buffer.
