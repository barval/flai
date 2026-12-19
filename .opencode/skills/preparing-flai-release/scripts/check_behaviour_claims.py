#!/usr/bin/env python3
"""Check documented behaviour against the call that implements it.

Paths, commands and keys are checked mechanically elsewhere. The harder claim is
behavioural: "the tool queues indexing", "an upload is indexed on arrival",
"a run never publishes a result event". Those sentences read perfectly while the
call behind them is gone, and the release then ships documentation that tells a
user something the code does not do.

Measured: `AGENTS.md` said `write_document` "queues the existing index_document
task, so the file is indexed and graphed exactly like an upload". It did not and
does not — the panel's index switch is the only path — and the claim survived a
whole release because nothing read it against the code.

This script keeps a registry of such claims: a phrase that must exist in a
document, and the code that must (or must not) contain the call it promises.
A claim whose phrase disappeared is reported too — a reworded sentence leaves the
registry pointing at text nobody reads any more.

It also lists, without judging, the sentences that contain the words a behaviour
claim is usually made of. That list is a reading task for the release reviewer,
not a gate.

Exit codes:
    0  every registered claim matches the code
    1  at least one claim contradicts the code, or lost its anchor
    2  usage error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Words a sentence uses when it promises behaviour rather than naming a file.
CLAIM_WORDS = re.compile(
    r"\b(automatically|immediately|on arrival|in the background|queues?|starts?|triggers?|"
    r"indexe[sd]?|syncs?|publishes?|creates?|uploads?|scans?|sends?|writes?|stores?)\b",
    re.I,
)


@dataclass(frozen=True)
class Claim:
    """One sentence, one call. The doc must say it; the code must do it."""

    id: str
    doc: str
    doc_pattern: str
    code: str
    code_must: str
    code_must_not: str = ""
    note: str = ""


CLAIMS: tuple[Claim, ...] = (
    Claim(
        id="write-document-no-auto-index",
        doc="AGENTS.md",
        doc_pattern=r"does \*\*not\*\* index it",
        code="app/tools.py",
        code_must=r"def _exec_write_document",
        code_must_not=r"index_document",
        note="a generated file is indexed by the panel switch, never by the write call",
    ),
    Claim(
        id="a-large-clip-arrives-in-pieces",
        doc="docs/VIDEO_UNDERSTANDING.md",
        doc_pattern=r"sent in 8 MB pieces",
        code="app/chunked_upload.py",
        code_must=r"def create_upload",
        note="a clip over one request body is assembled from 8 MB pieces, and only the prepared copy is stored",
    ),
    Claim(
        id="the-transcript-has-its-own-cap",
        doc="docs/VIDEO_UNDERSTANDING.md",
        doc_pattern=r"transcript is capped separately",
        code="app/queue.py",
        code_must=r'VIDEO_TRANSCRIPT_MAX_SECONDS',
        note="measured 2026-12-14: Whisper's budget is a timeout, so an hour of audio returned an empty transcript",
    ),
    Claim(
        id="an-uploaded-clip-is-stored-smaller",
        doc="docs/VIDEO_UNDERSTANDING.md",
        doc_pattern=r"stored at a usable size",
        code="app/video_prepare.py",
        code_must=r"def prepare_bytes",
        note="a phone clip is re-encoded and cut before it is stored or analysed",
    ),
    Claim(
        id="stills-are-one-per-scene",
        doc="docs/VIDEO_UNDERSTANDING.md",
        doc_pattern=r"one per scene",
        code="app/video_frames.py",
        code_must=r"def select_frame_times",
        note="measured 2026-12-14: the equidistant set missed the climax that eight scene-aware stills caught",
    ),
    Claim(
        id="rag-citations-carry-document-links",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"RAG answers cite their sources",
        code="app/utils.py",
        code_must=r"def format_rag_context",
        note="numbered chunks and their safe preview links are built by the context formatter",
    ),
    Claim(
        id="background-web-push-uses-vapid-and-rfc8291",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"Optional background Web Push",
        code="app/web_push.py",
        code_must=r"def send_push\(",
        note="the documented optional delivery is the encrypted VAPID sender, not a placeholder",
    ),
    Claim(
        id="message-branching-follows-active-leaf",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"Message editing, regeneration and branches",
        code="app/db.py",
        code_must=r"def resolve_branch_leaf",
        note="a variant switch activates the newest descendant leaf of the chosen message",
    ),
    Claim(
        id="targeted-document-edits-use-locators",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"targeted `edits`",
        code="app/documents_write.py",
        code_must=r"def apply_targeted_edits",
        note="a locator edit refuses ambiguous/missing targets before anything is written",
    ),
    Claim(
        id="stage-and-gpu-lock-metrics-are-histograms",
        doc="docs/MONITORING.md",
        doc_pattern=r"flai_stage_duration_seconds",
        code="app/metrics_store.py",
        code_must=r"def observe_stage",
        note="the dashboard/alerts read real per-stage and GPU-lock wait histograms from /metrics",
    ),
    Claim(
        id="a-lone-video-file-is-a-clip",
        doc=".opencode/skills/mega-test/SKILL.md",
        doc_pattern=r"video-first file",
        code="app/routes/messages.py",
        code_must=r"VIDEO_FIRST_EXTENSIONS",
        note="measured 2026-12-14: a 19 MB .mp4 labelled audio/mp4 was demoted to a voice note",
    ),
    Claim(
        id="a-shared-page-runs-sandboxed",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"served `sandbox`",
        code="app/routes/documents.py",
        code_must=r"SANDBOXED_PAGE_CSP",
        note="only the caller's own generated page runs; an upload or a shared page has no scripts and no network",
    ),
    Claim(
        id="upload-indexes-on-arrival",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"indexed on arrival",
        code="app/routes/documents.py",
        code_must=r'"index_document"',
        note="an upload queues indexing; this is the difference the write path is measured against",
    ),
    Claim(
        id="restart-cancels-a-running-run",
        doc="docs/SCHEDULER.md",
        doc_pattern=r"A restart cannot wedge an item",
        code="app/scheduler_runs.py",
        code_must=r"def recover_after_restart",
        note="the documented restart recovery is the call the module exports",
    ),
    Claim(
        id="start-task-only-in-a-run",
        doc="AGENTS.md",
        doc_pattern=r"scheduler_run",
        code="app/tools.py",
        code_must=r"SCHEDULER_RUN_EXCLUDED_TOOLS",
        note="chat is never offered start_task; the run catalogue adds it",
    ),
    Claim(
        id="music-sidecar-answers-unload",
        doc="docs/MUSIC.md",
        doc_pattern=r"POST /v1/unload",
        code="services/music/flai_contract.py",
        code_must=r'"/v1/unload"',
        note="the documented lifecycle contract is the route the image serves",
    ),
    Claim(
        id="down-stops-every-profile",
        doc="README.md",
        doc_pattern=r"./deploy.sh --down",
        code="deploy.sh",
        code_must=r'--profile "\*" down --remove-orphans',
        note="a down without every profile leaves the optional services running (measured 2026-12-01)",
    ),
    Claim(
        id="video-takes-an-attached-soundtrack",
        doc="docs/VIDEO.md",
        doc_pattern=r"An attached audio file",
        code="app/queue.py",
        code_must=r"def _process_media_mux_task",
        note="the documented mux route is the task the queue dispatches",
    ),
    Claim(
        id="clip-is-classified-by-streams",
        doc="docs/VIDEO.md",
        doc_pattern=r"decided by its \*\*streams\*\*",
        code="app/media_probe.py",
        code_must=r"def has_video_stream",
        note="a browser may call an .mp4 audio/mp4; ffprobe decides what the part is (measured 2026-12-02)",
    ),
    Claim(
        id="router-reads-the-text-before-whisper-reads-the-file",
        doc="docs/VIDEO.md",
        doc_pattern=r"\*\*before\*\* Whisper reads",
        code="app/queue.py",
        code_must=r"def _text_asks_for_media",
        note="a video or song request makes the file a soundtrack and no transcript appears",
    ),
    Claim(
        id="a-supplied-clip-is-muxed-not-regenerated",
        doc="docs/VIDEO.md",
        doc_pattern=r"a supplied clip is never re-generated",
        code="app/queue.py",
        code_must=r"_requeue_media_mux_task",
        note="the router's video intent keeps the attached clip instead of rendering a new one",
    ),
    Claim(
        id="container-formats-are-rendered",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"\| Containers \|",
        code="app/documents_write.py",
        code_must=r"BINARY_FORMATS = \{",
        note="the documented .docx/.xlsx/.pdf set is the binary branch of the write path",
    ),
    Claim(
        id="run-round-ceiling-comes-from-config",
        doc="AGENTS.md",
        doc_pattern=r"SCHEDULER_RUN_ROUNDS",
        code="app/scheduler_runner.py",
        code_must=r"SCHEDULER_RUN_ROUNDS",
        note="the documented ceiling is the value the runner reads",
    ),
    Claim(
        id="video-releases-the-context-before-the-preload",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"release runs \*\*before\*\* the synchronous preload",
        code="app/queue.py",
        code_must=r"released = self\._unload_video_pipeline\(\)",
        note="a video task frees the LTX CUDA context before it preloads the chat model",
    ),
    Claim(
        id="ltx-preflight-reads-the-process-reservation",
        doc="docs/VRAM_MANAGEMENT.md",
        doc_pattern=r"process_reserved_mb",
        code="app/resource_manager.py",
        code_must=r"process_reserved_mb",
        note="the unload pre-flight must not trust pipeline_loaded alone: the worker keeps its CUDA context",
    ),
    Claim(
        id="watchdog-checks-embeddings-through-embeddings",
        doc="docs/VRAM_MANAGEMENT.md",
        doc_pattern=r"`/v1/embeddings`",
        code="app/tasks/health_monitor.py",
        code_must=r"/v1/embeddings",
        note="a chat completion against the embeddings server answers 500 and marks a healthy model unhealthy",
    ),
    Claim(
        id="voice-isolation-defaults-to-mp3",
        doc="README.md",
        doc_pattern=r"mp3 by default",
        code="app/config.py",
        code_must=r'VOICE_ISOLATION_FORMAT", "mp3"',
        note="README said WAV while the setting defaults to mp3; the sentence must follow the default",
    ),
    Claim(
        id="music-on-cpu-is-a-deploy-flag",
        doc="docs/MUSIC.md",
        doc_pattern=r"only when\s+the deploy script is asked for it",
        code="deploy.sh",
        code_must=r"--with-music",
        note="the CPU music path is selected by --with-music, not by a removed MUSIC_ALLOW_CPU variable",
    ),
    Claim(
        id="a-pasted-drawing-is-not-stored",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"Nothing is\s+stored",
        code="app/queue.py",
        code_must=r"SvgBlockFilter",
        code_must_not=r"_document_from_svg_answer",
        note="the block is rendered inline; the library gets a file only from write_document",
    ),
    Claim(
        id="music-reloads-an-unloaded-sidecar",
        doc="docs/MUSIC.md",
        doc_pattern=r"asks the sidecar",
        code="modules/music.py",
        code_must=r"_weights_are_online",
        note="the card manager unloads over HTTP and never resets the local flag (measured 2026-12-03)",
    ),
    Claim(
        id="preload-cannot-evict-a-render",
        doc="docs/MUSIC.md",
        doc_pattern=r"holds `_gpu_lock` for the whole warm-up",
        code="app/queue.py",
        code_must=r"self\._gpu_lock\.acquire\(blocking=False\)",
        note="an unguarded preload released the music weights mid-song (measured 2026-12-03)",
    ),
    Claim(
        id="read-document-reads-an-upload",
        doc="docs/DOCUMENTS.md",
        doc_pattern=r"of an upload from its indexed chunks",
        code="app/documents_write.py",
        code_must=r"def _uploaded_text",
        note="reading is not editing: an upload's text is readable while every write path refuses it",
    ),
    Claim(
        id="backfill-restores-missing-files",
        doc="docs/DEVELOPMENT.md",
        doc_pattern=r"written back to its recorded path",
        code="app/cli.py",
        code_must=r"os\.path\.isfile\(dest\)",
        note="column base64 is the last copy when the file is missing; clearing it blindly destroys the attachment",
    ),
    Claim(
        id="app-logger-emits-once",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"single root console handler",
        code="app/__init__.py",
        code_must=r"app\.logger\.handlers\.clear\(\)",
        note="Flask's default handler plus the root handler wrote every application record twice",
    ),
    Claim(
        id="static-assets-are-gzipped",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"gzips static assets and HTML pages",
        code="app/__init__.py",
        code_must=r"gzip\.compress",
        note="the static tree is ~1 MB uncompressed and direct Docker installs have no nginx gzip",
    ),
    Claim(
        id="hidden-tabs-skip-reconcile-poll",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"hidden tabs skip the SSE reconcile poll",
        code="app/static/js/events.js",
        code_must=r"if \(document\.hidden\) return;",
        note="an open background tab must not poll queue status every interval",
    ),
    Claim(
        id="idle-sidecars-wake-on-use",
        doc="docs/ARCHITECTURE.md",
        doc_pattern=r"stops `flai-svg-trace`",
        code="app/sidecar_idle.py",
        code_must=r"def ensure_sidecar_running",
        note="an idle-stopped sidecar must be started again by its first real request",
    ),
    Claim(
        id="deploy-pulls-prebuilt-by-default",
        doc="README.md",
        doc_pattern=r"pulls prebuilt Docker images",
        code="deploy.sh",
        code_must=r"pull_prebuilt_images\(\) \{",
        note="deploy must pull the published images first and fall back to a local build",
    ),
)

@dataclass(frozen=True)
class DocClaim:
    """A shipped feature may not contradict another document.

    These are not doc-vs-code claims: the feature is in the code and in the
    README, and the failure is another page that still describes it as planned,
    or the same figure written two ways. v13.6 shipped music while ROADMAP.md
    still planned it, and MUSIC.md called the same image "~9 GB" and "20.8 GB".
    """

    id: str
    anchor_doc: str
    anchor_pattern: str
    forbidden_doc: str
    forbidden_pattern: str


DOC_CLAIMS: tuple[DocClaim, ...] = (
    DocClaim(
        "music-image-size",
        "docs/MUSIC.md",
        r"20\.8 GB on disk",
        "docs/MUSIC.md",
        r"~9 GB",
    ),
    DocClaim(
        "music-image-size-ru",
        "docs/MUSIC-ru.md",
        r"20,8 ГБ на диске",
        "docs/MUSIC-ru.md",
        r"~9 ГБ",
    ),
)


def _check_doc_claims(root: Path) -> list[tuple[str, str, str]]:
    findings: list[tuple[str, str, str]] = []
    for claim in DOC_CLAIMS:
        anchor = _read(root, claim.anchor_doc)
        forbidden = _read(root, claim.forbidden_doc)
        if not re.search(claim.anchor_pattern, anchor):
            findings.append(
                (claim.id, "anchor_lost", f"{claim.anchor_doc} no longer contains {claim.anchor_pattern!r}")
            )
            continue
        if re.search(claim.forbidden_pattern, forbidden):
            findings.append(
                (
                    claim.id,
                    "contradicted",
                    f"{claim.forbidden_doc} still contains {claim.forbidden_pattern!r}, which the shipped feature denies",
                )
            )
    return findings




def _read(root: Path, name: str) -> str:
    path = root / name
    return path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""


def _behaviour_sentences(root: Path) -> list[tuple[str, int, str]]:
    """Sentences a reviewer should read against the call, not a verdict."""
    found: list[tuple[str, int, str]] = []
    documents = [root / "AGENTS.md", root / "README.md"]
    documents += sorted((root / "docs").glob("*.md"))
    for document in documents:
        if not document.exists() or document.stem.endswith("-ru"):
            continue
        for number, line in enumerate(document.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            text = line.strip()
            if len(text) < 40 or text.startswith(("|", "#", "```")):
                continue
            if CLAIM_WORDS.search(text):
                found.append((str(document.relative_to(root)), number, text[:180]))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--list", action="store_true", help="print every behaviour-shaped sentence for a human to check"
    )
    parser.add_argument("--max-list", type=int, default=40, help="how many sentences --list prints (default 40)")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[4]
    if not (root / "AGENTS.md").exists():
        print(f"not a repository root: {root}", file=sys.stderr)
        return 2

    findings: list[tuple[str, str, str]] = []  # (id, kind, detail)
    for claim in CLAIMS:
        doc_text = _read(root, claim.doc)
        code_text = _read(root, claim.code)
        if not re.search(claim.doc_pattern, doc_text):
            findings.append((claim.id, "anchor_lost", f"{claim.doc} no longer contains {claim.doc_pattern!r}"))
            continue
        if not re.search(claim.code_must, code_text):
            findings.append((claim.id, "missing_call", f"{claim.code} does not contain {claim.code_must!r}"))
        if claim.code_must_not and re.search(claim.code_must_not, code_text):
            findings.append(
                (claim.id, "contradicted", f"{claim.code} contains {claim.code_must_not!r}, which the document denies")
            )

    findings.extend(_check_doc_claims(root))

    listed = _behaviour_sentences(root) if args.list else []

    if args.json:
        print(
            json.dumps(
                {
                    "findings": [{"id": i, "kind": k, "detail": d} for i, k, d in findings],
                    "listed": [{"file": f, "line": n, "text": t} for f, n, t in listed],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        for claim_id, kind, detail in findings:
            print(f"{kind.upper():13} {claim_id}: {detail}")
        if args.list:
            print(f"\n{len(listed)} behaviour-shaped sentence(s) to read against the code:")
            for file_name, number, text in listed[: args.max_list]:
                print(f"  {file_name}:{number}  {text}")
        print(f"\n{len(findings)} claim(s) out of step, {len(CLAIMS) + len(DOC_CLAIMS)} registered")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
