# Model Benchmarks

## Measured throughput

> **Current runtime pin (v14.1):** llama-swap v283 bundles llama.cpp **b13360**; the historical rows below name the build they were measured on.

All numbers are **synthetic measurements** on an RTX 5060 Ti 16 GB (Blackwell, 448 GB/s): Flash Attention on, q4_0 KV cache, all layers on GPU (`-ngl -1`). Most rows come from **`llama-bench`** (llama.cpp build 10603); the Swift row was measured through **llama-server timings** (build 11889, the runtime FLAI actually uses) — a 512-token prompt and 128 generated tokens, `timings.prompt_per_second` / `timings.predicted_per_second`, averaged over 3 runs after a warm-up with the prompt cache disabled and the model alone on the card (another resident makes llama.cpp keep part of the weights in RAM, and the same protocol then measures a partial CPU offload: 6.7 t/s). Two metrics are reported: **Prompt (pp512)** — throughput for processing a ~512-token prompt — and **Generation (tg128)** — throughput for generating 128 tokens. File sizes are the GGUF file sizes. File sizes are the GGUF file sizes. Real-world throughput differs: the FLAI system prompt and chat history enlarge the prompt, and llama-swap shares VRAM between loaded models.

| Model | Type | Quant | File | Prompt (pp512) | Generation (tg128) | Notes |
|-------|------|-------|------|----------------|--------------------|-------|
| **Qwen3.6-35B-A3B** | Reasoning | UD Q2_K_XL (MoE) | 11.44 GiB | 1594 t/s | **107.5 t/s** | The 12 GB default — MoE 35B (3B active), 24 576 ctx with ~10 % of the layers in RAM |
| **Qwen3.6-35B-A3B** | Reasoning | UD IQ3_XXS (MoE) | 12.30 GiB | — | **97.8 t/s** | 16 GB **fallback** when the host has only 24 GB of RAM — 15 005 MiB at 131 072, same projector as Q2_K_XL |
| **Qwen4-35B-A3B** | Reasoning | UD IQ2_XS (MoE) | 24.08 GiB | 1 990 t/s* | 89.1 t/s* | MTP **off**; 13 521 MB VRAM + 11.5 GB n-gram table in RAM |
| **Qwen4-35B-A3B + MTP** | Reasoning | UD IQ2_XS (MoE) | 24.08 GiB | 1 935 t/s* | **122.0 t/s*** | MTP **on** (built-in draft head): +37 % generation, −3 % prefill; 13 521 MB |
| Qwen4-35B-A3B | Reasoning | UD IQ3_XXS (MoE) | 28.70 GiB | 920 t/s* | 41.7 t/s* | MTP **off**; 4 layers on CPU (`-ngl 34`, 17.2 GiB transformer does not fit) |
| Qwen4-35B-A3B + MTP | Reasoning | UD IQ3_XXS (MoE) | 28.70 GiB | 931 t/s* | 46.8 t/s* | MTP **on**: +12 % generation, 14 670 MB |
| **Qwen4-35B-A3B GSQ-RCO** | Reasoning | IQ3_XXS, 3.25 bpw (MoE) | 14.47 GiB + 10.7 GiB table | 1 270 t/s* | **121.9 t/s*** | MTP on; **32K**, `--n-cpu-moe 8`, 14 864 MiB |
| **Qwen4-35B-A3B GSQ-RCO** | Reasoning | IQ3_XXS, 3.25 bpw (MoE) | 14.47 GiB + 10.7 GiB table | 1 268 t/s* | **124.4 t/s*** | MTP on; **64K**, `--n-cpu-moe 8`, 15 346 MiB |
| **Qwen4-35B-A3B GSQ-RCO** | Reasoning | IQ3_XXS, 3.25 bpw (MoE) | 14.47 GiB + 10.7 GiB table | 1 064 t/s* | 102.5 t/s* | MTP on; **128K**, `--n-cpu-moe 12`, 15 392 MiB; 16 GB default (live) |
| Qwen4-35B-A3B GSQ-RCO | Reasoning | IQ3_XXS, 3.25 bpw (MoE) | 14.47 GiB + 10.7 GiB table | 672 t/s* | 35.9 t/s* | MTP on; **256K**, `--n-cpu-moe 19` on 16 GB; every layer fits a 24 GB card |
| **Qwen4-35B-A3B GSQ-RCO** | Reasoning | Q2_K_XL, 3.00 bpw (MoE) | 13.47 GiB + 10.7 GiB table | 1 332 t/s* | **118.8 t/s*** | MTP on; **128K**, `--n-cpu-moe 8`, 15 584 MiB |
| gpt-oss-20b | Reasoning | MXFP4 (MoE) | 11.27 GiB | 2052 t/s | 120.1 t/s | Fast but outdated — MoE 3B active |
| gemma-4-26B-A4B-it | Reasoning | UD Q2_K_XL (MoE) | 9.81 GiB | 2749 t/s | 104.5 t/s | MoE 26B (4B active) |
| Qwen3-4B-Instruct-2507 | Reasoning | Q4_K_M | 2.32 GiB | 5520 t/s | 119.0 t/s | Dense 4B — SD text encoder |
| Ternary-Bonsai-27B | Reasoning | Q2_g64 | 7.05 GiB | 993 t/s | 43.3 t/s | Ternary 27B |
| gemma-4-12B-it-qat | Reasoning | QAT Q4_K_XL | 6.24 GiB | 2310 t/s | 48.3 t/s | Dense 12B |
| Qwen3.8-27B | Reasoning | UD Q2_K_XL | 9.14 GiB | 763 t/s | 33.2 t/s | Dense 27B |
| **Swift-1.5-Qwen3.8-27B** | Reasoning | IQ3_XXS | 9.40 GiB | 705 t/s | **33.1 t/s** | Dense 27B fine-tune; measured **10.9 GB** VRAM at 24 576 ctx |
| Muse-Glimmer-30B | Reasoning | UD Q2_K_XL | 11.58 GiB | 664 t/s | 26.1 t/s | Dense 30B |
| Ternary-Bonsai-2-27B | Reasoning | Q2_0 | 7.10 GiB | 785 t/s* | 44.8 t/s* | Bonsai 2 — upstream b12407 |
| Ternary-Bonsai-2.5-27B | Reasoning | Q2_0 | 7.15 GiB | 765 t/s* | 44.6 t/s* | Bonsai 2.5 — upstream b12407 |
| Ternary-Bonsai-2.5-27B | Reasoning | PTQ1_0 | 5.80 GiB | 829 t/s* | 59.7 t/s* | Prism fork b12220, plain |
| Ternary-Bonsai-2.5-27B | Reasoning | PTQ1_0 + MTP | 5.80 GiB | 687 t/s* | **89.8 t/s*** | Prism fork, built-in draft head, 1.50× |
| **Qwen3VL-8B-Instruct** | Multimodal | Q4_K_M | 4.68 GiB | 3343 t/s | **74.8 t/s** | **Current multimodal model** — fastest vision model |
| bge-m3-Q8_0 | Embedding | Q8_0 | 0.60 GiB | 31500 t/s | 550 t/s | Embedding (RAG) only |

> **\* Bonsai rows — server timings, not `llama-bench`.** Measured on the same RTX 5060 Ti 16 GB through `llama-server` chat completions (≈573-token prompt, 128 generated tokens), `q4_0` KV, Flash Attention on, all layers on GPU. `Q2_0` ran on upstream b12407; `PTQ1_0` and the MTP head on the PrismML fork b12220. The same method on the current Qwen3.6-35B-A3B gives **2 145 t/s prompt / 117.4 t/s generation**. The MTP row uses the built-in draft head (`--spec-type draft-mtp`, n-max 3, p-min 0.1); the prefill drop is its documented cost.

> **\* Qwen4 rows — server timings on llama.cpp b12973 (llama-swap v279), MTP on and off.** The pinned b12407 refuses the file with `unknown pre-tokenizer type: 'qwen4'`; the architecture `qwen4exp` is present there, the tokenizer is not. Every row keeps the n-gram table in RAM (`-ot per_layer_token_embd.weight=CPU`). Protocol: 777-token prompt, 128 generated, prompt cache off, three runs, `q4_0` KV, Flash Attention on. MTP is Qwen4's **built-in** draft head (`nextn_predict_layers` in the main file, no extra download): llama.cpp reports `creating MTP draft context against the target model`, it costs no measurable VRAM and it changes the balance — 89.1 → **122.0** t/s on `IQ2_XS` (the incumbent is 117.4), 41.7 → 46.8 on `IQ3_XXS`.

> **Qwen4 on CPU (no GPU, 12 threads, 8 192 ctx).** Same protocol: `Qwen3.6-35B-A3B Q2_K_XL` 50.1 t/s prompt / 2.6 t/s generation; `Qwen4 IQ2_XS` MTP off 47.2 / 2.3; with MTP 41.8 / **2.8**. So on the CPU tier the MTP head pays the same way it does on a card (+22 % generation for −11 % prefill), and Qwen4 lands within 10 % of the incumbent's prompt speed.

> **Qwen4 verdict (2026-12-05).** The second GGUF file is the **per-layer n-gram table (Engram)**, not more transformer layers, so the model runs on a 16 GB card in the layout it was built for: the 12.95 GiB transformer on the GPU and the 11.5 GB table in RAM (`-ngl 999 -ot per_layer_token_embd.weight=CPU`). With its built-in MTP head `IQ2_XS` reaches **122.0 t/s generation** — above the incumbent's 117.4 — and 1 935 t/s prompt against 2 145, measured through the app's own llama-swap path at 1 892 / 120.2 with the projector loaded (14 889 MB VRAM). On CPU the same file gives 2.8 against 2.6 t/s. Quality spot checks passed (`17*23` → 391, "Four." from a fact question), `flask kernel-eval` scores 0.949/0.943 intent on the 276-case set, vision works through `mmproj` (14 084 MB with the projector), the model thinks by default (`enable_thinking: false` answers in 3 tokens), and `--lazy-mode` reads the table on demand for SSD offload. The remaining cost is the 11.5 GB of RAM, and `IQ3_XXS` is not worth it on this card: the transformer alone does not fit.
> **\* GSQ-RCO rows — server timings on llama.cpp b13186 (llama-swap cuda13), measured 2026-12-12.** GSQ-RCO (IST-DASLab) is non-uniform per-tensor quantization: the dense tensors and the routed experts draw from separate ladders, so the 3.25-bpw IQ3_XXS build puts **14.03 GB** on the GPU against 16.03 GiB for Unsloth's IQ3_XXS. Protocol: 569-token prompt, 128 generated, prompt cache off, three runs, `q4_0` KV, Flash Attention on, MTP on, the 10.7 GiB n-gram table as the second split (mmap; never in VRAM). Even so, 14.03 GB does not leave room for 128K: IQ3_XXS fits at 32K with 6 (109 t/s, 0.8 GiB free), runs 122 t/s with 8, needs **12** at 128K and **19** at 256K (a 160-token answer, 35.9 t/s); Q2_K_XL needs **8** at 128K. Without that offload both fail — IQ3_XXS at 32K OOMs on the 861 MiB projector, Q2_K_XL at 128K OOMs on compute buffers. `--n-cpu-moe N` keeps attention and KV on the GPU and moves only the routed experts of the first N layers to RAM, so 12 of 41 layers cost 18 % of generation rather than the 62 % that whole-layer offload cost (102.5 against 46.8 t/s). The lab's own evaluation (AIME25, GPQA-Diamond, LiveCodeBench v6, Terminal-Bench 2.1, DeepSWE 1.1) scores IQ3_XXS at **100.2 %** of the BF16 base and Q2_K_XL at **96.0 %**.

> **GSQ-RCO verdict (2026-12-12, default revised 2026-12-13).** The 3.25-bpw build is the first 3-bit
Qwen4 that is usable on 16 GB: 32K and 64K run at 122–124 t/s with eight expert layers in RAM — above
the incumbent Qwen3.6's 97.8 t/s — while 128K needs twelve and drops to 102.5 and 256K needs nineteen
and drops to 35.9 (160 tokens). The project default is now **128K on a 16 GB card** (live, 15 392 MiB,
102.5 t/s) and **256K on 24+ GB**, where the whole 14.5 GiB transformer and the 5.8 GB KV fit the card
with no expert offload at all. 512K was measured on 16 GB with 32 expert layers (25 t/s, 15 748 MiB,
563 MiB free), where the next long prefill can OOM, so it stays an option rather than a default. The
cost is RAM: the 10.7 GiB n-gram table plus ~2.5–3.8 GB of offloaded experts at 128K (the app's RAM
budget charges ~4.4 GB), which is why the Qwen4 tier brings 32 GB; a host with 24 GB keeps Qwen3.6.
Q2_K_XL keeps 118.8 t/s at 128K for 96.0 % quality. Two caveats: the table used here is the Unsloth
IQ2_XS second shard, reused as a symlink and loaded by llama.cpp without a re-download; and the earlier
`--n-cpu-moe` expert/layer bug is fixed, so the automatic offload now lands on the measured values.


> **Current stack: CPU vs GPU (the three models FLAI uses by default).**

Splits the stack by mode: **GPU mode** uses the full-quality models below; **CPU-only mode** uses lightweight replacements — Qwen3VL-4B (multimodal) and gpt-oss-20b-mxfp4 (reasoning); the embedding model is shared.

The CPU column in the table below was measured **live on the previous 12-core CPU-only stack (Qwen3VL-8B + Qwen3.6-35B)** — the CPU models are faster because they are smaller (Qwen3VL-4B) or have CPU-friendly MXFP4 kernels (gpt-oss-20b). The 16 GB column was measured on an RTX 5060 Ti 16 GB (Blackwell, 448 GB/s). The 8/12 GB columns are **estimates** for typical cards of that class — real throughput scales with the card's memory bandwidth and generation, so treat them as guidance, not guarantees.

| Model | Role | File | CPU 12C (prev stack, measured) | GPU 8 GB* | GPU 12 GB* | GPU 16 GB (measured) |
|-------|------|------|--------------------|-----------|-----------|----------------------|
| **Qwen3VL-8B-Instruct-Q4_K_M** | Multimodal (chat/router/vision) | 4.7 GB + mmproj 1.1 GB | **3.7 tok/s** (Qwen3VL-4B on CPU: faster) | 25–35 tok/s | 45–60 tok/s | **73.1 tok/s** |
| **Qwen3.6-35B-A3B-UD-Q2_K_XL** | Reasoning | 12 GB | **9.5 tok/s** (gpt-oss-20b-mxfp4 on CPU) | 15–20 tok/s (partial CPU offload) | 70–90 tok/s | **106.2 tok/s** |
| **bge-m3-Q8_0** | Embedding | 0.6 GB | **~1020 tok/s** (warm, 20 ms/doc) | 1.5–2.5 k tok/s | 2.5–4 k tok/s | ~4 k tok/s |

> **Context windows (auto-fit):** at deployment the seed config automatically fits the context window to the hardware from the GGUF metadata and measured RAM/VRAM — multimodal 32768 on 24/16 GB tiers, 16384 on 8 GB, 8192 in CPU mode (see `app/database.py:_autofit_context()`); reasoning 32768/24576 on 24/16 GB, 16384 on 8 GB, 8192 CPU. The reasoning model's `--reasoning-budget` scales with the fitted window. Multimodal needs ≥16384 for vision token counts. The universal row starts at 262 144 on 24+ GB cards with Qwen4 (131 072 with Qwen3.6), 131 072 on 16 GB, 24 576 on 12 GB, and 8 192/16 384/32 768 on CPU by RAM; those windows fit because `VRAM_FIT_PERCENT` defaults to 95.

> **Read the CPU row as follows:** a typical chat answer (~200 tokens) from the multimodal model takes ~55 s on CPU vs ~3 s on a 16 GB GPU; a reasoning answer takes ~21 s on CPU vs ~2 s on GPU. Embedding/vector indexing is the least affected (bge-m3 is small and fast even on CPU).

> **A dense 27B at IQ3_XXS:** Swift-1.5-Qwen3.8-27B keeps all 27B parameters active, so every token reads the whole 9.4 GiB of weights: 33.1 t/s — about a third of the MoE Qwen3.6-35B-A3B at a similar file size, which reads ~3B active parameters per token. Measured VRAM: 9 626 MB of weights + 1 305 MB of KV cache and buffers, **10 931 MB** total at the 24 576-token window.

> **Why MoE models win as reasoning models:** Despite "20B+" parameters, these models use the Mixture-of-Experts (MoE) architecture with several experts — only a small number of parameters (~3B) is active per token. This gives the compute cost of a 3B model with the "knowledge" of a 20B+ model. MoE models are always faster than dense models of the same size.

> **Qwen3.6-35B-A3B for reasoning:** MoE architecture (35B total, ~3B active) delivers **107.5 t/s** — only 10% slower than gpt-oss-20b. The best option when gpt-oss-20b quality is not enough.

> **MTP does help on 128-bit GPUs — the earlier blanket conclusion was wrong.** Measured on the same RTX 5060 Ti: Bonsai 2.5 `PTQ1_0` decodes 59.7 t/s plain and **89.8 t/s with the built-in MTP head (1.50×)** at ~17 % more prompt time; a community run of the previous Ternary-Bonsai with a DSpark drafter agrees (44.4 → 79.1 t/s, 1.78×). The earlier note generalised one Qwen MTP experiment, where a separate drafter's own weight reads plus young Blackwell kernels ate the gain; that is not a property of a 128-bit bus. MTP needs the Prism fork for the Bonsai head — the plain `Q2_0` file has none.

> **MXFP4 on Blackwell:** RTX 5060 Ti (Blackwell GB206) has 5th-gen Tensor cores with native FP4 hardware support. MXFP4 models achieve near-Q4_K_M quality at similar file sizes while benefiting from Blackwell's optimized FP4 pathways.

> **Bonsai 2 / 2.5 in FLAI.** Only `Q2_0` runs on upstream llama.cpp (b11556 or newer); `PTQ1_0`/`PQ2_0` and the built-in MTP head need the PrismML fork. The vision projector ships as `...-mmproj-Q8_0.gguf` and must be **renamed to start with `mmproj`** (FLAI accepts `mmproj*<model>*` or a lone `mmproj*.gguf` in the model's own directory; the shipped name matches neither). With that, both `Q2_0` (upstream) and `PTQ1_0` + MTP (fork) load as universal models with vision; the MTP+fork path crashed once mid-sweep and should be watched before it is offered by default.

## Choosing a model for a small card

A throughput table is a record; a decision needs a rule. A candidate enters the
seed list of a tier only when all four hold:

1. It fits that tier's card together with the KV cache at that tier's window and
   the `VRAM_HEADROOM_MB` margin — a fit at a smaller window is not a fit.
2. It reaches the incumbent's measured generation rate on the same hardware;
   prefill may be slower (the MTP head costs ~17 % and still wins).
3. It runs on an upstream llama.cpp build, or the fork it needs is maintained
   and its failure mode is understood.
4. It has what its role needs — a vision projector for `universal`, an embedding
   head for `embedding`.

Failing one rule is a no-go for that tier, not for the model: the same
checkpoint may be the right answer where the default does not fit at all.

### Bonsai 2.5 — no-go on 16 GB today, unresolved on 8–12 GB

Measured on the RTX 5060 Ti 16 GB: `Q2_0` decodes 44.6 t/s and `PTQ1_0` with the
built-in MTP head 89.8 t/s, against 117.4 t/s for the current
Qwen3.6-35B-A3B measured the same way. Rule 2 fails on this tier, and the MTP
path needs the PrismML fork, which crashed once mid-sweep (rule 3). The tier that
matters is 8 GB, where the universal Qwen does not fit: `Q2_0` at 7.15 GiB with
the renamed projector is a plausible candidate there, but 44.6 t/s comes from a
16 GB card and the deciding measurement — the same file on an 8–12 GB card with
vision — has not been made. Verdict: not adopted; adoptable after that one
measurement, and only if it beats the pair on that tier.

### SenseNova Loop 9B — no-go until llama.cpp merges the architecture

The checkpoint is attractive on paper: 9B parameters, a middle block executed
twice (32 physical layers, 56 executions), text and images, 512K context, Apache
2.0, and a 5.8 GB `Q4_K_M` file that fits an 8 GB card. It fails rule 3 today and
would fail rule 2 even if it passed.

Measured 2026-12-04 on this installation:

- The published GGUF declares `general.architecture = sensenova_loop` (read
  directly from the file header).
- The build used for this measurement — **b12407, commit `e574a17b0`, 2026-11-15** — has
  no `sensenova` string in its binary at all, so it cannot dispatch the
  architecture. `llama-server` on the file stops in the loader. The current pin is b13360; this model was not re-measured on it.
- Upstream support is an **unmerged** pull request (ggml-org/llama.cpp #32588,
  open on 2026-12-03); the model card itself says a fork build is required. The PR
  adds no backend-specific kernels, and the maintainers split it up for review.
- The best published number from a fork build is 18.1 t/s without the MTP head and
  21.0 t/s with it on an **RTX 4060 8 GB** (`Q4_K_M`, c=8192, 400 tokens). The
  incumbent on that tier, Qwen3VL-8B, was measured at 72.6 t/s here.

Verdict: **not adopted**. Rule 3 (upstream or an understood, maintained fork) and
rule 2 (reaches the incumbent) both fail. On a 16 GB card it is irrelevant anyway —
the universal Qwen3.6-35B-A3B decodes at 105–119 t/s there. Revisit when the
architecture is merged and a CUDA kernel path lands; the same file and a fresh
`llama-bench` run would then settle it in an hour.

## Media generation (measured)

Video and image generation run in their own containers with the LLM unloaded, so these numbers are
independent of the chat throughput above. Measured on the same **RTX 5060 Ti 16 GB**.

| Backend | Clip | Steps | Time | Peak VRAM (card-wide) |
|---|---|---|---|---|
| **LTX-Video 2B 0.9.8 distilled** | 768×512×120 @ 24 fps (5 s) | 8 | tens of seconds | ~3.1 GB |
| **Wan 2.2 TI2V 5B Turbo Q4_K_M** | 832×480×121 @ 24 fps (5 s) | 4 | **209 s** (128 s of it is the VAE decode) | **15.3 GB** |
| Wan 2.2 TI2V 5B Turbo Q4_K_M | 704×480×33 @ 16 fps (2 s) | 4 | 93.6 s | ~11 GB |

The Wan figures assume the umt5-xxl text encoder sits on the GPU. Below 12 GB of VRAM the wrapper
streams it from RAM (`--offload-to-cpu`), which removes ~6 GB from the peak and adds time.

Wan on a CPU-only host was measured once and rejected: 256×192×17 at 4 steps took **98 s** and
~12 GB of RAM, and 512×288×49 already exceeded a 12 GB container cap. A 5-second 480p clip
extrapolates to ~90 minutes, so the backend is refused there by default.

**Stem separation (CPU sidecar).** A 180 s track was separated in **83.5 s** on the reference
host's CPU lane (RTF 0.46, the per-request model load included), returning one zip with
`vocals.mp3` and `accompaniment.mp3`. An earlier 6.2 s song took 6.2 s warm. The tool's
estimate is built from the 180 s point plus ten seconds.

---

See also [VRAM_MANAGEMENT.md](VRAM_MANAGEMENT.md) for how a model is fitted to a GPU at deployment time.
