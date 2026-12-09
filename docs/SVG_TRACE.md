# Image to SVG (Unlimited-SVG) — FLAI v13.9

FLAI can redraw an attached picture as an editable SVG: a diagram, a chart, a
screenshot or a photo becomes vector markup with the text kept as `<text>` elements.
It is a deliberate action, not a step before every answer.

## What it does

Ask in chat: "trace this diagram as SVG" or "turn this screenshot into an editable
drawing", with the image attached. An attached picture takes the image path, whose
classifier answers a vector request with `[-SVG-TRACE-]`; the queue sends the
picture to the sidecar, validates the result and shows the drawing inline in the
chat — the same way a drawing written from a text description appears. A document is
created only when the person asks for a file or a document: the classifier then
answers `[-SVG-SAVE-]`, and the file card previews it, `read_document` returns the
markup and `edit_document` changes it. The same save action exists as the
`image_to_svg` chat tool, which reads the picture of the message it is called on. The
tracer stops at the first `</svg>`: without that stop a photo it cannot outline runs
to the token ceiling (measured 2026-12-10: 6 400+ tokens and still generating).

## The model and the sidecar

`baidu/Unlimited-SVG` (MIT): a DeepSeek-VL2/OCR encoder with a mixture-of-experts
decoder, ~0.5B activated of 3.34B parameters. It reads a 2048×2048 image padded on
grey and answers with SVG markup. FLAI runs the Q8 GGUF
(`markldn/Unlimited-SVG-GGUF`, 3.0 GB) with a 0.8 GB projector through llama.cpp
`b12973` in the optional `with-svg-trace` container:

```bash
docker compose -f docker-compose.gpu.yml --profile with-svg-trace up -d svg-trace
```

The container is **CPU-only** on purpose: the vision encoder wants about 1.2 GB of
CUDA that the chat model may hold, and the CPU run is fast enough for one action.
It needs no GPU lock and works on a CPU-only installation.

## Enabling it

Set `SVG_TRACE_URL=http://flai-svg-trace:8010` (the deploy script's
`--with-svg-trace` flag writes it) and keep `SVG_TRACE_ENABLED=1`. The tool is
offered only while the sidecar answers `/health`, the same rule the camera and the
stem separator follow. Other settings: `SVG_TRACE_TIMEOUT_S` (900),
`SVG_TRACE_MAX_TOKENS` (12000), `SVG_TRACE_HEALTH_TTL_S` (60).

## Limits and safety

- The image is padded and scaled to 2048×2048; transparent pixels are composited
  onto white, so alpha does not read as black.
- The model's markup passes `app/svg_safety.py` before it is stored: no scripts, no
  external references, no SMTP-style SMIL animation. Inert `data-*` attributes that
  the model emits are removed first.
- A model that stops before closing `</svg>` is a refusal, not a partial document.
- The result is an SVG document, never an HTML page and never a generated photo.
  The usual document limits apply (256 KB of text, the per-user quota).

## Measured

2026-12-09 on the reference host, CPU sidecar: a 768×768 flowchart with three boxes,
an ellipse and labels became a 1106-character SVG in **9.5 s** through the client
(11.7 s in the first raw run, greedy, 400 tokens). The output arrived as groups
(`background`, `flow-connectors`, `process-boxes`, `labels`) with the labels as
`<text>`. GPU latency and a full 2048×2048 photograph are not measured yet.
