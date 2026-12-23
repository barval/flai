# Smart Help and Diagnostics (v14.3)

## Purpose

Smart help answers questions about FLAI itself from the current state of this
installation. A person can ask "how do I set up web search here", "how do I make a
video", "how do I search my documents", "why is the search not working" or "why are
you so slow", and the assistant replies with what is actually configured, what is
disabled by the installation administrator and concrete steps that work in this
installation. The same check layer also names the likely cause when an ordinary
request fails, without a second model call.

The chat has no administrator account: the administrator works in the admin panel
only. Every chat caller is a regular user, so all help and diagnosis output is written
for a regular user and never names secrets, internal hosts, ports, paths or
admin-panel instructions. Installation-wide features are described as managed by the
installation administrator.

## Entry points

### Help questions in chat

How-to, setup and troubleshooting questions about FLAI are classified by the request
kernel (`intent: "help"`) or the marker router (category 16 `[-HELP-]`). Both paths
keep the request in the ordinary chat loop, narrow the tool selection to the
read-only `flai_check` tool plus the always-kept narrowing-exempt tools (the skill
loader, document tools, voice isolation, image-to-SVG and scheduler; the skill body
forbids using them to perform actions) and load the bundled `flai-help` skill body
ahead of the question. The skill instructs the model to call `flai_check` before
answering, state the verdict first, then give short numbered steps in the user's
language.

A help turn only explains and checks. It never generates media, writes a document or
changes a setting. If a person then asks to perform the action, the next message is
routed normally. If the `flai-help` skill is disabled by the installation
administrator, help routing still works: the turn still offers `flai_check` (with
the same always-kept narrowing-exempt tools), whose description tells the model to
call it for how-to and troubleshooting questions.

### Proactive failure diagnosis

When an ordinary web-chat request fails and the failure maps to a topic, the stored
error message keeps its existing text and gets a short localized `🩺` block appended
(see [Failure diagnosis block](#failure-diagnosis-block)). The check layer runs
deterministically, makes no model call, never sends test webhooks or e-mail, never
spends Tavily credits and never replaces or blocks the original error.

## Topic catalogue

All thirty-four topics are in scope. Each topic has a reference section in
`prompts/en/help_topics.md` and `prompts/ru/help_topics.md` (at most 1 500 characters
per section) and at least one check in `app/help_checks.py`.

| # | Topic id | Group | What a chat user can ask about |
|---|---|---|---|
| 1 | `web_search` | search | Searching the web, why search stopped working, where to add a personal Tavily key, SearXNG and outbound internet reachability. |
| 2 | `page_reading` | search | Opening one link, summarizing a page and studying a whole site into a saved document; whether the page-reader service is available. |
| 3 | `net_tools` | search | DNS, whois, ping, traceroute, port, HTTP/TLS and speed checks through the optional network-diagnostics service and the account permission. |
| 4 | `documents_upload` | documents | Uploading files from the Documents tab, supported formats, per-file and per-account limits, storage state and indexing status. |
| 5 | `document_search` | documents | Asking questions about uploaded files, search scope, hybrid search and why a document is not found or not yet searched. |
| 6 | `document_ocr` | documents | Recognizing scanned PDFs and photographed pages with the vision model, the OCR time budget and partial recognition. |
| 7 | `document_management` | documents | Document folders, read-only sharing, version history and restoring earlier versions of a generated document. |
| 8 | `file_writing` | documents | Asking the assistant to write, edit or restore a report, spreadsheet, PDF, HTML page or SVG, and its format and size limits. |
| 9 | `deep_analysis` | documents | Selecting documents and using the Deep analysis toggle for multi-step work across a corpus or an attached image. |
| 10 | `knowledge_graph` | documents | Building and exploring the knowledge-graph view from indexed documents and why a card has no graph button. |
| 11 | `memory` | documents | What long-term memory stores, automatic extraction, recall settings, the optional embedding sidecar and removal with the account. |
| 12 | `images` | media | Generating pictures from text, editing attached images with reference pictures, GPU/VRAM needs and timeouts. |
| 13 | `svg_trace` | media | Tracing a diagram or vectorizing a screenshot or logo into an editable SVG document; sidecar availability and input limits. |
| 14 | `video` | media | Text-to-video and image-to-video, the LTX or Wan backend, GPU/VRAM requirements, CPU limits and resolution or duration caps. |
| 15 | `video_understanding` | media | Asking about an attached clip: the WeMM-Video sidecar or the stills-plus-Whisper hybrid path, mode settings and clip limits. |
| 16 | `music` | media | Asking for a song or instrumental piece, lyrics, format, duration limits and sidecar availability. |
| 17 | `voice` | media | Transcribing audio, speech synthesis voices, voice isolation and stem separation, including their sidecars and account limits. |
| 18 | `camera` | behaviour | Requesting a camera snapshot, listing rooms, per-user camera permissions and how the user-scoped MCP rule applies. |
| 19 | `tasks` | behaviour | How background tasks run, depth and step limits, the GPU lock and why a task waits for the next slot. |
| 20 | `scheduler` | behaviour | Creating reminders and scheduled actions, recurrence limits, delivery chats and per-account webhook configuration. |
| 21 | `chat_interface` | behaviour | Model setup, interface language and theme, attachment limits, message actions (regenerate the latest answer, switch variants), session search, groups and pinning, and export. |
| 22 | `api` | integrations | Creating API keys, active versus revoked keys, API rate limits and how the OpenAI-compatible `/v1` API is used. |
| 23 | `skills` | integrations | Bundled and installed skills, enabling or disabling them, `allowed-tools` and the skill loader. |
| 24 | `mcp` | integrations | Enabling MCP servers, configured server names, reachability and user-scoped servers that are not offered to chat. |
| 25 | `models` | administration | Which AI models and vision projectors are installed, llama-swap reachability, context fit and the single-model or pair mode; managed by the installation administrator. |
| 26 | `model_hub` | administration | Downloading models from the hub, Hugging Face reachability and free disk space; managed by the installation administrator. |
| 27 | `settings_monitoring` | administration | Configuration and settings storage, Redis and health components; managed by the installation administrator. |
| 28 | `users_limits` | administration | The caller's storage quotas, GPU daily budget and account permissions. |
| 29 | `branding_backups` | administration | Site branding assets and backup storage state; managed by the installation administrator. |
| 30 | `installation` | administration | Platform and accelerator detection and the model-tier defaults; managed by the installation administrator. |
| 31 | `performance` | behaviour | Why answers are slow: CPU-only mode, VRAM and RAM, model placement, reasoning time, queue and GPU lock, session context, and comparison with measured benchmark tiers. |
| 32 | `voice_dialog` | media | Opening the continuous voice dialog (listen-on-pause, Stop recording / Stop / Interrupt), local dialog/time/reminders/help, preludes and handoff to chat, spoken-sentence highlight and microphone release. |
| 33 | `code_interpreter` | documents | The optional `run_python` sandbox: enabled state, document inputs, saved output documents, daily quota, timeouts and audit. |
| 34 | `docling` | documents | Optional Docling structured parsing for complex PDF/DOCX before indexing, the built-in fallback, size/time limits and extracted-text preview. |

Special values of `flai_check`:

- `topic=""` (omitted) lists every topic id, group and localized title.
- `topic="all"` runs a self-diagnostic sweep over every topic with shared cached
  probes and one overall budget (6 seconds). It returns a compact report of
  findings only, with fail and warn problems (with advice) first and a short
  "works: ..." summary of `ok` topics; reference sections are omitted. It says so
  when nothing fails, and marks the report partial if the time budget runs out.

## `flai_check` contract and security rules

### Tool contract

- `flai_check` is defined in `app/tools.py` (parameter `topic`, optional string) and
  executed by `_exec_flai_check`, which delegates to
  `app/help_checks.help_tool_text(topic, login=..., lang=..., app=...)`.
- It is always part of the full chat catalogue and read-only; restricted roles such
  as the research step do not receive it.
- `help_tool_text` returns plain text with the topic id and localized title, an
  overall status (`ok`, `warn`, `fail` or `unknown`), short localized findings with
  optional advice and the localized how-to reference section for the topic. An empty
  topic returns the topic list; `topic="all"` returns the self-diagnostic report; an
  unknown topic returns an error with the list of valid ids. There is no fuzzy
  matching.
- Every result goes through `bound_tool_output` (4 000 characters); there is no
  exception for `flai_check`.
- `flai_check` has its own per-account budget of 10 calls per minute and 60 per
  hour (Redis counters; a refused call is not counted), so `topic="all"` cannot
  run a 6 second sweep every message. The self-check excludes its own running
  request from the queue and GPU-lock snapshot, counts an idle-stopped optional
  sidecar (crawler, SVG trace, Whisper) as available because it wakes on demand,
  and trusts the loaded camera module instead of racing the camera health probe.
- Probes use a 1.0 second per-probe timeout and a 60 second TTL cache; checks are
  exceptions-safe (a failing check becomes `unknown` or empty and never raises to
  the model). For a single topic, at most two actionable findings are selected for
  failure diagnosis.

### Security and privacy

- All checks are read-only: they read settings, module availability, database rows
  and configured service `/health` endpoints. They never write, change a setting,
  call an action tool or contact a user-supplied address.
- The only outbound reachability probe is a fixed neutral check (DNS resolution of
  `example.com` plus a short-timeout HTTPS `HEAD` to `https://example.com`), run only
  for topics that depend on the internet (`web_search`, `page_reading`, `model_hub`)
  and cached with the rest. An offline installation truthfully reports the internet
  as unreachable.
- User-facing text never contains secrets, API keys, tokens, database passwords,
  internal hostnames, ports, container names or filesystem paths. The Tavily key
  state uses the existing masked status helpers and never echoes the key.
- Output never points a chat user to admin-panel sections. Topics 25-30 explain what
  the feature is and that the installation administrator manages it; the
  administrator's own diagnostics remain `flask doctor`, `/health` and the admin panel.
- `topic` is validated against the registry in `app/help_topics.py`; reference
  content is static repository text, so prompt injection cannot read arbitrary files.
- No keyword or regex routing exists in Python: classification happens only in the
  request kernel prompt (`prompts/en/kernel.template`) and the marker router templates
  (`prompts/{en,ru}/base_text.template`).

## Failure diagnosis block

### Format

When at least one check yields an actionable finding (`fail` or `warn`), the
localized cause and next step are appended to the same message as the original
error:

```
⚠️ <original localized error>

🩺 <one-line cause or state>
<one-line next step>
```

`diagnose_failure` in `app/help_checks.py` selects up to two findings (fails before
warns) and renders their text and advice under the `🩺` marker. `append_diagnosis`
joins the block to the original error with a blank line. When every check passes or
no topic applies, `diagnose_failure` returns an empty string and the original error
stays byte-identical to the previous behaviour.

The next step is written for a regular chat user: their own settings are either
fine (the problem is on the server or network side) or the feature is disabled by the
installation administrator and they should ask the administrator. It never directs
the user to an admin panel and never reveals a secret.

### When it is added and skipped

- Added only to ordinary web-chat failures that are wired with a topic, including
  soft-failure notices saved through the normal message path (such as the
  search-services-unavailable notice).
- Skipped for API requests (tasks marked `api_request`, synchronous and asynchronous
  `/v1` calls), any background-task session (the Tasks tab renders steps and async
  `/v1` poll results), cancelled requests, user-input validation errors and failures
  whose task type or call site maps to no topic. API envelopes and task views keep
  their current shape and text.
- Time budget: each probe has a short timeout (1.0 second), the whole diagnosis has
  a 2.0 second wall-clock cap and uses the same 60 second TTL cache as help checks.
  Past the budget or on any exception the diagnosis returns an empty string and the
  original error ships unchanged.
- No recursion: a failing check is swallowed and never triggers another diagnosis.
- Wiring lives in `app/queue.py` (`_append_failure_diagnosis`,
  `_build_error_response`, `_diagnosed_error_text`, `_failure_text_for_task`) with
  explicit topics at the main user-facing failure sites and the shared task-type
  mapping TASK_TYPE_TOPICS from `app/help_topics.py`, used by the shared task
  exception handler.

## Adding a topic

1. **Registry** — add a `HelpTopic` entry to HELP_TOPICS in `app/help_topics.py`
   with a unique `id`, a valid `group` (`search`, `documents`, `media`,
   `behaviour`, `integrations` or `administration`), a gettext `title` (`N_(...)`), the
   check function name (`check_<id>`) and optional `task_types` so failures of that
   task type are diagnosed. TASK_TYPE_TOPICS is derived from `task_types`.
2. **Reference text, both languages** — add a `## <id>` section with the same id and
   order to `prompts/en/help_topics.md` and `prompts/ru/help_topics.md`. Keep each
   section at most 1 500 characters, write it for a regular chat user, state that
   administrator-managed features are configured by the installation administrator
   and name no admin-panel paths, secrets, hosts or ports.
3. **Check function** — implement `check_<id>` in `app/help_checks.py` and register it
   in `CHECKS`. Return `Finding(status, text, advice)` values localized through
   gettext inside the existing locale scope, use the shared probe helpers and the
   short timeout, read state only and never raise. Add new user-facing strings to both
   `translations/{en,ru}/LC_MESSAGES/messages.po` files and compile them to `.mo`.
4. **Translations and docs** — add the topic title and check strings to both message
   catalogues; update the catalogue table in `docs/HELP.md` and `docs/HELP-ru.md`.
5. **Gate and tests** — extend `tests/test_help_topics.py` (id, group, bilingual
   sections and parity), `tests/test_help_checks.py` (valid result, no secrets or
   hosts, failure diagnosis behaviour) and any tool or task coverage map the new
   topic serves. Add a mega-test help case to `.opencode/skills/mega-test/cases.md`
   and register the new feature in `check_feature_wiring.py` with its help surface.
   The release gates that guard the feature are
   `check_readme_features.py`, `check_skills_coverage.py`, `check_doc_headings.py`,
   `check_readme_toc.py` and `check_dead_paths.py` under
   `.opencode/skills/preparing-flai-release/scripts/`; run `ruff check` on the changed
   files.

## Related

- [ARCHITECTURE.md](ARCHITECTURE.md) — smart help in the request flow
- [SKILLS.md](SKILLS.md) — the bundled `flai-help` skill and skill mechanics
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — deployment troubleshooting
- [CONFIGURATION.md](CONFIGURATION.md) — environment reference
