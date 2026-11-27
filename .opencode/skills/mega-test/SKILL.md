---
name: mega-test
description: "Use when the whole FLAI installation must be verified end to end — both interface languages, every request path, and every file type it can generate, accept or process — before a release, after a routing/document/media change, or when the user asks for the mega test."
---

# Mega test

## What this is

A live acceptance sweep of one FLAI installation against a synthetic world: every
request path, both interface languages, every file type the project can produce and
every type it can accept and analyse.

It complements `pytest`; it does not replace it. The unit suites judge the code, this
sweep judges the assembled installation — routing, tools, the document pipeline, media
sidecars, localisation and the UI — the way a person meets it.

## Hard rules

- **Synthetic data only.** Every name, company, contract, address, number and file in
  the sweep is invented (see the fixture in `cases.md`). A real user's document, session,
  message or account is never opened, renamed, shared or deleted.
- **Every artifact is removed at the end.** Generated documents, uploaded files, the test
  API key, the test folders — all gone, with the lexical statistics rebuilt once.
- **One case, one verdict.** A case passes only when the route, the artifact (name,
  format, content), the answer language and the error text all match. "It answered
  something" is not a pass.
- **Evidence, not impressions.** Read `docker logs flai-web` for the kernel decision and
  the tool calls; read the database read-only for the created rows. A verdict without a
  log line or a file listing is a guess.
- **Do not fix code mid-sweep.** Record the failure and continue; a half-fixed install
  makes every later case unreadable.
- **No heavy test runs.** The host kills the agent when memory passes 90 %; the sweep is
  HTTP requests and log reads, not `pytest`.

## Before the first request

1. `docker ps` — which sidecars are up (sd, ltx, music, whisper, piper, isolator,
   crawler, netdiag, searxng, slm, camera). A case whose service is down is `blocked`,
   not `failed`.
2. `/health` returns 200; `/v1/models` answers.
3. Note the switches that change routing: `KERNEL_ENABLED`, `NET_TOOLS_ENABLED`,
   `MCP_ENABLED`, `GRAPH_RAG_ENABLED`, `RLM_ENABLED`, the active video backend.
4. Record the user whose language and libraries will be used, and their current
   language — it must be restored at the end.

## The fixture

`cases.md` defines the synthetic world once (company, employee, contract, access
register, domain, cities, image) and then the cases:

| Block | What it covers | Depth |
|-------|----------------|-------|
| A | chat, routing only | 0 actions |
| B | chat, one tool | 1 action |
| C | chat, two tools | 2 actions |
| D | chat, three tools (the chat limit) | 3 actions |
| E | generated files — every format, edit, restore, append | ≤ 2 |
| F | file intake — every accepted type, analysis and processing | 1–2 |
| G | background tasks | ≤ 5 steps |
| H | API surface | — |
| I | negative and boundary cases | — |
| J | router parity and languages | — |

Keep the counts: a chat request may spend at most **3** tool actions, a task at most
**5** plan steps. A case that needs a sixth step is split into two tasks — that is the
limit being tested, not a suggestion.

## Phases

### 0. Inventory

List the enabled capabilities and the reachable sidecars. Anything a case needs but the
installation does not have is marked `blocked` up front.

### 1. Language matrix (first, always)

For **each** language (`ru`, `en`), run the same eight probes: a greeting, a time
question, a calculation, a search, a document question, a generated file, an uploaded
file and one refused request. Check:

- the answer is in that language (not the other one, not mixed);
- UI labels and status stages are localised;
- an error message is localised and starts with the warning sign;
- a Cyrillic PDF renders text, not boxes;
- a generated file keeps its name in that language.

Restore the original language when the matrix is done.

### 2. Chat depth 0–3

Blocks A–D of `cases.md`. For each case record: kernel intent (or marker when the
kernel is off), tools called, answer language, artifact, duration.

### 3. Generated files

Block E. Every format the writer supports — `md`, `csv`, `json`, `txt`, `svg`, `docx`,
`xlsx`, `pdf` — plus a `.doc` request (must become `.docx`), `edit_document`,
`restore_document_version`, `append`, and a refusal of an unsupported format. Open each
file with a real reader: a file nobody can open is a failed case even if the tool said
"written".

### 4. File intake

Block F. Upload one file of every accepted type (documents and images), ask a question
whose answer is inside it, and check: the upload is accepted, the preview opens, the
index reaches `indexed`, the answer quotes the synthetic fact, and the card shows the
right badge. Include a scanned PDF (OCR), a legacy `.doc`, a password-protected file
(refused) and an oversized file (refused before writing).

### 5. Tasks

Block G. A task is judged on its plan too: the number of steps, the order (a document
step saves a composed text, never a raw search dump), the file name and format, the
final answer, and the budget. Exercise stop, retry, delete and one clarifying question.

### 6. Router parity

Repeat five representative chat cases with the kernel on and off. The route must not
change; a difference is a finding, not noise.

### 7. API

Block H. The OpenAI-compatible surface: chat (sync and streaming), async chat with
polling, embeddings, speech, transcription, isolation, images, video, files, documents,
sessions, tasks, and the documented refusals.

### 8. Negatives

Block I. Every limit: too many images, too large a file, a private address for the
network tools, a forbidden camera room, a missing corpus for deep analysis, an SVG with
a script, a malformed tool call, a cancelled task.

### 9. Cleanup and report

Delete every generated document through the application's own delete path, remove the
uploaded files, rebuild the lexical statistics once, revoke the test API key, restore
the language. Then produce the report.

## Report — the deliverable

Two lists, in this order, plus the reason for anything that was not run:

### 1. Passed checks

| Case | Lang | Depth | Route | Artifact | Evidence |
|------|------|-------|-------|----------|----------|

`Evidence` is the log line, the file listing or the response id. Close the table with a
one-line summary per block (`A`–`J`): "A — 6/6 routes correct in both languages", "E —
9/9 formats open in a real reader", and so on. A block with a failure is summarised as
the count that actually passed — never rounded up.

### 2. Problems to fix

One numbered entry per finding, most severe first:

```
P1 [blocker] [ru, en] E09 — a requested .doc arrives as markdown
   Expected: "weather.docx", a Word document that opens.
   Actual:   "weather.md"; the answer claims a Word file was written.
   Evidence: document row <id>; log "document written ... .md (14 335 bytes)".
   Cause:    <file:function> if known, otherwise "unknown".
   Next:     fix / investigate / accept (say which and why).
```

Severity: `blocker` — the user cannot get the asked result; `major` — the result is
wrong but usable; `minor` — wording, layout, a cosmetic mismatch; `blocked` — not run
because a service was down. Every problem names the case, the language(s), the expected
and the actual, and at least one concrete evidence item. "It felt slow" without a
duration is not a finding.

### 3. Not run

Each case that was skipped, with the reason (service down, missing permission, needs a
human decision). Never leave a case silently absent.

The report must be actionable by a person who did not run the sweep: no real user data,
no secrets, no paths outside the project, and no softened wording — an accepted defect
is listed as a problem with `Next: accept`, not omitted.

## Common mistakes

- Running the sweep in one language and declaring both covered.
- Reading the tool's own "saved" message instead of opening the file.
- Leaving the test documents, folders and API key behind.
- Treating a disabled sidecar as a failed feature.
- Fixing the first failure and continuing on a half-restarted container.
- Using a real document "just to check retrieval" — the fixture exists for that.
