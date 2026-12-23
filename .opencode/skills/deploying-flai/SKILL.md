---
name: deploying-flai
description: "Use when an AI agent must install, update or verify a FLAI deployment on a server the user names — a fresh clone, an update of an existing installation, or a check that a running install is healthy."
---

# Deploying FLAI

## What this skill is for

The user points an agent at this repository and a server, and the agent deploys
FLAI there: inspects the host, asks only what it cannot detect, runs the supported
script, downloads the models, verifies the result and reports. This is the
procedure to follow — `deploy.sh` stays the source of truth for flags and defaults,
and its `--help` must be read before running it.

The target is a self-hosted installation on the user's own hardware: one machine,
Docker, no cloud on the processing path.

## Hard rules

- **Only the host named in this request.** A host listed in an SSH config, a panel
  or a previous conversation is not permission. If no host is named, ask.
- **Approval before** writing `.env`, pulling models (tens of gigabytes), opening a
  port to the network, changing an existing installation, deleting a file, or
  running the test suite.
- **Back up the database before any update of an existing installation** and check
  the dump is not empty:
  `docker exec flai-postgres pg_dump -U flai -d flai > backups/pre-update_$(date +%F_%H-%M-%S).sql`
- **Never print a secret.** `SECRET_KEY`, API keys and tokens stay on the host; show
  a mask when reporting.
- **`deploy.sh` creates `.env` only when it is absent.** An existing `.env` is never
  rewritten — treat it as the user's configuration, not as a generated file.
- Do not invent compose commands: the script resolves the file and the profile list.
  When a command is needed outside the script, take it from the script's own output.
- AMD and Intel are **experimental** (never run by this project). Detect the vendor
  and confirm with the user before choosing one.

## Phase 0 — Recon (read-only)

Run on the target host and report a table, not prose:

```bash
uname -a; cat /etc/os-release | head -2
docker --version; docker compose version; docker info 2>/dev/null | grep -E "Runtimes|Storage"
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null
free -h; df -h /; nproc
ss -ltn 2>/dev/null | grep -E ':5000|:8080' || true
ls -la .env 2>/dev/null; docker ps --format '{{.Names}}\t{{.Status}}' | head
```

What the answers decide:

| Finding | Consequence |
|---|---|
| NVIDIA with `nvidia-smi` and the nvidia runtime | GPU mode, `docker-compose.gpu.yml` |
| No NVIDIA, but `amdgpu`/`vulkaninfo` | Vulkan (experimental) — confirm first |
| No GPU at all | `--cpu`, slower, media downscales automatically |
| Free RAM under ~16 GB | A smaller profile; the memory-embedding sidecar (`with-slm`) and Kokoro are the first to drop |
| Free disk under ~40 GB | Models will not fit; ask before starting |
| `.env` exists | An update, not an install — back up first |
| Containers already running | An update; never `down -v` |

## Phase 1 — Ask, then act

Ask in one message, with the detected default first. Do not ask what recon answered.

| Decision | Default | What to say |
|---|---|---|
| CPU-only or GPU | detected | «Нашёл RTX 5060 Ti, 16 ГБ — ставлю GPU-режим, если не против» |
| Optional services | none | image generation (+~7 GB disk, VRAM), video LTX or Wan (Wan needs ≥24 GB VRAM), RAG/Qdrant, memory embedding sidecar (`with-slm`; the PostgreSQL memory store itself is built in and works lexically without it), web search, crawler, voice (Whisper + Piper or Kokoro ~6 GB RAM), Docling structured PDF/DOCX extraction (`--with-docling`), the `run_python` code interpreter (`--with-code-interpreter`) |
| Models now or later | now | ~20–30 GB download and 20–60 min; without them the interface starts but nothing answers |
| Exposure | `localhost:5000` | LAN (`0.0.0.0`) or a reverse proxy with TLS — ask which, and never expose 5000 to the internet unwrapped |
| Admin password | none | you will set it with `flask admin-password`; ask for a password or let the user set it later |
| Data location | repo `./data` | mounted volume; say where documents and uploads will live |

## Phase 2 — Install

```bash
git clone <repo> flai && cd flai
git checkout <release branch or tag>       # never a feature branch for a deployment
./deploy.sh --download-models [flags] --help first
```

The full key set, and every one of them is a documented flag of the script:

| Keys | What they start |
|---|---|
| `--with-image-gen` | stable-diffusion.cpp (image generation and editing) |
| `--with-rag` | Qdrant (document search) |
| `--with-slm` | the lightweight CPU memory-embedding sidecar (`flai-memory-embed`, FastEmbed/ONNX, semantic recall; enabled by default since v14.1; the PostgreSQL long-term-memory store is always enabled) |
| `--without-slm` | omit the memory-embedding sidecar (lexical recall only; opt-out from the default) |
| `--with-search` | SearXNG (web search) |
| `--with-crawler` | Crawl4AI (deep site reading) |
| `--with-net-tools` | the network diagnostics sidecar (dig, whois, ping, mtr, nmap, iperf3); its token is generated and access is granted per user in the panel |
| `--with-voice` / `--with-voice-piper` | Whisper ASR + Piper TTS (the two spellings are the same choice) |
| `--with-voice-kokoro` | Whisper ASR + Kokoro TTS |
| `--with-video` | LTX-Video (fast, clips up to 10 s) |
| `--with-video-wan` | Wan 2.2 (quality, 5 s, GPU only) |
| `--with-music` | ACE-Step 1.5 music generation (`flai-music`, MIT; ~11 GB of weights on first start; writes `MUSIC_URL`) |
| `--with-stems` | Demucs stem separation into vocals and accompaniment (`flai-stem-separator`, MIT, CPU-only, ~80 MB of checkpoints on first use; writes `STEM_SEPARATION_URL`) |
| `--with-svg-trace` | Unlimited-SVG raster-to-SVG tracing (`flai-svg-trace`, MIT, CPU-only, 3.8 GB of GGUF; writes `SVG_TRACE_URL`) |
| `--with-docling` | Docling structured PDF/DOCX extraction (`flai-docling`, CPU-only; writes `DOCLING_ENABLED=true`, `DOCLING_URL` and a generated `DOCLING_API_TOKEN`) |
| `--with-code-interpreter` | the `run_python` sandbox with pandas/matplotlib/openpyxl (`flai-code-interpreter`, CPU-only; writes `CODE_INTERPRETER_ENABLED=true`, `CODE_INTERPRETER_URL` and a generated `CODE_INTERPRETER_API_TOKEN`) |
| `--with-video-understand` | WeMM-Video 2B clip understanding (`flai-wemm`, Apache-2.0, 5.0 GB, CUDA build on NVIDIA and CPU elsewhere; writes `WEMM_VIDEO_URL`) |

Every voice profile above also starts `flai-voice-isolator` (Inworld Voice Isolator v1, ~245 MB of
weights on first request, writes `VOICE_ISOLATION_URL`) and it is the only thing that writes that key.
The sidecar runs on CPU on CPU/AMD/Intel hosts and on CUDA on NVIDIA hosts; its action is capped at five minutes (`VOICE_ISOLATION_ACTION_MAX_SECONDS`, default 300) and it is never part of the recognition path.
| `--cpu` | CPU-only mode |
| `--gpu-nvidia` / `--gpu-amd` / `--gpu-intel` | the platform (AMD and Intel are experimental) |
| `--build` | build all service images locally instead of pulling the prebuilt ones (default: GHCR, with the Docker Hub mirror as a fallback) |
| `--platform=NAME` | the same as one option: `auto|nvidia|amd|intel|cpu` |
| `--download-models` | download the model files for the chosen profiles (alias `--models=auto`) |
| `--models=none` / `--no-models` | download nothing; pick models in Admin -> Model Hub |
| `--run-tests` | run the test suite after deployment |
| `--two-models` | keep the multimodal + reasoning pair instead of one universal model |
| `--strict-stack` | switch off the services the flags do not name (without it an existing `.env` is additive) |
| `--skip-disk-check` | continue past the disk estimate; it counts a whole installation, so an update that already holds most of it can fit — both numbers are still printed |
| `--down` | stop the stack and exit: the main compose project (all profiles) and the camera sidecar, then list any `flai-*` container it did not start |
| `--rollback` | restore the previous image tag recorded by the last deployment after a mandatory pre-rollback database backup; it never downgrades the database and warns when the new schema may be incompatible |
| `--help` | the authoritative list, always read it first |

`--with-video` and `--with-video-wan` are mutually exclusive; the voice backends
are too. `--down` never passes `-v`, so the database and the uploads survive it;
`docker compose down -v` is the only command that deletes them, and it must never
be run on a user's behalf without an explicit request.

The script checks prerequisites, creates directories, writes `.env` from
`.env.example` with a generated `SECRET_KEY`, resolves the compose file and
profiles, generates the llama-swap config, downloads models and pulls the prebuilt
service images (GHCR, then the Docker Hub mirror, then a local build as fallback;
`--build` forces a local build).

## Phase 3 — Models and the operating mode

Sizes come from `./deploy.sh --help`; quote them instead of estimating. Check the
disk **before** the download and say what remains after it. A model download can be
deferred: the stack starts, `/health` is green, and the first message then takes a
model load. Tell the user which of the two they are choosing.

**The deployment picks the operating mode from the hardware, and the mode decides
what to download.** One universal model (chat + vision + reasoning) where it fits,
the multimodal+reasoning pair below that:

| Hardware | Mode | Model to download (+ projector) |
|---|---|---|
| 24+ GB VRAM, 32+ GB RAM | one model | `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS` + projector, 262 144 tokens (every layer on the GPU) |
| 16 GB VRAM, 32 GB RAM | one model | `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS` + projector (15 392 MiB at 131 072, 12 expert layers in RAM, 102.5 t/s) |
| 12 GB VRAM | one model | `Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf` + projector (24 576 tokens, ~10 % of the layers in RAM) |
| 8 GB VRAM | pair (4 096 tokens) | Qwen3VL-4B + Qwen3.6-35B-A3B Q2 |
| CPU 15+ GB RAM | one model | `Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf` + projector (8K / 16K / 32K window by RAM) |
| CPU < 15 GB RAM | pair | Qwen3VL-4B + gpt-oss-20b-mxfp4 |

`./deploy.sh --models=auto` (alias `--download-models`) does this itself and downloads
**only** the tier's set; `--models=none` skips the download and leaves the choice to
Admin → Model Hub. A non-interactive run defaults to `none`; a TTY run asks.
`--two-models` keeps the pair on a fresh install even where one model would fit (the
reasoning model is then fetched without a projector, so the app does not enable
universal). The Qwen4 tier needs 32 GB of system RAM for its 10.7 GiB n-gram table; a GPU
host with 24 GB keeps the Qwen3.6 tier (Q4_K_M on 24+ GB, IQ3_XXS on 16 GB). The 131 072 and
262 144 windows need `VRAM_FIT_PERCENT=95`, the default. **The projector name must contain the
model's own name** (`mmproj-<model>-F16.gguf`) unless it sits alone inside the
model's own subdirectory — the app matches it that way and will not offer a model
without one.

Do not switch the mode by editing the database or the generated llama-swap config:
the admin panel is the supported switch, and it also fits the context window.

## Phase 4 — Verify (always, even when the script says "complete")

```bash
docker ps --format '{{.Names}}\t{{.Status}}' | grep flai
curl -s http://localhost:5000/health
docker exec flai-web flask admin-password '<password>'
```

| Check | Pass looks like |
|---|---|
| Containers | every `flai-*` container `Up (healthy)` |
| Image source | `docker inspect --format '{{.Config.Image}}' flai-web` names the release tag from `ghcr.io/barval` (or `docker.io/barval` when the mirror was used); a local build is expected only with `--build` or after both pulls failed — report which path ran |
| `/health` | `status: ok`, and `services.database`, `redis`, `llamacpp` are `ok` |
| Memory | `services.slm` is `ok` (PostgreSQL memory store, always enabled); `services.memory_embed` is `ok` when the default `--with-slm` sidecar is deployed, `unreachable` is expected with `--without-slm`; if the sidecar is down memory still recalls lexically, so check both values |
| Login page | `GET /` answers `200` |
| PWA and metrics | `GET /manifest.webmanifest` answers `200` as `application/manifest+json`, `/sw.js` answers `200` with `Service-Worker-Allowed: /`, and `/metrics` carries `flai_open_fds`, `flai_web_info`, `flai_stage_duration_seconds` and `flai_gpu_lock_wait_seconds`; `WEB_PUSH_VAPID_FILE` (default `data/web_push_vapid.json`) is writable under the bind-mounted data directory |
| Admin | the password command returns success; it is set, not printed |
| Operating mode | `curl -s -b <admin-cookie> /admin/api/models/universal` lists the mode the hardware should have; a model entry means single-model mode |
| First answer | one real message through the UI or `/v1/chat/completions` returns text |

Report each row as PASS or NOT VERIFIED. A green container says nothing about the
code inside it; only the checks above do.

## Phase 5 — Update an existing installation

**The supported update is the install command itself, with the same flags**:

```bash
docker exec flai-postgres pg_dump -U flai -d flai > backups/pre-update_$(date +%F_%H-%M-%S).sql
git checkout <release branch or tag> && git pull --ff-only
./deploy.sh --download-models <the same flags as the install>
```

It keeps the existing `.env`, pulls the prebuilt images for the new release tag
(GHCR, then the Docker Hub mirror, then a local build as the last fallback) and runs
`up -d`; `--build` builds every service locally instead. A PostgreSQL major-version
bump is migrated by the script before the stack starts: it takes a `pg_dump` and a
tar backup of the old volume, replaces the volume, restores the dump on the new image
and aborts on a downgrade or a stopped database with pending data. `docker compose up -d` alone
restarts the old images and is not an update. The script prints the compose command it
used; take the file and profiles from that output, never from memory. After a successful
deployment the script writes `.flai-deploy-state` (previous image tag, current tag, compose
file and profiles; git-ignored) and updates `FLAI_IMAGE_TAG` in `.env` so
`./deploy.sh --rollback` can return to the previous tag after a fresh PostgreSQL backup.

Without the script, the equivalent sequence — note `pull` before `up -d`:

```bash
docker compose -f <file> config >/dev/null        # catches a broken merge before it starts
docker compose -f <file> pull
docker compose -f <file> up -d
```

Then check that what runs is what the install command names:

```bash
docker compose -f <file> ps --services            # compare with the profiles in use
```

A service missing from that list means `.env` advertises a feature that is not running
(search without `searxng`, the optional memory embedding sidecar without `memory-embed`, no TTS container). The PostgreSQL memory store itself is part of `flai-web`, not a sidecar.

- `./app`, `./modules`, `./prompts` are bind-mounted: a restart is enough.
- **`services/*` is baked into images.** A fixed bug there keeps running until the
  service is rebuilt. `memory-embed` (`flai-memory-embed`) is the current example — check which
  services the release touched and rebuild exactly those.
- **A changed default does not reach the user.** Their `.env` keeps the value from
  the first install and beats the code fallback. Say which defaults changed since
  their last install and offer both ways: edit `.env`, or save the value in Admin →
  Settings (the panel value overrides `.env`, and the panel marks each field's
  source and the value this version ships).
- Never overwrite `.env` from `.env.example`: it carries their secrets and choices.
  Since v13.3 a run without the original flags does not switch optional services off:
  the script keeps the existing `.env` and restores the previous optional profiles from
  `.flai-deploy-state` and active `.env` keys (`--strict-stack` opts into switching
  them off). `--without-slm` overrides the additive guard explicitly, and switching the
  TTS backend replaces the previous backend URL. Repeat the flags anyway so the stack
  is explicit. `tests/test_deploy_scripts.py` covers fresh and additive-update `.env`
  flows; `tests/test_deploy_down.py` covers stopping every profile.
- After the update, repeat Phase 4.

## Phase 6 — Rollback

Preferred on a deployed host: run `./deploy.sh --rollback` (or `./deploy-ru.sh --rollback`).
It reads `.flai-deploy-state`, takes a mandatory `pg_dump` backup under
`backups/pre-rollback_*.sql` (and refuses if `flai-postgres` is not running), starts the
previous image tag with the recorded compose file and profiles, and warns that the database
schema is not rolled back. If the state file is missing or the rollback command is
unavailable, stop the stack, return the checkout to the previous tag or branch, pull the
previous images (or rebuild the same services with `--build`) and `up -d`. Restore the
database only on an explicit instruction, and only from a dump whose size was checked.
Report what was lost between the backup and the rollback.

## Phase 7 — When something fails

```bash
docker logs flai-web --tail 100
docker logs flai-llamaswap --tail 50
docker compose -f <file> config | head -40
nvidia-smi
```

- Port 5000 busy: stop the other process or change the mapping; do not kill a
  service the user did not mention.
- `unhealthy` on `flai-memory-embed`: the optional embedding sidecar is down; memory
  still works lexically, but semantic recall is degraded. Check `services.slm` and
  `services.memory_embed` in `/health`, then `docker logs flai-memory-embed --tail 50`.
  The old `flai-slm` container no longer exists; a leftover one means an incomplete
  update (`docker rm -f flai-slm` after confirming, keeping its volume for migration).
- Out of VRAM: smaller model set or CPU mode; the router and the queue will not fix
  a card that cannot hold the model.
- More: `docs/TROUBLESHOOTING.md` and `docs/VRAM_MANAGEMENT.md`.

## Report

```text
FLAI deployment — <host>

Mode:        GPU (NVIDIA, 16 GB) / CPU
Profiles:    image gen, RAG, search
Version:     vX.Y
URL:         http://<host>:5000
Models:      downloaded (N GB) / deferred
Health:      status ok · database ok · redis ok · llamacpp ok · slm ok
Checks:      containers PASS · login PASS · first answer PASS
Not done:    <what was skipped and why>
Next:        <admin password, reverse proxy, backups>
```
