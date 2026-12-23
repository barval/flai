# Development

Contributor guide for FLAI: where the code lives, how to run the test suite, and the CLI tools that ship with the app. For project rules and hard constraints, read [../AGENTS.md](../AGENTS.md) — this document assumes you have.

## Code layout

| Path | What lives there |
|------|------------------|
| `app/__init__.py` | `create_app()` — the Flask entry point and blueprint registration |
| `app/routes/` | HTTP layer: auth, chat, admin, queue, messages, sessions, documents, backups, events, debug, rlm, `/v1` |
| `app/queue.py` | `RedisRequestQueue` — fast (CPU) and slow (GPU) workers, VRAM serialization, task handlers |
| `app/resource_manager.py` | Per-module KV cost, VRAM estimation, `ensure_vram_for()` |
| `app/llamacpp_client.py` | `DirectLlamaBackend` and `LlamaSwapBackend` |
| `app/database.py` | `get_db()`, schema init, `_autofit_context()` |
| `app/tasks/` | Background tasks: `dry_load.py`, `health_monitor.py` |
| `modules/` | Model subsystems: base/router, multimodal, sd_cpp, cam, rag, audio, tts, slm, search, video, crawler, rlm |
| `prompts/ru/`, `prompts/en/` | Prompt templates, `skills.txt` (single source of truth for capability lists) |
| `services/` | Non-Python services (kokoro TTS, ltxvideo wrapper) |
| `tests/` | pytest suite, `tests/load/` for Locust |
| `translations/` | Flask-Babel catalogs (`en`, `ru`) |

## Lint and type check

```bash
ruff check .
mypy app/ modules/               # blocks CI; no silenced modules remain
```

## Dependencies and the lock file

`requirements.txt` and `pyproject.toml` hold the ranges a human edits; `requirements.lock` pins the
exact set the image installs. Because the image installs the lock, a bump is resolved from the
manifest in a scratch container, frozen into the lock, and then rebuilt so the image is proven to
match it:

```bash
docker run --rm -v "$PWD":/src -w /src python:3.13-slim \
  sh -c "pip install -q --no-cache-dir -r requirements.txt && pip freeze" > requirements.lock
docker compose -f docker-compose.gpu.yml build web
docker run --rm flai-web:latest pip freeze > /tmp/lock-check
diff <(sort requirements.lock) <(sort /tmp/lock-check)   # must be empty
```

`setuptools` is the one deliberate exception to "the lock is a frozen environment": the base image
ships its own copy, but pip leaves `pip`, `setuptools` and `wheel` out of `pip freeze`, so the lock
pins the patched release by hand and the image install upgrades it. That is why the check above skips
the line.

CI audits `requirements.lock` with `pip-audit`, so a version that carries a known vulnerability is
bumped in the manifest, the lock and the image tag together. The pinned images are scanned with
Trivy as a report: they are published by third parties and a finding in them is fixed by a rebuild
upstream, not here. Base images that publish a floating tag (`python:3.13-slim`, `searxng`) are pinned
by digest, which is why a deliberate bump replaces a `sha256:` value rather than a version number. The
scanning action is pinned by commit for the same reason: the March 2026 Trivy compromise force-pushed
its version tags.

## Tests

FLAI ships tests for every key component, plus load tests for the web interface.

v14.2 release guards cover RAG citations (`test_rag_citations.py`), session search/groups/pinning (`test_session_search.py`), the installable PWA and notifications (`test_pwa.py`), the monitoring pack and detailed metrics (`test_monitoring_pack.py`, `test_metrics_detail.py`), the admin update check (`test_admin_update_check.py`), deploy rollback (`test_deploy_rollback.py`), optional background Web Push (`test_web_push.py`), answer regeneration/branching (`test_message_branching.py`), answer text hygiene (`test_text_hygiene.py`), smart-help message controls (`test_help_topics.py`), memory context gating (`test_context_assembly.py`) and targeted document edits (`test_document_targeted_edits.py`).

v14.3 release guards add the three-layer voice dialog and combined triage (`test_voice_dialog.py`, `test_voice_dialog_ui.py`, `test_voice_triage.py`, `test_voice_help.py`; benchmark `bench/voice_triage.py`), follow-up image questions (`test_session_images.py`), Docling parsing (`test_docling_client.py`), the `run_python` code interpreter (`test_code_interpreter.py`), PostgreSQL major-version deploy migration (`test_deploy_pg_migration.py`), additive fresh/update deployment `.env` flows (`test_deploy_scripts.py`), document-card rows (`test_document_card_rows.py`), citation and saved-link rendering (`test_links_new_tab_ui.py`, `test_documents_preview_ui.py`) and the Unicode token highlight helpers (`test_tts_sentences_js.py`, `test_voice_dialog_ui.py`).

**Language:** test code is English only — test names, docstrings, comments and fixtures that are not language data. Russian input/expected strings are allowed only where a test exercises Russian-language behaviour (morphology, SLM extraction, date words, localization catalogs); everything else is written in English.

### Install

```bash
pip install -e ".[test]"
```

### Run

```bash
pytest                           # everything
pytest -m unit                   # only unit tests (no external deps)
pytest -m "not slow"             # skip slow tests
pytest -m "not (requires_db or requires_redis)"
pytest --cov=app --cov=modules --cov-report=html
pytest tests/test_queue.py       # a specific file
```

Each test module builds its own Flask apps (`create_app()` → worker threads, Redis, Qdrant), so state can leak between modules. The CI runs the whole suite as `pytest --forked` (`pytest-forked` in the dev extras): every module runs in its own subprocess, which isolates that state and surfaces single-module flakes instead of cross-module order effects. On a single development host the same isolation applies at a coarser level — run only the suites you touched (see AGENTS.md for the memory budget) — and the Docker image build is gated on the suite passing. `./deploy.sh --run-tests` runs this suite once a deployment finishes.

FLAI includes comprehensive testing for all key components and load testing for the web interface.

### Load testing

Load tests use [Locust](https://locust.io/) to simulate concurrent users.

```bash
# Install Locust (if not already installed)
pip install locust

# Web interface — open http://localhost:8089
locust -f tests/load/locustfile.py --host http://localhost:5000

# Headless mode — 10 users, spawn 2/sec, run 1 minute
locust -f tests/load/locustfile.py --headless -u 10 -r 2 --run-time 1m

# Using the convenience script
./tests/load/run_load_test.sh --host http://localhost:5000 --users 10 --spawn-rate 2 --run-time 1m
```

See [tests/load/README.md](../tests/load/README.md) for detailed load testing instructions.

---

### Benchmarks

`bench/` holds scripts that measure one hot path against a real database. They are not part of the test suite: they write and remove their own synthetic rows and take seconds.

```bash
# BM25 corpus statistics: the live count against the cache
DATABASE_URL=... python -m bench.lexical stats --chunks 10000

# Chunk mirroring: one INSERT per chunk against one executemany
DATABASE_URL=... python -m bench.lexical store --chunks 300
```

See [bench/README.md](../bench/README.md) for what each subcommand measures.

---

### Test structure

- **Fixtures** in `tests/conftest.py`:
  - `test_app` — isolated app + temp dirs
  - `client` — Flask test client
  - `runner` — CLI runner

### Mocking external services

**External services are ALWAYS mocked**:
- Redis (`redis.from_url`)
- llama.cpp (`app.llamacpp_client.LlamaCppClient`)
- Qdrant (`modules.rag.QdrantClient`)

### Database mode

- **Mock by default** (no `DATABASE_URL`).
- **A scratch database** when you need real PostgreSQL: the tests write, delete and truncate, so they run only against a database whose name ends in `_test`. With any other `DATABASE_URL` every `requires_db` test is skipped — an installation's own database is never a test target.

```bash
docker exec flai-postgres psql -U flai -d postgres -c "CREATE DATABASE flai_test OWNER flai"
docker exec flai-postgres sh -lc 'pg_dump -U flai --schema-only -d flai | psql -U flai -d flai_test'
DATABASE_URL=postgresql://flai:<password>@<postgres-host>:5432/flai_test pytest -m requires_db
```

### Background workers

`RedisRequestQueue` threads are stopped via `stop_workers(timeout=3)` in `test_app` teardown to prevent pytest hang.

### Available markers

- `unit` — fast unit tests
- `integration` — tests requiring external services (mocked)
- `e2e` — end-to-end tests
- `slow` — long-running tests
- `requires_db` — tests requiring PostgreSQL
- `requires_redis` — tests requiring Redis

### Test examples

`tests/test_resource_manager_ltx_unload.py`

11 tests across 4 classes:
  - `Preflight` — pre-flight check logic
  - `Cache` — 30s result cache behavior
  - `SuccessCondition` — reachable success condition
  - `DockerRestart` — Docker restart on 3 consecutive timeouts

`tests/test_morph.py` **(NEW in v9.0)**

16 tests for pymorphy3 morphological analysis of camera room names.

`tests/test_memory_store.py` **(NEW in v14.1)**

25 tests for the PostgreSQL memory store: tokenization and keyword scoring, recency and temporal windows, cosine similarity, adaptive recall cutoff and settings, legacy SQLite migration, and structural completeness of the `flai-memory-embed` replacement.

`tests/test_slm_module.py` / `tests/test_slm_warmup.py` **(UPDATED in v14.1)**

19 + 2 tests for the `SlmModule` PostgreSQL interface, profile isolation, archiving, similarity, adaptive recall/embedding behavior and database-or-sidecar warm-up.

`tests/test_slm_rules.py` **(NEW in v9.0)**

29 tests for rule-based SLM fact extraction: sentence splitting, scoring by category patterns (preferences, facts, instructions, personality), text normalization, Levenshtein similarity, fact extraction, deduplication, and explicit remember parsing.

`tests/test_slm_merge_rules.py` **(NEW in v9.0)**

16 tests for rule-based SLM fact merging: fast_cleanup (exact duplicates, fragments), edit_distance_merge (Levenshtein near-duplicates), fragment_merge (stricter substring detection), temporal_decay (auto-archive old low-confidence facts), and merge scheduling logic.

`tests/test_backups.py`

Fixed in v9.0:
`Babel(flask_app)` added to `app` fixture (was causing KeyError 'babel')
`test_restore_backup` fixed via `dirs_exist_ok=True` in `app/routes/backups.py:restore_backup()` (legacy `data/slm` files are now only optional compatibility data)

`tests/test_api_docs.py` **(NEW in v12.3)**

5 tests for the interactive API reference: Swagger UI served without any CDN references (asset `src`/`href` on `script`/`link`/`img` tags only — plain `<a href>` attribution links load nothing), a valid OpenAPI 3.0.3 document at `/v1/openapi.json`, global Bearer authentication declared, **route drift guard** (every registered `/v1` route must have a spec entry and vice versa, doc routes `/v1/docs*` + `/v1/openapi.json` excluded), and key paths presence. The drift guard keeps `docs/openapi-v1.yaml` from falling behind the implementation.

`tests/test_api_inventory.py` **(NEW in v12.3)**

Contract guard enumerating all 26 expected `/v1` paths with their method sets; fails the build on a missing or unexpected route (documentation routes `/v1/docs`, `/v1/docs/oauth2-redirect.html`, `/v1/openapi.json` are allowlisted separately).

Public `/v1` API test files (all added in v12.3): `test_api_v1_auth.py` (Bearer auth, 8 tests), `test_api_v1_chat.py` (chat sync/SSE/session continuity, 28 tests), `test_api_v1_embeddings.py` (12 tests), `test_api_v1_media.py` (image/video/audio generation, 77 tests), `test_api_v1_ratelimit.py` (9 tests), `test_api_chat_async.py` (async chat + poll, 16 tests), `test_api_tasks.py` (owner-scoped task list/status/cancel/content, 27 tests), `test_api_documents.py` (12 tests), `test_api_rlm.py` (8 tests), `test_api_sessions.py` (8 tests), `test_api_limits.py` (19 tests: wait-slot cap, CORS), `test_api_bridge.py` (68 tests: session resolution, enqueue, wait, stream, requeue ownership), `test_api_tokens.py` (API key management, 11 tests).

**Web Crawler (Crawl4AI, v12.4) test files (all NEW in v12.4):** `test_crawler_guard.py` (8 tests: SSRF ranges, credentials, port), `test_crawler_config.py` (3 tests: allow-list defaults, env parsing), `test_crawler_module.py` (15 tests: availability, /md contract, client-side BFS scope, caps, deadline, anti-bot `SiteBlockedError`), `test_read_page_tool.py` (7 tests: tool schema, gating, localized errors), `test_router_crawl.py` (2 tests: `[-CRAWL-]` marker parsing, search marker untouched), `test_crawl_task.py` (42 tests: dedicated executor, no GPU coupling outside the indexing lock, domain replacement, quota, context budget, anti-bot fallback to web search), `test_crawl_ui.py` (15 tests: compose service placement + no published ports, `docker compose config`, stage labels in ru/en catalogs vs chat.html msgids, counter reads `data.pages`, deploy flag init).

### Known test issues
  - **Unit test speed:** `CamModule` has 5×2s init retries, making `test_cam.py` ~10s per fixture. Not blocking, but slow.
  - **Load tests** (`tests/load/`) excluded from pytest collection — require locust fixtures. Run separately: `locust -f tests/load/locustfile.py --host http://localhost:5000` or `locust -f tests/load/locustfile_public.py --host http://localhost:5000` for public endpoints.

### Test infrastructure fixes (v9.0)
  - `tests/test_backups.py`: `Babel(flask_app)` added.
  - `tests/test_resource_manager.py`: `patch("app.resource_manager.requests.X", new=mock)`.
  - `app/routes/backups.py:restore_backup()`: `dirs_exist_ok=True`.
  - `tests/test_morph.py` **(NEW):** 16 tests for pymorphy3 morphological analysis.

## Configuration for contributors

When adding or changing environment variables in `app/config.py`, both `.env` and `.env.example` MUST be updated. `.env` contains real values; `.env.example` has placeholders and comments. Section order must match, and secrets from `.env` must never reach `.env.example`. The full variable reference lives in [CONFIGURATION.md](CONFIGURATION.md).

## CLI tools

```bash
docker exec flai-web flask admin-password <password>
docker exec flai-web flask cleanup-uploads
docker exec flai-web flask migrate-messages-format [--dry-run]
docker exec flai-web flask backfill-attachment-paths [--dry-run]
docker exec flai-web flask import-history-to-slm [--force] [user_id]
```

`backfill-attachment-paths` migrates legacy chat messages whose attachment payloads still live as base64 inside the content JSON: it saves each part to disk via `save_uploaded_file` (the primary part reuses the row-level `file_path`), replaces the payload with the saved relative path and clears the column `file_data` only where a `file_path` exists. Column-level base64 is cleared only when the referenced file exists on disk; if the file is missing, the payload is written back to its recorded path first, so the last copy of an attachment is never dropped. It commits per row, is idempotent (a re-run updates 0 messages) and `--dry-run` reports without writing anything; take a database backup first.

Long-term memory maintenance uses the web container's CLI against PostgreSQL:

```bash
docker exec flai-web flask memory-report --user <login>
docker exec flai-web flask memory-profile --user <login> [--apply]
docker exec flai-web flask memory-eval --user <login> --dataset /app/data/q.jsonl
docker exec flai-web flask memory-migrate-slm --user <login> --sqlite /app/data/slm-readonly/memory.db --meta /app/data/slm-readonly/flai_fact_meta.db
```

### Scoring the request kernel

`flask kernel-eval --dataset tests/data/kernel_eval.jsonl --mode kernel --matrix`
answers how well the request kernel classifies requests. The dataset carries at
least ten cases for every intent in both languages (276 cases over 12 intents);
`--matrix` prints the full expected-by-predicted grid, `--misses` names each wrong
decision with its message, and `--out` writes the JSON report.

Two scoring rules are deliberate. `schedule` counts as satisfied by `none`, because
the scheduler tools live in the chat loop and the kernel maps the intent to the
same action — the label exists only to keep search and reasoning away. And only
`none` cases score tools, because every other intent is answered by a subsystem
with its own tools.

Baseline measured 2026-12-04 on the reference host: intent 0.953, tool exact 1.000,
0 false tools, skills 0.975. The remaining misses are boundary cases (a drawing
that could be an SVG document, a request that reads like the user's own files). The
set is **authored**, not captured from real traffic: it is a regression net, and a
case learned from a real conversation is worth more than ten invented ones.

## Dev server

```bash
python wsgi.py                  # 0.0.0.0:5000, debug=True
gunicorn -c gunicorn_config.py wsgi:app   # production: 1 worker, 900s timeout
```

## Deployment images

`.github/workflows/images.yml` builds the service images on a release tag `v*` or a
manual `workflow_dispatch` and pushes each one to GHCR (`ghcr.io/barval/flai-*`) and
the Docker Hub mirror (`docker.io/barval/flai-*`). It logs in with `GITHUB_TOKEN` for
GHCR and the repository secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` for Docker
Hub; secrets are never stored in the repository. The image repos are `flai-web`,
`flai-sd-cpp` (`-cuda`/`-cpu`/`-vulkan`), `flai-ltxvideo` (`-cuda`/`-cpu`),
`flai-music` (`-cuda`/`-cpu`), `flai-wemm` (`-cuda`/`-cpu`), `flai-voice-isolator`
(`-cuda`/`-cpu`), `flai-stem-separator`, `flai-docling`, `flai-code-interpreter`,
`flai-kokoro`, `flai-piper`, `flai-memory-embed`, `flai-netdiag` and `flai-llamaswap`
(`-vulkan`), all tagged with `APP_VERSION`. The compose files name the images through
`FLAI_IMAGE_REGISTRY` (default `ghcr.io/barval`) and `FLAI_IMAGE_TAG` (default
`14.3`), keeping `build:` for local builds. `deploy.sh` pulls prebuilt images by
default (Docker Hub mirror as fallback, then a local build); `--build` forces a local
build of every service.

`.github/workflows/dockerhub-metadata.yml` runs on release tags and on manual
dispatch: it reads `.github/dockerhub-metadata.json` and updates the Docker Hub
repository description, overview and categories with the same
`DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` secrets (the token needs the
`repo:admin` scope for that metadata update).

## Documentation

Readme-level documentation is user-facing and translated. Code-level documentation is English-only. See [../AGENTS.md](../AGENTS.md) rule 6.

### README table of contents

`scripts/update_toc.py` regenerates the table of contents in both READMEs from their `##` headings. Run it after renaming, adding or removing a section.

Anchors follow the GitHub/Gitea rule, which is easy to get wrong by hand:

- every character except letters, digits, `_` and `-` is dropped — an emoji leaves its following space behind, so the anchor starts with a hyphen;
- each remaining space becomes one hyphen, and spaces are never collapsed: the `&` removed from `Types of Requests & Search Mechanisms` leaves two spaces, so the anchor is `-types-of-requests--search-mechanisms`, not `-types-of-requests-search-mechanisms`;
- the text is lowercased first and is never truncated.

Hand-written anchors have broken this TOC more than once. Never type an anchor by hand: regenerate the TOC, then open the rendered README and confirm the link resolves.
