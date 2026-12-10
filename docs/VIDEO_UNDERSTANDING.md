# Video understanding (WeMM-Video)

FLAI can generate a clip but, until v13.9, could not watch one. WeMM-Video
(Tencent, Apache-2.0) reads frames and the original soundtrack together and
answers in text: what happens on screen, what is said, what objects are present.

## What it does

Attach a clip to a chat message and ask a question:

- «Что происходит в этом видео?»
- «Перескажи, что говорит человек на записи.»
- «Есть ли на видео кошка?»

A clip with no text is analysed with a default question: describe the scene and
summarize the speech. The answer is WeMM's own text — there is no second pass
through the chat model in v1.

The request goes to the `video_understand` queue type on the slow worker. On a
CUDA host the task takes the GPU gate and evicts the chat model for the measured
budget; on a CPU-only host it runs without the GPU lock.

## Limits

| | |
|---|---|
| File size | the document upload limit, 25 MB |
| Duration | `WEMM_VIDEO_MAX_SECONDS`, 120 s |
| Frames | `WEMM_VIDEO_MAX_FRAMES`, 32 by default, 128 maximum |
| Sampling | `WEMM_VIDEO_FPS`, 1 frame per second by default |
| Context | `WEMM_VIDEO_CONTEXT`, 32 768 tokens |

A 120 s clip at `fps=1` needs 120 frames to cover the whole recording; with the
default 32 the first part is what the model sees. Raise the frame limit or lower
the rate for full coverage. A longer clip is refused before the sidecar is
called.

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
| `WEMM_VIDEO_FPS` | 1 | frames sampled per second |
| `WEMM_VIDEO_CONTEXT` | 32768 | context window of the runtime |
| `WEMM_VIDEO_THREADS` | 0 | CPU threads (0 = runtime default) |
| `WEMM_VIDEO_VRAM_MB` | 7200 | budget on a GPU host |
| `WEMM_VIDEO_HEALTH_TTL_S` | 60 | how long an availability answer is trusted |

## When the sidecar is off

Without `WEMM_VIDEO_URL` a clip keeps the old behaviour: the message is answered
as text and the model is told a clip is attached, which it cannot see. Nothing
is queued and no model is loaded. The video MIME type stays accepted because a
clip attached with a soundtrack is still used by the mux.
