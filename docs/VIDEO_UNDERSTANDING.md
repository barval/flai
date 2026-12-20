# Video understanding (WeMM-Video)

FLAI can generate a clip but, until v13.9, could not watch one. WeMM-Video
(Tencent, Apache-2.0) reads frames and the original soundtrack together and
answers in text: what happens on screen, what is said, what objects are present.

## What it does

Attach a clip to a chat message and ask a question:

- "What happens in this video?"
- "Summarize what the person on the recording says."
- "Is there a cat in the video?"

A clip with no text is analysed with a default question: describe the scene and
summarize the speech. Since v14.1 WeMM's observation goes through a second pass
of the chat model, which answers the user's question in the user's language
(the raw WeMM text stays the fallback if the chat model is unavailable). The
answer ends with an explicit coverage line — for example «Covered 0–32 s of
120 s» — so a partial sampling never reads as a complete clip.

The request goes to the `video_understand` queue type on the slow worker. On a
CUDA host the task takes the GPU gate and evicts the chat model for the measured
budget; on a CPU-only host it runs without the GPU lock.

## Which path runs

Two mechanisms answer a clip, and `VIDEO_UNDERSTAND_MODE` decides between them:

| Value | Behaviour |
|---|---|
| `auto` (default) | WeMM when the sidecar is configured **and** the card can hold it beside the chat model (at least `VIDEO_WEMM_MIN_VRAM_MB`, 24 576 MB); otherwise stills + a Whisper transcript |
| `wemm` | the sidecar only; a host without it keeps the old text turn |
| `hybrid` | stills + transcript, whatever the card |
| `off` | the old text turn: the model is told a clip is attached and cannot see it |

The hybrid path extracts `VIDEO_FRAMES_COUNT` stills (8) at 768 px, transcribes the
soundtrack with Whisper and lets the resident chat model answer from both. A clip
without a soundtrack is answered from the stills alone. On a host without ffmpeg
the clip falls back to the text turn.

A clip bigger than one request body (256 MB) is sent in 8 MB pieces by the
browser (`/api/uploads/init`, `…/chunk`, then a message carrying `upload_id`; up
to `MAX_CHUNKED_UPLOAD_MB`, 2048) and prepared from the assembled temporary file
— only the small copy is stored, so the quota is charged for the result.

**An uploaded clip is stored at a usable size.** A phone records at tens of
Mbit/s, so the received file is re-encoded before anything else sees it: wider
than `VIDEO_UPLOAD_MAX_WIDTH` (768 px) or heavier than `VIDEO_UPLOAD_TARGET_MB`
(25 MB) and the stored copy becomes an mp4 at 768 px, CRF 30, mono 16 kHz audio;
longer than `VIDEO_UPLOAD_MAX_SECONDS` (1800 s) and it is cut there. The chat says
so with a system line, like a resized image. The original bytes are not kept —
the same policy an uploaded picture follows. The transcript is capped separately
at `VIDEO_TRANSCRIPT_MAX_SECONDS` (900 s), because Whisper's budget is a timeout,
not a length: on a CPU host an hour of audio outlives it and comes back empty.
The prompt states how far the transcript reached, so the answer can say it.

The stills are taken **one per scene**. ffmpeg's scene score gives the hard cuts,
the timeline is split into `VIDEO_FRAMES_COUNT` equal buckets, and each bucket
contributes the middle of the scene it overlaps most, never a scene already used —
so every still is a different shot instead of a second frame of the same one. A
clip with fewer scenes than frames keeps the equidistant midpoints, which is what
every clip used before. The scan decodes the clip once: measured 1.2 s for the
9-minute cartoon and 0.5 s for 60 s of 1080p, bounded by a 20 s timeout after
which the midpoints are used. The count stays `VIDEO_FRAMES_COUNT`; scenes decide
where the frames come from, never how many are taken. Measured 2026-12-14 on the
560 s cartoon: with four stills the equidistant midpoints spent two of them on a
face and an empty snowfield and missed the glowing-flower climax, while four
scene-aware stills covered four different shots, the climax among them; at six the
midpoints still missed it and the scene-aware set did not; at eight both were
readable, and the scene-aware set was eight distinct shots.

`auto` prefers WeMM only from 24 GB because the chat model and the sidecar do not
fit together on a smaller card: measured on a 16 GB machine, 14.4 GB + 7.3 GB, so
every clip evicted the chat model and the next message waited 29–64 s for its
reload.

Measured on the reference host (2026-12-10, `bench/video_understanding.py`),
seven questions over four clips:

| Path | Mean time | Answers | Card |
|---|---|---|---|
| hybrid | 5.4 s | 0.95 | the chat model only |
| WeMM, GPU | 4.2 s | 0.88 | 7 341 MB more |
| WeMM, CPU | 24.9 s | 0.88 | none |

## Limits

| | |
|---|---|
| File size | the document upload limit, 50 MB |
| Duration | `WEMM_VIDEO_MAX_SECONDS`, 120 s |
| Frames | `WEMM_VIDEO_MAX_FRAMES`, 32 by default, 128 maximum |
| Sampling | `WEMM_VIDEO_FPS`, up to 1 frame per second by default; adaptive `min(fps, max_frames/duration)` |
| Context | `WEMM_VIDEO_CONTEXT`, 32 768 tokens |

Sampling is adaptive: for a known duration the rate is
`min(WEMM_VIDEO_FPS, WEMM_VIDEO_MAX_FRAMES / duration)`, so 32 frames over a
120 s clip become ~0.27 fps and cover the whole recording instead of the first
32 seconds. The sidecar accepts fractional fps (0.01–30); if a clip still cannot
be covered, the answer says how far the frames reached (for example «Covered
0–32 s of 120 s»). A longer clip is refused before the sidecar is called. **These limits are WeMM's.** The hybrid path (stills + Whisper) has no
duration ceiling: it takes `VIDEO_FRAMES_COUNT` stills from anywhere in the clip
and gives the transcript a 600 s budget (measured 2026-12-14: the WeMM cap was
wrongly applied to a 19 MB cartoon and refused it).

## Measured

On the reference host (RTX 5060 Ti 16 GB / 12-core CPU), a 55 s clip with 16
frames at 192×128:

| | Time | Peak VRAM |
|---|---|---|
| CPU, 6 threads | 35.3 s | — |
| GPU, 8K context | 12.5 s | 6 859 MiB |
| GPU, 32K context | 10.6 s | 7 171 MiB |

The model is 5.0 GB: `language.gguf` 2.4, `audio.gguf` 2.0, `mmproj.gguf` 0.64.

## Deploy and models

```bash
mkdir -p services/llamacpp/models/wemm
hf download tencent/WeMM-Video-2B-GGUF --local-dir services/llamacpp/models/wemm
./deploy.sh --with-video-understand
```

`--with-video-understand` writes `WEMM_VIDEO_URL=http://flai-wemm:8020` and
starts the `with-video-understand` profile: a CUDA build on an NVIDIA host, the
CPU build on CPU, AMD and Intel. `--download-models` also fetches the three GGUF
files (~5 GB) when the profile is on. The folder is git-ignored.

The sidecar is Tencent's `wemm-native` (their pinned llama.cpp with the
`wemm_audio` architecture), wrapped in a small HTTP app that answers one request
at a time and is cancellable.

## Settings

| Key | Default | Meaning |
|---|---|---|
| `WEMM_VIDEO_ENABLED` | 1 | master switch |
| `WEMM_VIDEO_URL` | empty | sidecar address; empty disables the feature |
| `WEMM_VIDEO_TIMEOUT_S` | 900 | one analysis, sidecar side |
| `WEMM_VIDEO_MAX_SECONDS` | 120 | longest accepted clip |
| `WEMM_VIDEO_MAX_FRAMES` | 32 | frame ceiling |
| `WEMM_VIDEO_FPS` | 1 | maximum frames sampled per second (lowered adaptively to `max_frames/duration`) |
| `WEMM_VIDEO_CONTEXT` | 32768 | context window of the runtime |
| `WEMM_VIDEO_THREADS` | 0 | CPU threads (0 = runtime default) |
| `WEMM_VIDEO_VRAM_MB` | 7200 | budget on a GPU host |
| `WEMM_VIDEO_HEALTH_TTL_S` | 60 | how long an availability answer is trusted |
| `VIDEO_UNDERSTAND_MODE` | auto | wemm, hybrid, off, or auto (see above) |
| `VIDEO_WEMM_MIN_VRAM_MB` | 24576 | card size at which auto prefers WeMM |
| `VIDEO_FRAMES_COUNT` | 8 | stills the hybrid reads, one per scene |

## When the sidecar is off

Without `WEMM_VIDEO_URL` the clip is answered by the hybrid path when ffmpeg is
available: stills plus a Whisper transcript on the resident chat model. The text
turn — the message says a clip is attached and nothing reads it — appears only
with `VIDEO_UNDERSTAND_MODE=off`, with `wemm` forced on a host that has no
sidecar, or on a host without ffmpeg. The video MIME type stays accepted because
a clip attached with a soundtrack is still used by the mux.
