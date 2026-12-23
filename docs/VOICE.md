# Voice: Transcription and Speech Synthesis


## Voice dialog

The web chat has a continuous voice dialog beside the one-shot voice message
button. On desktop the input row shows two icon-only buttons with tooltips:
`🎤` records a voice message as before and `🗣️` opens the voice dialog. On
mobile the row keeps one `🎤` button; tapping it opens a bottom sheet with
«Voice message» and «Voice dialog». Opening the dialog starts listen-on-pause
mode immediately: there is no Talk button and no extra VAD toggle. The panel is
a single compact row with the status, one primary control and the close button.
While listening the control is the red **Stop recording** button; while a turn
is transcribing, queued, thinking or speaking it becomes the dark-yellow
**Stop / Interrupt** button. The dialog hides the one-shot microphone and
per-message TTS buttons while open and releases the microphone and playback on
exit, error, reload or session switch.

The client keeps an armed recorder running from shortly before speech starts,
so the first word is not clipped. Recording begins after a few speech frames,
stops after about 1.2 s of silence, and posts the clip to
`POST /api/voice/dialog/turn` together with the session voice gender. The route
transcribes it with the existing Whisper client (one voice-dialog transcription
at a time), saves the recognized text as a normal user message and enqueues a
`voice_dialog` task on the same chat queue/priority class and `_gpu_lock` as
other chat turns. The worker makes one compact combined triage call
(`prompts/{ru,en}/voice_triage_combined.template`, JSON constrained) that returns
the action, slots and — for ordinary conversation — the short spoken reply. It
replaces the separate classifier-plus-answer calls: measured on the reference
host over 49 Russian/English utterances, the combined call scored 100% routing
against 98% for the separate flow and cut median time-to-first-sound from 1.84 s
to 0.93 s (`bench/voice_triage.py`, dataset
`tests/data/voice_triage_eval.jsonl`).

The layers:
- **Layer 1 — dialog:** the combined triage reply is saved directly; no second
  LLM call. The prompt includes the session voice-gender instruction so Russian
  self-references match the male/female TTS voice, a style instruction and the
  bounded recent session history (`VOICE_DIALOG_HISTORY_MESSAGES`,
  `VOICE_DIALOG_HISTORY_MSG_CHARS`).
- **Layer 2 — local actions without a second LLM call:** current time/date is
  formatted from the server clock; a reminder is created through the existing
  scheduler (`_exec_schedule_reminder`, triage returns a concrete
  `YYYY-MM-DD HH:MM` moment and text); FLAI help is answered from the existing
  help checks in human-readable language (`app/voice_help.py`), matched from the
  user transcript rather than the model-facing topic catalogue.
  `POST /api/voice/dialog/cancel` cancels only the caller's turn
  (owner-checked).
- **Layer 3 — external/heavy work:** the worker publishes a prepared prelude
  phrase from `prompts/{ru,en}/voice_preludes_by_style.json` (5 variants per
  each of `search`, `documents`, `reasoning`, `media`, `camera`,
  `long_handoff` in every response style, avoiding the last two used phrases)
  and hands the original transcript to the existing chat pipeline through the
  same queue. The client speaks the prelude while the normal pipeline runs;
  streamed results are spoken sentence by sentence. Video and background-task
  actions use the `long_handoff` pool: after the prelude the voice panel closes
  and the task continues in the chat with its normal notification.

The currently spoken sentence is highlighted in the answer with the CSS Custom
Highlight API (`::highlight(voice-reading)`) without changing the rendered DOM.
The same highlight is applied by the regular per-message TTS (`🗣️`) using
`::highlight(tts-reading)`; matching is token-based and strips Markdown so bold
text, inline code, links and URLs in the source sentence still match the
rendered message.

The mode is personal by session and history but does not reserve GPU/CPU while
idle. Multiple users may have the panel open; their turns queue with ordinary
chat fairness, background tasks yield as usual, and a running heavy GPU task is
not preempted (the panel shows the queued state and allows cancel). A voice turn
is bounded by `VOICE_DIALOG_MAX_TOKENS`; recording is capped by
`VOICE_DIALOG_MAX_SECONDS`. `VOICE_DIALOG_ENABLED=false` hides the entry point
and rejects the endpoint. Audio is not stored as an attachment; only the
transcript and answer messages are saved.


## Whisper ASR

Uses `onerahmet/openai-whisper-asr-webservice` (faster_whisper engine).

A voice message may be recorded on top of attached images: the transcript task carries the images, so the answer is re-queued as an image-chat task and the model sees both what you said and what you attached (voice in the legacy attachment slot and in the multi-attachment layout both pair correctly).

A message may carry several audio items at once — one microphone recording plus audio files, up to `MAX_CHAT_AUDIO` (4) in total (1 voice + 3 files, or 4 files). Every item is transcribed in order (the recording first, then the attachments in order), each transcript is saved as its own assistant message and labelled with the file name when several items ride the message, and the model's question is your typed text followed by all transcripts. An audio message is always answered: the answer continues as a document task (`doc_chat`) when a document is attached, as an image task when an image is, otherwise as a plain text task — a plain audio file next to a typed question used to be transcribed and left unanswered. Tasks share the same cap and the same transcription order.

Audio longer than `MAX_AUDIO_DURATION_SECONDS` (default 1800 s / 30 minutes; `0` disables the ceiling) is refused before Whisper is woken, with a localized notice naming the duration and the limit. The 15 MB upload cap is not a duration cap: 15 MB of a low-bitrate MP3 can hold more than an hour. `WHISPER_API_TIMEOUT` defaults to 600 s: measured on the reference CPU, Whisper runs at RTF 0.11–0.12 on long recordings (30/60/120 s took 6.9/7.2/13.8 s after a ~7 s cold start), so 30 minutes take roughly 200–230 s.

```bash
# Enable voice features (Whisper ASR; choose ONE TTS backend profile — with-voice-piper or with-voice-kokoro)
docker compose -f docker-compose.gpu.yml --profile with-voice-piper up -d
```

### Whisper on the GPU (optional)

CPU is the default and needs no VRAM. The ASR part is selected by its own profile,
separate from the TTS backend:

```bash
# CPU (default, unchanged): Whisper CPU + Piper
docker compose -f docker-compose.gpu.yml --profile with-voice-piper up -d
# or the ASR part alone, then a TTS backend of your choice
docker compose -f docker-compose.gpu.yml --profile with-whisper-cpu --profile with-tts-piper up -d

# GPU: Whisper on the card + Piper, without the CPU ASR container
docker compose -f docker-compose.gpu.yml \
  --profile with-whisper-gpu --profile with-tts-piper up -d
# then WHISPER_GPU=true in .env and restart flai-web
```

The two ASR containers have different names (`flai-whisper`, `flai-whisper-gpu`)
because compose profiles are additive: a second service cannot reuse a container
name, and selecting both families would otherwise put two servers on one port.
The app picks the endpoint from `WHISPER_GPU` unless `WHISPER_API_URL` is set
explicitly. With the GPU profile the transcription takes `_gpu_lock`, calls
`ensure_vram_for("whisper")` with the `WHISPER_VRAM_MB` budget, and the container
counts as a resident VRAM consumer whose eviction is a restart (only that releases
its CUDA context). Keep `WHISPER_GPU=false` unless chat and Whisper fit together.

### Cost of the voice services (measured)

| Service | Runs on | Model residency | Measured |
|---|---|---|---|
| Whisper (`medium`, faster_whisper) | **CPU**, 6 cores / 3 GB | loaded once in the container | 12 s of speech → **4.1–4.3 s** (RTF 0.33, `large-v3-turbo`); with `medium` it was 5.2 s, and 11.7 s on the old 2-core limit |
| Piper | **CPU**, 2 cores / 1 GB | loaded once | 12 s of speech → **2.0–2.5 s** (RTF 0.17–0.20) |
| Kokoro | **CPU** (`map_location="cpu"`), 6 GB | loaded once | one phrase well under a second |

None of them takes a GPU slot, `_gpu_lock` or VRAM: they are ordinary CPU
services, and the queue still serialises them, so two transcriptions never run
at once.

**Should Whisper run on a GPU when the card allows it?** It would cut RTF to
~0.05–0.1 (a one-minute message: ~25 s now, ~3–6 s then), but it needs three
things beyond flipping a flag: the NVIDIA runtime on the container, a CUDA build
of `ctranslate2` (the current image is CPU-oriented, `ASR_DEVICE=cpu`), and the
transcription routed through the GPU queue (`_gpu_lock` + `ensure_vram_for`) so a
voice message cannot collide with the chat or reasoning model. On a 16 GB card
`medium` (~2 GB) could live next to the chat model, not next to the reasoning
model, so the arbiter would evict it between turns. With the 6-core budget above,
CPU latency is one wait per voice message; the GPU path is worth it only for
long recordings and only as an opt-in profile.

Piper and Kokoro are not worth moving to the GPU at all: Piper is a small ONNX
model already running faster than real time, and Kokoro's 82M-parameter model
synthesises a phrase in well under a second on CPU — the GPU would save
milliseconds while taking VRAM the chat model needs.

## Voice isolation

Cleaning one recording on request. The model is Inworld's **Voice Isolator v1**
(64M parameters, 48 kHz, Apache-2.0) in the `services/voice-isolator` container:
it removes what surrounds the voice — music, traffic, room noise, other voices —
while the speaker's timbre, breaths and laughter stay. Ask to "isolate the
voice", "remove the noise and the music" or "clean up this recording" and attach
the audio: the answer is a new message with the cleaned recording as mp3 by default — a panel setting, and wav keeps it
lossless — with a player and a download. The original file is never modified.

**It is not a step in front of recognition.** Measured with `large-v3-turbo` on
the reference CPU host: the vendor's noisy sample and a speech-plus-music mix
were transcribed correctly from the raw audio, while the cleaned copies differed
by words ("street" → "streets", "alive" → "allied"); a speech-plus-heavy-noise
mix, still mostly readable raw, degraded further after cleaning ("from the
time…", "dumb creation…"). Whisper already ignores what surrounds the voice, so
cleaning belongs to playback and archiving, not to transcription — and no
transcription waits for it.

**Cost depends on the device, and the answer says which.** Measured on the
reference CPU host, a recording costs 12–20× its own length (5 s → 27–38 s,
10.8 s → 130–220 s). The same file on a 16 GB card took 3 s of model time — 6 s
end to end. The NVIDIA stack therefore builds the sidecar with CUDA and gives it
the card — and the buffer is the **render chunk**, not the recording. Measured
2026-12-04 with a 20 s clip on a 16 GB card, `--precision fp32`: 8 s chunks (the
checkpoint default) peak at **8 500 MB**, 4 s at 4 782, 2 s at 3 159, 1 s at
2 156 and 0.5 s at 1 203, with the same 8 s wall time on this clip. **The shipped
chunk is 2 s**: listened to on 2026-12-05 on real recordings, the 0.5 s and 1 s
outputs were audibly worse, so 2 s is the floor. At 3 159 MB it does not fit
beside the 14.5 GB Qwen4 default (14 884 + 3 159 + 1 200 above 16 311), so the
task still takes the global GPU lock and evicts the chat model through
`ensure_vram_for()`; the next answer reloads it in about 15 s. The old 8 s default
paid the same eviction with 5 GB more to move.
The reservation with `VOICE_ISOLATION_VRAM_MB=0` comes from the measured table in
`app/vram_estimate.py:voice_isolation_vram_mb`; an explicit number still wins. CPU-only and
AMD/Intel installations keep the CPU image and the same code path. Before
queueing, the tool asks the sidecar for the length and states the estimate for
the active device: a third of the recording plus ten seconds on a card, fifteen
times its length on the CPU — in seconds until a minute, in minutes above it.

A run can be cancelled while it is going: the task announces an "Isolating the
voice..." stage, the chat shows its stop button while that stage lasts, and the
button flags the task. The web app then calls the sidecar's `POST /cancel`, which
terminates the CLI process, and the chat reports the cancellation instead of a
half-written file. `POST /api/queue/voice/cancel` does the same for a caller that
has no task id.

Input is any container Whisper accepts: the sidecar extracts the audio track with
ffmpeg, so an `.mp4` attachment behaves like a `.webm` recording. One request
runs at a time and a second is refused with `503`; the weights (245 MB) are
downloaded on the first request into `data/voice-isolator`, after which the stack
needs no network.

| Setting | Default | Meaning |
|---|---|---|
| `VOICE_ISOLATION_URL` | empty | Sidecar address; empty disables the client |
| `VOICE_ISOLATION_ENABLED` | `1` | Master switch |
| `VOICE_ISOLATION_TIMEOUT_S` | `7200` | One file, sidecar side |
| `VOICE_ISOLATION_MAX_MB` | `100` | Largest upload |
| `VOICE_ISOLATION_MAX_MINUTES` | `30` | Hard ceiling of the sidecar |
| `VOICE_ISOLATION_ACTION_MAX_SECONDS` | `300` | Longest recording the action accepts |
| `VOICE_ISOLATION_HEALTH_TTL_S` | `60` | How long an availability answer is trusted |
| `VOICE_ISOLATION_VRAM_MB` | `0` | VRAM reserved on a card; `0` derives it from the chunk (measured table) |
| `VOICE_ISOLATION_CHUNK_SECONDS` | `2` | Render chunk; shipped 2 s (3 159 MB) — 0.5 s and 1 s were audibly worse on real recordings. `0` = the checkpoint's 8 s |
| `VOICE_ISOLATION_OVERLAP_SECONDS` | `0` | Crossfade between chunks; `0` is the checkpoint's 2 s |
| `VOICE_ISOLATION_FORMAT` | `mp3` | Format of the delivered file: `mp3` or `wav` |

The container starts with every voice profile (`with-voice-piper`,
`with-voice-kokoro`, `with-whisper-cpu`, `with-whisper-gpu`), so an installation
that can transcribe can also clean. It is limited to 2 CPUs and 8 GB: peak RSS
is about 7 GB for a 10.8 s file (the peak follows the 8-second render chunk),
and 2 GB and 4 GB ceilings were killed by the runtime. The limit is a ceiling,
not a reservation — an idle container holds about 50 MB.

Isolation removes what surrounds the voice; it does not restore bandwidth the
microphone never captured, and it does not choose between two talkers at the same
level.

**A song is the hard case, and often beyond it.** Measured on a vocal mixed with
music at a comparable level: the output kept 11–19 % of the input level and about
three quarters of the timeline came out near-silent — the model removes the vocal
together with the music. The streaming variant behaves the same way, so this is
the model, not the pipeline; v1 is a denoiser, not a source separator. When the
person says the result sounds incomplete, that is the reason.

### Lifecycle contract

The isolator answers the same two routes as the music sidecar, so the resource
manager decides by what the service reports instead of by its container type:

- `GET /v1/vram_info` returns `models_loaded`, `busy` and the CUDA numbers. Between
  requests the model does not exist — it lives in the child process — so an idle
  sidecar reports `models_loaded: false` and zero allocated memory, on CPU and on
  a card alike.
- `POST /v1/unload` ends the running child and reports `cancelled`. It is the same
  action as `/cancel`: there is nothing else to release, and no restart step.

Before an isolation takes the card, `release_voice_isolation_vram()` asks these
routes and ends a still-running child; the container is never restarted for it.

**Whisper is the one exception, and the code says so.** The ASR image is
third-party and has no unload route, so its CUDA context is released by
restarting `flai-whisper`. That is reported as a restart — the call returns
whether the container came back, not "unloaded".

### Daily allowance and the queue

The sidecar serves one request at a time, so a second one waits. Two facts the
answer now states instead of hiding: the queue position at enqueue time, and the
daily ceiling.

- `VOICE_ISOLATION_DAILY_MINUTES` (panel, default 60, `0` disables) is charged in
  **input seconds per account per day**, in Redis with a two-day TTL. A recording
  that does not fit the remaining allowance is refused before it is promised,
  with the limit in the message. Five minutes of audio costs 75–100 minutes on the
  CPU, which is why the ceiling exists at all.
- The answer adds "there are N requests ahead of it" when the enqueue position is
  above one, and the stated wait includes their estimated time.

## Stem separation

A second optional sidecar answers the question the isolator cannot. Measured on a
song, `isolate_voice` kept 11-19 % of the level and lost the voice as well; the
job "separate the vocals from the music" is Demucs, not a denoiser.

- The tool is `separate_stems`, offered only while the sidecar answers `/health`
  (the same rule the camera follows). It reads the recording attached to the
  message, asks the sidecar for its length first and refuses over
  `STEM_MAX_MINUTES` (15) before promising anything.
- The sidecar runs Demucs v4 `htdemucs` (MIT, ~80 MB of checkpoints on first use)
  and returns one zip with `vocals.mp3` and `accompaniment.mp3`; the answer is a
  file in the chat with a player and a download.
- It runs on the crawler's CPU lane, takes no GPU lock, and is **CPU-only in this
  image**: the CUDA build needs about 7 GB of a 16 GB card, which is more than the
  chat model can spare, and without a gate it would collide with it. Measured
  2026-12-04 on the reference host: a 6.2 s song took **6.2 s warm** and
  14.7 s on the first run, which also downloads the checkpoints; peak RSS was
  951 MB and the card did not move. Measured 2026-12-09 on a full **180 s** track:
  **83.5 s** (RTF 0.46, the per-request model load included). The announced
  estimate is built from that point plus ten seconds, not from the old 1.0x guess.
- The whole scenario is one conversation: `generate_music` writes the song, then
  `separate_stems` returns `vocals.mp3` and `accompaniment.mp3`. The two tools are
  advertised together; there is no separate skill for the chain.
- Unlike isolation there is no daily allowance: this is one deliberate action like
  a video, and the GPU budget (see `VRAM_MANAGEMENT.md`) does not count a CPU lane.

Configuration: `STEM_SEPARATION_URL`, `STEM_SEPARATION_ENABLED`,
`STEM_MAX_MINUTES`, `STEM_SEPARATION_TIMEOUT_S`. Deploy with
`deploy.sh --with-stems` (profile `with-stems`).

## Piper TTS

Uses ONNX Piper models for text-to-speech.

```bash
# Download voice models (see services/piper/download-voices.sh)
mkdir -p services/piper/piper_models

# English (male)
curl -L -o services/piper/piper_models/en_US-ryan-medium.onnx \
  "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium/en_US-ryan-medium.onnx"

# Russian (male)
curl -L -o services/piper/piper_models/ru_RU-dmitri-medium.onnx \
  "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx"
```

## Kokoro TTS

Higher-quality backend (ElevenLabs-level). Selected with `--with-voice-kokoro` / `--profile with-voice-kokoro`. Models are downloaded in one step by `services/kokoro/download-model.sh` (the deploy script runs it automatically):

```bash
bash services/kokoro/download-model.sh
```

## Choosing the backend: Piper vs Kokoro

| Criterion | Piper (default) | Kokoro |
|-----------|-----------------|--------|
| Model size on disk | ~0.24 GB (4 medium voices) | ~0.95 GB (3 model files + voices + espeak-data) |
| Service memory limit | 512 MB | 6 GB |
| Idle RAM (no TTS activity) | ~200–300 MB | ~1.6 GB with the torch worker warm; drops to the Flask process after `KOKORO_WORKER_IDLE_TIMEOUT` (default 600 s), RUAccent already unloaded at 300 s |
| RAM during active sessions | ~500 MB (all 4 voices cached) | ~3–5.5 GB (RUAccent + model in worker; peak during long phrases) |
| Russian quality | Good (WER 4.38%) | Higher (WER 2.50%, studio actors) |
| Russian voices | `dmitri` (male), `irina` (female) | `dima` (male), `sveta` (female) |
| Russian pronunciation | espeak-ng phonemes, no real word stress | RUAccent: lexical stress, yo restoration, akanye, orthoepy |
| First phrase (fresh container) | ~0.8 s | **~2 s** — a background warmup (one full ru synthesis) runs right after container start (`KOKORO_WARMUP_G2P=1`, default on) |
| Subsequent phrases (same session) | ~0.7–0.8 s | RU ~1.1 s |
| First RU phrase after idle | none — voices stay cached | Depends on `KOKORO_G2P_IDLE_TIMEOUT` (default 300 s): after it expires without a Russian request the RUAccent G2P worker (~3.1 GB) is auto-killed to return RAM, and the next Russian phrase reloads it (~10–11.5 s). Set `0` to never unload (always warm, +3.1 GB RAM permanently). EN is not affected. |

> **Memory notes (measured):** Piper caches every used voice in memory — with all 4 voices loaded it reaches ~497 MiB (limit 1 GB). Kokoro holds ~4.5 GB after its startup warmup (model + RUAccent worker) and releases ~3.1 GB to the OS after `KOKORO_G2P_IDLE_TIMEOUT` seconds without Russian TTS (default 300 s) — a quiet period is followed by a single slower first Russian phrase (~10–11.5 s, then ~1.1 s).

#### Kokoro tuning parameters (.env)

| Parameter | Default | Effect |
|-----------|---------|--------|
| `KOKORO_WARMUP_G2P` | `1` | Runs one full ru synthesis in the background right after container start. With it, the first Russian phrase after deployment takes ~2 s instead of ~55 s. The port is up immediately, so a user clicking during warmup simply takes the regular cold path. Disable (`0`) to keep idle RAM at ~1.6 GB. |
| `KOKORO_G2P_IDLE_TIMEOUT` | `300` | Seconds without a Russian request before the RUAccent G2P worker (~3.1 GB) is terminated to free RAM. Trade-off: longer = always-warm Russian synthesis (no ~10 s reload penalty) at the price of permanently higher RAM; `0` = never unload. |
| `KOKORO_WORKER_IDLE_TIMEOUT` | `600` | Seconds without any TTS request before the torch synthesis worker (~1.5 GB with the model) is terminated. The next phrase starts a fresh worker and reloads the model (~1.5 s). `0` = never unload. |
| `KOKORO_TIMEOUT` | `60` | Web-app client timeout for one synthesis request (code default in `app/config.py`). Covers a cold RUAccent load (~10–20 s) plus model reload under host load; raise it (e.g. to `120`) if cold starts come close to the limit and cause client timeouts. |

---
