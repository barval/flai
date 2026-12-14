"""Clip understanding: the WeMM sidecar against frames + a Whisper transcript.

Both arms answer the same question about the same file, so the comparison says
which one FLAI should keep spending VRAM on:

* **wemm** — the optional WeMM-Video 2B sidecar reads frames and the soundtrack
  together and answers in one pass (its own 5 GB of weights, ~7 GB of the card);
* **hybrid** — ffmpeg takes N still frames and the soundtrack, Whisper turns the
  soundtrack into text, and the resident chat model answers from both. The chat
  model is already loaded, so this arm costs no extra weights.

Everything is HTTP: the script does not import the Flask app, so it runs from a
container on the compose network:

    docker run --rm --gpus all --network flai_network \\
      -v "$PWD/bench:/app/bench:ro" -v "$PWD/bench/out:/out" flai-web \\
      python -m bench.video_understanding run --clips /out/clips.json --out /out

    # build one synthetic clip (Piper speech over one or two stills) and a manifest
    docker run --rm --network flai_network -v "$PWD/bench:/app/bench:ro" \\
      -v "$PWD/bench/out:/out" -v "$PWD:/repo:ro" flai-web \\
      python -m bench.video_understanding sample --out /out/sample.mp4 \\
      --image /repo/app/static/logo-header.png --script "..."

Read `bench/README.md` for what the numbers mean and when the answer decides.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

import requests

DEFAULT_LLAMA = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
DEFAULT_WHISPER = os.getenv("WHISPER_API_URL", "http://flai-whisper:9000/asr")
DEFAULT_WEMM = os.getenv("WEMM_VIDEO_URL", "http://flai-wemm:8020")
DEFAULT_PIPER = os.getenv("PIPER_URL", "http://flai-piper:8888/tts")


# --------------------------------------------------------------------------- media


def _run(cmd: list[str]) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {result.stderr.strip()[:300]}")
    return result.stdout


def clip_duration(path: Path) -> float:
    out = _run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]
    ).strip()
    return float(out)


def extract_frames(clip: Path, count: int, target: Path) -> list[Path]:
    """``count`` stills spread evenly across the clip, in order."""
    duration = clip_duration(clip)
    frames: list[Path] = []
    for index in range(count):
        moment = duration * (index + 0.5) / count
        frame = target / f"frame-{index:02d}.jpg"
        _run(["ffmpeg", "-y", "-ss", f"{moment:.3f}", "-i", str(clip), "-frames:v", "1", "-q:v", "2", str(frame)])
        frames.append(frame)
    return frames


def has_audio_stream(clip: Path) -> bool:
    out = _run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(clip)]
    )
    return bool(out.strip())


def extract_audio(clip: Path, target: Path) -> Path:
    audio = target / "soundtrack.mp3"
    _run(["ffmpeg", "-y", "-i", str(clip), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(audio)])
    return audio


# --------------------------------------------------------------------------- arms


def _vram_peak(stop: threading.Event, out: dict[str, float]) -> None:
    peak = 0.0
    while not stop.is_set():
        try:
            value = _run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
            ).splitlines()[0]
            peak = max(peak, float(value))
        except Exception:  # noqa: BLE001 - no card or no nvidia-smi is not a failure here
            return
        stop.wait(0.2)
    out["peak_vram_mb"] = peak


def measure(run):
    """Run ``run`` while sampling card usage; return ``(result, peak MB)``."""
    stop = threading.Event()
    out: dict[str, float] = {}
    sampler = threading.Thread(target=_vram_peak, args=(stop, out), daemon=True)
    sampler.start()
    started = time.time()
    try:
        result = run()
    finally:
        seconds = time.time() - started
        stop.set()
        sampler.join(timeout=2)
    result["seconds"] = round(seconds, 1)
    # No card in the container (no --gpus) means the figure is unknown, not zero.
    result["peak_vram_mb"] = round(out["peak_vram_mb"]) if out.get("peak_vram_mb") else None
    return result


def arm_wemm(clip: Path, question: str, base: str, lang: str) -> dict[str, Any]:
    with clip.open("rb") as handle:
        response = requests.post(
            f"{base.rstrip('/')}/v1/understand",
            files={"file": (clip.name, handle, "video/mp4")},
            data={"prompt": question, "fps": "1", "max_frames": "32", "context": "32768", "max_tokens": "512"},
            timeout=900,
        )
    if response.status_code != 200:
        raise RuntimeError(f"wemm HTTP {response.status_code}: {response.text[:200]}")
    payload = response.json()
    return {"text": str(payload.get("text") or "").strip(), "transcript": ""}


def whisper(clip: Path, url: str, lang: str, workdir: Path) -> str:
    audio = extract_audio(clip, workdir)
    with audio.open("rb") as handle:
        response = requests.post(
            url,
            files={"audio_file": (audio.name, handle, "audio/mp3")},
            params={"output": "json", "language": lang},
            timeout=300,
        )
    if response.status_code != 200:
        raise RuntimeError(f"whisper HTTP {response.status_code}: {response.text[:200]}")
    return str(response.json().get("text") or "").strip()


def chat_model_name(base: str, explicit: str | None) -> str:
    """The model that answers with images: ``universal`` first, never ``embedding``.

    llama-swap advertises every configured entry, and the first one on a
    single-model host is ``embedding``, which refuses image input with «you may
    need to provide the mmproj» (measured 2026-12-10).
    """
    if explicit:
        return explicit
    listing = requests.get(f"{base.rstrip('/')}/v1/models", timeout=30).json()
    names = [str(entry.get("id") or "") for entry in listing.get("data") or []]
    for preferred in ("universal", "multimodal", "reasoning"):
        if preferred in names:
            return preferred
    vision = [name for name in names if "embed" not in name.lower()]
    if not vision:
        raise RuntimeError(f"no chat model advertised by llama-swap: {names}")
    return vision[0]


def arm_hybrid(
    clip: Path,
    question: str,
    *,
    llama: str,
    whisper_url: str,
    model: str,
    lang: str,
    frames: int,
    workdir: Path,
) -> dict[str, Any]:
    images = extract_frames(clip, frames, workdir)
    # A clip without a soundtrack is a valid case: the arm then answers from the
    # pictures alone, exactly as a silent recording should be handled.
    transcript = whisper(clip, whisper_url, lang, workdir) if has_audio_stream(clip) else ""
    parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"{question}\n\n"
                f"Transcript of the clip's soundtrack (Whisper): {transcript or '(no speech)'}\n\n"
                f"{len(images)} still frames follow in chronological order."
            ),
        }
    ]
    for image in images:
        encoded = base64.b64encode(image.read_bytes()).decode()
        parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}})
    response = requests.post(
        f"{llama.rstrip('/')}/v1/chat/completions",
        json={
            "model": model,
            "messages": [{"role": "user", "content": parts}],
            "stream": False,
            "temperature": 0.2,
            "max_tokens": 512,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        timeout=600,
    )
    if response.status_code != 200:
        raise RuntimeError(f"chat HTTP {response.status_code}: {response.text[:200]}")
    message = response.json()["choices"][0]["message"]
    return {"text": str(message.get("content") or "").strip(), "transcript": transcript}


# --------------------------------------------------------------------------- scoring


def _words(text: str) -> list[str]:
    cleaned = "".join(char.casefold() if char.isalnum() else " " for char in text)
    return cleaned.split()


def word_error_rate(reference: str, hypothesis: str) -> float | None:
    """Token edit distance over the reference length; None when there is no reference."""
    ref, hyp = _words(reference), _words(hypothesis)
    if not ref:
        return None
    previous = list(range(len(hyp) + 1))
    for i, ref_word in enumerate(ref, start=1):
        current = [i]
        for j, hyp_word in enumerate(hyp, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ref_word != hyp_word),
                )
            )
        previous = current
    return round(previous[-1] / len(ref), 3)


def score(answer: str, item: dict[str, Any]) -> dict[str, Any]:
    folded = answer.casefold()
    expect = [str(term) for term in item.get("expect") or []]
    forbid = [str(term) for term in item.get("forbid") or []]
    hits = [term for term in expect if term.casefold() in folded]
    wrong = [term for term in forbid if term.casefold() in folded]
    return {
        "expect_hit": round(len(hits) / len(expect), 2) if expect else None,
        "expect_missing": [term for term in expect if term not in hits],
        "forbidden_hits": wrong,
    }


# --------------------------------------------------------------------------- runner


def load_manifest(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    clips = data.get("clips") if isinstance(data, dict) else data
    if not isinstance(clips, list) or not clips:
        raise SystemExit(f"{path}: expected a non-empty 'clips' list")
    return clips


def run(args: argparse.Namespace) -> int:
    manifest = load_manifest(Path(args.clips))
    outdir = Path(args.out or "bench-out")
    outdir.mkdir(parents=True, exist_ok=True)
    arms = ["wemm", "hybrid"] if args.arms == "both" else [args.arms]
    model = chat_model_name(args.llama, args.chat_model) if "hybrid" in arms else ""
    report: list[dict[str, Any]] = []

    for clip in manifest:
        clip_path = Path(clip["path"])
        if not clip_path.is_file():
            print(f"skip {clip.get('name') or clip_path}: no such file", file=sys.stderr)
            continue
        questions = clip.get("questions") or []
        for question in questions:
            row: dict[str, Any] = {"clip": clip.get("name") or clip_path.name, "question": question["q"]}
            for arm in arms:
                workdir = Path(tempfile.mkdtemp(prefix=f"vubench-{arm}-", dir=outdir))
                if arm == "wemm":
                    action = partial(arm_wemm, clip_path, question["q"], args.wemm, args.lang)
                else:
                    action = partial(
                        arm_hybrid,
                        clip_path,
                        question["q"],
                        llama=args.llama,
                        whisper_url=args.whisper,
                        model=model,
                        lang=args.lang,
                        frames=args.frames,
                        workdir=workdir,
                    )
                try:
                    result = measure(action)
                    result.update(score(result["text"], question))
                    # WeMM returns no transcript of its own, so a WER there would
                    # compare the script with an empty string and always read 1.0.
                    if arm == "hybrid" and clip.get("script"):
                        result["wer"] = word_error_rate(str(clip["script"]), result.get("transcript") or "")
                except Exception as exc:  # noqa: BLE001 - one dead arm must not stop the run
                    result = {"error": str(exc)[:300]}
                row[arm] = result
                if "error" in result:
                    print(f"  {arm}: {result['error']}", file=sys.stderr)
            report.append(row)
            _print_row(row)

    target = outdir / "report.json"
    target.write_text(json.dumps({"model": model, "frames": args.frames, "rows": report}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nreport: {target}")
    _print_verdict(report)
    return 0


def _print_row(row: dict[str, Any]) -> None:
    print(f"\n{row['clip']} — {row['question']}")
    for arm in ("wemm", "hybrid"):
        result = row.get(arm)
        if not result:
            continue
        if "error" in result:
            print(f"  {arm:6} error: {result['error']}")
            continue
        peak = "n/a" if result.get("peak_vram_mb") is None else f"{result['peak_vram_mb']} MB"
        pieces = [f"{result['seconds']:>5.1f}s", f"peak {peak}"]
        if result.get("expect_hit") is not None:
            pieces.append(f"expect {result['expect_hit']:.0%}")
        if result.get("wer") is not None:
            pieces.append(f"wer {result['wer']}")
        if result.get("forbidden_hits"):
            pieces.append(f"WRONG {result['forbidden_hits']}")
        print(f"  {arm:6} {'  '.join(pieces)}")
        print(f"         {result['text'][:300]}")


def _mean(rows: list[dict[str, Any]], arm: str, key: str) -> float | None:
    values = [row[arm][key] for row in rows if arm in row and key in row[arm] and row[arm][key] is not None]
    return round(statistics.mean(values), 2) if values else None


def _print_verdict(rows: list[dict[str, Any]]) -> None:
    print("\nverdict")
    for arm in ("wemm", "hybrid"):
        hit = _mean(rows, arm, "expect_hit")
        peak = _mean(rows, arm, "peak_vram_mb")
        seconds = _mean(rows, arm, "seconds")
        wrong = sum(len(row[arm].get("forbidden_hits") or []) for row in rows if arm in row)
        print(f"  {arm:6} expect {hit}  peak {peak} MB  time {seconds} s  forbidden {wrong}")
    print(
        "\nThe hybrid is the better default when its expect-hit is not lower than WeMM's and it\n"
        "uses less of the card. WeMM keeps the job when the question needs what was said *and*\n"
        "what was shown at the same moment, or when the clip has no usable soundtrack."
    )


# --------------------------------------------------------------------------- sample


def make_sample(args: argparse.Namespace) -> int:
    out = Path(args.out or "bench-out/sample.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    if not args.script:
        raise SystemExit("--script is required: it is the ground truth for the transcript")
    response = requests.post(args.piper, json={"text": args.script, "language": args.lang}, timeout=120)
    if response.status_code != 200 or "audio" not in response.headers.get("content-type", ""):
        raise SystemExit(f"piper refused the text: HTTP {response.status_code}")
    speech = out.with_suffix(".mp3")
    speech.write_bytes(response.content)

    images = [Path(item) for item in args.image]
    inputs: list[str] = []
    for image in images:
        inputs += ["-loop", "1", "-t", str(args.seconds), "-i", str(image)]
    inputs += ["-i", str(speech)]
    per_image = args.seconds / max(1, len(images))
    streams = "".join(f"[{i}:v]scale=640:360,setsar=1,trim=duration={per_image:.2f}[v{i}];" for i in range(len(images)))
    joined = "".join(f"[v{i}]" for i in range(len(images)))
    audio_index = len(images)
    graph = (
        f"{streams}{joined}concat=n={len(images)}:v=1:a=0[v];"
        f"[{audio_index}:a]apad[a]"
    )
    _run(
        ["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
         "-t", str(args.seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)]
    )
    print(f"clip: {out} ({clip_duration(out):.1f}s)")

    keywords = [word.strip(".,!?«»\"'") for word in args.script.split() if len(word.strip(".,!?«»\"'")) >= 6]
    manifest = {
        "clips": [
            {
                "name": out.stem,
                "path": str(out),
                "script": args.script,
                "questions": [
                    {
                        "q": "What does the person say, and what is shown?",
                        "expect": keywords[:6],
                        "forbid": [],
                    }
                ],
            }
        ]
    }
    manifest_path = out.with_suffix(".json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"manifest: {manifest_path}")
    print("Review the expected keywords before trusting a score: they come from the script verbatim.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bench.video_understanding")
    sub = parser.add_subparsers(dest="command", required=True)

    runner = sub.add_parser("run", help="answer each question with both arms and score them")
    runner.add_argument("--clips", required=True, help="manifest with clips, questions, expect and forbid terms")
    runner.add_argument("--out", help="directory for report.json and the per-run scratch files")
    runner.add_argument("--arms", choices=("both", "wemm", "hybrid"), default="both")
    runner.add_argument("--llama", default=DEFAULT_LLAMA)
    runner.add_argument("--whisper", default=DEFAULT_WHISPER)
    runner.add_argument("--wemm", default=DEFAULT_WEMM)
    runner.add_argument("--chat-model", default=None, help="default: the first id from /v1/models")
    runner.add_argument("--frames", type=int, default=4)
    runner.add_argument("--lang", default="ru")

    sample = sub.add_parser("sample", help="build one synthetic clip and its manifest")
    sample.add_argument("--out", default="bench-out/sample.mp4")
    sample.add_argument("--image", action="append", default=[], required=True)
    sample.add_argument("--script", required=True)
    sample.add_argument("--seconds", type=float, default=12.0)
    sample.add_argument("--piper", default=DEFAULT_PIPER)
    sample.add_argument("--lang", default="ru")

    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else make_sample(args)


if __name__ == "__main__":
    raise SystemExit(main())
