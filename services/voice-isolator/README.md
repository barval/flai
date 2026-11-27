# Voice isolation sidecar

Cleans one recording on request. FLAI posts an audio (or video) file here and
receives the same recording with everything around the voice removed — music,
traffic, other voices, the room tail — while the speaker's timbre, level, breaths
and laughter stay.

It is not a step in front of recognition: measured with Whisper large-v3-turbo,
cleaning did not improve a transcript and made it worse in every tested case.
FLAI calls this container only for the explicit "isolate the voice" action.

Two builds: the default installs the CPU torch wheel, the NVIDIA overlay builds the
same file with `TORCH_INDEX_URL=https://pypi.org/simple` (the CUDA wheel) and reports
`device: cuda` in `/health`. CPU: a recording costs about 12–20× its own length here
(5 s → 27–38 s, 10.8 s → 130–220 s with two threads). Peak RSS is ~7 GB for a
10.8 s file — the peak follows the 8-second render chunk, not the length — so
the compose ceiling is 8 GB. On a 16 GB card the model takes 3 s, but it needs
~1.7 GB and does not fit beside a 13 GB chat model.

The model is Inworld's **Voice Isolator v1** (64M parameters, 48 kHz, Apache-2.0).
It removes what surrounds the voice; it does not restore bandwidth the microphone
never captured, and it does not choose between two talkers at a similar level.

## Contract

| Endpoint | Answer |
|---|---|
| `GET /health` | `{"ok": true, "model": "voice-isolator-v1", "ready": bool, "ffmpeg": bool, "cli": bool}` |
| `POST /isolate?max_minutes=N` | `audio/wav` — 16-bit PCM, 48 kHz, mono |
| `POST /cancel` | `{"ok": true, "cancelled": bool}` — terminates the running child |
| | `413 {"reason": "too_long"}` — longer than `max_minutes` |
| | `413 {"reason": "too_large"}` — larger than `VOICE_ISOLATOR_MAX_MB` |
| | `503 {"reason": "busy"}` — one request at a time |
| | `499 {"reason": "cancelled"}` — `/cancel` killed the run |
| | `504 {"reason": "timeout"}` — the model did not answer in time |

Any input container is accepted: ffmpeg extracts the audio track, so an `.mp4`
attachment behaves exactly like a `.webm` recording. The original file is never
modified — the cleaned recording is a new one.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8002` | Listen port |
| `VOICE_ISOLATOR_MODEL` | `voice-isolator-v1` | Reported in `/health` |
| `VOICE_ISOLATOR_MAX_MB` | `100` | Largest upload |
| `VOICE_ISOLATOR_MAX_MINUTES` | `30` | Hard duration ceiling, whatever the caller asks |
| `VOICE_ISOLATOR_CALL_TIMEOUT_S` | `1800` | One model call |
| `VOICE_ISOLATOR_MODELS` | `/models` | Weight cache; mount a volume here so the stack stays offline after the first download |
| `VOICE_ISOLATOR_DEVICE` | unset | `cpu` or `cuda`; unset picks CUDA when the image can see a card |

## Run it alone

```bash
docker build -t flai-voice-isolator:cpu .
docker run --rm -p 8099:8002 -v "$PWD/models:/models" flai-voice-isolator:cpu
curl -s localhost:8099/health
curl -s -F "file=@sample.wav" "localhost:8099/isolate?max_minutes=10" -o clean.wav
```

The first request downloads the weights into `/models`; afterwards the container
never needs the network.

## Known limits

- One request at a time (a `threading.Lock`); a second concurrent call receives `503`.
- The package is invoked through its CLI, which is the entry point its release
  material documents. A swap to an in-process call is a change inside `app.py`
  only: the HTTP contract, and therefore the web application, stay the same.
- Denoising only. Restoration and speaker selection are not part of v1.
