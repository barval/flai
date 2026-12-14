# Benchmarks

Scripts that measure one hot path of the retrieval pipeline against a real
database. They are deliberately outside `tests/`: each one writes its own
synthetic rows under a `bench_lexical_<pid>` user, removes them in a `finally`
block, and takes seconds rather than milliseconds.

They need `DATABASE_URL` and refuse to run without it — there is no mock mode,
because the point is to measure PostgreSQL.

## `python -m bench.lexical stats --chunks N [--runs 20]`

Prints three numbers for one query against a corpus of N chunks:

- **live count** — `count(*)`, `avg(cardinality(lemmas))` and the per-term
  document frequency computed over the whole corpus. This is what the query
  path did before the cache existed, and it is still the fallback for a user
  with no cache row.
- **cached statistics** — the two primary-key reads of `rag_stats` and
  `rag_term_df` that the query path uses now.
- **`_lexical_search` end to end** — the shipped method, including the
  candidate fetch and the scoring loop.

The live number grows with `--chunks`; the cached one should not.

## `python -m bench.lexical store --chunks N`

Times three phases of mirroring one document: lemmatization alone (pymorphy3,
pure Python), one `INSERT` per chunk, and `store_rag_chunks` as shipped — the
one that also deletes the previous mirror, writes in one `execute_values`
statement per 500-row page, and rebuilds the statistics. The last line is the
one a user waits for on upload; the per-chunk figure next to it is what scales.

## Reading the output

`stats` prints `p50`/`p95` in milliseconds; `store` prints total milliseconds
and milliseconds per chunk. A change is accepted on a number from this output,
not on an argument about complexity: run the same subcommand before and after
and put both lines in the changelog.

## `python -m bench.video_understanding run --clips M.json`

Answers the same question about the same clip two ways and scores both:

- **wemm** — the optional WeMM-Video 2B sidecar reads frames and the soundtrack
  together in one pass (its own ~5 GB of weights, roughly 7 GB of the card);
- **hybrid** — ffmpeg takes N stills and the soundtrack, Whisper turns the
  soundtrack into text, and the resident chat model answers from both. No extra
  weights: the chat model is loaded anyway.

This bench imports no Flask app; it speaks HTTP, so run it from a container on
the compose network:

```bash
docker run --rm --gpus all --network flai_network \
  -v "$PWD/bench:/app/bench:ro" -v "$PWD/bench/out:/out" -v "$PWD:/repo:ro" \
  flai-web python -m bench.video_understanding run --clips /out/clips.json --out /out
```

`--gpus all` is for the VRAM sampler only; without it the arm still runs and
`peak` prints `n/a` instead of a number. `--peak` is card-wide, so it counts the
chat model the card already holds: compare the arms with each other, not with a
budget.

Each manifest entry names a clip, its ground-truth `script` (optional, used for
the transcript WER) and its questions, with `expect` terms a correct answer must
contain and `forbid` terms it must not:

```json
{"clips": [{"name": "kitchen", "path": "/out/kitchen.mp4",
            "script": "Я поставил чайник на плиту и выключил свет.",
            "questions": [{"q": "Что человек сделал?",
                           "expect": ["чайник", "свет"], "forbid": ["микроволновка"]}]}]}
```

`sample` builds one synthetic clip from Piper speech over one or two stills and
writes the matching manifest; it validates the harness, not the quality — real
numbers need real footage with a known answer.

Per arm the report holds `seconds`, `peak_vram_mb` (card-wide, sampled every
200 ms), `expect_hit`, `expect_missing`, `forbidden_hits`, and `wer` when a
script is given. `report.json` keeps the answers so a disputed row can be read.

**How the number decides.** The hybrid is the better default when its
`expect_hit` is not lower than WeMM's and it uses less of the card. WeMM keeps
the job when the question needs what was said *and* what was shown at the same
moment, or when the clip has no usable soundtrack. A run with WeMM unavailable
is a hybrid-only measurement, not a comparison — say so in the changelog.
