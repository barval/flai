# flai-wemm

Optional video-understanding sidecar: Tencent's WeMM-Video 2B (Apache-2.0) in its
own runtime, reachable over HTTP. It answers one request at a time.

| | |
|---|---|
| Model | `tencent/WeMM-Video-2B-GGUF` Q4_K_M, 5.0 GB (`language` 2.4 + `audio` 2.0 + `mmproj` 0.64) |
| Runtime | `wemm-native`, built here from the pinned repository commit |
| Measured | 55 s clip: 12.5 s / 6 859 MiB on the GPU, 35.3 s on six CPU threads |
| Files | mounted read-only at `/models/wemm` |

Endpoints:

- `GET /health` — `ok` when the binary and the three GGUF files exist.
- `POST /v1/understand` — multipart `file` plus `prompt`, `fps`, `max_frames`,
  `total_pixels`, `context`, `threads`, `max_tokens`, `audio`; one request at a
  time, `503 busy` otherwise.
- `POST /cancel` — terminates the running child; the request answers `499`.

`WEMM_GPU_LAYERS=99` offloads to CUDA; `0` (the default) runs on the CPU.
Validated by `tests/test_wemm_service.py`.
