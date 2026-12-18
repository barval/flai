# Long-Term Memory (SLM)

FLAI remembers facts across sessions. Every user has a persistent memory profile; facts extracted from conversation are recalled into the reasoning context of later requests.

The memory store lives in **PostgreSQL** (`memory_entries` for notes and the profile block, `memory_facts` for typed facts with validity intervals). The old SuperLocalMemory sidecar container is gone: extraction and merge logic stay in FLAI, and semantic recall uses a lightweight CPU embedding sidecar (`services/memory-embed`, FastEmbed/ONNX). The deploy script enables it by default since v14.1 because lexical-only recall does not survive a language change; `--without-slm` leaves it out and recall then falls back to lexical matching.

## Enabling

The PostgreSQL store is always enabled. The semantic embedding sidecar is enabled by default on a fresh `deploy.sh` install (and added to an existing `.env` when the script runs with its defaults); `--without-slm` disables it, and `docker compose -f docker-compose.gpu.yml --profile with-slm up -d` starts it manually. The sidecar costs about 591 MiB of RAM and closes the cross-language lexical-recall gap. With it in `.env`:

```bash
MEMORY_EMBED_URL=http://flai-memory-embed:8767
MEMORY_EMBED_TIMEOUT_S=10
```

Restart the web container so it picks up `MEMORY_EMBED_URL`:

```bash
docker compose -f docker-compose.gpu.yml restart web
```

Without `MEMORY_EMBED_URL` the instance is still functional: facts are stored and recalled lexically through PostgreSQL, but a Russian question does not match an English fact.

## How a fact is remembered

1. **Candidate check (CPU, no model).** After an answer the exchange is queued only
   when the message looks personal (a first-person marker or an explicit "remember").
   This is a cost filter, not a router: a missed fact is cheaper than a model call on
   every message about the weather.
2. **Extraction (background queue, the resident multimodal model).** A strict JSON
   schema asks only for durable facts about the user — profile, preferences,
   projects, standing instructions. Questions, task text, the assistant's answer,
   one-off numbers and third-party facts are rejected by the prompt *and* by the
   parser (`app/memory_facts.py`), and low-confidence entries never reach the store.
   The rule-based extractor this replaced fired on 0 of 30 real messages.
3. **Dedup and merge.** A new fact is compared against the store (`0.85` similarity)
   before it is written; near-duplicates are folded in by edit distance, and
   fragment facts are merged into a stronger existing statement. Similarity uses
   the embedding sidecar when present and lexical comparison otherwise.
4. **Recall.** The profile block (the newest `kind=profile` facts) is injected on
   every request regardless of the query wording; other facts only above
   `SLM_MIN_RECALL_SCORE` (0.5), so a recalled sentence that did not score costs
   neither tokens nor attention. Up to `SLM_RECALL_LIMIT` facts in total.

A wrong fact is worse than a missing one: measured before the change, the store
held image-generation prompts and arithmetic tasks, and recall returned them at
0.63 for "do I like apples?".

**Extraction is the lowest-priority job in the system.** It runs on the
background queue only while the fast and slow queues are empty, and any chat or
API request interrupts it: the flag `memory_extract:interrupt` (TTL
`MEMORY_EXTRACT_QUIET_S`, default 45 s) is refreshed by every user-facing
request, the extractor checks it between streamed chunks, and an interrupted run
writes nothing and puts its task back at the head of the queue. It therefore
resumes after the quiet window instead of competing with the conversation.

The interruption is checked before the call and on every raw stream line through
the client's `stop_check` callback (throttled to twice a second), not only on
emitted text: a loop guard holding the answer back cannot make a started run
atomic. The generator closes the upstream stream and the task is re-queued with
nothing written within about half a second of a chat request.

**Hosts without a GPU.** The chat model already stays resident there (`ttl: 0`), so the
extraction is not a reload — it is one short generation that occupies the same CPU
model chat is using. On the CPU tier that generation is ~30 s while the installation
is idle, and a chat request aborts it mid-stream, so `SLM_AUTO_EXTRACT=auto`
(default) runs on CPU hosts too: CPU accounts receive automatic memory like GPU
ones. `off` disables it; the explicit "remember this" path works either way.

**Profile consolidation.** Individual facts accumulate duplicates and
contradictions ("lives in city A" next to an older "lives in city B"). The profile
block is the one place where that can be resolved once instead of on every
request:

```bash
docker exec flai-web flask memory-profile --user <login>          # shows the block
docker exec flai-web flask memory-profile --user <login> --apply  # stores it
```

The block is stored as a `kind=profile` fact and, being the newest, leads every
recall. The individual facts stay in the store.

**Measuring memory.** RAG has had `flask rag-eval` since v12.5; memory now has
the same harness:

```bash
docker exec flai-web flask memory-eval --user <login> --dataset /app/data/q.jsonl
docker exec flai-web flask memory-eval --user <login> --dataset /app/data/q.jsonl --no-profile
```

The dataset is JSONL with `{"question": "…", "expected": ["substring", …]}`. The
report gives hit@k, MRR, the number of injected facts (the context cost) and
recall latency. `--no-profile` scores recall alone: the always-injected profile
otherwise takes rank 1 and distorts MRR. An early five-question probe over a live profile (hit@5 0.8, MRR 0.7) was too
small to tune four thresholds on, so adaptive recall is opt-in since v14.1
(`SLM_ADAPTIVE_RECALL=0` by default, fixed `SLM_MIN_RECALL_SCORE` applies) and the
embedding sidecar is on by default. The single miss in that probe — a Russian
question against an English fact — is why semantic embeddings are the default.

## Typed facts and their intervals

A free-text fact makes every contradiction a judgement call: "I moved to Tbilisi"
and "I live in Moscow" are different sentences. Measured on a synthetic profile,
four consolidation runs over the same six facts produced four different splits,
one of them inverting a preference. A typed fact turns the same question into a
lookup.

`memory_facts` stores `(subject, predicate, value)` with a validity interval. The
predicate list is closed on purpose — with an open one a typo becomes a second
predicate, and two predicates that mean the same thing never supersede each other:

```
lives_in, works_at, works_as, studied_at, born_in, born_on,
has_pet, likes, dislikes, speaks, owns, lives_with, married_to
```

Storing a new value for the same `(subject, predicate)` closes the old row with
`valid_until` set to the new fact's `valid_from`; returning to an earlier value
reopens that row instead of failing on the unique constraint. Nothing is deleted,
which is what answers "where did I live in 2024" from the interval the old fact
held rather than from a creation timestamp.

Whatever the closed schema cannot express goes into `notes` and is stored as a
free-text fact, so the typed path does not narrow what memory hears.

Recall injects the facts that hold now. A question that names a year also pulls
the closed facts valid in that year, labelled with the year.

```bash
flask memory-extract-backfill --user <login>   # what extraction would produce from stored messages
flask memory-triples-backfill --user <login>   # convert stored free-text facts into triples
```

A stated date is trusted only when its year appears in the message: with the
schema example in the prompt, the model copied the example's date onto a message
that named no time at all, and once the sample lost its date it ignored real
ones. The year is the deterministic anchor for both failures.

## Configuration

```bash
# Recall
MEMORY_EMBED_URL=http://flai-memory-embed:8767   # optional semantic recall sidecar
MEMORY_EMBED_TIMEOUT_S=10
SLM_RECALL_LIMIT=7
SLM_MIN_RECALL_SCORE=0.5   # fixed fallback / hard score when adaptive is off
SLM_ADAPTIVE_RECALL=0      # experimental adaptive cutoff (0 = fixed SLM_MIN_RECALL_SCORE, default)
SLM_ADAPTIVE_FLOOR=0.40    # absolute minimum score for a semantic recall
SLM_ADAPTIVE_RATIO=0.75    # keep facts within this share of the best score
SLM_ADAPTIVE_CONTRAST=0.05 # best candidate must stand out from the background
SLM_ADAPTIVE_MAX_FACTS=3   # cap on non-profile facts per message
ROUTER_SLM_FACTS=2

# Rule-based extraction and merge
SLM_SIMILARITY_THRESHOLD=0.85
SLM_TEMPORAL_DECAY_DAYS=90
SLM_MIN_CONFIDENCE_FOR_DECAY=0.5

# Background merge job
MERGE_MAX_FACTS=100
MERGE_CONTEXT_SIZE=4096
MERGE_FACT_MAX_CHARS=120
MERGE_MAX_FIT_FACTS=62
```

`SLM_*` names are historical compatibility keys for memory thresholds; the store itself is PostgreSQL and needs no URL. `MERGE_MAX_FIT_FACTS` is auto-calculated from `MERGE_CONTEXT_SIZE` — set it only if you need to override.

## Memory is per user

Every FLAI account owns its rows in PostgreSQL (`memory_entries.user_id` / `memory_facts.user_id`). Deleting a user removes both tables' rows in the same transaction (`userdb.delete_user()`); legacy `data/slm/<login>/` directories are also removed when present. This is part of the GDPR erasure path — see [ADMINISTRATION.md](ADMINISTRATION.md).

## Maintenance

Inspect what the store holds and what would be injected:

```bash
docker exec flai-web flask memory-report --user <login> --query "what do I avoid?"
```

Remove facts written by one source (the history import stored every user message
verbatim):

```bash
docker exec flai-web flask memory-purge --user <login> --source auto_import        # dry run
docker exec flai-web flask memory-purge --user <login> --source auto_import --yes  # delete
```

Import past conversations into memory (explicit command; no longer runs on startup):

```bash
docker exec flai-web flask import-history-to-slm [--force] [user_id]
```

Prune and merge memories on the background queue (or via `flask` commands above). The optional semantic sidecar is checked with:

```bash
docker inspect --format '{{.State.Health.Status}}' flai-memory-embed
docker logs flai-memory-embed --tail 50
```

To move notes from an old SuperLocalMemory SQLite volume into PostgreSQL:

```bash
docker exec flai-web flask memory-migrate-slm --user <login> \
  --sqlite /app/data/slm-readonly/memory.db --meta /app/data/slm-readonly/flai_fact_meta.db
```

Add `--dry-run` to see the count first; `--source-profile` selects the old profile when it differs from the login.

## See also

- [DOCUMENTS.md](DOCUMENTS.md) — RAG over uploaded documents (different mechanism: vector search over files, not learned facts)
- [ADMINISTRATION.md](ADMINISTRATION.md) — user deletion and the GDPR erasure path
- [../CHANGELOG.md](../CHANGELOG.md) — when PostgreSQL-backed memory replaced the sidecar
