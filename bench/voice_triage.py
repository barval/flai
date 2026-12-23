"""Compare separate vs combined voice-triage calls on the live resident model.

Run inside the web container (it can reach llama-swap and Piper):

    docker exec -i flai-web python3 -m bench.voice_triage --runs 1

The dataset lives in tests/data/voice_triage_eval.jsonl. The script measures
classification accuracy, reminder-slot extraction, JSON validity and the
latency from the end of speech to the first spoken sound for layer-1 dialog.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.voice_dialog import voice_gender_instruction  # noqa: E402
from app.voice_triage import (  # noqa: E402
    TriageParseError,
    parse_triage_json,
    render_triage_system_prompt,
)

DEFAULT_DATASET = ROOT / "tests/data/voice_triage_eval.jsonl"
DEFAULT_BASE_URL = "http://flai-llamaswap:8080"
DEFAULT_PIPER_URL = "http://flai-piper:8888/tts"
NOW_STR = "2026-12-22 10:00"


def _dataset(path: Path, limit: int) -> list[dict]:
    cases = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                cases.append(json.loads(line))
    return cases[:limit] if limit else cases


def _resolve_model(base_url: str, model: str | None) -> str:
    if model:
        return model
    try:
        resp = requests.get(f"{base_url}/v1/models", timeout=10)
        resp.raise_for_status()
        data = resp.json().get("data") or []
        if data and data[0].get("id"):
            return str(data[0]["id"])
    except Exception:
        pass
    return "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002"


def _first_sentence(text: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```|~~~[\s\S]*?~~~", " ", str(text or "")).strip()
    if not cleaned:
        return ""
    match = re.search(r"[.!?…]", cleaned)
    if match and len(cleaned[: match.end()].strip()) > 2:
        return cleaned[: match.end()].strip()
    return cleaned


def _tts_latency(piper_url: str, text: str, lang: str, skip_tts: bool) -> float:
    if skip_tts or not text:
        return 0.0
    started = time.perf_counter()
    response = requests.post(
        piper_url,
        json={"text": text, "language": lang, "gender": "male"},
        timeout=60,
    )
    _ = response.content
    return time.perf_counter() - started


def _render_answer_system_prompt(lang: str) -> str:
    path = ROOT / "prompts" / lang / "voice_chat.template"
    template = path.read_text(encoding="utf-8")
    return template.format(
        response_language="русский" if lang == "ru" else "English",
        current_time_str=NOW_STR,
        voice_gender_instruction=voice_gender_instruction(lang, "male"),
    )


def _call_json(base_url: str, model: str, messages: list[dict], max_tokens: int) -> tuple[str, float]:
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    started = time.perf_counter()
    response = requests.post(f"{base_url}/v1/chat/completions", json=payload, timeout=180)
    latency = time.perf_counter() - started
    response.raise_for_status()
    data = response.json()
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return content, latency


def _call_compact_stream(base_url: str, model: str, lang: str, transcript: str, max_tokens: int) -> tuple[float, float, str]:
    """Return (first_token_s, first_sentence_s, first_sentence_text)."""
    system_prompt = _render_answer_system_prompt(lang)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": transcript},
        ],
        "stream": True,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    started = time.perf_counter()
    first_token = None
    first_sentence = None
    sentence_text = ""
    with requests.post(f"{base_url}/v1/chat/completions", json=payload, stream=True, timeout=180) as response:
        response.raise_for_status()
        for line in response.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data: "):
                continue
            if line.strip() == "data: [DONE]":
                break
            try:
                obj = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            delta = ((obj.get("choices") or [{}])[0].get("delta") or {})
            chunk = delta.get("content")
            if not chunk:
                continue
            if first_token is None:
                first_token = time.perf_counter() - started
            sentence_text += chunk
            match = re.search(r"[.!?…]", sentence_text)
            if match and len(sentence_text[: match.end()].strip()) > 2:
                first_sentence = time.perf_counter() - started
                sentence_text = sentence_text[: match.end()].strip()
                break
    return first_token or 0.0, first_sentence or (time.perf_counter() - started), sentence_text


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "median": 0.0, "mean": 0.0, "max": 0.0}
    return {
        "n": len(values),
        "median": round(statistics.median(values), 3),
        "mean": round(statistics.fmean(values), 3),
        "max": round(max(values), 3),
    }


def run_mode(
    mode: str,
    cases: list[dict],
    runs: int,
    base_url: str,
    model: str,
    piper_url: str,
    skip_tts: bool,
) -> dict:
    combined = mode == "combined"
    answers: list[dict] = []
    triage_latencies: list[float] = []
    tts_latencies: list[float] = []
    first_sound_dialog: list[float] = []
    first_token_dialog: list[float] = []
    parse_errors = 0
    dialog_reply_missing = 0

    for run_index in range(runs):
        for case in cases:
            lang = case["lang"]
            transcript = case["message"]
            system_prompt = render_triage_system_prompt(
                lang,
                combined=combined,
                current_time_str=NOW_STR,
                style_instruction="Neutral, clear, concise spoken style.",
                voice_gender_instruction=voice_gender_instruction(lang, "male"),
            )
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": transcript},
            ]
            max_tokens = 220 if combined else 120
            try:
                raw, latency = _call_json(base_url, model, messages, max_tokens)
            except Exception as exc:  # noqa: BLE001
                parse_errors += 1
                answers.append({
                    "run": run_index + 1,
                    "message": transcript,
                    "lang": lang,
                    "expected": case["expected_action"],
                    "action": None,
                    "error": f"http: {exc}",
                })
                continue
            triage_latencies.append(latency)
            entry = {
                "run": run_index + 1,
                "message": transcript,
                "lang": lang,
                "expected": case["expected_action"],
                "triage_s": round(latency, 3),
            }
            try:
                decision = parse_triage_json(raw, combined=combined)
            except TriageParseError as exc:
                parse_errors += 1
                entry.update({"action": None, "error": str(exc), "raw": raw[:200]})
                answers.append(entry)
                continue

            entry["action"] = decision.action
            entry["layer"] = decision.layer
            entry["when"] = decision.when
            entry["text"] = decision.text
            if decision.action == "reminder" and case.get("expect_when"):
                entry["when_ok"] = bool(decision.when)
            if decision.action == "reminder" and case.get("expect_text"):
                entry["text_ok"] = bool(decision.text)

            if decision.action == "dialog":
                if combined:
                    reply = decision.reply.strip()
                    if not reply:
                        dialog_reply_missing += 1
                        entry["error"] = "empty reply"
                    first_sentence = _first_sentence(reply)
                    tts_s = _tts_latency(piper_url, first_sentence, lang, skip_tts)
                    if tts_s:
                        tts_latencies.append(tts_s)
                    first_sound = latency + tts_s
                    first_sound_dialog.append(first_sound)
                    entry["reply"] = reply[:200]
                    entry["tts_s"] = round(tts_s, 3)
                    entry["first_sound_s"] = round(first_sound, 3)
                else:
                    first_token, sentence_s, first_sentence = _call_compact_stream(
                        base_url, model, lang, transcript, 180
                    )
                    tts_s = _tts_latency(piper_url, first_sentence, lang, skip_tts)
                    if tts_s:
                        tts_latencies.append(tts_s)
                    first_sound = latency + sentence_s + tts_s
                    first_sound_dialog.append(first_sound)
                    first_token_dialog.append(first_token)
                    entry["answer_first_token_s"] = round(first_token, 3)
                    entry["answer_sentence_s"] = round(sentence_s, 3)
                    entry["reply"] = first_sentence[:200]
                    entry["tts_s"] = round(tts_s, 3)
                    entry["first_sound_s"] = round(first_sound, 3)
            answers.append(entry)

    total = len(answers)
    correct = sum(1 for a in answers if a.get("action") == a["expected"])
    per_action: dict[str, dict[str, int]] = {}
    for a in answers:
        bucket = per_action.setdefault(a["expected"], {"total": 0, "correct": 0})
        bucket["total"] += 1
        if a.get("action") == a["expected"]:
            bucket["correct"] += 1
    reminder_entries = [a for a in answers if a.get("expected") == "reminder" and a.get("action") == "reminder"]
    reminder_slots_ok = sum(1 for a in reminder_entries if a.get("when_ok") and a.get("text_ok"))
    mistakes = [
        {"message": a["message"], "expected": a["expected"], "got": a.get("action"), "error": a.get("error")}
        for a in answers
        if a.get("action") != a["expected"]
    ]

    return {
        "mode": mode,
        "cases": len(cases),
        "runs": runs,
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 3) if total else 0.0,
        "parse_errors": parse_errors,
        "dialog_reply_missing": dialog_reply_missing,
        "by_action": per_action,
        "reminder_entries": len(reminder_entries),
        "reminder_slots_ok": reminder_slots_ok,
        "triage_latency": _stats(triage_latencies),
        "tts_latency": _stats(tts_latencies),
        "first_token_dialog": _stats(first_token_dialog),
        "first_sound_dialog": _stats(first_sound_dialog),
        "mistakes": mistakes,
        "answers": answers,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--piper-url", default=DEFAULT_PIPER_URL)
    parser.add_argument("--model", default=None)
    parser.add_argument("--modes", default="separate,combined")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--skip-tts", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    cases = _dataset(args.dataset, args.limit)
    model = _resolve_model(args.base_url, args.model)
    results = []
    for mode in [m.strip() for m in args.modes.split(",") if m.strip()]:
        result = run_mode(
            mode,
            cases,
            runs=args.runs,
            base_url=args.base_url,
            model=model,
            piper_url=args.piper_url,
            skip_tts=args.skip_tts,
        )
        results.append(result)
        summary = {k: v for k, v in result.items() if k not in ("answers", "mistakes")}
        print(f"\n=== MODE {mode} ===")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        for mistake in result["mistakes"][:15]:
            print("MISTAKE:", json.dumps(mistake, ensure_ascii=False))
    if args.output:
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
