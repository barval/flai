# Release Guide — FLAI v14.3

This document describes the process of releasing a new version, updating READMEs, and maintaining documentation. Read it when preparing a new release.

The agent skill `opening-flai-release` performs the opening step (cutting the branch from the previous release branch, renaming every current-version marker, emptying What's New); its entry point is [`.opencode/skills/opening-flai-release/SKILL.md`](../.opencode/skills/opening-flai-release/SKILL.md).

The agent skill `preparing-flai-release` is the executable procedure: its gate table is the reference for what a release must check, and its `scripts/` directory holds the mechanical checks — branch merge status, translations and catalog drift, API spec and prose, paths, commands, compose profiles, environment parity, schema changes, release strings, secrets, demo pages. **This guide keeps the documentary steps; the skill keeps the gate.** When the two disagree about a check, the skill is right and this file is corrected. Its entry point is [`.opencode/skills/preparing-flai-release/SKILL.md`](../.opencode/skills/preparing-flai-release/SKILL.md).

The agent skill `releasing-flai` handles publication after the gate passes: committing and pushing the release branch to Gitea, merging it into `master` with `--no-ff`, mirroring `vX.Y` and `master` to GitHub, waiting for GitHub CI and fixing failures on Gitea `vX.Y`, then tagging the release and verifying image publication. Its entry point is [`.opencode/skills/releasing-flai/SKILL.md`](../.opencode/skills/releasing-flai/SKILL.md).

> **v10.0 release steps:** Version bump from 9.2 to 10.0 (pyproject.toml, deploy scripts, docs, metrics, `.po` footers). Removed standalone chat model (Qwen3-4B-Instruct) — multimodal model (Qwen3VL-8B-Instruct) is now the single chat/router/vision model. Updated deploy scripts to download multimodal instead of chat. Removed chat from llama-swap config (`ttl=0` for multimodal, `preload: on_startup`). Removed chat card from admin panel. Updated test fixtures: `chat` → `multimodal` in all module-type assertions. DB self-healing: `DELETE FROM model_configs WHERE module = 'chat'` at startup.

> **Note (v9.2):** Version bump from 9.1 to 9.2 everywhere (pyproject.toml, deploy scripts, docs, metrics, `.po` headers/footers). Critical dependency updates: CVE-2026-25645 (`requests`→≥2.33), CVE-2025-71176 (`pytest`→≥9.0), `gunicorn`→26.1, `redis`→8.x, `qdrant-client`→1.19. Qdrant server v1.12.1→v1.19.0 (clean start required — segment format incompatible). RAG reconnection (`check_availability()` with 3× startup retry + per-request reconnect). SLM recall optimization (single call, timeout 30→15s). Smart SD offload level selection (VRAM budget with VAE decode buffer). Router category numbering fix (camera=4, documents=5). Camera VRAM fix (`ensure_vram=False` in `chat_with_image_stream()`). VRAM regression fix (`ensure_vram_for()` returns True when model already loaded). Streaming output throttle (120ms render, 500ms save). Reasoning retry-on-empty. Tool call single-quote JSON fallback (`ast.literal_eval()`). Reasoning prompt fix (no web search from model). Qdrant client API migration (`search()`→`query_points()`). Router prompt fix (person-name queries → RAG). Streaming output freeze fix (O(n²) → throttled rendering).

> **v9.1 release steps:** Version bump from 9.0 to 9.1 everywhere (pyproject.toml, deploy scripts, docs, metrics). Added `trafilatura>=2.0.0` to core dependencies. Unpinned `pytz==2023.3` to `pytz>=2023.3` (required by trafilatura's transitive dep `dateparser`). Simplified Docker volumes — 35 individual file mounts replaced with 3 directory mounts (`./app:/app/app`, `./modules:/app/modules`, `./prompts:/app/prompts`), added `PYTHONDONTWRITEBYTECODE=1`. Enhanced web search: parallel page fetching for short snippets, softened prompt instructions. Fixed budget overflow: `format_results_context()` truncates to 2K per-result + dynamic total, `_get_context_for_model()` returns RAG+SLM without history when budget exceeded. (Note: explicit `categories=general,news` was added then removed — caused DuckDuckGo rate limiting.)

## Release Documentation Process

When releasing a new version, update these files **in order**:

### 1. README.md and README-ru.md — "What's New" section

- Located near the top of the README — the `## 🆕 What's New in vX.Y` section, right after the documentation table
- List only the **most impactful changes** from the new version
- Keep the current bullet-list format used by the READMEs: `- **Feature name** — brief description`. Do not switch to a table.
- Keep entries concise (1-2 lines per feature)

### 2. AGENTS.md — version section

- Update the version title in `# AGENTS.md — FLAI vX.Y`
- Document technical details of new features (architecture, algorithms, parameters)
- Update the "Known issues" section — move fixed items to the version section
- Move historical details to `CHANGELOG.md` or `docs/` files

### 3. CHANGELOG.md

- Add a new section for the version
- Include all significant changes, bug fixes, and migration notes
- Add the same section to `CHANGELOG-ru.md`; `check_doc_headings.py` compares the heading sequence of the two files
- See `CHANGELOG.md` template below

### 4. Git: release branch + push

Since v10.0 every release lives on its own **version branch** (`vX.Y`). Release tags are not created by default; the existing `release-vX.Y` tags are historical. Do not create a tag without explicit approval:

```bash
git checkout -b vX.Y                      # branch from the previous release branch
# ...release commits...
git push origin vX.Y                      # 'origin' = gitea (the authoritative remote for vX.Y)
```

Translations ship **precompiled**: `.po` **and** `.mo` are tracked in git (since v11.5, commit f93d4a7/dd8564e). If the version bump touched `.po` files, recompile per branch and commit:

```bash
pybabel compile -d translations           # per branch — footers differ between vX.Y and master
```

Older releases are merged forward into the long-lived branches for the public mirror: `master` (gitea) and `main` (github). The gitea branch keeps the per-version state; `github/main` receives the merge and keeps the github video asset link intact.

## Version Update Checklist
When releasing a new version:

### 1. Update version number in:
  - `pyproject.toml`: `version = "X.Y.Z"`
- `app/config.py`: `APP_VERSION = "X.Y"` — the only place the version is defined (metrics, templates and `window.FLAI_VERSION` all read it)
  - `AGENTS.md`: version title `# AGENTS.md — FLAI vX.Y`
  - `README.md`: `## 🆕 What's New in vX.Y`
  - `translations/{en,ru}/LC_MESSAGES/messages.po`: `Project-Id-Version` header only (then `pybabel compile -d translations` and commit both `.po` and `.mo`) — the footer strings no longer contain a version
  - `deploy.sh`, `deploy-ru.sh`: version string in headers, success messages, and usage text
  - `docs/*.md`: version in titles and change notes

### 2. Update "What's New" section in both READMEs:
  - Replace the section with this release's features (a bullet list, not a table)
  - Remove features that are no longer new
  - Keep entries concise (1-2 lines per feature)

### 3. Reconcile `docs/ROADMAP.md` and `docs/ROADMAP-ru.md`:
  - Remove items this release delivered (their record is the CHANGELOG entry) and rewrite the ones it only advanced
  - There is no "Completed" section: delivered work lives in `CHANGELOG.md`

### 4. Update model list if models changed:
  - Add new models to benchmark table
  - Update VRAM requirements
  - Update performance numbers

### 5. Update deployment commands if profiles changed:
  - Add new `--profile` flags
  - Update example commands
  - Update description of each profile

### 6. Create/refresh the release branch:
```bash
git checkout -b vX.Y        # if not created yet
git push origin vX.Y        # gitea — authoritative remote for the version branch
# merge into master (gitea) and main (github) only when promoting the release
```

### 7. Rebuild the interface demo:
```bash
# after the version bump and the last interface change, and after a database backup
python -m demo.capture --lang all --base-url http://localhost:5000 --password '<demo password>' --force
python -m demo.build
pytest tests/test_demo_pages.py -q   # fails when a committed page is stale
```
Commit `demo/snapshot`, `demo/media` and `docs/demo` together with the release. Details →
[DEMO.md](DEMO.md).

### 8. Secrets and personal data (release blocker):
```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_secrets.py
```
A release publishes every tracked file: the demo pages and snapshots are downloadable by anyone.
No real account, password hash, API key, token, E-mail/Tavily identifier, session dump, backup
file or private path may remain in them. Any hit is a blocker: remove it, rebuild the artefact
instead of editing it, fix the pipeline that produced it, add a guard test, and **rotate the
credential** — a public file may already have been copied. If the value is in pushed history,
report the commits and branches to the user and rewrite history only with approval (mirror
backup → `git filter-repo --replace-text` → force-push to every remote).

## README Update Guide
When updating README.md and README-ru.md, follow the rules in `docs/LOCALIZATION.md`.

### README.md (English)

Sections to update:
  1. **What's New list** (`## 🆕 What's New in vX.Y`) — update the version and add the significant changes
  2. **Full documentation table** (`### 📚 Full documentation`) — add a link pair for every new document
  3. **Features list** (`## ✨ Features` and its `###` groups) — add new features, remove deprecated ones
  4. **Hardware tiers and operating modes** (`### Hardware tiers`, `### Operating modes: one model or two`, `### What each optional profile costs`) — update VRAM/RAM requirements and measured footprints if changed
  5. **Quick Start and configuration** (`## 🚀 Quick Start`, `### Configuration`) — update deploy.sh flags, profiles and environment variables if changed
  6. **Types of Requests & Search Mechanisms** (`## 🧭 Types of Requests & Search Mechanisms`) — keep the category list and count current
  7. **`.env` / `.env.example` sync** — if env vars were added/changed in `app/config.py`, ensure both `.env` and `.env.example` are updated. `.env` has real values; `.env.example` has placeholders and comments. Section order must match.

Format rules:
  - Use tables for structured data (tiers, profiles, request types)
  - Use emoji prefixes for feature lists (consistent with existing style)
  - Keep descriptions concise (1-2 lines per feature)
  - Include version number in "What's New" header: `## 🆕 What's New in vX.Y`

### README-ru.md (Russian)

Translation rules:
  - Translate ALL new content from README.md to Russian
  - Keep technical terms in English (Docker, GPU, VRAM, llama.cpp, etc.)
  - Keep code blocks and command examples in English
  - Translate section headers, feature descriptions, and explanatory text
  - Maintain identical structure and formatting as README.md

Sections that MUST be translated:
  - Feature list (all bullet points)
  - What's New list (all bullets)
  - Full documentation table (both columns)
  - Hardware tiers and operating modes (all prose and tables)
  - Request types (all prose and tables)
  - Quick Start instructions (descriptions, not commands)
  - All explanatory text and notes

Sections that stay in English:

  - Code blocks (```bash ... ```)
  - Command examples (`./deploy.sh --download-models`)
  - Technical parameters (ports, model names, file paths)
  - Badge text (already in English)
  - GitHub links and URLs

### Common Mistakes to Avoid
  - ❌ Don't add code changes to README updates — separate commits
  - ❌ Don't change section order without reason — maintain consistency
  - ❌ Don't remove existing features from lists — only add new ones
  - ❌ Don't translate code blocks or command examples
  - ❌ Don't change emoji prefixes — keep existing style
  - ✅ Always verify both READMEs have identical structure
  - ✅ Always test deploy.sh commands after updating

## CHANGELOG.md Template

```markdown
# Changelog

All notable changes to FLAI are documented in this file.

## [vX.Y] — YYYY-MM-DD

### Added
- **Feature name** — brief description

### Changed
- **Change description** — what changed and why

### Fixed
- **Fix description** — what was broken and how it was fixed

### Migration
- Any breaking changes or migration steps
```

### Documentation Philosophy
  - **AGENTS.md** — Constitution: commands, critical rules, hard constraints. Always read by AI agents. Its Documentation Map is the index of every `docs/` file.
  - **README.md** — Short overview plus quick start. Every topic has a dedicated `docs/` file linked from the section that mentions it.
  - **One topic per file** — a reader with a specific question must land directly on the answer. Do not grow the README back into a manual.
  - **No duplication** — a fact lives in exactly one file; other files link to it. When moving material, delete the original.
  - **Translation parity** — every user- or admin-facing `docs/X.md` has a `docs/X-ru.md` twin with the same section structure, updated in the same commit.