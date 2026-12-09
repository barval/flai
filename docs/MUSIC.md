# Music generation

FLAI can turn lyrics and a style prompt into a sung song. The model runs in its own
container (`flai-music`) because it pins its own PyTorch stack; the web application only
speaks its REST API.

| Item | Value |
|---|---|
| Model | ACE-Step 1.5, `acestep-v15-turbo` (2B DiT) + `acestep-5Hz-lm-0.6B` |
| Licence | MIT for code and weights |
| Image | 20.8 GB on disk (about 9 GB compressed when pulled); weights are a volume, 11 GB on first start |
| Enable | `./deploy.sh --with-music`, or `--profile with-music` manually |
| Settings | `MUSIC_URL` (empty disables the module), `MUSIC_TIMEOUT_S`, `MUSIC_MODEL`, `MUSIC_LM_MODEL`, `MUSIC_DEFAULT_DURATION_S`, `MUSIC_MAX_DURATION_S` |

## Requirements

| | GPU host | CPU-only host |
|---|---|---|
| VRAM | 8 GB minimum (6.9 GB measured peak), 16 GB comfortable | — |
| RAM | ~6 GB (offloaded weights) | **15 GB** measured |
| Disk | image 20.8 GB on disk + weights 11 GB | image 11.8 GB on disk + weights 11 GB |
| Image | `flai-music:cuda` (`services/music/Dockerfile`) | `flai-music:cpu` (`Dockerfile.cpu`, CPU torch wheel) |
| Speed, 30 s song | 12–15 s | 4–5 min (~8x real time) |
| Enable | `./deploy.sh --with-music` | `./deploy.sh --cpu --with-music` (the script warns when the host is tight) |

AMD and Intel hosts have no CUDA image: they run the CPU stack, where music runs only when
the deploy script is asked for it with `--with-music` (the CPU path is described below).
That combination is not measured.

The 8–12 GB tiers run the 2B pair after the chat model is evicted from the card; the music
container releases VRAM when the song is done, so chat reloads on its next message. The XL 4B
tier needs ≥12 GB with offload and 19 GB of weights — it is not part of the default install.

## What it costs

Measured on an RTX 5060 Ti (16 GB) with `nvidia-smi` sampled every 200 ms:

| Measurement | Value |
|---|---|
| Idle after load | 5.5 GB |
| Peak, 30 s song | 6.9 GB |
| 30 s song, wall clock | 12–15 s |
| 45 s song | 14–17 s |
| Model load | 18–26 s: DiT plus the 0.6B LM (19 s of it is the LM) |
| Container start until `/health` | 9.2 s (3.2 s command + 6.0 s process) |
| Cold path, restart to finished song | ~39 s (9.2 + 18 + 12) |

The earlier figure of ~170 s for the first song after a container start did not
reproduce on 2026-12-01 and is withdrawn: the container was up in 9.2 s, `/v1/init`
took 26 s with the card free and 18–19 s when warm, and a 30 s song took 12.2 s.

The music module is a full GPU task: the queue unloads llama.cpp before it, and the
sidecar is restarted afterwards because only a new process can drop the CUDA context
it accumulated. The restart no longer blocks the answer: it runs in the background
preload that follows every task, so a finished song reaches the chat immediately and
the card is reclaimed behind it.

Since v13.8 the sidecar also answers a lifecycle contract — `GET /v1/vram_info` and
`POST /v1/unload` (`services/music/flai_contract.py`, served on top of the upstream
app, no upstream file patched). The resource manager asks what is held and unloads the
weights first, then decides by fact whether a restart is still needed. Measured
2026-12-01: the unload takes 4 s and leaves ~180 MB of process memory in a clean state
(2.2 GB only after a failed init); the following `ensure_vram_for("multimodal")` found
15 399 MB free against 14 178 MB needed and loaded the chat model **without restarting
the sidecar**. A restart remains the fallback for a card where the remainder does not
fit.

Two rules keep a render from being evicted under itself. Measured 2026-12-03: a
60-second song answered "Music generation failed", the sidecar log showed `POST
/v1/unload` at the same second as the start and `llm_initialized=False`.

- `MusicModule.ensure_loaded()` asks the sidecar (`GET /v1/vram_info`:
  `models_loaded`/`lm_loaded`) instead of trusting its own `_loaded` flag, because
  the card manager unloads over HTTP and never resets that flag. A build without the
  contract answers nothing, and the local flag stays authoritative there.
- The background chat preload holds `_gpu_lock` for the whole warm-up and skips when
  the card is busy, so no task can start inside the window where it used to release
  the music weights.

Instrumental music is the same tool called with empty lyrics: the sidecar treats an
empty lyric as an instrumental piece, and the default 30 s applies.

A video clip can carry a soundtrack: the request, the two separate prompts and the
mux are described in [VIDEO.md](VIDEO.md).

## What the model needs from the text

Two rules come from measurement, not from taste:

- **Structure tags.** Lyrics must carry `[verse]`/`[chorus]`. Without them the same
  Russian lines produced no intelligible vocal at all (Whisper found no speech); with
  them the words came back at 0.78–0.83 recall.
- **Duration must fit the lyric length.** Six lines at 30 s sang the words; ten lines at
  45 s scored 0.04–0.50, and six lines at 60 s made the planner label the track an
  instrumental and drop the vocals. Quality falls with length, and the language matters: a 16-line Russian lyric sang end to end,
the same count in English looped the chorus and dropped verses. Roughly 6 seconds per line: measured, a 16-line lyric at 5 s per line ended exactly at the
requested 80 s and cut the last phrase.

The client adds structure tags when the text has none and refuses a duration above
`MUSIC_MAX_DURATION_S` instead of silently clamping it.

## CPU-only hosts

The model runs on CPU, as upstream documents, but it is heavy and slow — measured on a
12-core host with the CUDA-free image:

| Measurement | Value |
|---|---|
| Model init | 74–77 s |
| 10 s song | 80–90 s (~8x real time) |
| 30 s song (extrapolated) | 4–5 min |
| Container RAM | 15 GB |

`--with-music` always starts it. The deploy script measures the host and warns when RAM is below
30 GiB or free disk below 25 GB, because a song takes ~15 GB of RAM next to the main model and the
image plus weights need ~23 GB of disk. It also warns that video and music must not run together. The CPU stack
builds `flai-music:cpu` from `services/music/Dockerfile.cpu` (CPU torch wheel, no CUDA),
and the compose file has no GPU reservation.


### XL 4B on a 16 GB card

Measured: init 38.5 s, then **CUDA OOM** during generation — the card peaked at 15 794 MB
and the task failed. The XL tier needs 24 GB, or explicit offload plus INT8 quantisation,
which turns it into a CPU-bound run (a 20 s song took 144 s on CPU earlier). The default
install ships the 2B pair for this reason.

## Output format

`MUSIC_FORMAT` selects what the sidecar writes: `mp3` (default, ~1.4 MB per minute),
`wav` (lossless, ~11.5 MB per minute), `flac`, `opus` or `aac`. The message carries the matching MIME type, so the player and the download work
for any of them.

## Reproducing a take

The sidecar reports the seed it used, and the message stores it. Passing that number
back (`generate_music` → `seed`, or the same value in a direct call) renders the same
take again instead of a new roll of the dice. The answer keeps both numbers in the
message metadata: `seed` is what the render really used, `requested_seed` is what the
caller asked for. A seed turns `use_random_seed` off; without one the take stays random.

When a clip gets a generated soundtrack, the result records both halves: `seed`
(what the video render used), `requested_seed` (what the request asked for) and
`soundtrack_seed` (what the music sidecar used). The soundtrack is generated with
the clip's seed, so repeating the pair means passing the clip seed to the video
request and reading `soundtrack_seed` back.

## Quality is stochastic

Two runs of the same configuration scored 0.04 and 0.50 recall on the long fixture. A
single take proves nothing, which is what `MUSIC_TAKES=2` answers: the task renders two
takes, transcribes each with the CPU Whisper and keeps the one whose transcript contains
more of the requested lyric (`app/music_takes.py`; the share of distinct lyric words
heard, so punctuation, case and order do not matter). The message records `takes` and
the winning `recall`; the losing file is deleted.

Two limits are deliberate. Without lyrics there is nothing to score, so a second take is
not rendered — an instrumental would be a coin flip dressed as a choice. And with
`WHISPER_GPU` on, scoring is skipped too: the render already holds the card, and moving
Whisper onto it mid-song is the OOM this project has spent releases avoiding.

Since v13.9 the kept take is scored even when only one was rendered, whenever lyrics exist
and Whisper runs on the CPU. A weak song says so in the message — "Recognized only N % of
the lyrics — possibly not every line was sung" — instead of arriving as a complete result.
The threshold is `MUSIC_RECALL_WARN` (0.6): measured weak takes scored 0.04–0.50, good ones
0.78–0.83. The per-verse share (`section_recall`) is written to the log, so a missing chorus
is visible even when the overall number clears the threshold. The cost is one extra CPU
transcription per song; `WHISPER_GPU` disables it together with the second take.

## Karaoke companion

When a song has lyrics, the task also writes an `.lrc` file and links it under the
player. The lines are timed **proportionally** across the rendered duration, which
is honest but not a forced alignment: Whisper's transcript of singing is too weak to
time a verse reliably (measured recall 0.04–0.50), so a confident timestamp would be
wrong more often than a spread. The file is an ordinary document — download it,
read it with `read_document`, edit it with `edit_document`.

The full karaoke scenario is three actions in one conversation: ask for the song,
then `separate_stems` for the instrumental, then use the song and the `.lrc` together
in any player. The LRC is the only piece FLAI adds; the minus and the vocals come
from the stem sidecar.

## Verification

```bash
docker compose --profile with-music up -d music
docker exec flai-music curl -fsS http://localhost:8001/health
curl -s http://localhost:5000/health | python3 -m json.tool   # "music": "ok"
```

The first start downloads the weights; the container reports `models_initialized: false`
until the first song (models load lazily, ~21 s).
