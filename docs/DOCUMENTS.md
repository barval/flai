# Documents and RAG

## Duplicate files

An upload is stored by content: the file's SHA-256 decides the physical copy, and an
identical document already on the instance is reused instead of written twice. Each upload
still becomes its own document — its own name, folder and owner — so deleting yours removes
only your record; the file itself survives while somebody else still holds the same content
and is deleted with the last reference.

The storage quota is charged on what an upload actually added: the first upload of a file
pays for the bytes, and anybody who later adds the same file pays nothing, because nobody can
know in advance that the document exists. The admin Users tab reports the disk saved this way
next to the database sizes.

Indexing follows the same idea. A document whose content hash is already indexed has its
vectors copied into the new owner's collection instead of being embedded again, so a colleague
adding the same contract costs one copy of the file and no embedding work — the copy is
searchable on its own name, and the original document is untouched. The vectors are reused only
when the source was indexed with the current embedding model; otherwise the document is indexed
normally.

## Sharing documents

A document can be shared with other accounts of the same instance. Sharing grants **read access
only**: the recipient finds the document in their own Documents panel marked with the owner's
name, can open its preview and download it, and their own questions search it. They cannot
rename, move, delete or re-share it, and the file, the index and the storage quota stay with the
owner.

Nothing is copied for a share. The document's vectors remain in the owner's Qdrant collection,
and a search visits the collection of every user who shared a document with the caller (plus the
caller's own) and ranks the merged hits; a scope limited to attached documents is split the same
way. Revoking a share takes effect on the next question, because that collection is simply no
longer visited.

Sharing is per document, never per folder.

### Appending to a document

A document the assistant wrote can be appended to instead of replaced: `write_document` with
`append: true` finds the document by its display name, writes into the same file, and charges
the quota on the delta. Only a document this tool created is eligible — an upload's bytes are
shared through the content-addressed blob store, so appending to a same-named upload would
edit a file another user also references. The file stops at 2 MB, and a document that was
indexed is marked **stale** rather than re-indexed on every append: a log written every fifteen
minutes would otherwise rebuild its index ninety-six times a day.

### Names are first come, first served

A document's display name belongs to whoever used it first. An upload keeps the name it
arrived with, and the assistant cannot take it: a write to a name an upload already holds is
refused (`⚠️ ` sentence naming the file), so the model can report the conflict or choose
another name. In the other direction an upload whose name the assistant already wrote is
offered a rename instead of being silently suffixed — the person chose that name and should
hear about the collision.

Two names the assistant itself wrote collide differently: the second write gets ` (2)`,
because there is no person to ask and a log with two files is better than a refusal. There is
**no content deduplication for written documents** — that exists for uploads (identical bytes
are stored once); a generated file is stored in full. If that ever matters, it is a change to
`app/documents_write.py`, not to the upload path.

## Upload limits

| What | Limit | Variable |
|------|-------|----------|
| One document | 50 MB | `MAX_DOCUMENT_SIZE_MB` |
| Documents per user | 1000 | `MAX_DOCUMENTS_PER_USER` |
| Documents storage per user | 1024 MB | `MAX_DOCUMENTS_STORAGE_MB` |
| Folders per user | 1000 (same as the documents limit) | `MAX_DOCUMENTS_PER_USER` |
| Scanned-PDF OCR budget | 30 min per document | `OCR_TIME_BUDGET_S` (0 = unlimited) |
| Daily indexing per account | 100 documents and 100 OCR pages per day | `INDEX_DAILY_LIMIT`, `OCR_DAILY_PAGES` (0 = unlimited) |

Indexing is the lowest-priority slow-queue work (class 5): chat and media tasks go first, and a daily per-account quota bounds the queue cost of large scans (`INDEX_DAILY_LIMIT` documents and `OCR_DAILY_PAGES` vision-OCR pages, both 100 by default; the quota resets tomorrow). When the OCR budget or the daily page quota expires, the pages recognized so far are indexed and the user is notified how far the recognition went.

## Documents the assistant writes

The model can produce a file, not only a paragraph. `write_document` stores text as an
ordinary document of the person who asked, so it appears in the Documents panel, can be
opened, shared, moved and deleted. Unlike an upload it is **not indexed on arrival**: a
file written on nearly every answer would otherwise fill RAG and the graph with its own
output. The index switch on the card is the one place that puts such a document into
search and the knowledge graph, through the same path as an upload and under the same
`GRAPH_AUTO_EXTRACT` switch; switching it off takes the document out again without
deleting it. An SVG is the exception: it has no switch and is never indexed.

| | |
|---|---|
| Text formats | `.md` (default), `.csv`, `.json`, `.txt` |
| Vector graphics | `.svg` — stored as text, previewed as an image, and never indexed |
| HTML pages | `.html` — save-only: stored when the person asks to keep a page (the 💾 button beside the ▶ preview, or `write_document` with format html), shown in the panel as source, opened in its own tab by ▶ through `/preview/html` — under the chat preview's CSP only when the caller generated the page themselves, sandboxed for an upload or a page shared by another account (never embeddable) — and indexed only through the card's index switch like any generated file |
| Containers | `.docx` (Word), `.xlsx` (spreadsheet), `.pdf` (fixed layout) |
| Legacy Word | a requested `.doc` is written as `.docx`: the binary Word 97-2003 container is not produced |
| Inline markup | `**bold**` and `*italic*` become real formatting in a container instead of literal asterisks; in a PDF italic stays upright, because the image ships no oblique face |
| Tables | the model passes `rows` — a list of rows, each a list of cells — so a comma or a quote inside a value cannot corrupt the file; `xlsx` also takes `sheets`, each `{name, rows}` |
| JSON | validated before writing: a file that does not parse is refused instead of stored |
| Size | text at most 256 KB per call; a rendered container at most 5 MB |
| Formulas | a cell that starts with `=`, `+`, `-` or `@` is stored as text (prefixed with `'`), so a generated spreadsheet cannot execute what the model wrote |
| Append | text only: a `.docx`/`.xlsx`/`.pdf` is rewritten by its structure, not by bytes at the end, so the tool writes a new file instead; an `.svg` is one XML document and is edited rather than appended |
| Name | a display name only; the server strips any path, caps it at 120 characters and appends the extension |
| Collision | a name the user already has gets ` (2)`, ` (3)` — a generated file never overwrites another |
| Quota | checked **before** anything is written, against the same document quota as an upload |
| Preview | text is shown as plain text (Markdown is not rendered); an image, including SVG, opens as an image; a container opens in its own reader |
| PDF font | DejaVu is embedded, so Russian text is real text, not empty boxes; an image without the font refuses the render instead |

A document written this way carries `source = 'generated'`, and the panel marks it with a
badge. The `source` column distinguishes all four origins — `upload`, `crawl` (a site the
crawler saved), `chat` (a file attached to a message) and `generated`. Rows that predate
the column read `upload`; nothing can tell them apart retroactively.

An SVG is stored as text but behaves as a picture: the panel previews it as an image and
CSS animation inside it plays. It is **never indexed** — a drawing's markup is not a text
corpus, and the index switch is absent from its card. The writer validates the SVG before
storing it, and the check is an **allowlist**: only the 40 element names, 95 attribute
names and 53 CSS properties a drawing may contain are accepted, with a separate sentence
for a forbidden construct (`svg_element`, `svg_attribute`, `svg_css`) so the model can
correct it. Scripts, event handlers, external references, `foreignObject`, a doctype and
SMIL animation are refused explicitly, and `url(...)` may only point at a local `#id`.
The list was built from the 53 SVG documents this installation had produced by
2026-12-04, so a construct nobody has thought of is refused rather than trusted. The preview is
served with a sandbox CSP, so a stored drawing is safe both in the panel and when opened
on its own.

A drawing that arrives as text stays in the answer. When the model writes the markup into the
answer as a ```svg block instead of calling the tool, the block is **not streamed** — the status
changes to "Creating an SVG document…" and the raw markup never reaches the chat — and the message
then shows it as a picture: inline, click to enlarge, with download, replay and a source toggle. Nothing is
stored; the library gets a drawing only from `write_document` or from an explicit request to save
it as a document. Animation plays in the message (CSS and SMIL alike, because an image context runs
no script); a **stored** drawing accepts CSS animation only, since the validator refuses SMIL.
A block that cannot become an image — broken markup, or more than 700 000 characters — stays
visible as code, and a drawing above the limit carries a short notice with its size and a download
button, so the markup does not read as a failure.

An HTML page is a save-only document: a request for one is answered as a ```html block in the
chat, kept only when the person asks (the 💾 button or `format="html"`), shown as source in the
Documents panel and opened in its own tab by ▶ under the chat preview's CSP.

Ask for it in plain language — "put a report together from these contracts and give it to
me as a file", "save that as a table", "draw the queue as a diagram". The tool answers
with the stored name and the size, and reminds you about the index switch; until it is
ticked the file is not searched. An SVG answer says it is not indexed instead.

### Editing one, and going back

`edit_document` replaces the body of a document this assistant wrote;
`restore_document_version` brings an earlier state back. Both work **only** on generated
documents: an upload is never changed in place, because its bytes may be shared with everyone
the document is shared with — the answer to "fix my uploaded file" is a new document built
from it, under a different name.

The format is fixed by the existing document, so an edit cannot turn a `.md` into a `.docx`.
A container is re-rendered from the body it was drawn from, and that is also how a PDF comes
back: a PDF is a drawing, not text, so it is never patched byte by byte. History is
append-only — a restore writes a new version with the old body, so undoing a restore is
another restore — and the last 10 states are kept. A version's stored body **is** counted
against the storage quota: the admin's number is what the volume holds, and ten bodies of a
large document are real bytes.

The card carries a 🕘 button that lists those states with their size and shows a unified
diff between two neighbours, so "restore" is not a guess. The diff compares the stored body,
which is what a container is re-rendered from; a container version still opens the list, and
the diff says there is no text to compare instead of pretending.

An edit marks an indexed document `stale`: search must not keep serving the old body until
the person ticks the index switch again.

Besides whole-body replacement, `edit_document` accepts a targeted `edits` list with locators:
`replace` (one exact unique snippet in text-based formats), `heading` (a markdown section body;
the heading line stays, the content is replaced until the next same-or-higher-level heading),
`row` (1-based row in csv/xlsx, optional sheet) and `cell` (A1-style cell in csv/xlsx). An
ambiguous or missing locator refuses the whole call before anything is written; the stored
version note records the touched locators (`edited: …`), the tool result names them, and the
versions dialog still shows the unified diff of the stored body.

The library is also reachable by name without the panel: `list_documents` returns the exact
display names (newest first, with an optional filter), `read_document` returns the text — of a
generated document from its newest version, of an upload from its indexed chunks or by extracting
it on demand, bounded, with no OCR inside the call, so a scanned PDF is reported instead of
rendered and the refusal names the OCR path (page count, index it from the Documents panel) — and the writer resolves a short name — "the report" or "the journal" — by the base of
the file when exactly one document matches it. Several matches are named back instead of guessed.
Reading an upload is allowed; **editing** one is not: its bytes may be shared, so the answer is a
new document built from it. `write_document` with `append` grows an existing text document, so a
log does not become another copy; two same-named uploads are named back, not guessed.

## 1. Configure RAG in Admin Panel

After starting the services, log in as admin and go to **Admin Panel → Models** tab. Scroll down to the **Chunks** section. Here you can fine-tune RAG behavior:

- **Chunk Size (characters):** How documents are split into pieces for indexing.
- **Chunk Overlap (characters):** Number of overlapping characters between consecutive chunks.
- **Chunk Strategy:** `fixed` (by character count), `recursive` (by headings/paragraphs) or `structured` (one logical entry per chunk — see [Chunking strategies](#chunking-strategies)).
- **Number of chunks (top_k):** Maximum number of chunks to retrieve from Qdrant per query.
- **Threshold (documents):** Minimum similarity score for general document queries.
- **Threshold (reasoning):** Minimum similarity score when RAG is triggered from a reasoning request.

Click **Save** to apply changes. If chunking parameters (size or strategy) are modified, a background reindex of all documents is triggered automatically.

> **Note:** Environment variables like `RAG_CHUNK_SIZE` in `.env` are only used as initial defaults before the first configuration save. The primary configuration is stored in the database.

## 2. Enable in Docker Compose
```bash
docker compose -f docker-compose.gpu.yml --profile with-rag up -d
```

## 3. Upload Documents
1. Log in to web interface
2. Click **Documents** tab in sidebar
3. Click ➕ to upload PDF, DOC, DOCX, ODT, RTF, EPUB, TXT, MD, HTML, CSV, JSON, XLSX, XLS, PPTX, FB2, XML, YAML, TOML, INI, LOG, EML, and images. The picker takes several files at once — they are uploaded one after another and the list reloads when the batch finishes
4. Wait for indexing to complete (status: ✅ Indexed)

## 4. Search Your Documents in Chat

Once documents are indexed, asking about them is automatic:

1. Make sure the documents are in the **Documents** panel with status **✅ Indexed**.
2. Ask any question in the chat. When the answer needs your documents, the assistant calls the 📚 `rag_search` tool and streams **«📚 Searching documents...»** live, then works the retrieved fragments into the answer (RAG retrieval runs on the fast worker; the grounded answer is produced by the reasoning model). Retrieval is **coverage-safe**: if one of your indexed documents is missing from the semantic top matches, its best fragment is still forwarded to the reasoning model — the answer won't silently lose whole contracts that simply scored low on the query. A document that matches best and is small (up to `WHOLE_DOCUMENT_MAX_TOKENS`, 2 000 tokens) is passed to the model **whole**, because the answer may need two of its fragments — the rule in one and the hours it applies to in another.
3. RAG is **per-user and per-query**: the search covers only the current user's documents, and the LLM router decides when a question actually needs them.
4. **RAG answers cite their sources.** Every retrieved chunk is numbered and carries a Markdown link such as `[1](/api/documents/<id>?chunk=<n>)`. The model is told to repeat the exact link of each source it uses; the chat client intercepts the link and opens that document's preview on the **Extracted text** tab with chunk N highlighted (never a raw path or another user's file). Links are generated only from the caller's retrieved chunks, so an invented or foreign document link cannot be rendered from context. If a model still prints a bare citation `[/api/documents/<id>?chunk=<n>]`, the client turns it into a clickable **Source N** / **Источник N** link numbered by unique target within the answer; the same chunk keeps the same number. External links in model answers open in a new tab, while a saved HTML copy of the chat leaves internal `/api/...` links as plain text because they cannot resolve in a static file.
5. **Instant session search and organisation.** The Sessions panel has a search box that queries titles and messages with PostgreSQL full-text search plus a substring fallback (no model call), and it supports single-level session groups, a group filter, and pinning important chats. Search and group filters run through `/api/sessions?q=&group_id=`, while group CRUD and per-session group/pin actions are owner-scoped.

The same panel also shows a **knowledge graph** of the library. Entities and the relations between them are extracted from every indexed document while the instance is idle — one chunk per background task, on the model that is already resident — and the result is a 3D cloud: open it with 🕸️ on a document card (focused on that document) or in the panel header (the whole graph). The view is independent of retrieval and always available once a graph is built. **Retrieval use is opt-in** (`GRAPH_RAG_ENABLED`, off by default): measured on the instance, the graph adds 11 % of context without moving MRR or nDCG and costs about 65 ms per query, so it ships as an instrument for reading relations rather than as a retriever. When it is enabled, a question that names an entity pulls in the documents connected to it, bounded by `GRAPH_SHARE` (15 % of the evidence budget by default). Existing documents are backfilled with `flask graph-build --user <login>`; the whole feature is documented in [GRAPH.md](GRAPH.md).

For deep, multi-step work across a document set — comparisons, totals, structured reports, "find every exception" — use the 🔬 **Deep Analysis** toggle instead (see [Deep Analysis Mode](#-deep-analysis-mode-rlm)).

---

## Reranking

Retrieval decides which passages are candidates; a cross-encoder decides their order by reading the
query and the passage together. `bge-reranker-v2-m3` (Q4_K_M, ~0.42 GB) runs as a **CPU-only**
llama-server registered by the llama-swap config, so it never takes a GPU slot and a search never waits
behind a chat request. The CPU group is declared `exclusive: false` and `persistent: true`, which keeps
the reranker and the embedding model resident together — without that, the two evict each other and
every query pays two model loads (3.5 s instead of 0.15 s).

Enable it with `RAG_RERANK_ENABLED=true` (off by default, see the measurement below);
`RAG_RERANK_CANDIDATES` (default 10) sets how many top candidates are reordered. The endpoint returns
raw logits, so `app/reranker.py` sigmoids them and scales them to the best candidate for ordering; the
search itself keeps each chunk's own cosine score. Applying an absolute relevance threshold to a
relative scale collapsed a 20-chunk context to the top two and the answer lost almost every entry.

Measured on the same 22-question set: in a narrow 5-chunk window (the `rag_search` tool used by deep
analysis and tasks) it helps (nDCG 0.815 → 0.831, MRR 0.723 → 0.750), but in the 20-chunk chat and
task windows with hybrid search on it lowers nDCG (0.965 → 0.922) and costs ~280 ms per search. That
is why it stays off by default and is switched on per deployment only when the smaller window is the
only consumer.

Download (optional):

```bash
curl -L -o models/bge-reranker-v2-m3-Q4_K_M.gguf \
  https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q4_K_M.gguf
```

## Chunking strategies

Three strategies are available in Admin Panel → Models → Chunks:

| Strategy | Behaviour |
|---|---|
| `fixed` | Character windows with overlap; cheapest, cuts through sentences |
| `recursive` | Splits by paragraphs, sentences and words; keeps sentences whole |
| `structured` | Splits on logical entries: a dated entry (start date, organisation, city) or a dated block stays in one chunk, its closing date and city lines included; a block larger than the chunk size falls back to the recursive splitter |

`structured` exists for counting questions ("how many jobs in this city"): when two
entries share a chunk the model has to count inside a fragment and usually gets it
wrong. The changelog entry for hybrid retrieval records the measurement — retrieval
was no longer the bottleneck, chunking was.

Changing the strategy re-chunks on the next index. Re-index existing documents with
`flask rag-reindex --user <login>` (or `--doc <id>`); the old points are deleted
first, so no orphan chunks survive.

## Search scope and the document corpus

A question can be answered from a chosen set of documents. That set — the **corpus** — is chosen in
the **Documents** panel: tick individual documents, a folder (its checkbox ticks every document inside)
or the **Unfiled** group for documents in the root. The same corpus scopes ordinary chat RAG, 🔬 Deep
Analysis and background tasks.

The 🔍 button next to the input is a **live bulk editor of that corpus**, not a second filter:

- Its folder list mirrors the Documents checkboxes: a folder is ticked when every document inside is
  ticked, shows the **indeterminate** state when only a part of it is, and is empty otherwise. Clicking
  a folder ticks every document in it (inside the active date range); clicking it again clears the
  group. The **Unfiled** row does the same for documents in the root.
- The **upload-date range** applies immediately: it narrows the selection inside the groups that
  already hold ticked documents. Both ends are inclusive.
- There is **no Apply step**. The Documents ticks, the bulk bar and the chip update on every click;
  **Clear** empties the selection and the date range.
- The chip reads `📄 documents (7)` for a partial selection, `📁 Kitchen · 📄 documents (7)` when a whole
  folder is ticked, and `📁 folders (2) · 📄 documents (3)` for several complete folders. A long folder
  name is shortened in the chip; the document count never is.
- **Snapshot.** The ticks are a set of document ids; a document uploaded into a folder afterwards is
  not included until its folder (or the document itself) is ticked again.
- **Nothing ticked** means all indexed documents.
- **Attachments** are added to the corpus for that request: a document attached to a chat message is
  saved and indexed like a Documents upload (also in 🔬 mode), and an attachment of a task joins its
  `doc_ids`. The rest of the search stays inside the corpus.
- **Isolation and coverage.** Retrieval never sees a document outside the corpus, and the file-coverage
  pass (every indexed document gets a slot) is limited to it.
- **Period** is the upload date, not a date inside the document.
- **API.** `POST /api/send_message` accepts `doc_ids` (a JSON list in multipart or a list in JSON);
  only the user's own ids are kept. The legacy `filter_folder`, `filter_from`, `filter_to` fields are
  still parsed for compatibility, but the UI now sends the resolved `doc_ids`. The public `/v1` API
  does not expose the corpus yet.
- **Deep analysis** changes the tool (RLM reads the full texts, RAG searches the index), not the
  corpus; switching it off keeps the ticked documents.

## Hybrid retrieval

Search is dense by default: the query is embedded and Qdrant returns the closest chunks. That misses
queries built around a rare word — "how many jobs in Moscow" ranks chat chatter about Moscow above the
resume, because a vector blurs the one term that matters.

With `RAG_HYBRID_ENABLED=true` every chunk is also mirrored into PostgreSQL (`rag_chunks`, plus a
`lemmas` array built with pymorphy3) and both retrievers run: Qdrant by meaning, PostgreSQL by **BM25
over lemmas**. The two ranked lists are merged with **reciprocal rank fusion** (`RAG_RRF_K`, default
60), so a chunk both finders agree on outranks a chunk only one found.

`ts_rank_cd` was replaced because it has neither IDF nor length normalisation: it needed a rarity gate
that dropped common words, a prefix hack for the stemmer's case inconsistencies, and a title bonus to
stop small talk from outranking a resume. BM25 carries all of that in the formula, so the lexical half
now scores every lemma of the query against the chunks that contain at least one of them.

Measured on two 30-question sets — the generated one and its paraphrase (mean word overlap 0.46) — the
fused MRR rose from 0.688/0.653 to 0.802/0.811 and nDCG@20 from 0.765/0.742 to 0.872. Dense alone
already scored better than the old fusion (MRR 0.787/0.786), which is what pointed at the lexical half;
a BM25 without lemmatization (what Qdrant's native BM25 would give) was worse than both (0.569/0.500).

BM25 needs three corpus-wide numbers per query — how many chunks the user has, their average lemma
count, and how many chunks contain each query term. Counting them from `rag_chunks` on every search is
linear in the corpus (measured: 16 ms at 1 000 chunks, 97 ms at 10 000), so they live in `rag_stats`
and `rag_term_df`. When a document is stored, re-indexed or removed, only its term-frequency delta is
applied to `rag_term_df`, while `n_chunks` and `avgdl` are refreshed by the exact aggregate over the
user's chunks (no corpus-wide `unnest`/`group`); both happen in the same transaction as the write. A
user with no cache row still falls back to counting live, which rebuilds it, and the first document
rebuilds fully. Ranking is unchanged: the cached numbers are identical to a full rebuild. The query
reads them by primary key.

Existing documents are lemmatized with `flask rag-lemmatize-chunks --user <login>` (or re-mirrored
with `flask rag-backfill-chunks --user <login>`); both refresh the statistics. `flask
rag-stats-rebuild [--user <login>]` recomputes them for one user or for everyone — the repair path
after restoring an older dump or editing `rag_chunks` by hand. New uploads are mirrored automatically
and deleted together with their vectors. Configuration: `RAG_HYBRID_ENABLED`,
`RAG_HYBRID_CANDIDATES` (per-retriever candidate pool, default 30), `RAG_RRF_K`; all three are also in
Admin Panel → Settings. Measure the effect with `docs/RAG_EVAL.md` before enabling it everywhere.

## 5. Documents attached in chat

A document can be attached directly to a chat message (the same 📎 button, any document format above up to `MAX_DOCUMENT_SIZE_MB`). It is saved as a full user document, indexed through the normal pipeline (text extraction; scanned PDFs go through page OCR within `OCR_TIME_BUDGET_S`, and a partial notice is saved if the budget expires), and the question is answered over it through RAG — no manual Documents-panel step needed. The indexed document appears in the Documents panel and counts toward the per-user quota; images may accompany it in the same message and provide the visual context.

Chat attachments (images, and the attached document) are stored on disk under the session's upload folder; their paths live in the message record, so every image stays visible after a page reload. Deleting a session unlinks all files referenced by its messages — including every attached image, not just the first one — and subtracts their sizes from the user's storage quota. The `flask cleanup-uploads` command collects references from the same two sources, so it never deletes files of live sessions, and after deleting orphans it rebuilds every user's `user_storage` counter from the files that remain (a counter that was never decreased outside session deletion could keep an empty account over quota).

## 6. Organize documents in folders

Single-level folders (no nesting) keep the Documents panel tidy.

- **Create** — the 📁 button above the list opens a dedicated folder-name dialog (a native `prompt()` is not used): enter the name (≤ 64 chars, duplicates rejected), confirm with **Create** or Enter, close with **Cancel**/Esc/✕; duplicate or invalid names show an inline error under the field. **Rename** — ✏️ on the folder opens the same dialog pre-filled. **Delete** — 🗑️ asks twice: a plain confirm first, then a second one stating «this will also delete N documents (SIZE) inside the folder» — the cascade removes RAG entries, files on disk and DB rows, and frees quota exactly like deleting the documents one by one.
- **Collapse/expand** — click the folder header (📂 expanded / 📁 collapsed); the state is remembered per user in `localStorage`.
- **Move** — the 📂 button on a document opens a picker (root + every folder) and works on mobile; on desktop you can also drag a document onto a folder header.
- **Upload into a folder** — when folders exist, ➕ shows a target menu (root or a folder); otherwise it uploads into the root as before.
- **Bulk actions** — every document has a checkbox; folder checkboxes follow the all/partial/none tristate. The bar appears once something is checked and reads «Selected N · SIZE» with three buttons: **➤ 📂** (move into a folder — hidden while the Deep Analysis toggle is on), **✖** (clear selection) and **🗑️** (delete the selected documents — confirms with «You want to delete N selected documents on SIZE?», then deletes them one by one through the same pipeline as single deletion and reloads the list).
- **Card layout** — each document card has three rows: the status mark, name and 🗑️ delete icon; the date/time, size and processing duration; and the embedding (and image-description) model with the shared-audience badge, 🕸️ graph, 🕘 versions, 👥 share, ➤ 📂 move and index controls.
- **One selection set for moves and Deep Analysis** — the checkboxes are the single document picker. With the 🔬 toggle on, checking a document marks it for the RLM corpus (green frame + check mark); with the toggle off the same checkboxes drive the move bar. The pick mirrors into the analysis set in both modes, so un-checking a folder also clears the green highlight of its documents; switching the toggle off clears the corpus instantly, and turning it back on re-derives it from the current checkboxes.

API: `GET /api/documents` now returns `{folders, documents}`, where each folder carries `id`, `name`, `created_at`, `count` and `size`; `POST /api/document-folders` (create), `PATCH /api/document-folders/<id>` (rename), `DELETE /api/document-folders/<id>` (cascade, returns `deleted_documents`/`deleted_size`), `PATCH /api/documents/<doc_id>/folder` (move one; `folder_id: null` moves to the root) and `POST /api/documents/move` (`{doc_ids, folder_id}`) for bulk moves. Document uploads accept an optional `folder_id` form field, validated against ownership.

## 7. Document preview

Click a document card in the Documents tab to open it in the main window (the chat/task window switches to a read-only preview). The header shows «Preview: <file name>» (truncated with an ellipsis when long) in the same style as the chat/task headers; the «Messages» counter is hidden and the only action is 💾 **Save**, which downloads the original file with its current name. Switching to another tab (or pressing Escape) restores the chat/task window.

- **PDF and images** are served inline (`/api/documents/<id>/preview/file`) and rendered by the browser (`<iframe>` / `<img>`). On phones (≤ 768 px) the PDF iframe is replaced by **server-rendered page images** (`pdftoppm` → JPEG, `/api/documents/<id>/preview/pdf-page/<n>`, the first `PREVIEW_PDF_MAX_PAGES` = 30 pages, with a «Showing the first N pages» note) plus an «Open PDF» link — Chrome for Android cannot display a PDF inside an iframe and shows «This content is blocked» instead. A PDF preview has two tabs: **PDF** shows the original file, **Extracted text** fetches `/api/documents/<id>/preview/text` and shows the structured Markdown that was indexed (Docling's output when it converted the file, otherwise the built-in extractor; stored RAG chunks first, on-demand extraction when there is no index yet). A citation link with `?chunk=N` opens the Extracted text tab, highlights chunk N in yellow and scrolls to it.
- **Plain text** (`.txt`, `.md`, `.markdown`, `.csv`, `.json`, `.log`, `.ini`, `.cfg`, `.yaml`, `.yml`, `.toml`, `.xml`) is shown as-is.
- **DOC, DOCX, ODT, RTF, EPUB, XLSX, XLS, PPTX, FB2, EML** are converted to text (`extract_text_from_file`) and labelled **«Extracted text»** — the original formatting is not reproduced.
- **HTML is shown as source.** The panel prints the page's markup and never runs it: a stored page may be an upload or a file shared by another account, and a script inside the logged-in panel would be stored XSS. The block carries the chat's two buttons — 📋 copies the source, ▶ opens the file in a new tab (`/api/documents/<id>/preview/html`). Only the page the caller generated themselves gets the chat preview's relaxed CSP (CDN and inline scripts, eval) with `frame-ancestors 'none'`; an upload or a document shared by another account is served `sandbox` with `default-src 'none'` — no scripts, no network — because executing it in the panel's origin would let it act as the viewer. Nothing is ever embeddable. The encoding is taken from the page's own `<meta charset>`.
- A format without a preview gets a localized «Preview is not available for this format» note. Text previews are capped at 200 000 characters with a «Preview is truncated» note.

All preview endpoints are owner-scoped and use the same `realpath` containment check as the download route. PDFs and images are served inline; an HTML page is served only as a top-level document (`frame-ancestors 'none'`), never as an embeddable frame.

### RTF, EPUB and task-created files (v13.8)

RTF is read through `striprtf`'s `parse_rtf`/`rtf_to_text` when the installed build exposes one, with the pure control-word fallback otherwise; the build on the image exposes neither, so the fallback is the working path (F14). EPUB is read with the standard library (`zipfile` plus HTML stripping of the XHTML chapters): the old code imported a module that does not exist and indexed the zip bytes as text, and `ebooklib` is AGPL and is not added (F17). A document step in a task replaces its own generated file when the requested name already exists, keeping a version; chat writes never overwrite, and an upload with that name is refused. A request to read one named file is routed to `read_document`, not to document search; when several documents share the display name, the tool names them all and the answer does not pick one.

## 8. Docling parsing for complex PDF and DOCX

An optional CPU sidecar (`services/docling`, profile `with-docling`, `deploy.sh --with-docling`) converts `.pdf` and `.docx` files into structured Markdown with Docling before the existing chunking and Qdrant pipeline runs. The conversion preserves heading hierarchy, tables and formulas as LaTeX instead of flattening the document to layout text, which is what `pdftotext`/`pdfplumber` and the `python-docx` reader do.

`extract_text_from_file()` calls the sidecar first when `DOCLING_ENABLED=true` and `DOCLING_URL` is set. If the container is stopped, the request fails, or the file is not one of the two supported formats, extraction falls back to the built-in path without failing the upload or the task step. Scanned PDFs still take the existing page-OCR path when Docling returns no text. Settings: `DOCLING_ENABLED`, `DOCLING_URL`, `DOCLING_API_TOKEN` (masked secret), `DOCLING_TIMEOUT_S` (default 300 s), `DOCLING_MAX_FILE_MB` (default 100); all are editable in Admin → Settings → Documents and RAG.

The sidecar accepts one multipart `file` at `POST /convert` with the shared Bearer token, caches its models in `data/docling` (`HF_HOME=/models`), runs as a non-root user with a read-only root filesystem and drops every capability. It exposes `GET /health` and returns `{ok, markdown, chars}`; no external network access is needed after the first model download. Marker is not used.
