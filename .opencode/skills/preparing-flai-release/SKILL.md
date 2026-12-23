---
name: preparing-flai-release
description: "Use when preparing, auditing, or signing off a FLAI version release (vX.Y) — before merging release branches, bumping the version, updating READMEs/docs, or declaring the release ready."
---

# Preparing a FLAI Release

## Overview

A release is a gate, not a cleanup sprint. Every claim in the release report must be backed by a command run on the current tree. Memory of "what we changed" is not evidence.

Two modes:

- **Audit** (default, read-only): produce findings and a release report.
- **Apply** (only after explicit approval): make the approved changes, then re-run the gate.

Never silently fix, merge, commit, push, tag, or touch the database.

Feature work that lands on this release line is designed, planned and executed
through `implementing-flai-change`; this skill starts at the merge.

## Helper scripts

Run these from the repository root. They are read-only and exit non-zero when they find a problem: `0` clean, `1` findings, `2` usage or git error.

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_release_branches.py --release vX.Y --previous vX.(Y-1)
python3 .opencode/skills/preparing-flai-release/scripts/check_translations.py
python3 .opencode/skills/preparing-flai-release/scripts/check_catalog_drift.py
python3 .opencode/skills/preparing-flai-release/scripts/check_api_docs.py
python3 .opencode/skills/preparing-flai-release/scripts/check_doc_headings.py
python3 .opencode/skills/preparing-flai-release/scripts/check_readme_toc.py
python3 .opencode/skills/preparing-flai-release/scripts/check_secrets.py
python3 .opencode/skills/preparing-flai-release/scripts/check_dead_paths.py
python3 .opencode/skills/preparing-flai-release/scripts/check_doc_claims.py
python3 .opencode/skills/preparing-flai-release/scripts/check_behaviour_claims.py --list
python3 .opencode/skills/preparing-flai-release/scripts/check_deploy_keys.py
python3 .opencode/skills/preparing-flai-release/scripts/check_mypy_ratchet.py
python3 .opencode/skills/preparing-flai-release/scripts/check_skills_coverage.py
python3 .opencode/skills/preparing-flai-release/scripts/check_help_coverage.py
python3 .opencode/skills/preparing-flai-release/scripts/check_default_model.py
python3 .opencode/skills/preparing-flai-release/scripts/check_model_requirements.py
python3 .opencode/skills/preparing-flai-release/scripts/check_readme_features.py
python3 .opencode/skills/preparing-flai-release/scripts/check_skill_claims.py
python3 .opencode/skills/preparing-flai-release/scripts/check_compose_profiles.py
python3 .opencode/skills/preparing-flai-release/scripts/check_feature_wiring.py
python3 .opencode/skills/preparing-flai-release/scripts/check_env_parity.py
python3 .opencode/skills/preparing-flai-release/scripts/check_env_defaults.py
python3 .opencode/skills/preparing-flai-release/scripts/check_api_parity.py
python3 .opencode/skills/opening-flai-release/scripts/check_version_markers.py \
  --version "${REL#v}" --previous "${PREV#v}" --released
python3 .opencode/skills/preparing-flai-release/scripts/check_schema_changes.py --base "$PREV"
python3 .opencode/skills/preparing-flai-release/scripts/list_release_tests.py --base "$PREV"
```

`check_dead_paths.py` reads every backticked path in `AGENTS.md` and `docs/*.md`
and fails on one that no longer exists — documentation drifts by path, and no test
reads prose. Measured: the architecture summary still described
`memory_extract.template` after the live path moved to `memory_triples.template`.

`check_doc_claims.py` resolves three kinds of claim mechanically: a `flask <command>`
that no longer exists, an environment key named in backticks that nothing outside
the documentation mentions, and a `with-…` compose profile no compose file defines.

`check_deploy_keys.py` compares the three inventories of a deployment key: what
`deploy.sh`/`deploy-ru.sh` parse, what their usage text describes, and what
`.opencode/skills/deploying-flai/SKILL.md` tells an agent to run. Measured: `--with-search`
and `--with-crawler` were implemented and absent from both usage texts, `--with-net-tools`
was missing from the Russian usage and from the agent skill, and the Russian block had lost
its indentation. A key one language implements and the other does not is a finding too.

`check_readme_features.py` is the same idea for the public description. It requires every
`docs/*.md` to be linked from the README of its language, every router marker to appear in
both, the TL;DR's category count to match the highest category in the prompt, and a fixed
list of user-facing capabilities to be named. Measured at v13.6: the READMEs had no
scheduler, network diagnostics, assistant-written files, document sharing or panel-installed
skills, and still said eleven categories while the router had fourteen.

`check_skills_coverage.py` derives the capability inventory from `_EXECUTOR_MAP` and
`TOOL_SPECS` and compares it with `prompts/{en,ru}/skills.txt` — the list the model answers
"what can you do?" from. Measured: the list named ten things while page reading, crawling,
network diagnostics, reminders, file writing, deep analysis, background tasks, memory and
skills all worked. An unowned tool, a missing phrase in either language, or lists of unequal
length is a finding. A new chat tool is covered only when its entry in `TOOL_OWNER` names a
capability **and** a bullet in both languages mentions it: measured, v13.7 added
`list_documents` and `read_document` and the gate failed until both were declared.

`check_help_coverage.py` compares the smart-help topic registry in `app/help_topics.py` with the reference files in both languages: every topic needs a non-empty `## <id>` section within the 1 500-character cap, and both files must carry the same ids, count and order. It also requires the bundled `flai-help` skill in both language variants to name `flai_check`, and both READMEs to link their HELP document. A topic added to the registry without a section, or a section without a matching README link, is a finding.

`check_mypy_ratchet.py` reads the `ignore_errors` list from `pyproject.toml`, checks those
modules again with the silence lifted, and fails when an entry reports nothing — a fixed
module whose line stays is how a ratchet stops ratcheting. `mypy app/ modules/` itself
blocks CI, and since v13.7 the list is empty: the backlog found when the check was switched
on (38 modules, 198 errors at the time) was cleared module by module, and the script prints
`0 silenced module(s); the check covers the whole project`. A silence added later re-enters
the same ratchet.

`check_behaviour_claims.py` checks the sentence a document makes about **what the code
does** — "the tool queues indexing", "an upload is indexed on arrival", "a restart cancels
a run" — against the call that implements it. It keeps a small registry: a phrase that must
exist in a document and, in a named file, a call that must (or must not) exist. Measured:
`AGENTS.md` promised that `write_document` queues indexing "like an upload"; the tool never
did, the panel's index switch is the only path, and the false sentence survived a release.
With `--list` it also prints every behaviour-shaped sentence it finds in the English
documents, for a reviewer to read against the code.

`check_skill_claims.py` applies the same idea to `.opencode/skills/*/SKILL.md` — the
instructions an agent follows. It reports a path, a `flask` command, a compose profile or
an environment key a skill names that the repository no longer has, and it checks each
skill's inventory: every script in its `scripts/` directory must be named in its
`SKILL.md`, so a helper cannot be added and then forgotten by the procedure that runs it.

`check_compose_profiles.py` closes the direction `check_doc_claims.py` leaves open: a
profile that exists and is documented nowhere. Measured — `with-tts-kokoro` started a
container and was named in no README, no `AGENTS.md` and no `docs/` page. It also
compares the **service sets** of the default GPU stack
(`docker-compose.gpu.base.yml` + `docker-compose.gpu.nvidia.yml`) and
`docker-compose.cpu.yml`: a service present on one side and absent from the other is a
finding unless it is listed in `GPU_ONLY_SERVICES`/`CPU_ONLY_SERVICES` with a reason.
Measured 2026-12-07: Crawl4AI was added only to the GPU compose file in v12.4 and
silently vanished from every CPU installation, although it is Playwright + Chromium
with no GPU requirement; `whisper-gpu` is the one genuine GPU-only entry.

`check_model_requirements.py` keeps the pinned inference build and the default model's
requirement claims in step. It reads the llama-swap image tag from
`docker-compose.gpu.base.yml` and requires the same llama.cpp build in README, MODELS,
UPGRADES, BENCHMARKS and AGENTS, the Qwen4 build requirement, the **11.5 GB
system-RAM note** in both READMEs, and the 24 GB RAM sentence in MODELS. Measured
2026-12-07: MODELS and UPGRADES said `b12977` while the image pinned `b12973`, and the
README's 16 GB tier asked for 24 GB of RAM without saying the Qwen4 n-gram table is why.
Since v13.9 it must also agree with the tier seeds in `app/database.py`
(`_UNIVERSAL_SEED`: Qwen4 GSQ-RCO IQ3_XXS on 24 and 16 GB when the host has 32 GB of
RAM; `_UNIVERSAL_SEED_QWEN36` keeps Q4_K_M / IQ3_XXS / Q2_K_XL for a RAM-limited GPU
host and the 12 GB tier; CPU Q2 from 15 GB RAM) and with the windows in
`_UNIVERSAL_CTX_GOALS` / `_QWEN4_CTX_GOALS` / `_CPU_CTX_BY_RAM` (262 144 on 24+ GB with
Qwen4, 131 072 on 16 GB, 24 576 on 12 GB, 8K/16K/32K on CPU). Those windows are what
`VRAM_FIT_PERCENT=95` buys: at 85 the same loads miss by 129–383 MB, so a release that
reverts the default silently turns 128K or 256K into an offload.
`check_default_model.py` compares the 16 GB seed, the deploy branch and the tier rows;
it must see the Qwen4 downloader (`download_qwen4_gsq_universal`) and the
`RAM_MB >= 30000` guard, not the old Qwen3.6 call.

`check_env_parity.py` compares the keys `app/config.py` reads with `.env.example`,
excluding panel settings (they live in the database, so the template correctly omits
them). `check_env_defaults.py` compares the **numeric values** both files carry: a
release that raises a timeout in the code and forgets the template teaches a fresh
installation the old number. Measured: the voice isolation timeout became 7200 s in the
code and stayed 1800 s in the configuration guide.

`check_api_parity.py` compares the product with the public API. Every capability in its
registry needs a `/v1` route, and a web-only capability must be listed under "Not
available through the API" in both `docs/API.md` files. Measured: the voice action
shipped as a chat tool with no API attachment path, and every other gate passed because
nothing compared the two surfaces. The `.env`/`.env.example` diff below catches a key added to a deployment but not
to the template; this catches the opposite — a key added to the code and forgotten.

`check_version_markers.py` is the opening skill's script, run here with `--released`. It
reads every place the version is stamped — `APP_VERSION`, `pyproject.toml`, the OpenAPI
spec, the `AGENTS.md` title, the versioned document titles, the deploy scripts, both README
What's New headings and their anchors, both `Project-Id-Version` lines, the demo pages, the
`CONTRIBUTING` branch examples and the `CHANGELOG.md` sections — and reports every
disagreement. In this mode the release section carries a date instead of `Unreleased`,
What's New holds at least one bullet, the section sits above the previous release, and its
date cannot precede the previous line's head. **One script serves both skills on purpose**:
a second copy of the marker list drifts from the first, and the drift stays invisible until
a release misses a marker only one copy knew about.

`check_schema_changes.py` reads the release diff of `app/database.py`. `init_db()` runs on
every start, so a `DROP COLUMN` there is not a one-time migration: it deletes data the
moment the new code boots, and no test sees it because the tests build their own schema.
Every destructive or narrowing statement must be named in a `### Migration` section of
`CHANGELOG.md`; the script prints the backup-and-inspect commands for the rest.

`list_release_tests.py` names the test files the release must run, from the diff: changed
tests, tests whose name matches a changed module, and tests importing a changed module
that is not imported by the whole suite. It never runs them — one file at a time, with the
test database exported in the same command.

The branch, translation, catalog-drift, API, TOC, secrets, dead-path and doc-claim scripts accept `--json`; run any script with `--help` for details. A non-zero exit is evidence, not a reason to bypass the check. Deployment changes also run `tests/test_deploy_scripts.py` (fresh `.env` creation, Docling/code-interpreter tokens, additive-update preservation of optional keys and profiles, token generation) alongside `test_deploy_pg_migration.py`, `test_deploy_rollback.py`, `test_deploy_down.py`, `test_prebuilt_images.py` and `test_compose_services.py`.

## Hard rules

- Work on the designated `vX.Y` release branch. Never commit directly to `master`; merge to `master`/`main` only with approval.
- No file change, branch creation, merge, commit, push, tag, or DB work without explicit approval.
- Merge branches one at a time: ask before each merge, report the commits and conflicts, and stop on the first conflict. Do not invent resolutions.
- Back up the database before any DB work (schema check, data repair, migration).
- Tests: the narrow set below is mandatory. CI is the next gate. A full local `pytest` run happens only with explicit user permission. Check `pgrep -c pytest` and `free -h` first; never run two suites at once or background one.
- Code, comments, logs, tests, `AGENTS.md`, `CHANGELOG.md`, `README.md`, and `docs/*.md` are English only. Russian is allowed only as the documented exceptions: localized content and Russian-language data (`CHANGELOG-ru.md` is the Russian twin of `CHANGELOG.md`).
- User-facing text is localized; every error shown to a user starts with `⚠️ `.
- `APP_VERSION` in `app/config.py` is the only code source of the version; `pyproject.toml` carries the full `X.Y.Z`.
- `.po` and compiled `.mo` are both tracked.
- Report `PASS` only with command output; otherwise write `NOT VERIFIED`.

## Phase 0 — Freeze and inventory

```bash
REL=vX.Y
PREV=vX.(Y-1)
git fetch --all --prune
git status --short
git branch --show-current
git log --oneline --decorate -20
```

Build the release manifest. Do not trust branch names; count commits.

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_release_branches.py \
  --release "$REL" --previous "$PREV"
```

Record: branch, commits, merged status, owner, conflicts. The release range is `$PREV..$REL`, not `$PREV..HEAD`.

## Phase 0.5 — Feature wiring

Every surface gate can pass while a feature is unreachable. That happened in v13.6:
`docs/MUSIC.md`, the READMEs, the deploy scripts and the compose profile were all in
place, but neither the marker router nor the kernel prompt knew that music exists, so
"compose a song" was answered as a **video** request; the README's full-stack example
also never named `--with-music`. No existing check compared "a capability exists" with
"the product can reach it".

For every feature added in the range, walk this list by hand, then add one entry to
`FEATURES` in `check_feature_wiring.py` naming each file and the exact marker:

1. **Reachability.** If a model must choose the capability, its name appears in the
   answer prompt (`prompts/*/chat.template`) and the routing prompt
   (`prompts/*/base_text.template`, `prompts/en/kernel.template`) with a sentence that
   says what it is NOT. A status label the user sees ("Generating video") is proof the
   route was wrong.
2. **Queue and configuration.** The task type is routed (fast/slow) and dispatched; every
   new setting is in `app/config.py`, `.env`, `.env.example` and `docs/CONFIGURATION*.md`.
3. **Deploy.** Both scripts parse the flag, write the env key, describe it in `--help`,
   and the agent skill `deploying-flai` names it. Compose profiles exist in every file
   that runs that stack (GPU, CPU, AMD, Intel as applicable). A **service** — not just a
   profile — is present in both `docker-compose.gpu.base.yml` and
   `docker-compose.cpu.yml` unless it is a declared GPU-only exception; a GPU-only sidecar
   must still be listed in `GPU_ONLY_SERVICES` in `check_compose_profiles.py`, and the CPU
   `web` service must receive the token that sidecar needs (Crawl4AI was missing both
   halves until v13.8).
4. **Documentation and smart help.** Its own `docs/X.md` + `docs/X-ru.md`, a README row
   (EN and RU), a What's New bullet, and every place that enumerates capabilities or
   profiles: `CONFIGURATION`, `ARCHITECTURE`, `FAQ`. Add or extend a `flai_check` topic
   (`app/help_topics.py`), its bilingual reference section
   (`prompts/{en,ru}/help_topics.md`), its read-only check (`app/help_checks.py`) and its
   result in `docs/HELP*.md`; register the feature in `HELP_COVERAGE` inside
   `check_feature_wiring.py` (or list it in `INTERNAL_FEATURES` with a reason).
5. **Capability list.** `prompts/{en,ru}/skills.txt` names it (the skills-coverage gate
   fails otherwise) — and the phrase must be true, not decoration.
6. **Public API.** A user-facing capability is either served by `/v1` or declared
   web-only in both API documents, with `check_api_parity.py` carrying the entry. A
   feature that needs an attachment or a UI action the API cannot express belongs in the
   web-only list with its reason, not in silence.
7. **Live, not mocked.** A capability that depends on a sidecar, a card or a deployed
   container cannot be signed off from unit tests: run one real request against the
   running installation (the real file through the VRAM gate, the real output format) and
   record the evidence. Measured: the voice task passed every test while the VRAM budget
   was too small for the CUDA context, and the live run died with OOM. A mocked sidecar
   hides the two failures a real call finds first: a wrong request URL and a wrong
   charset. Measured 2026-12-10: the SVG tracer posted to `/v1` instead of
   `/v1/chat/completions` and the mocks agreed, so every diagram answered 404 for a day,
   and the event stream was decoded as latin-1, which made every Cyrillic label mojibake
   and the SVG invalid. A sidecar-client test therefore pins the exact URL and one
   non-ASCII string through the stream.

Run `check_feature_wiring.py` after adding the entry; it is the ratchet that keeps these
places from drifting apart again. Since v14.3 the table also covers Docling extraction,
the `run_python` code interpreter, the three-layer voice dialog, image follow-up questions
and the citation-link UI, and `check_env_parity.py` counts keys read by compose files
(`${KEY...}`) as used so container-only limits are not flagged. The same script now
enforces `HELP_COVERAGE`: every non-internal feature in `FEATURES` needs a help marker in
both `prompts/{en,ru}/help_topics.md`, and a new feature missing from both
`HELP_COVERAGE` and `INTERNAL_FEATURES` fails until its help topic and mega-test case are
added. `tests/test_help_topics.py` also fails when a new chat tool or task capability has
no help topic mapping.

## Phase 1 — Merge every release branch

- If the local release branch does not exist: `git checkout -b "$REL" "$PREV"` (approval).
- If it exists, confirm it is up to date with `origin/$REL`; fast-forward only, never rebase a shared release branch.
- Ask before each merge. Merge with `git merge --no-ff "$branch"`, report the commit count and result, then continue.
- A branch that is an ancestor of `$REL` is already merged. A branch that contains `$REL` can fast-forward, but prefer `--no-ff` for a traceable release merge unless the user chooses otherwise.
- Do not merge `master`/`main` into the release branch.
- After all merges, `check_release_branches.py` must exit `0`; the output must contain no `UNMERGED` rows.
- Push the release branch only with approval.

## Phase 2 — Code, language, translations, dead code

### Static checks

```bash
ruff check .
python3.13 -m compileall -q app modules   # the image is python:3.13-slim; CI runs the same version
mypy app/ modules/        # blocks CI
git diff --check
```

The container and CI run Python 3.13, so compile with `python3.13` (or the image interpreter);
a module that uses an unsupported newer API passes a local run on a newer interpreter and
fails at the first import on a real installation.

### English-only scan

Scan **tracked files only**. A plain `grep -r` also walks git-ignored trees — the nested
third-party service clone under `services/room-snapshot-api/room-snapshot-api/` (which holds
Russian camera configs and its own `README-ru.md`) — and buries the real findings in noise.

```bash
git ls-files 'app/*.py' 'modules/*.py' 'tests/*.py' 'services/*' 'prompts/*' \
  | xargs -r grep -lP '[\x{0400}-\x{04FF}]' \
  | grep -vE '^(prompts/ru/|services/kokoro/ru_g2p\.py)'

git ls-files 'AGENTS.md' 'CHANGELOG.md' 'README.md' 'docs/*' \
  | grep -vE '(README-ru\.md|.*-ru\.md)$' \
  | xargs -r grep -lP '[\x{0400}-\x{04FF}]'
```

**A file-level hit is not a finding.** Nearly every module that processes Russian text matches
a file, and the string literals are the data it processes. Narrow the scan to the two places a
defect can hide — comments and docstrings:

```bash
python3 - <<'PY'
import ast, io, tokenize
from pathlib import Path
CYR = lambda s: any('\u0400' <= ch <= '\u04FF' for ch in s)
for p in Path("app").rglob("*.py"):
    src = p.read_text(encoding="utf-8", errors="replace")
    if not CYR(src):
        continue
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc and CYR(doc):
                print(f"{p}:{getattr(node, 'lineno', 0)} docstring {getattr(node, 'name', '<module>')}")
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT and CYR(tok.string):
            print(f"{p}:{tok.start[0]} comment {tok.string.strip()[:80]}")
PY
```

Repeat the same idea for JS/CSS/HTML comments (`//`, `/* */`, `<!-- -->`). In `app/templates`
and `app/static/js` the only allowed Cyrillic is the language-switcher labels (`base.html`,
`header.js`), and in `docs/demo/*-en.html` the switcher labels are legitimate too — the English
demo page carries «Русский» because a language switcher must name each language natively.

Classify every remaining hit:

- Allowed: `prompts/ru/**`, `translations/ru/**`, `README-ru.md`, `docs/*-ru.md`, `CHANGELOG-ru.md`, `LICENSE-ru`, `CONTRIBUTING-ru.md`, `deploy-ru.sh`.
- Allowed as data: Russian regexes, word lists, month/weekday names, stop words, memory/Kokoro/search fixtures and assertions that exercise Russian behavior.
- The only Cyrillic allowed in `app/` is the language-switcher labels in `base.html` and `header.js`.
- A Russian comment, docstring, log message or test name in English code is a defect.
- A Russian quote in an English document is a defect; describe the meaning in English instead.

### User-facing strings

- Inspect `git diff "$PREV..$REL" -- '*.py' '*.html' '*.js'`.
- Every new user-facing string is wrapped in `_()`, `_tr()` or `gettext()`.
- Errors go through `_build_error_response()` or start with `⚠️ `; raw `str(e)` is never returned.
- New JS `TRANSLATIONS` keys exist in both languages and in the fallback layer.
- Adding a settings key is four edits, not one: `DESCRIPTIONS` in
  `app/settings_registry.py`, the `msgid` in both catalogues, and the string in the
  `TRANSLATIONS` map in `app/templates/admin.html`. `tests/test_settings.py` fails
  on a missing one, so a release that skips it fails CI instead of shipping raw
  English to the panel.

### Prompt and template changes

A release often carries a sentence added to `prompts/{ru,en}/*.template` or to a skill body,
and a prompt line is the easiest change to ship without evidence. The rule:

- **Measure the change on the live model, in both languages**, against the same prompt that
  motivated it. A rule that "should" work and was not run is not a fix; it is an untested
  change to every request.
- **If the measurement shows no change, revert it.** Dead instructions make the prompt
  longer, cost tokens on every request and teach the next reader that the file is aspirational.
  Measured, v13.7: a hard "answer in the response language even when the user writes in
  another" rule changed nothing across runs, and was removed rather than kept.
- **A rule that fixes a routing or content class needs a case that fails without it.** Name
  the case in the commit message, the way a test is named.
- **Answer language hygiene and memory gating (v14.2).** `app/text_hygiene.py` must be
  called on both answer-save paths, and `tests/test_text_hygiene.py` must keep spaced,
  quoted, code and all-CJK content intact while removing glued CJK/Kana/Hangul runs
  (`prompts/{en,ru}/chat.template`, `chat_simple.template`, `reasoning.template` carry the
  language-lock rule). `tests/test_context_assembly.py` must prove `_active_facts_block()`
  is skipped when `skip_slm` is true and that prompts forbid reciting personal facts.
  `tests/test_help_topics.py` must prove the `chat_interface` reference names message
  controls, latest-answer-only regeneration, variant switching and session groups.
  Release docs/README/help text must say **groups**, `session_groups` and `group_id` —
  `session_folders`/`folder_id` remain only in migration code, migration tests and the
  CHANGELOG Migration section; the new-group button is `➕` with title "New group".
- **A model-dependent behaviour that no rule changes is a limitation, not a defect to keep
  patching.** Write it down (see the report's "Measured limitations") with the rep counts and
  what was tried, so the next release does not repeat the experiment.

### Guards, notices and model-facing safety nets

The release report lists every deterministic guard added in this cycle, with its test:

- a guard is called from the real path **and** covered by a unit test that fails without it;
- its user-facing sentence is localized and in both catalogs, and the compiled `.mo` is
  committed;
- a guard that can only act after the answer was streamed is checked against the client:
  does the UI repaint the message from the saved answer? If not, the guard protects the
  stored answer and the API only, and the report says so.

Measured, v13.7: `write_document` refusals were followed by a confident "saved as …" with
no file; the guard is `_file_not_saved()` + a localized notice, tested in
`tests/test_chat_file_claim.py`.

### Translations

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_translations.py
```

The script checks both `.po` catalogs for missing ids, empty and fuzzy entries, and verifies that each compiled `.mo` matches its source. It compares the two catalogs with **each other**, so a string that exists in the code and in neither catalog passes it — and that string reaches the user in English. Run the drift check as well:

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_catalog_drift.py
```

It extracts the tree with the same keys `babel.cfg` is read with and reports three sections:

- `untranslated` — present in the code, absent from a catalog. **A user-facing string here is a defect**: it renders in the source language.
- `obsolete` — in a catalog, no longer in the code. Informational; it is what `pybabel update` marks obsolete.
- `structural` — raw-format defects Babel parses without complaining: two `msgstr` lines in one entry (Babel silently keeps the last), two `msgid` lines in one entry, a duplicated entry, or an unescaped `"` inside a message. These come from editing a catalog block by hand — the compiled `.mo` then disagrees with what the file appears to say. Treat every one as a blocker.

`check_translations.py` exits `0` on all three of these; that is why the drift check exists.

Then, when a change is needed:

```bash
pybabel extract -F babel.cfg -k _tr -k ApiImageRejectedError -k ApiTaskError \
  -o translations/messages.pot .
pybabel update -i translations/messages.pot -d translations
# Review every fuzzy block; fill real translations in en and ru.
pybabel compile -d translations
git status --short translations
```

- `babel.cfg` lists **files only**; the extraction keywords come from the `-k` flags. Babel's defaults already cover `_`, `gettext` and `N_`; `_tr` and the localized error classes are not defaults, so a new wrapper must be added to both the command here and the one in `AGENTS.md`. A wrapper missing from the flags produces a string that never reaches a catalog — exactly what `check_catalog_drift.py` reports.
- No empty `msgstr`, no fuzzy entries, both `en` and `ru`.
- One `msgstr` per entry, no duplicated entry, quotes inside a message escaped as `\"`; `check_catalog_drift.py` exits `0`.
- Never replace a catalog block with a text splice: a hand-written `msgid`/`msgstr` pair drops the blank line before it, leaving two entries glued together, and leaves the old `msgstr` behind. Let `pybabel update` write the entry, or re-run the drift check immediately after a manual edit.
- `.po` and `.mo` are committed.

### Schema changes and migrations

`app/database.py:init_db()` is not a migration runner: it re-runs its statements on every
start, on every installation. That makes three things true at once, and only the first is
checked by a test:

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_schema_changes.py --base "$PREV"
```

- **A destructive statement is permanent.** `DROP COLUMN` removes the data on the first
  boot of the new version. The script names every `DROP`, `TRUNCATE`, `RENAME`,
  `ALTER COLUMN … TYPE` and `NOT NULL` addition in the release diff, and fails until each
  one is named in `### Migration` of `CHANGELOG.md`.
- **The data must be inspected before it is dropped.** Take the backup (rule 5), restore it
  into a scratch database and count the affected rows; the script prints the commands. A
  column is not "probably unused" because the new code stopped reading it.
- **It must be idempotent.** Start the application twice against that copy. A migration
  that only works on the first run fails in front of the user on the second.
- **A fresh database is a different test.** `init_db()` also runs on an empty install, where
  nothing it alters exists yet. Measured (v13.5): `ALTER TABLE task_steps ADD COLUMN extra`
  sat above the `CREATE TABLE IF NOT EXISTS task_steps` that makes the table — invisible on
  the live installation, `UndefinedTable` on the first start of a clean one, and CI was the
  only gate that saw it. `tests/test_schema_order.py` now fails on any ALTER that precedes
  its CREATE; run the narrow suite against a scratch database (`CREATE DATABASE flai_fresh`)
  as well as the migrated one.

`tests/test_demo_pages.py` and the other guards cannot see any of this: the test suite
builds its own schema from scratch.

### Secrets and real data in published artefacts

A release publishes everything that is committed: demo pages and snapshots are downloadable by
anyone. **No real account, password hash, API key, token, Tavily/E-mail identifier, session dump,
backup file or private path may reach a tracked file** — the demonstration and the fixtures included.

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_secrets.py
```

The script reads tracked files. It also flags the project author's own name outside
a copyright line: a fixture that quotes a real question containing a real name is
the same class of artefact as a key — a router test carried one until a release
audit replaced the subject with a fictional name. A real camera configuration (`services/room-snapshot-api/room-snapshot-api/config/cameras.conf`) is therefore invisible to it — and must stay that way: that whole tree is a nested clone listed in `.gitignore`. Confirm the ignore rule rather than the absence of the hit:

```bash
git check-ignore -v services/room-snapshot-api/room-snapshot-api   # must print a .gitignore rule
git ls-files services/room-snapshot-api | wc -l                    # only the wrapper files, never the clone
```

Classify every hit: a placeholder (`flai_xxxxxxxx…`, `tvly-abcdefgh12345678`) is expected in docs and
fixtures; anything else is a blocker. For a real hit:

1. Remove it from the working tree and rebuild the artefact (a demo page is generated, never edited).
2. Fix the pipeline that produced it, and add a guard test so it cannot come back.
3. **Rotate the credential** (password, key, token) — a public artefact may already have been copied,
   so removing the file is not enough.
4. Assess git history (`git log -S <value> --all`). If the value is in pushed commits, report the
   branches and commits to the user and rewrite history only with explicit approval (a mirror backup
   first, then `git filter-repo --replace-text`, then a force-push to every remote).

### Dead code and unused symbols

```bash
ruff check --select F401,F811,F821,F841 .
grep -rnE '\b(print|breakpoint)\(' app modules
grep -rnE 'pdb\.set_trace|debugger;|console\.log' app modules app/static/js
```

- Inspect the release diff for commented-out blocks, obsolete TODOs, unused routes, templates, CSS and JS.
- Ruff finds unused imports and locals, not unused module-level functions or orphan assets. For each new module, confirm an import; for each removed feature, search for references.
- Report pre-existing dead code separately. Delete it only with approval, including old code.

### Tests

```bash
python3 .opencode/skills/preparing-flai-release/scripts/list_release_tests.py --base "$PREV"
pytest tests/test_app_version.py tests/test_api_docs.py \
  tests/test_api_inventory.py tests/test_js_signatures.py \
  tests/test_translations.py
```

The five files above are the release's own guards. The rest of the set is the code this
release changed: `list_release_tests.py` prints it, and the workflow runs it one file at a
time. This is not optional — two tests had been red since v13.5 and no gate ever ran them,
because the short list was written when the project was smaller.

- Add the test files for changed areas. Memory changes run
  `tests/test_memory_store.py`, `tests/test_slm_module.py`,
  `tests/test_slm_warmup.py`, `tests/test_memory_facts.py`,
  `tests/test_memory_triples.py`; any threshold change (`SLM_ADAPTIVE_*`) must also
  be measured with `flask memory-eval` or the synthetic recall benchmark and its
  numbers recorded in `CHANGELOG*.md`. `phase 0.5` covers `memory_postgres` wiring.
- Run the printed list before the gate, **one file per `pytest` command**:

  ```bash
  DATABASE_URL="postgresql://flai:flai_password@172.23.0.16:5432/flai_test" \
    .venv/bin/python -m pytest tests/test_voice_isolation.py -q
  ```

  The repository's `flai-guards` hook refuses anything that looks like a whole-suite run, and
  a `for` loop over many files is refused as one: `⛔ flai-guards: the command runs the whole
  suite; select one file or a ::/-k slice`. The loop this section used to print therefore never
  ran; at v13.7 thirty-two files were run one at a time. Do not compose a loop, do not
  background a run, and do not read a batch command as one file.
- A file that fails is fixed (or reported as a pre-existing failure with the commit that broke
  it), never skipped. A green gate over stale tests is the normal case: v13.7 added a refusal
  to a tool, its tests still built a context without the field, and only the printed list
  caught it.
- The full suite is a CI/merge-gate decision. Locally run only the narrow set; state what was not run.

### Frontend changes: first paint and reload

The frontend guards (`test_multi_attachment_ui.py`, `test_js_signatures.py`,
`test_crawl_ui.py`) read the shipped source. They prove that a string exists, not that the
browser built that element, and every one of them passed while v13.7 shipped a broken player.

For every user-facing rendering change, open the running page and compare two states:

- the **first paint** — the optimistic message, the streaming placeholder, the event-driven
  render, built by the JS that runs while the page is open;
- **after a reload** — the same message rebuilt from the stored row.

A difference between the two is a defect in the live path, not in the CSS: the live element is
built from browser-side data (a `File.type`, an in-flight payload) while the reload reads what
the server stored. Measured v13.7: a `.webm` picked from disk is `video/webm` to the browser and
`audio/webm` in the database, so the first paint drew a `<video>` at its intrinsic 300 px and
only a reload produced the player; three rounds of width rules were applied to an element that
was never built. Compare the **element type**, not only its size.

The same separation applies to an HTML preview: the saved bytes and the served page are different
outputs. The preview passes through `_ensure_three_importmap()`, which rewrites module specifiers,
and a test that asserts a source string does not prove the browser rendered. Load the
`/api/html-preview/<id>` URL and read its network log; measured 2026-12-06 a CDN URL in a loader
array was rewritten to `three`, the page requested `/api/html-preview/three` (404 JSON) and the
preview failed while the saved file worked.

### API docs

`tests/test_api_docs.py` is the path-level drift guard: every registered `/v1` route must appear in `docs/openapi-v1.yaml`, and every documented path must exist. It compares path templates only. It does not look at HTTP methods, request parameters, request or response bodies, or error codes, so a spec with the wrong verb and an outdated payload still passes.

`tests/test_api_inventory.py` is the method-level contract guard: it enumerates every in-scope `/v1` endpoint with its exact method set, so a removed route, a rename or a dropped method fails the build. Its `EXPECTED_ENDPOINTS` table mirrors the endpoint table in `docs/API.md`; add a new endpoint there and in the test in the same commit.

Neither test covers parameters, payloads or response schemas, and neither looks at the prose. Run the third guard:

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_api_docs.py
python3 .opencode/skills/preparing-flai-release/scripts/check_api_docs.py --live http://localhost:5000
```

It checks what the tests do not:

- `info.version` equals `APP_VERSION` plus `.0` (a spec stamped with the previous release is a release blocker);
- every operation carries `responses`, `operationId`, a summary or description, and declares each `{path}` parameter (references to `#/components/...` are resolved);
- a body-bearing method (`POST`/`PUT`/`PATCH`) either has `requestBody` or is marked `x-no-body: true`, so "no body" is a decision rather than an omission;
- every spec path is described in `docs/API.md` **and** `docs/API-ru.md`, and every templated `/v1` path those documents mention exists in the spec;
- `docs/openapi.yaml` still carries its staleness disclaimer;
- with `--live`, the served `/v1/openapi.json` matches the file and `/v1/docs` answers `200`.

`--live` reads the spec the **container** serves, and `docs/` is baked into the image — `./app`,
`./modules`, `./prompts`, `./skills` and `./translations` are the mounted trees. A release that
changed `docs/openapi-v1.yaml` therefore fails `--live` against a container built before it
(measured v13.7: `live spec differs from the file: -['/v1/audio/isolations']`). Rebuild
(`docker compose -f docker-compose.gpu.yml --profile with-voice-piper build web`, then `up -d
web`) and re-run. A passing non-live check is not evidence about the running instance.

What still needs a human eye is the content of a changed endpoint:

- request body and query parameters, their types and required flags;
- response schema and status codes, including the localized `⚠️ ` error bodies;
- the endpoint table, authentication notes and examples in `docs/API.md` and `docs/API-ru.md`.

The internal web/admin API (`/api/...`) has **no** spec and no drift guard: `docs/openapi.yaml` is a v8.2 snapshot whose header says it is not maintained, not served and not checked against the code, and the code in `app/routes/` is the reference. Do not update that file to look current — keep the disclaimer intact, confirm nothing links to it as the current reference, and report the internal API as `NOT VERIFIED` unless the release changed a `/api/...` route and you reviewed it by hand.

## Phase 3 — Documentation and version

Start from the Documentation Map in `AGENTS.md`. A major feature without an owner doc is a release blocker unless the user accepts a README-only entry.

For every changed feature, update `docs/X.md` and `docs/X-ru.md` in the same commit; same heading count and order.

Update:

- `AGENTS.md`: version title, architecture summary, critical rules, known issues; move history out.
- `README.md` and `README-ru.md`: Features, What's New, Core Components, Hardware Tiers, Benchmarks, Quick Start, Compose profiles, Configuration, Contents links.
- `CHANGELOG.md`: `## [vX.Y] — YYYY-MM-DD`, all significant changes, migration notes. While the release is being prepared the heading reads `## [vX.Y] — Unreleased`; replacing `Unreleased` with the release date is part of the version bump, not of writing the entries.
- `CHANGELOG-ru.md`: the Russian twin of every entry, with the same `##` and `###` sequence. `check_doc_headings.py` compares the two; a version present in one and missing from the other is a release blocker.
- `docs/ROADMAP.md` and `-ru`: remove delivered items, rewrite the partially done ones (see below).
- `docs/RELEASE_GUIDE.md` and `-ru` if the process itself changed.
- `docs/CONFIGURATION.md` and `-ru`, `.env`, `.env.example` for every environment change; key order and sections match.
- `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md`, `docs/MODELS.md`, `docs/BENCHMARKS.md`, `docs/MONITORING.md` as touched.

### Documentation accuracy audit

Paths and named things are checked by the two scripts above. The rest is a
reading job, and it is not optional: a release ships documentation that describes
the interface, the limits and the defaults, and a wrong sentence costs a user more
than a missing one.

Read `README.md`/`README-ru.md`, `AGENTS.md` and every `docs/*.md` the release
touched against the code, and check each claim type at its source:

| Claim | Where the truth is |
|---|---|
| A limit, quota or default (size, pages, images, documents) | `app/config.py`, `app/settings_registry.py`, the route that enforces it |
| A format, extension or MIME list | the validator (`validate_file`, `DOCUMENT_ACCEPT`), not the prose |
| A settings key and its meaning | `DESCRIPTIONS` in `app/settings_registry.py` |
| A CLI command and its flags | `@click.command` in `app/cli.py` and the option decorators |
| An endpoint, method or payload | `app/routes/`, `docs/openapi-v1.yaml`, `docs/API.md` |
| A compose profile or service | `docker-compose*.yml` |
| A model name, size or hardware tier | `docs/MODELS.md`, `docs/BENCHMARKS.md`, `app/database.py` (`_UNIVERSAL_SEED`, `_UNIVERSAL_CTX_GOALS`), the GGUF files on disk |
| "One command", "no cloud", "everything local" | the code path that would contradict it |

### Behaviour claims

A path can be correct while the sentence around it is wrong. The class that survives every
mechanical check is the claim about **what happens**: a document says a call queues a task,
publishes an event, indexes a file or cancels a run, and the call was renamed, moved or
never existed. A code answer is part of that class: `app/code_check.py` compiles Python, balances a
full HTML page, runs `bash -n`, parses JavaScript with tree-sitter and validates three.js
addon paths and the published version range; one hidden repair round follows a defect and
the client repaints the saved answer. A release that touches the chat tool loop must keep
`tests/test_code_check.py` and `tests/test_stream_token_budget.py` green, and the READMEs
must not promise a checked answer while the hook is absent.
`check_behaviour_claims.py` covers the claims already registered; the rest is
a reading task:

1. Collect the sentences with `--list` (and read the release diff for the ones it misses).
2. For each, find the call: `queues` → a `add_…task`/`enqueue` in the named module; `indexed`
   → the branch that sets the status; `publishes` → the publisher call; `on arrival` → the
   route that runs at that moment.
3. If the call is not there, the document is wrong, not "close enough". Fix the sentence in
   English and its `-ru` twin, and add the pair to the registry so the next release checks it.
4. If the call is there but the document denies it, that is a finding too — a registry entry
   with `code_must_not` exists for exactly this.

Measured, v13.5: `docs/DOCUMENTS.md`, its Russian twin, `AGENTS.md`, the `write_document`
tool description and the CHANGELOG all said a generated file is indexed like an upload. It
is not; the index switch on the card is the only path, and the tool's own reply says so.

Then look for the failures a script cannot see:

- **Two documents disagree.** The code decides; both documents get the same
  sentence in the same commit. A README that promises what `TROUBLESHOOTING`
  denies is worse than either alone.
- **A name that no longer exists.** Measured: `TOOL_LABELS` in `ARCHITECTURE.md`
  and its twin, where the code has `TOOL_META`; `FLM_SESSION_LIFETIME_SECONDS`
  cited as a real setting in `TROUBLESHOOTING` and defined nowhere. Both read
  perfectly and send a reader to something that is not there.
- **A behaviour described in the present tense after it changed.** The architecture
  summary described the old extraction template months after the live path moved.
- **A default presented as "the" value.** A deployment keeps the `.env` of its
  first install; a changed default reaches nobody automatically. If the release
  changes one, the documents say so and name both ways to adopt it.
- **A count.** "Eleven categories", "13 predicates", "five styles" — recount it
  from the code, do not carry the number over.

The audit ends with a written verdict per document: current, updated in this
release, or stale with a named owner. "Looks fine" is not a verdict.

**A list in the documentation is a claim about the code.** An accepted-format list, a settings table, a
limit or a default must match `app/routes/documents.py`, `app/settings_registry.py` and `app/config.py`.
When the release changes one of them, grep the whole tree for the old values — the same list is usually
repeated in the READMEs, `DEEP_ANALYSIS` and `TROUBLESHOOTING`, and a stale copy keeps advertising a
format or a key the code now refuses. Media limits are repeated in many places: for v14.1's tuned
ceilings verify `MAX_IMAGE_SIZE` (2048 px), `MAX_IMAGE_SIZE_MULTI` (1024 px),
`VIDEO_UPLOAD_MAX_WIDTH` (768 px), `WHISPER_API_TIMEOUT` (600 s) and
`MAX_AUDIO_DURATION_SECONDS` (1800 s) against `app/config.py`, `.env.example`, `CONFIGURATION*`,
`IMAGE_GENERATION*`, `VIDEO_UNDERSTANDING*`, `VOICE*`, `FAQ*`, `API*`, `openapi-v1.yaml`, `AGENTS.md`,
the READMEs, `CHANGELOG*` and the mega-test skill:

```bash
grep -rn "PDF, DOC," README*.md docs/*.md AGENTS.md
```

### ROADMAP reconciliation

`docs/ROADMAP.md` and `docs/ROADMAP-ru.md` hold planned and in-progress work only; delivered work belongs to `CHANGELOG.md`, which is why the roadmap has no "Completed" section. Reconcile it against the release being prepared:

- An item this release delivered leaves `## 🔄 In Progress` (or `## 📅 Planned`) entirely. Its record is the CHANGELOG entry written in this same phase.
- An item the release advanced but did not finish stays, rewritten to the remaining work: delete the shipped sub-bullets instead of leaving them listed as if still open.
- Add what the next cycle will actually work on, in priority order, taken from the user's direction for the next release — not from a wish list.
- Both twins change together; heading count and order stay identical.

Judge delivery by evidence, not memory: a roadmap item is delivered only when the `CHANGELOG.md` entry for this release names it and the code shows it. Otherwise it stays.

```bash
git log --oneline "$PREV..$REL"
grep -n '^## ' docs/ROADMAP.md
```

Version bump:

- `pyproject.toml`: `version = "X.Y.Z"`.
- `app/config.py`: `APP_VERSION = "X.Y"`.
- `AGENTS.md`: `# AGENTS.md — FLAI vX.Y`.
- `README.md` and `README-ru.md`: What's New header.
- `translations/{en,ru}/LC_MESSAGES/messages.po`: `Project-Id-Version` only.
- `deploy.sh`, `deploy-ru.sh`: headers, success messages, usage text.
- `docker-compose.*.yml`: the `FLAI_IMAGE_TAG:-X.Y` default (must match `APP_VERSION`; `tests/test_prebuilt_images.py`).
- `docs/*.md`: titles and change notes.

Verify:

```bash
pytest tests/test_app_version.py
python3 .opencode/skills/opening-flai-release/scripts/check_version_markers.py \
  --version "${REL#v}" --previous "${PREV#v}" --released \
  --source-date "$(git log -1 --format=%ad --date=short "$PREV")"
```

The marker script reads every stamping point, so the grep chain it replaces cannot be
half-remembered. `--released` switches it from the opening state to the shipping state: the
section must carry a date, What's New must have bullets, and `--source-date` checks that the
previous release is dated by its own head commit while the new one is not earlier than it.

Documentation heading parity and README links:

```bash
python3 .opencode/skills/preparing-flai-release/scripts/check_doc_headings.py
python3 .opencode/skills/preparing-flai-release/scripts/check_readme_toc.py
```

The TOC check compares every entry with the `##` headings and recomputes the
anchor the renderer will generate. Anchors are never written by hand: run
`python3 scripts/update_toc.py` after any heading change (`docs/DEVELOPMENT.md`,
"README table of contents").

### Demo pages

The four published demo pages (`docs/demo/{chat,admin}-{ru,en}.html`) are generated from the
committed snapshot. They go stale whenever the interface changes, and a stale page ships an
interface that no longer exists. They are a release gate:

```bash
python -m demo.build --check        # names the stale pages; a clean tree prints nothing to fix
python -m demo.build                # rebuild presentation only, from the existing snapshot
pytest tests/test_demo_pages.py     # drift guard: committed bytes == freshly built bytes
```

The rebuild is presentation-only. `demo/snapshot/` and `demo/media/` **must come out untouched** —
check `git status --short demo/` and `git diff --stat docs/demo/` before committing. Re-capturing
content (`python -m demo.capture`: requests, answers, images, videos) happens **only on an explicit
user request**; a UI change never re-captures.

### Deployment scripts and baked-in services

`deploy.sh` and `deploy-ru.sh` are code that ships: they choose the compose file,
the profiles and the `.env` a fresh installation starts with. Opening the line
changes only their four version strings; whether the rest still matches the
release is a separate question, and no test answers it:

- every environment key the release adds, renames or drops appears in
  `.env.example` **and** in the deploy script's `.env` writer — the parity diff
  below finds the first half, not the second;
- every new service or profile is reachable from the documented command, and the
  profiles in `AGENTS.md` and the READMEs name it;
- `docker compose -f <file> config` exits `0` for each compose entry a script
  names. It costs nothing and catches the broken merge before a user does;
- every profile a compose file defines is named in a user-facing document, and every
  profile a document names exists:
  `python3 .opencode/skills/preparing-flai-release/scripts/check_compose_profiles.py`;
- every service in the default GPU stack exists in `docker-compose.cpu.yml` unless it
  is a declared `GPU_ONLY_SERVICES` entry (the same script compares the sets), and the
  CPU `web` service receives every token a sidecar needs (`CRAWL_API_TOKEN` for
  Crawl4AI was missing until v13.8);
- an update must leave the install command's stack running: compare
  `docker compose -f <file> ps --services` with the profiles that command names. A
  service missing from that list means `.env` advertises search, memory or voice that
  is not running — the install looks healthy while half of it is absent;
- **`--down` stops the whole installation, not one compose project.** Measured
  2026-12-01: `docker compose down` without `--profile` sees only the unprofiled
  services and left eleven containers running, and it never touches the camera
  sidecar (its own project under `services/room-snapshot-api`). Both scripts carry
  `--down`; it passes `--profile "*" --remove-orphans`, stops the camera sidecar when
  running, lists any `flai-*` container it did not start, never passes `-v` (it would
  delete the database and uploads) and never rewrites `.env`.
  `tests/test_deploy_down.py` pins all of it; the READMEs document the command.
- **the deploy script downloads only the tier's defaults.** `--models=auto` (the
  interactive default on a TTY, and `--download-models`) fetches one set for the detected
  VRAM/RAM — Q4 on 24 GB, IQ3_XXS on 16 GB, Q2 on 12 GB, the pair on 8 GB, Q2 on CPU
  from 15 GB RAM — plus the embedding and reranker. `--models=none` (the default of a
  non-interactive run) downloads nothing and points at Admin → Model Hub. A "spare"
  Qwen3VL-8B/gemma/Q2 download is a release defect: it costs 5–12 GB on hosts that
  will never use it, and the pair rows reuse the universal file. Mirror `deploy.sh` and
  `deploy-ru.sh`; `bash -n` both.
- **both operating modes must generate a valid llama-swap config.** The mode is a
  `model_configs` row (`module='universal'`): non-empty runs one model, empty runs the
  pair. `tests/test_llama_swap_config_mode.py` pins one entry against two,
  `tests/test_universal_mode.py` pins the projector filter and the role redirect, and
  `tests/test_universal_seed.py` pins the seed and the window per VRAM/RAM tier. A
  release that touches model selection, the seeds, the projector search or the config
  generator runs all three files.

**A restart is not a deploy for a baked-in service.** `./app`, `./modules` and
`./prompts` are bind-mounted; `services/*` and the wrapper beside them are not.
`memory-embed` (`flai-memory-embed`) is the current example: its code lives in the
image, so a fixed bug keeps running until `docker compose build memory-embed`. For
every service whose code changed, rebuild it, restart it and confirm the change is
live (`/health`, a log line, the field that was fixed) — a container that reports
healthy says nothing about the code inside it. The long-term-memory store itself is
PostgreSQL code in `flai-web`; its schema is created by `init_db()` on startup.

Compare the image with the commit, not with the container's uptime:
`docker image inspect <image> --format '{{.Created}}'` must be later than
`git log -1 --format=%cI -- services/<dir>`. v13.7 is the measured case: the LTX
wrapper's `/v1/unload` had to answer `200` and recycle its gunicorn worker, and the
container stayed healthy with the old code (which dropped the connection) until the
image was rebuilt — every test and every log line looked correct on the host while
the running installation still had the defect.

**Liveness is part of the feature.** A release that adds or changes a background
service owes something that reports its death: a `/health` field, a log warning or
a metric. The SLM daemon was down for four days while the wrapper answered `200`
and every write reported success; what closed it was a body check plus
`services.slm` in `/health`.

A changed default does **not** reach an existing installation: the deployment
keeps the `.env` of its first install, and the environment value beats the code
fallback. Such a release needs a migration note in `CHANGELOG.md` and, when a user
would notice, a What's New bullet naming the new value and both ways to get it —
edit `.env`, or save it in the panel, which overrides `.env`. The panel marks each
field's source and the value this version ships, so the note can point at it.

### Environment sync

`.env.example` deliberately comments out optional keys, so the comparison must
include them; a plain `^KEY=` grep reports every optional key as missing:

```bash
diff -u <(grep -oE '^#? *[A-Z0-9_]+=' .env.example | sed -E 's/^#? *//' | sort -u) \
         <(grep -oE '^[A-Z0-9_]+=' .env | sort -u)
python3 .opencode/skills/preparing-flai-release/scripts/check_env_parity.py
```

The diff compares a deployment with the template. The script compares the **code** with the
template: a key `app/config.py` reads that `.env.example` does not document is a setting a
fresh installation cannot find, and one the panel does not own either. Keys that are panel
settings are excluded — they live in the database, not in the file.

## Phase 4 — README "What's New"

Replace the section; do not append. It contains only this release.

Source of truth: the `CHANGELOG.md` section for `vX.Y`, `git log "$PREV..$REL"`, and the merged branches.

**What's New is a release digest, not a changelog.** The CHANGELOG records every change; the README
answers one question for someone upgrading: *what will change how I work, and what would surprise
me?* A bullet that answers neither belongs in the CHANGELOG only.

Build the candidate list from the release, never from memory:

```bash
git log --oneline "$PREV..$REL"
sed -n '/^## \[vX.Y\]/,/^## \[/p' CHANGELOG.md
```

Then walk the surfaces a user meets and read the release diff for each: accepted file formats, admin
settings and their defaults, limits and quotas, user-facing routes, UI affordances. Every change to one
of them is a candidate; the questions below decide whether it becomes a bullet.

Test each candidate bullet before writing it:

- Would a user upgrading from `$PREV` do something differently, or be surprised by the new behaviour?
- Is it a whole feature or a whole subsystem, not one step inside one?

If both answers are not yes, leave it out.

A **removal or refusal** is a What's New item even when the feature behind it is small: someone who
used the removed path has a silently broken workflow, whatever a "major changes" reading of the list
would call it.

Never in the README:

- minor or one-line bug fixes;
- typo corrections, wording and translation tweaks;
- tests, internal refactoring, dead-code removal;
- routine dependency and version bumps;
- documentation-only edits;
- catch-all bullets ("also fixed", "various improvements").

Rules:

- 3–6 bullets: the most significant changes, additions and fixes of **this** release only.
- Each bullet links to its owning document.
- Mirror the same order and meaning in `README-ru.md`; technical terms stay English.
- Keep the current bullet-list format used by the READMEs. Do not switch to a table. If `RELEASE_GUIDE.md` disagrees, fix the guide.
- No "Unreleased" in the release READMEs.

### Audit the section, do not only write it

The gate is not "a section exists". At gate time read it again against the release and answer for every
bullet and every gap:

- does each bullet still describe the most significant work of **this** release?
- is a bullet left over from the previous release, describing something this one did not ship?
- is a user-facing change missing — a new format, setting, limit or route, or a removed and refused path?
- does the section duplicate the minor fixes that belong to `CHANGELOG.md` alone?

Two failures this audit exists for: a section that lists the previous release's headlines as this one's,
and a section that omits a capability the user will notice (a widened format list, a new accepted file
type) together with the refusal that can break their workflow.

## Phase 5 — Release gate and report

Check and record evidence:

| Check | Command | Result |
|---|---|---|
| All release branches merged | `check_release_branches.py` | PASS / FAIL |
| Version consistent | `pytest tests/test_app_version.py` | PASS / NOT VERIFIED |
| English-only | Cyrillic scan + classification | PASS / FAIL |
| Translations complete | `check_translations.py`, `pybabel compile` | PASS / FAIL |
| Catalog drift and PO structure | `check_catalog_drift.py` | PASS / FAIL |
| No secrets or real data | `check_secrets.py` + classification | PASS / FAIL |
| Dead code | `ruff --select F...`, diff review | PASS / FAIL |
| Docs parity | `check_doc_headings.py`, `.env` diff | PASS / FAIL |
| Documented paths exist | `check_dead_paths.py` | PASS / FAIL |
| Documented commands, keys, profiles resolve | `check_doc_claims.py` | PASS / FAIL |
| Documented behaviour matches the call | `check_behaviour_claims.py` (+ `--list` read by hand) | PASS / FAIL |
| Deployment keys agree across scripts, usage and the agent skill | `check_deploy_keys.py` | PASS / FAIL |
| The type check runs and only shrinks | `check_mypy_ratchet.py` | PASS / FAIL |
| The self-description covers every capability | `check_skills_coverage.py` | PASS / FAIL |
| The READMEs describe the product | `check_readme_features.py` | PASS / FAIL |
| The pinned build and default-model requirements agree | `check_model_requirements.py` | PASS / FAIL |
| Docs describe the current behaviour | reading audit, verdict per document | PASS / FAIL |
| Deploy scripts and compose entries | `docker compose -f … config`, key review | PASS / FAIL |
| Baked-in services rebuilt and verified | `docker compose build <svc>`, then the change observed live | PASS / NOT VERIFIED |
| Media task hands the card back | short video → an immediate chat question; no `TIMEOUT after 120s`, no `Force-restarting LTX-Video` | PASS / NOT VERIFIED |
| Music sidecar answers its lifecycle contract | `docker exec flai-music curl -s localhost:8001/v1/vram_info` → `models_loaded`; `POST /v1/unload` then `nvidia-smi` shows the card returned | PASS / NOT VERIFIED |
| Video-understanding sidecar reads a clip | `docker exec flai-wemm curl -s localhost:8020/health` → 200; one short clip through chat answers with a scene and a quote, `docker logs flai-wemm` has no OOM, and `nvidia-smi` shows the card back after the task | PASS / NOT VERIFIED |
| The mux routes answer without a GPU | `tests/test_media_mux.py`, `tests/test_media_mux_video.py`, `tests/test_video_attached_audio.py`, `tests/test_audio_attachment_route.py` | PASS / NOT VERIFIED |
| `--down` stops every profile and the camera | `tests/test_deploy_down.py`, plus one live run on the test host (it leaves `flai-*` outsiders named) | PASS / NOT VERIFIED |
| Generated media and documents carry readable names | the chat name equals the download name and is not a UUID (video, song, mux, document) | PASS / NOT VERIFIED |
| Demo pages current | `python -m demo.build --check`, `tests/test_demo_pages.py` | PASS / FAIL |
| User-facing rendering seen in the running app | first paint vs reload, element type compared | PASS / NOT VERIFIED |
| Roadmap reconciled | delivered items removed, next cycle listed | PASS / FAIL |
| README TOC resolves | `check_readme_toc.py` | PASS / FAIL |
| What's New | audit: every bullet traces to this release; no leftover, no minor fixes, no missing user-facing change | PASS / FAIL |
| Focused tests | `pytest ...` | PASS / NOT VERIFIED |
| Performance and idle guards (v14.0) | `tests/test_db_pool.py`, `tests/test_rag_batch_indexing.py`, `tests/test_rag_lexical_stats.py`, `tests/test_kokoro_idle.py`, `tests/test_sidecar_idle.py`, `tests/test_idle_resource_guards.py`, `tests/test_gguf_meta.py`, `tests/test_open_fds_metric.py`, `tests/test_compression.py`, `tests/test_logging_config.py` — one file per command | PASS / NOT VERIFIED |
| v14.2 surfaces: citations, sessions, PWA, monitoring, update/rollback | `tests/test_rag_citations.py`, `tests/test_session_search.py`, `tests/test_pwa.py`, `tests/test_monitoring_pack.py`, `tests/test_admin_update_check.py`, `tests/test_deploy_rollback.py` — one file per command | PASS / NOT VERIFIED |
| v14.2 follow-ups: branching, Web Push, detailed metrics, targeted document edits | `tests/test_message_branching.py`, `tests/test_web_push.py`, `tests/test_metrics_detail.py`, `tests/test_document_targeted_edits.py`, `tests/test_document_formats.py` — one file per command | PASS / NOT VERIFIED |
| v14.2 answer hygiene, memory gating, help controls, session groups | `tests/test_text_hygiene.py`, `tests/test_context_assembly.py`, `tests/test_help_topics.py`, `tests/test_session_search.py` — one file per command | PASS / NOT VERIFIED |
| Legacy attachment backfill is safe and idempotent | `tests/test_cli.py` (scratch `*_test` DB) plus a dry-run on the target install: `WOULD CLEAR` only when the file exists, `WOULD RESTORE` when missing; a second run changes 0 rows; `SELECT COUNT(*) FROM messages WHERE file_data IS NOT NULL` = 0 | PASS / NOT VERIFIED |
| Idle/resource baseline observed live | `/metrics` exposes `flai_open_fds` and it stays stable between requests; hidden-tab polling is paused (no `/api/queue/status` from a hidden tab); an idle-stopped optional sidecar wakes on its first real request | PASS / NOT VERIFIED |
| API docs (paths) | `tests/test_api_docs.py` | PASS / FAIL |
| API contract (methods) | `tests/test_api_inventory.py` | PASS / FAIL |
| API prose, spec structure, served spec | `check_api_docs.py` (with `--live` after rebuilding the image the instance runs) | PASS / FAIL |
| Schema changes documented and inspected | `check_schema_changes.py`, backup + row count + second start | PASS / FAIL |
| Release tests run | `list_release_tests.py`, one file per command | PASS / NOT VERIFIED |
| Skills resolve against the repository | `check_skill_claims.py` | PASS / FAIL |
| Compose profiles documented both ways | `check_compose_profiles.py` | PASS / FAIL |
| Code/environment parity | `check_env_parity.py` | PASS / FAIL |
| Numeric defaults match the template | `check_env_defaults.py` | PASS / FAIL |
| Every capability is reachable by API or declared web-only | `check_api_parity.py` | PASS / FAIL |
| Release strings agree | `check_version_markers.py --released --previous` | PASS / FAIL |
| Prebuilt images published for the release | `.github/workflows/images.yml` ran on the `vX.Y` tag (or manual dispatch); `ghcr.io/barval/flai-*` and `docker.io/barval/flai-*` answer for the version tag; packages are public; compose default tags match `APP_VERSION` (`tests/test_prebuilt_images.py`) | PASS / NOT VERIFIED |
| Prompt changes measured in both languages or reverted | run records in the report | PASS / NOT VERIFIED |
| Tools compile on the image's Python | `python3.13 -m compileall -q app modules` | PASS / FAIL |
| Runtime, lock, compose and sidecar pins agree | `tests/test_runtime_pins.py`, `tests/test_llama_swap_pins.py` | PASS / FAIL |
| Tree clean | `git status --short`, `git diff --check` | PASS / FAIL |

Final report:

```text
Release vX.Y — READY / BLOCKED

Merged branches: ...
Unmerged branches: ...
Version: ...
Tests run: ...
Not run: ...
Guards added: <name> — <test file>
Measured limitations: <behaviour> — tried <what>, <rep counts>, still <what>
Known risks: ...
```

**Measured limitations** is not a list of excuses: each line names a behaviour a user can
meet, what was tried to change it, how many runs showed no change, and why the attempt was
reverted. v13.7 example: "answer language follows the message, not the profile — a prompt
rule and a regeneration, 4 runs, no change, both removed". Without this section the next
release re-runs the same experiment and reaches a different conclusion from a smaller sample.

The gate ends here; publication (commit/push, `master` merge, GitHub mirror, CI loop, tag and images) belongs to `releasing-flai`.

Commit and push only with approval. Commit messages are English. Push to `origin` (gitea), then verify the upstream SHA. Do not create a release tag unless the user asks for one.

## Red flags

| Thought | Reality |
|---|---|
| "The feature branch is probably merged." | A branch can sit hundreds of commits outside the release branch. Use `check_release_branches.py`. |
| "Ruff is clean, so there is no dead code." | Ruff misses unused module-level functions and orphan assets. Inspect the diff. |
| "This small fix belongs in What's New." | Minor fixes and typos are excluded by definition. |
| "The prompt line is harmless, let it stay." | An unmeasured rule costs tokens on every request and usually changes nothing. Measure it or revert it. |
| "The guard is tested, so the user is protected." | A guard that fires after streaming only reaches the user if the UI repaints from the saved answer — check the client, not the test. |
| "The model behaves that way." | True or not, it needs the rep counts and the attempts recorded in Measured limitations, or the next release re-litigates it. |
| "The What's New section exists, so it is done." | It can list the previous release's headlines, or miss a capability (a widened format list) and the refusal that breaks someone's workflow. Audit it against the release. |
| "`check_translations.py` passed, so the translations are complete." | It compares the catalogs with each other. A string that is in the code and in neither catalog passes it and ships in English. Run `check_catalog_drift.py`. |
| "I'll just replace this `.po` block with the new text." | A text splice leaves the old `msgstr` behind and glues the previous entry on. Let `pybabel update` write the entry, or re-run the drift check. |
| "The demo is regenerated when someone asks." | `python -m demo.build --check` names every stale page; a stale page publishes an interface that no longer exists. |
| "`.mo` will be built at deploy." | `.mo` is tracked; compile and commit it. |
| "The docs are close enough." | Heading parity and `.env` key parity are mechanical checks. |
| "A Russian quote in an English document is fine." | It is a defect. Describe the meaning in English. |
| "The `/v1` tests passed, so the API docs are current." | They compare paths and method sets. The prose, the spec structure and the served Swagger page are separate — run `check_api_docs.py`. |
| "`docs/openapi.yaml` is out of date, I will regenerate it." | It is a v8.2 snapshot with a disclaimer that says so; the internal API has no spec and the code is the reference. Leave the disclaimer alone. |
| "Full pytest is the only proof." | Narrow runs are the default; the full suite needs explicit approval and a RAM budget. |
| "I'll merge master into the release branch." | No. Promote the release branch to master after approval. |
| "I'll delete old dead code while I'm here." | Report it; delete only with approval, including old code. |
| "A restart picked up the fix." | `services/*` code lives in the image; rebuild the service, then observe the fix — a healthy container proves nothing about the code inside. Compare `docker image inspect <image> --format '{{.Created}}'` with `git log -1 --format=%cI -- services/<dir>`. |
| "The default changed, so installations get it." | Their `.env` keeps the old value and beats the code fallback; write the migration note and the What's New bullet. |
| "The sentence names the right file, so it is true." | A path can be right while the verb is wrong: `write_document` was documented as queueing indexing and never did. Run `check_behaviour_claims.py`, then read `--list`. |
| "The docs read correctly, so they are current." | Paths and names drift silently — `memory_extract.template` and `TOOL_LABELS` both stayed documented after the code moved on. Run both scripts, then read. |
| "The README says it, so it is the product truth." | The README is a document like any other. When it contradicts `docs/` or the code, the code wins and both documents are fixed together. |
| "`init_db()` is just an `ALTER`; the tests will catch it." | The tests build their own schema from scratch. A `DROP COLUMN` in `init_db()` deletes real data on the first boot, and only a restored backup shows how much. Run `check_schema_changes.py`. |
| "The gate runs five test files, so the changed code is covered." | That list was written when the project was smaller. Two tests were red for a whole release because no gate ran them. `list_release_tests.py` names the set from the diff. |
| "The UI guard passed, so the element renders." | It asserts a string in a source file. v13.7 passed it three times while the live message built a `<video>`; only a reload showed the `<audio>` the CSS described. Watch the first paint and a reload. |
| "The saved HTML file works, so the preview does." | The preview is served through `_ensure_three_importmap()`. Measured 2026-12-06 it rewrote a CDN URL in a classic loader's string array to the bare specifier `three`, so `s.src='three'` requested `/api/html-preview/three` (404 JSON) and the page reported the CDN unreachable while the saved file worked. Open the preview URL in a browser and read its network log. |
| "The answer ended, so the context fitted." | A cut reply is visible in its counters: two cut turns read 17 050 + 11 192 and 23 140 + 5 205 against a 24 576 window (measured 2026-12-06), because the allocator reserved the reply but not the 7 348-token thinking cap. Check `prompt_tokens + completion_tokens` against the window. |
| "The poll says completed, so the file is downloadable." | The content endpoint has its own lookup. v13.7 answered `202`, then `completed`, then `404` on the download, because the lookup filtered the message type out. A media feature is signed off by downloading the file. |
| "It compiles locally, so the image will start." | The image is `python:3.13-slim` and the venv may be newer. Compile with `python3.13` (or inside the image). |
| "The profile is in the compose file, so it is documented." | The reverse check had no guard: `with-tts-kokoro` started a container and appeared in no document. Run `check_compose_profiles.py`. |
| "The requirement line names a build, so it is current." | A prose sentence can name a build the image does not carry: MODELS/UPGRADES said `b12977` while the image pinned `b12973`, and the 16 GB tier's 24 GB RAM had no explanation. Run `check_model_requirements.py`. |
| "The feature works in the UI, so it ships." | The public API is a separate surface with its own reachability: serve it by `/v1` or name it web-only in both API documents. `check_api_parity.py` is the comparison. |
| "The tests are green, so the feature works." | A sidecar, a GPU budget and a deployed container fail in ways mocks cannot see. Run one real request and check the artifact. |
| "The flag works, so it is documented." | A key is parsed in `deploy.sh`, described in the usage text and named in the deployment skill — three places that drift. `--with-search` worked and appeared in neither usage text. Run `check_deploy_keys.py`. |
| "A skill is prose; it cannot rot." | A skill is instructions an agent obeys. A renamed flag in `SKILL.md` makes the agent run a command that does not exist. Run `check_skill_claims.py`. |
| "The version strings were grepped, so they agree." | A dozen places, one grep chain, no assertions. `check_version_markers.py --released` reads all of them — the same script the opening skill used. |
