# Localization (i18n) — FLAI v14.3

This document describes the localization system, Flask-Babel usage, and rules for translating READMEs. Read it when adding user-facing strings or updating README files.

> **v10.0 note:** Version bump to v10.0 in `.po` headers and footer strings only. No new i18n keys — the removed chat model card in the admin panel was already untranslated.

> **Note (v9.2):** No new i18n keys added. Version bump to v9.2 in `.po` headers and footer strings only.

> **v9.1 change:** No new i18n keys added. The web search content extraction feature (`trafilatura`) uses English-only log messages in `modules/search.py`.

## Core Rules

- All **code comments** and **log messages** must be in English.
- All **user-facing messages** (UI, notifications, errors) must use the selected user language (i18n).
- Always keep translation files (`messages.po`) up-to-date and complete.
- **Code and English documentation are English only, tests included.** Russian appears only as localized content (`prompts/ru/*`, `translations/ru/*`, `README-ru.md`, `docs/*-ru.md`, `LICENSE-ru`, `CONTRIBUTING-ru.md`, `deploy-ru.sh`) or as *data* for Russian-language processing (regexes, word lists, month names, stop words, Russian test fixtures for morphology, SLM and search). Comments, docstrings, test names and English documents never contain Cyrillic — describe a Russian label in English instead.
- **Exception — the language switcher:** each language is named in its own language (the Russian option in Russian, the English option in English), in the header switcher (`base.html`, `header.js`) and in the README language links, so a user can always recognize their language.
- **Every** user-facing string MUST be wrapped in `_()` / `self._()` / `gettext()`. Raw `str(e)` must NEVER be returned to the user.
- **When adding or modifying error messages**, ALWAYS verify that corresponding translation keys exist in both `translations/en/LC_MESSAGES/messages.po` and `translations/ru/LC_MESSAGES/messages.po`.
- **When adding or renaming a tool, business step, or progress stage**, update `app/static/js/events.js` (`TOOL_META` for tool labels and `STAGE_LABEL_KEYS` for progress stages), `app/templates/chat.html` `TRANSLATIONS`, and both `.po`/`.mo` catalogs. Verify the Russian profile shows a Russian label rather than a raw tool name or English fallback, and run `tests/test_tool_stages.py`.

## Flask-Babel 4.0.0 — `_tr()` Format Strings

**CRITICAL**: Flask-Babel `gettext()` uses `%`-formatting (`string % variables`), NOT `str.format()`.

Passing `{status}` kwargs directly to `gettext()` silently returns the unformatted string.

### Correct Pattern

Always call `gettext(key)` without kwargs, then apply `result.format(**kwargs)` manually.

**Examples**:
- `app/llamacpp_client.py:28`
- `app/mixins.py:9`

```python
# ❌ WRONG — silently returns unformatted string
message = _tr("Error: {status}", status=status)

# ✅ CORRECT
message = _tr("Error: {status}").format(status=status)
```

## pybabel Extraction
Always use the keyword flags when extracting, since `_tr` is a custom keyword not recognized by default.
`ApiImageRejectedError` and `ApiTaskError` in `app/api_bridge.py` carry message ids as their first
argument, so they are registered as keywords too — otherwise API error strings never reach the catalogs:

```bash
pybabel extract -F babel.cfg -k _tr -k ApiImageRejectedError -k ApiTaskError -o translations/messages.pot .
pybabel update -i translations/messages.pot -d translations
pybabel compile -d translations  # after editing .po files
```

`pybabel update` fills new entries with fuzzy guesses from similar msgids. Always review the new
`#, fuzzy` blocks and replace them with a real translation — a wrong guess is worse than an empty
string because the UI shows it as a finished translation.

## Translation System (v9.0+)
Compiled `.mo` files are **tracked in git** together with the source `.po` files, so every fresh clone ships working translations out of the box (the `./translations:/app/translations` bind-mount in `docker-compose.gpu.yml` overrides the image-baked catalogs, which are also compiled at build time via `RUN pybabel compile -d translations` in the Dockerfile). After editing `.po` files, run `pybabel compile -d translations` on the host and commit both `.po` and `.mo`. `deploy.sh`/`deploy-ru.sh` refresh the catalogs automatically during deployment and warn loudly if any catalog is missing. All site features work in both Russian and English profiles.

## Error Message Prefix
All error messages displayed to users MUST start with `"⚠️ "`.

`_build_error_response()` adds this prefix automatically. However, error strings from `call_llamacpp()` (e.g., `"GPU memory unavailable"`, `"HTTP error 500"`) were returned as plain strings through `process_reasoning()` and `rag.generate_answer()` — ending up in `_save_and_respond()` without the `"⚠️ "` prefix.

Fix: Added `_is_llm_error_string()` helper and routed detected errors through `_build_error_response()` in all affected code paths:
  - `_process_reasoning_request`
  - `_process_text_task`
  - `_process_text_task_stream`
  - RAG answer handling in both `_process_text_task` and `_process_text_task_stream`

## README Translation Rules

### README.md (English)

Sections to update:

  1. **Features list** (`### ✨ Features`) — add new features, remove deprecated ones
  2. **What's New table** (`### What's New in vX.X`) — update version number and add new features
  3. **Core Components table** (`### Core Components`) — add/remove services, update ports
  4. **Hardware Tiers** (`### Hardware Tiers`) — update VRAM/RAM requirements if changed
  5. **Model Benchmarks** (`### Model Benchmarks`) — add new models, update performance data
  6. **Quick Start commands** (`### Quick Start`) — update deploy.sh flags if profiles changed
  7. **Docker Compose profiles** — list all available profiles with descriptions
  8. **Configuration** section — update environment variables if added/changed

Format rules:

  - Use tables for structured data (components, benchmarks, tiers)
  - Use emoji prefixes for feature lists (consistent with existing style)
  - Keep descriptions concise (1-2 lines per feature)
  - Include version number in "What's New" header: `### What's New in vX.X`

### README-ru.md (Russian)

Translation rules:

  - Translate ALL new content from README.md to Russian
  - Keep technical terms in English (Docker, GPU, VRAM, llama.cpp, etc.)
  - Keep code blocks and command examples in English
  - Translate section headers, feature descriptions, and explanatory text
  - Maintain identical structure and formatting as README.md

Sections that MUST be translated:

  - Feature list (all bullet points)
  - What's New table (Feature column translated, Notes column translated)
  - Core Components table (Component and Purpose columns translated)
  - Hardware Tiers (Feature column translated)
  - Quick Start instructions (descriptions, not commands)
  - All explanatory text and notes

Sections that stay in English:

  - Code blocks (```bash ... ```)
  - Command examples (`./deploy.sh --download-models`)
  - Technical parameters (ports, model names, file paths)
  - Badge text (already in English)
  - GitHub links and URLs

### Common Translation Mistakes
  - ❌ Don't translate code blocks or command examples
  - ❌ Don't change emoji prefixes — keep existing style
  - ❌ Don't change section order without reason — maintain consistency
  - ✅ Always verify both READMEs have identical structure