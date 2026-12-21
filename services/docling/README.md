# Docling sidecar

Optional CPU service behind the `with-docling` compose profile. It converts
complex `.pdf` and `.docx` files into structured Markdown with Docling (heading
hierarchy, tables, formulas as LaTeX) and returns the text to the web
application for the existing chunking and Qdrant pipeline.

```bash
./deploy.sh --with-docling
# or:
docker compose -f docker-compose.gpu.yml --profile with-docling up -d docling
```

`deploy.sh --with-docling` writes `DOCLING_URL=http://flai-docling:8030`,
`DOCLING_ENABLED=1` and a generated `DOCLING_API_TOKEN` into `.env`. The models
are downloaded into `data/docling` on the first conversion.

The container exposes two authenticated routes:

- `GET /health` — liveness and supported formats.
- `POST /convert` — multipart `file` field; returns `{ok, markdown, chars}`.

When the sidecar is disabled or unreachable, `extract_text_from_file()` falls
back to `pdftotext`/`pdfplumber`, `python-docx` and the existing scanned-PDF OCR
path without failing the document.
