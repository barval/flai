# Models: Download and Configuration

## Downloading GGUF models

The seed configuration ships without model files. Place them in the models directory before the first start.

### LLM Models (multimodal, reasoning, embedding)

```bash
mkdir -p services/llamacpp/models

# Multimodal model (chat/router/vision, always resident) — must be in subdirectory with mmproj
mkdir -p services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M
wget -O services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M/Qwen3VL-8B-Instruct-Q4_K_M.gguf \
  "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/Qwen3VL-8B-Instruct-Q4_K_M.gguf"
wget -O services/llamacpp/models/Qwen3VL-8B-Instruct-Q4_K_M/mmproj-F16.gguf \
  "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/main/mmproj-Qwen3VL-8B-Instruct-F16.gguf"

# Reasoning model (complex tasks)
mkdir -p services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS
for f in Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf; do
  wget -O "services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS/$f" \
    "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/UD-IQ2_XS/$f"
done
wget -O services/llamacpp/models/Qwen4-35B-A3B-UD-IQ2_XS/mmproj-Qwen4-35B-A3B-UD-IQ2_XS-F16.gguf \
  "https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/mmproj-F16.gguf"

# Embedding model (RAG)
wget -O services/llamacpp/models/bge-m3-Q8_0.gguf \
  "https://huggingface.co/gpustack/bge-m3-GGUF/resolve/main/bge-m3-Q8_0.gguf"
```

### Image Generation Models (Z_image_turbo)

```bash
mkdir -p services/sd_cpp/models/{diffusion_models,vae,text_encoders}

# Diffusion model
wget -O services/sd_cpp/models/diffusion_models/z_image_turbo-Q8_0.gguf \
  "https://huggingface.co/leejet/Z-Image-Turbo-GGUF/resolve/main/z_image_turbo-Q8_0.gguf"

# VAE
wget -O services/sd_cpp/models/vae/ae.safetensors \
  "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors"

# LLM text encoder (for SD, separate copy with Q4_K_M quantization)
wget -O services/sd_cpp/models/text_encoders/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
  "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
```

### Image Editing Models (Flux.2 Klein 4B)

```bash
# Diffusion model for editing
wget -O services/sd_cpp/models/diffusion_models/flux-2-klein-4b-Q8_0.gguf \
  "https://huggingface.co/leejet/FLUX.2-klein-4B-GGUF/resolve/main/flux-2-klein-4b-Q8_0.gguf"

# VAE for editing
wget -O services/sd_cpp/models/vae/flux2_ae.safetensors \
  "https://huggingface.co/Comfy-Org/flux2-dev/resolve/main/split_files/vae/flux2-vae.safetensors"
```

> **Note**: Since v10.0 there is no standalone chat model. The only Qwen3-4B copy in the project is the SD text encoder (`Qwen3-4B-Instruct-2507-Q4_K_M.gguf` in `services/sd_cpp/models/text_encoders/`), required by stable-diffusion.cpp for image generation/editing.

> ⚠️ **Important**: Multimodal models **must** be placed in a subdirectory named after the model, with the `mmproj-*.gguf` file inside. The llama.cpp router automatically discovers and loads the projector.

### Video Generation Models

Two backends are available; `VIDEO_BACKEND` selects one and the deploy script
(`--with-video` / `--with-video-wan`) downloads the matching files.

**LTX-Video 2B (default, `--with-video`):**

```bash
# Create models directory
mkdir -p services/ltx_video/models

# Diffusion transformer + VAE checkpoint
wget -O services/ltx_video/models/ltxv-2b-0.9.8-distilled.safetensors \
  "https://huggingface.co/Lightricks/LTX-Video/resolve/main/ltxv-2b-0.9.8-distilled.safetensors"

# T5 text encoder (run the download script)
bash services/ltx_video/download-t5-encoder.sh
```

**Wan 2.2 TI2V 5B Turbo (quality option, `--with-video-wan`):** the files live in the
stable-diffusion.cpp model directories, next to the image models:

```bash
SD=services/sd_cpp/models
mkdir -p "$SD/diffusion_models" "$SD/vae" "$SD/text_encoders"

wget -O "$SD/diffusion_models/wan2.2-ti2v-5b-turbo-Q4_K_M.gguf" \
  "https://huggingface.co/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF/resolve/main/Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf"

wget -O "$SD/vae/Wan2.2_VAE.safetensors" \
  "https://huggingface.co/QuantStack/Wan2.2-TI2V-5B-GGUF/resolve/main/VAE/Wan2.2_VAE.safetensors"

wget -O "$SD/text_encoders/umt5-xxl-encoder-Q8_0.gguf" \
  "https://huggingface.co/city96/umt5-xxl-encoder-gguf/resolve/main/umt5-xxl-encoder-Q8_0.gguf"
```

## Operating modes and the model per tier

FLAI has two operating modes, and the mode decides how many LLM entries llama-swap runs:

- **Single-model (default where it fits)** — one universal model answers chat, vision, routing and
  reasoning. It never swaps, so an answer does not wait for 11.7 GB to reload.
- **Two-model** — the historical pair: a small multimodal model for the router and vision, a large
  reasoning model loaded just in time.

The switch lives in **Admin → Models → Universal model**: choose a model to enter single-model mode,
choose “Two models (multimodal + reasoning)” to leave it. Nothing else changes — no deployment flag,
no second compose file, no restart. The list offers only models that both reason and carry a vision projector (`mmproj`) next to them.
The projector *is* multimodality in llama.cpp, and the thinking phase in the chat template is what
separates a reasoning model from a chat model — measured on Qwen3-VL-8B, which has a projector but
no thinking phase and is therefore not offered.

A fresh install seeds the mode its hardware can hold, and `deploy.sh` downloads exactly that model
plus the projector:

| Hardware | Mode | Model | Projector file | Measured |
|---|---|---|---|---|
| 24+ GB VRAM, 32+ GB RAM | single | Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS | `mmproj-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-F16.gguf` | 256K, every layer on the GPU (~21 GB VRAM) |
| 16 GB VRAM, 32 GB RAM | single | Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS | `mmproj-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-F16.gguf` | 15 392 MiB at 131 072, 12 expert layers in RAM, 102.5 t/s |
| 12 GB VRAM | single | Qwen3.6-35B-A3B-UD-Q2_K_XL | `mmproj-Qwen3.6-35B-A3B-UD-Q2_K_XL-F16.gguf` | 24 576 tokens, ~10 % of the layers in RAM |
| 8 GB VRAM | pair | Qwen3VL-4B + Qwen3.6-35B-A3B Q2 | — | 4 096 tokens; 72.6 t/s (small) / 31 t/s (unified) |
| CPU, 15+ GB RAM | single | Qwen3.6-35B-A3B-UD-Q2_K_XL | `mmproj-Qwen3.6-35B-A3B-UD-Q2_K_XL-F16.gguf` | 17.6 t/s, 11.3 GB RAM, 8K/16K/32K window by RAM |
| CPU, under 15 GB RAM | pair | Qwen3VL-4B + gpt-oss-20b-mxfp4 | — | 15.4 t/s (reasoning) |

Since v13.9 the project default is Qwen4 GSQ-RCO IQ3_XXS wherever its 10.7 GiB n-gram table fits in
RAM (16 GB and 24+ GB cards with 32 GB of system RAM). The 14.5 GiB transformer holds 128K on a 16 GB
card with twelve expert layers in RAM and 256K on a 24 GB card with every layer on the GPU; measured
102.5 t/s at 128K. The 12 GB tier keeps Qwen3.6 Q2_K_XL on purpose — Qwen4 there would need nineteen
expert layers plus the table — and its window is 24 576. A GPU host with only 24 GB of RAM keeps the
Qwen3.6 tier as well: the second GGUF file is the per-layer n-gram table (Engram) and must stay
resident.

The pair rows of a universal install reuse the same model file, so switching universal off in
the panel does not require a second 12–21 GB download; the admin can point them at other models
at any time.

The projector file name must contain the model's own name — `mmproj-<model>-F16.gguf` — or sit alone
in the model's subdirectory as `<model>/mmproj-F16.gguf`. A projector in a shared flat directory is
only matched by that name: without it, one model's encoder would silently be attached to another.

**The Model Hub downloads the projector with the model.** A multimodal GGUF repository ships its vision encoder as a separate file; the Hub attaches the best available one (F16, then BF16) and stores it as `mmproj-<model>-F16.gguf`, so the projectors of several models can share one models directory. A model downloaded before this rule has no projector and will not appear in the universal-model list until one is placed next to it.

Alternatives offered by the panel: Qwen3-VL 8B/32B, Qwen3.8-27B, gemma-4. Measured throughput on a
16 GB card: Qwen3.6-35B-A3B 105–119 t/s, gemma-4-26B-A4B 108–120 t/s, Qwen3.8-27B (dense) 32 t/s.
On CPU the dense 27B collapses to 2.8 t/s and is not usable.

`--two-models` keeps the pair on a fresh install even where one model would fit. An upgraded
installation keeps whatever mode it already had; the universal row is created empty.

## Models, licenses and sizes


### LLM Models (llama.cpp)

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf** | Reasoning (all tiers) | [Qwen License](https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF) | ~12 GB |
| **Qwen3VL-8B-Instruct-Q4_K_M** | Multimodal — chat/router/vision | [Qwen License](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF) | ~5.5 GB + mmproj ~1.1 GB |
| **bge-reranker-v2-m3-Q4_K_M.gguf** | Reranker (optional, CPU) | [MIT License](https://huggingface.co/BAAI/bge-reranker-v2-m3) | ~0.42 GB |
| **bge-m3-Q8_0** | Embedding (RAG) | [MIT License](https://huggingface.co/gpustack/bge-m3-GGUF) | ~0.6 GB |


### Qwen4 and its Engram table

Qwen4-35B-A3B carries a **per-layer n-gram table** (`per_layer_token_embd.weight`,
128 × 160,003,584 values) that is the model's second GGUF file — 11.5 GB at IQ4_NL,
i.e. almost as large as the transformer weights themselves. It is an embedding
lookup, not more layers, and it belongs in RAM: keep the main file on the card and
move only the table to the CPU.

```bash
llama-server -m Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf \
    -ngl 999 -fa on --jinja -c 24576 -ctk q4_0 -ctv q4_0 \
    -ot per_layer_token_embd.weight=CPU
```

Measured on the RTX 5060 Ti 16 GB: **13 123 MB of VRAM** (the transformer) and the
11.5 GB table in RAM, **1 935 t/s prompt and 122.0 t/s generation** — the last figure needs Qwen4's built-in MTP head, which llama.cpp enables with `--spec-type draft-mtp` and which costs no measurable VRAM. Without the
override both files compete for the card and llama.cpp offloads transformer layers
instead, which is the slower split. The table is why choosing Qwen4 on a 16 GB tier wants
**32 GB of system RAM** for the universal tier: the card holds the transformer, the
10.7 GiB table lives beside the OS and the other services (24 GB is the bare minimum
for a host that runs nothing else).

`--ple <table.gguf>` loads a table from any path and lets the precision be swapped
independently of the quant (BF16 for lossless, Q8_0, Q5_1, IQ4_NL); the quant's own
second file may then be absent. It needs a llama.cpp build with Qwen4 support —
`qwen4exp` exists in b12407 but its tokenizer does not, so b12973 or newer is
required. `--lazy-mode` reads a table on demand for SSD offload.

The reranker is optional: ~0.42 GB on disk, and a resident CPU llama-server holds about **0.9 GB of RAM**
(measured RSS). It is never offloaded to GPU memory and does not reserve a GPU queue slot.

**Choosing the reranker model.** It is a module like any other: Admin → Models → Reranker lists the GGUF
files whose type is `reranker` (recognised from the model's own name and architecture, so a renamed file
still appears in this card), shows the metadata read from the GGUF header and saves the choice together
with `RAG_RERANK_ENABLED` / `RAG_RERANK_CANDIDATES` / `RAG_RERANK_TIMEOUT`. The file is registered in
llama-swap's `cpu_only` group under the fixed name `reranker`; it must be a cross-encoder built with
`--reranking`. When no file is chosen the legacy path `/models/bge-reranker-v2-m3-Q4_K_M.gguf` is used,
so an existing installation keeps working.

### Image Generation Models (stable-diffusion.cpp)

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **Z-Image-Turbo (z_image_turbo-Q8_0)** | Image generation | [Apache 2.0](https://huggingface.co/leejet/Z-Image-Turbo-GGUF) | ~6.5 GB |
| **ae.safetensors** (VAE) | Variational autoencoder for Z-Image | [Apache 2.0](https://huggingface.co/Comfy-Org/z_image_turbo) | ~0.3 GB |
| **Qwen3-4B-Instruct-2507-Q4_K_M.gguf** | Text encoder for Z-Image | [Qwen License](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF) | ~2 GB |

### Image Editing Models (stable-diffusion.cpp)

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **Flux.2 Klein 4B (flux-2-klein-4b-Q8_0)** | Image editing (change colors, remove objects, stylize) | [Apache 2.0](https://huggingface.co/leejet/FLUX.2-klein-4B-GGUF) | ~5 GB |
| **flux2_ae.safetensors** | VAE for Flux.2 editing | [Flux License](https://huggingface.co/Comfy-Org/flux2-dev) | ~0.3 GB |

### Video Generation Models

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **ltxv-2b-0.9.8-distilled.safetensors** | LTX-Video 2B diffusion transformer + VAE | [LTX-Video License](https://huggingface.co/Lightricks/LTX-Video) | ~5.9 GB |
| **PixArt T5-XXL (text_encoder)** | T5 text encoder for LTX-Video | [PixArt License](https://huggingface.co/PixArt-alpha/PixArt-XL-2-1024-MS) | ~18 GB (disk, float32) |
| **wan2.2-ti2v-5b-turbo-Q4_K_M.gguf** | Wan 2.2 TI2V 5B Turbo diffusion transformer | [Apache-2.0](https://huggingface.co/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF) | ~3.4 GB |
| **Wan2.2_VAE.safetensors** | Wan 2.2 VAE | [Apache-2.0](https://huggingface.co/QuantStack/Wan2.2-TI2V-5B-GGUF) | ~1.4 GB |
| **umt5-xxl-encoder-Q8_0.gguf** | Wan text encoder | [Apache-2.0](https://huggingface.co/city96/umt5-xxl-encoder-gguf) | ~6 GB |

### Long-term Memory Models

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **nomic-embed-text-v1.5** | Text embedding for SLM retrieval | [Apache 2.0](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5) | ~500 MB |

### Morphological Analysis

| Package | Purpose | License |
|---------|---------|---------|
| **pymorphy3** | Russian morphological analysis for camera room name recognition (generates declension forms) | [MIT License](https://github.com/kmike/pymorphy3) |

### Voice Models

| Model | Purpose | License | Approx. Size |
|-------|---------|---------|-------------|
| **en_US-ryan-medium** | English TTS (male) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 MB |
| **en_US-ljspeech-medium** | English TTS (female) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 MB |
| **ru_RU-dmitri-medium** | Russian TTS (male) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 MB |
| **ru_RU-irina-medium** | Russian TTS (female) | [BSD-3-Clause (Piper)](https://huggingface.co/rhasspy/piper-voices) | ~63 MB |
| **Whisper medium** | Speech recognition | [MIT (OpenAI)](https://github.com/openai/whisper) | ~1.5 GB |

### Total Download Sizes (Approximate)

| Configuration | Approx. Download |
|---------------|-----------------|
| Minimal (Qwen3VL-4B + Qwen3.6-35B-A3B + bge-m3, 8 GB tier) | ~16 GB |
| CPU-only (Qwen3VL-4B + gpt-oss-20b-mxfp4 + bge-m3) | ~15 GB |
| Full LLM stack (Qwen3VL-8B + Qwen3.6-35B-A3B + bge-m3) | ~20 GB |
| + Image generation | ~29 GB |
| + Image editing | ~32 GB |
| + Voice (TTS + Whisper) | ~35 GB |
| + Video generation (LTX-Video + T5 encoder) | ~59 GB *(T5 encoder ~18 GB on disk in float32)* |
| Video generation switched to Wan 2.2 5B instead | ~41 GB *(no 18 GB T5 encoder; Wan adds ~11 GB)* |
| + Long-term memory (SLM embedding model) | ~59.5 GB *(SLM adds ~500 MB)* |

> **Note**: After downloading models, FLAI works completely offline. No external scripts or modules are loaded at runtime.

---

### Unlimited-SVG (optional image tracer)

`baidu/Unlimited-SVG` (MIT) redraws a raster image as editable SVG with the text kept as
`<text>`. FLAI runs the llama.cpp GGUF build in the optional CPU sidecar `with-svg-trace`:

| File | Size |
|---|---|
| `Unlimited-SVG-Q8_0.gguf` | 3.13 GB |
| `mmproj-Unlimited-SVG-F16.gguf` | 0.83 GB |

```bash
mkdir -p services/llamacpp/models/unlimited-svg
huggingface-cli download markldn/Unlimited-SVG-GGUF Unlimited-SVG-Q8_0.gguf \
  --local-dir services/llamacpp/models/unlimited-svg
huggingface-cli download markldn/Unlimited-SVG-GGUF mmproj-Unlimited-SVG-F16.gguf \
  --local-dir services/llamacpp/models/unlimited-svg
```

The folder is git-ignored. `./deploy.sh --with-svg-trace` starts the sidecar and writes
`SVG_TRACE_URL`; the tool is offered only while its `/health` answers. Details →
[SVG_TRACE.md](SVG_TRACE.md).

### WeMM-Video (optional video understanding)

`tencent/WeMM-Video-2B-GGUF` (Apache-2.0) watches a clip and answers in text. FLAI
runs it in the optional `with-video-understand` sidecar:

| File | Size |
|---|---|
| `language.gguf` | 2.4 GB |
| `audio.gguf` | 2.0 GB |
| `mmproj.gguf` | 0.64 GB |

```bash
mkdir -p services/llamacpp/models/wemm
hf download tencent/WeMM-Video-2B-GGUF --local-dir services/llamacpp/models/wemm
```

The folder is git-ignored. `./deploy.sh --with-video-understand [--download-models]`
starts the sidecar and writes `WEMM_VIDEO_URL`. `--models=none` (also
`--no-models`) downloads nothing and leaves the choice to Admin -> Model Hub.
Details → [VIDEO_UNDERSTANDING.md](VIDEO_UNDERSTANDING.md).

## Model setup in the admin panel

### GGUF Model Structure

llama.cpp runs in **router mode** (`--models-dir`), dynamically loading models from a shared directory:

```
services/llamacpp/models/
├── Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf             # Reasoning (all tiers)
├── bge-m3-Q8_0.gguf                            # Embedding
├── Qwen3VL-8B-Instruct-Q4_K_M/                 # Multimodal (subdirectory!) — chat/router/vision
│   ├── Qwen3VL-8B-Instruct-Q4_K_M.gguf
│   └── mmproj-F16.gguf                         # Vision projector
```

> ⚠️ **Multimodal models require a subdirectory** with the projector file named `mmproj-*.gguf` inside. The model server auto-discovers and loads it.

### Configure Models in Admin Panel

1. Log in as admin and go to `/admin` → **Models** tab
2. For each module (Multimodal, Reasoning, Embedding):
   - Select the GGUF model from the dropdown, set parameters, click **Save**

> 💡 **Changing the embedding model triggers automatic re-indexing** of all documents.

### Downloading, Deleting and Offline Model Files (Model Hub)

- **Downloading:** the **Model Hub** tab (admin) searches Hugging Face, shows a GPU/RAM fit badge per file, and downloads with progress, resume and sha256 verification. Progress is in a persistent active-downloads area outside search results, survives changing searches and is restored after same-tab reloads. Displayed total size uses grouped whole MB rounded up. A successful download writes a `.hubmeta` marker that records the model's companion files (mmproj, MTP/draft head, text encoder).
- **Model and service files:** each multi-part GGUF model displays the total size of all its shards. Shard tails, imatrix, MTP/draft heads and FastMTP sidecars are service files rather than independent model choices. For supported noMTP models with Q4_0 and Q8_0 draft heads, select one variant; Q8_0 is selected by default.
- **Deleting:** downloaded models show a **✓ Downloaded** badge with a **Delete** button — in the Hub tab and in the **«Downloaded models»** panel on the Models tab. Deleting a Hub-downloaded model removes it **together with its companions**; a model currently selected as a module base is refused.
- **Offline:** when Hugging Face is unreachable the Hub tab shows a warning and points to the manual path: drop `.gguf` files into `/models`, then press **«Update model list»** in the Models tab.
- ⚠️ **Manually placed files:** a `.gguf` copied into `/models` by hand has **no** `.hubmeta` marker, so deleting it removes **only that file** — its companions (e.g. `mmproj-*.gguf`, MTP head, text encoder) are not tracked and must be removed manually.

### Model Parameters

| Parameter | Multimodal | Reasoning | Embedding |
|-----------|------------|-----------|-----------|
| Context Length | 32768 (auto-fit: 24576 on 16 GB, 16384 on 8 GB, 8192 CPU) | 32768 on 24+ GB, 24576 on 16 GB / 16384 on 8 GB / 8192 CPU (auto-fit) | 512 |
| Temperature | 0.7 | 0.7 | – |
| Top P | 0.9 | 0.9 | – |
| Repeat Penalty | 1.1 | 1.15 | – |
| Timeout (s) | 120 | 120 | 120 |

> **Note:** Router classification always uses `temperature=0.1` (hardcoded) for deterministic query routing, regardless of admin panel settings.

> **⚠️ Warning — Repeat Penalty:** do not set Repeat Penalty too high in the admin panel. The defaults (1.1 / 1.15) are deliberately conservative; values like 1.6 severely degrade reasoning models — verified by A/B testing on the same prompt: 1.6 produced a burned context (59K chars of runaway reasoning + truncated answer), an empty answer, and an answer in the wrong language (4/4 failed generations), while 1.15 produced 4/4 clean, complete answers. Symptoms of an excessive penalty: the model spends the whole context on `reasoning_content` and never answers, stops right after the intro sentence, or drifts off the requested language. Occasional repetition during long code generation is better handled by the built-in repetition-loop detector (server-side) than by raising this parameter.

### Model Selection Guide

| Component | Default | Recommended Alternative | Notes |
|-----------|---------|------------------------|-------|
| **Chat/router/vision** | Qwen3VL-8B Q4_K_M (~5.5 GB) | Qwen3VL-4B Q4_K_M (~2.5 GB, 8 GB GPU & CPU-only) | Single multimodal model serves all three roles; always resident. Requires subdirectory with `mmproj-*.gguf` |
| **Reasoning** | Qwen3.6-35B-A3B Q2_K_XL (~12 GB) | gpt-oss-20b-mxfp4 (~11.3 GB, default in CPU-only mode) | MoE architecture: ~3B active params, ~106 tok/s. GPU mode: Qwen3.6-35B on all tiers (8 GB uses partial CPU offload). CPU-only mode: gpt-oss-20b-mxfp4 (native MXFP4, CPU-friendly) |
| **Embedding** | bge-m3 Q8_0 (~0.6 GB) | — | Single model for all tiers |

> **Context windows:** defaults are auto-fitted at deployment (`app/database.py:_autofit_context`). The universal row starts at 131 072 on a 16 GB card and at 262 144 on 24+ GB with Qwen4 (131 072 for Qwen3.6), 24 576 on 12 GB, and 8 192 / 16 384 / 32 768 on CPU by RAM (15 / 22 / 30 GB). The pair keeps 32768 (multimodal) and 32768/24576 reasoning on 24/16 GB, 16384 on 8 GB, 8192 in CPU-only mode. The admin panel enforces the bounds (512 … GGUF architecture max) and — also for context-only changes — fit-checks every save against the RAM/VRAM budget, rejecting values that cannot fit, then plans a background test load (dry-load) of the new config and automatically rolls the change back (restoring `context_length`) if the backend fails to load it.

> **Tip: for long-context and coding tasks use a context window of at least 64K (128K and above recommended).** The defaults are 262 144 on 24+ GB cards and 131 072 on a 16 GB card (the 16 GB figure is measured at 15 392 MiB with Qwen4) and 24 576 on 12 GB, which holds ~10 % of the layers in RAM. They fit because `VRAM_FIT_PERCENT` defaults to 95; at 85 the same loads miss by 129–383 MB and the fitter offloads a layer for nothing.

> **Tip: for coding and complex tasks use a model quantization no lower than Q2_K_XL (Q4_K_M and above recommended).** The window can be widened in the panel at any time; a quant cannot be recovered at runtime.

---
