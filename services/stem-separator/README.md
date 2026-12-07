# Stem separation sidecar

Splits a recording into the voice and everything else. FLAI posts an audio (or
video) file here and receives a zip with `vocals.mp3` and `accompaniment.mp3`.

This is not the voice isolator. The isolator removes what surrounds a speaker —
music, traffic, room noise — and keeps the speaker; measured on a song it also
removed the voice (11–19 % of the level survived). Separation is the other job:
both halves are kept, for karaoke, an instrumental, or a vocal edit.

**Model:** Demucs v4 `htdemucs` (Hybrid Transformer), MIT licence, ~80 MB of
checkpoints downloaded on the first run into `/models` (mounted from
`./data/stem-separator`). The project repository is no longer maintained; the
maintained fork is `adefossez/demucs`. The model was trained on MUSDB18 HQ and an
extra set of 800 songs.

**CPU only in this image.** Measured 2026-12-04 on the reference host: a 6.2 s
song took **6.2 s warm** (1.0× the recording) and 14.7 s on the first run, which
also downloads the checkpoints; peak RSS was **951 MB**, and the card did not move.
The CUDA build would need roughly 7 GB of a 16 GB card — more than the chat model
can spare — and this task takes no GPU lock, so it would collide with it. The
Dockerfile keeps the `TORCH_INDEX_URL` argument, so a CUDA build is one overlay
away once a gate exists.

## Contract

| Endpoint | Answer |
|---|---|
| `GET /health` | `{"ok": true, "model": "htdemucs", "device": "cpu", "ready": bool, "ffmpeg": bool, "cli": bool}` |
| `GET /duration` | `{"ok": true, "seconds": 12.3}` |
| `POST /separate?max_minutes=N` | `application/zip` with `vocals.mp3` and `accompaniment.mp3` |
| `POST /cancel` | `{"ok": true, "cancelled": bool}` — terminates the running child |
| `GET /v1/vram_info` | the shared lifecycle contract (`models_loaded`, `busy`, CUDA numbers) |
| `POST /v1/unload` | ends the running child; nothing is resident between requests |
| | `413 {"reason": "too_long"}` / `"too_large"` |
| | `503 {"reason": "busy"}` — one request at a time |
| | `504 {"reason": "timeout"}` |

Any input container is accepted: ffmpeg normalises it to 44.1 kHz stereo, which is
what Demucs was trained on. Both stems are mp3 at 192 kbit/s; the archive is the
one file the chat can attach.

## Running it

```bash
docker compose -f docker-compose.gpu.yml --profile with-stems up -d stem-separator
curl -s http://127.0.0.1:8003/health   # from inside the network: flai-stem-separator:8003
```

The web application reaches it through `STEM_SEPARATION_URL`. `deploy.sh
--with-stems` starts the profile and writes that key.
