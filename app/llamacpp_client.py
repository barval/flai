# app/llamacpp_client.py
"""
Client for llama-server/llama-swap OpenAI-compatible API.

Uses backend pattern to support:
- DirectLlamaBackend: direct connection to llama-server
- LlamaSwapBackend: connection via llama-swap proxy
"""

import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Generator
from typing import Any

import requests
from flask import current_app
from flask_babel import force_locale
from flask_babel import gettext as _

from app.circuit_breaker import CircuitBreaker
from app.model_config import get_model_config
from app.utils import estimate_tokens, record_token_calibration, record_usage_for_current


def _thinking_kwargs_needed(model_type: str) -> bool:
    """Whether this call must run with the model's thinking phase disabled.

    In single-model mode the same weights answer the router, describe images and
    hold the conversation, and those calls are small and latency-bound. Measured
    on Qwen3.6-35B: with thinking on, a trivial question spent 294 tokens before
    the first answer token, and the request kernel's JSON reply never appeared at
    all inside its token budget (37 of 37 cases fell back to "none"). The
    reasoning role keeps thinking — that is what it is for.

    ``chat_template_kwargs`` is understood by llama-server (build b12407) and
    ignored by templates that do not define the flag, so sending it is safe for
    models that do not think.
    """
    if model_type == "reasoning":
        return False
    try:
        from app.universal_mode import is_enabled

        return is_enabled()
    except Exception:  # noqa: BLE001 — a mode lookup must never break a request
        return False


def _prompt_text_chars(messages: list[dict]) -> int | None:
    """Count text characters that are proportional to tokenizer tokens.

    Image and audio parts contribute prompt tokens without adding characters,
    so a call carrying them cannot calibrate the chars-per-token ratio.
    """
    chars = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    return None
                text = part.get("text")
                if text is None:
                    if part.get("type") == "text":
                        continue
                    return None
                chars += len(str(text))
        elif content is not None:
            return None
    return chars


def _record_prompt_tokens(
    result: dict[str, Any], model_type: str, lang: str, messages: list[dict], tools: Any = None
) -> None:
    """Feed the real prompt token count (usage.prompt_tokens) into calibration.

    The server reports the exact tokenizer count for the prompt we sent;
    paired with its char length this calibrates estimate_tokens() per model.
    """
    try:
        if isinstance(result, dict) and "prompt_tokens" in result:
            usage: Any = result
        else:
            usage = result.get("usage") if isinstance(result, dict) else None
        if not usage:
            return
        actual = usage.get("prompt_tokens")
        if not actual or actual <= 0:
            return
        chars = _prompt_text_chars(messages)
        if chars is not None:
            if tools:
                chars += len(json.dumps(tools, ensure_ascii=False))
            if chars > 0:
                record_token_calibration(model_type, lang, chars, actual)
        # Feed the real usage totals (input + output) into the per-request
        # accumulator so the message header can show billed token counts.
        record_usage_for_current(actual, usage.get("completion_tokens"))
    except Exception:
        return


def _tr(key: str, lang: str = "ru", **kwargs: Any) -> str:
    """Translate a user-facing error string using the specified language."""
    try:
        with force_locale(lang):
            result = _(key)
        if kwargs:
            result = result.format(**kwargs) if kwargs else result
        return result  # type: ignore[no-any-return]
    except Exception:
        return key.format(**kwargs) if kwargs else key


# A runaway generation can spend the whole window on one malformed tool call (measured:
# 21 000 tokens and four minutes). An answer never needs more than this, and a stray loop
# now costs seconds instead of the context.
# 8 192 cut a detailed page inside the tool-call arguments (measured 2026-12-12: a 24 KB
# three.js scene fitted only on the fifth attempt, the first three came back as truncated
# JSON and were rejected). 16 384 fits such a page with room to spare; a loop is still
# bounded by the window and by the repetition guard.
MAX_STREAM_TOKENS = 16384


def _answer_token_budget(
    messages: list[dict], tools: list[dict] | None, context: int, lang: str = "ru"
) -> int:
    """How many tokens this round may generate.

    A fixed cap is wrong at both ends: 8 192 cut a 24 KB page inside its
    tool-call arguments, while a small window granted the whole cap and then
    failed at the server with no room for the prompt. The budget is the ceiling
    bounded by the room this very prompt leaves: measured prompt (messages plus
    the tool catalogue, which is a real part of the request) and a margin of 5 %
    of the window for the template overhead and tokenizer drift.
    """
    parts: list[str] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            )
    prompt = estimate_tokens("\n".join(parts), "multimodal", lang) if parts else 0
    if tools:
        prompt += estimate_tokens(json.dumps(tools, ensure_ascii=False), "multimodal", lang)
    margin = max(1024, int(context * 0.05))
    return max(512, min(MAX_STREAM_TOKENS, context - prompt - margin))


def _tool_call_was_unparsable(response: Any) -> bool:
    """Whether llama-server refused the message because its tool call was malformed."""
    try:
        body = (response.text or "")[:4000].lower()
    except Exception:  # noqa: BLE001 - a bodyless error is not this case
        return False
    return "tool call" in body and ("parse" in body or "json" in body)


def _payload_without_tools(payload: dict[str, Any]) -> dict[str, Any]:
    """The same request with the tool catalogue removed: the answer without tools."""
    return {key: value for key, value in payload.items() if key not in ("tools", "tool_choice")}


def _extract_error_message(response: Any) -> str:
    """Extract a human-readable error message from a llama.cpp HTTP response.

    Tries to parse JSON {"error": {"message": "..."}} and falls back to raw body.
    Used to surface the real reason (e.g., "Failed to load image or audio file")
    instead of a generic "HTTP error 400" to the user.
    """
    try:
        body = response.text[:500] if hasattr(response, "text") else str(response)[:500]
    except Exception:
        body = ""
    if not body:
        return ""
    try:
        data = response.json() if hasattr(response, "json") else None
    except Exception:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            if msg:
                return str(msg)
        elif isinstance(err, str) and err:
            return err
    return body


def _translate_llama_swap_error(msg: str, lang: str = "ru") -> str:
    """Translate known llama-swap error messages to user-friendly text.

    llama-swap returns raw English errors (e.g., "could not find suitable inference handler
    for X.gguf"). These are not in .po files, so we map them manually.
    """
    lower = msg.lower()
    if "could not find suitable inference handler for" in lower:
        # Extract model name: "... for <model_name>" or "... for <model_name>.gguf"
        parts = msg.rsplit(" for ", 1)
        model_id = parts[-1].strip().rstrip(".").strip() if len(parts) > 1 else ""
        # Strip .gguf for display
        model_display = model_id.removesuffix(".gguf")
        return _tr(
            "Model '{model}' is not available. Select a different model in admin panel.", lang, model=model_display
        )
    if "upstream command exited prematurely" in lower:
        return _tr("Model crashed during startup. Check model file compatibility and GPU memory.", lang)
    if "failed to parse tool call arguments" in lower or "parse tool call arguments" in lower:
        # A small model can drift into malformed tool-call syntax and repeat it until the
        # server refuses the message. The attempt is retried once without tools, so the
        # user reads this only when even a plain answer failed. Measured 2026-12-07: the
        # second attempt emitted raw newlines inside the JSON string ("control character
        # U+000A (LF) must be escaped"), so the cause is a malformed call, not size; the
        # size hint stays because an oversized document call is the other common cause.
        return _tr(
            "The model could not form a valid tool call (the arguments were not valid "
            "JSON). The file was not created. Try again; if the request was a large "
            "document, one call holds at most 256 KB of text (5 MB for docx/xlsx/pdf) — "
            "ask for a smaller file or split it.",
            lang,
        )
    if "no slot available" in lower:
        return _tr("Server is busy. All slots are occupied. Please try again shortly.", lang)
    if "failed to load image or audio file" in lower:
        return _tr("Failed to load image or audio file. Check the image and try again.", lang)
    if "can't load image" in lower or "cannot load image" in lower:
        return _tr("Failed to load image or audio file. Check the image and try again.", lang)
    if "no router for requested model" in lower:
        return _tr(
            "Requested model is not available on the model server. Check the selected model in the admin panel.",
            lang,
        )
    if "model unloaded" in lower:
        return _tr(
            "Model was unloaded to free GPU memory. Please repeat the request.",
            lang,
        )
    if "group is shutting down" in lower:
        return _tr(
            "Model server is reloading due to configuration changes. Please wait a few seconds and repeat the request.",
            lang,
        )
    return msg


# The server's own message can be the whole malformed tool-call buffer: measured on the
# live instance, 85 156 characters of repeated <tool_call> blocks reached the chat as a
# single answer. The user gets a short sentence; the log keeps the rest.
MAX_USER_ERROR_CHARS = 300


def _format_user_error(response: Any, lang: str = "ru") -> str:
    """Build a user-facing error string with the "⚠️ " prefix.

    Uses _extract_error_message to surface llama.cpp's real reason; falls back
    to a translated generic "HTTP error {status}" string if extraction fails.
    """
    msg = _extract_error_message(response)
    if msg:
        translated = _translate_llama_swap_error(msg, lang)
        if not translated.startswith("⚠️"):
            translated = f"⚠️ {translated}"
        if len(translated) > MAX_USER_ERROR_CHARS:
            translated = translated[: MAX_USER_ERROR_CHARS - 1].rstrip() + "…"
        return translated
    status = getattr(response, "status_code", 0) or 0
    return f"⚠️ {_tr('HTTP error {status}', lang, status=status)}"


# ── Thinking tag filters ──────────────────────────────────────────────
# Models like Qwen, DeepSeek, Gemma use: <think>...</think>
# gpt-oss-20b uses:  <|channel|>analysis<|message|>...<|end|>  (reasoning)
#                    <|channel|>commentary<|message|>...<|end|>  (actual answer)
# Only the `analysis` channel is thinking — `commentary` IS the answer.
# These filters strip reasoning blocks from both streaming and non-streaming output.

_THINK_OPEN_RE = re.compile(r"<think[\s>]|<\|channel\|>analysis<\|message\|>")
_THINK_CLOSE_RE = re.compile(r"</think>|<\|end\|>")


def _strip_thinking_tags(text: str) -> str:
    """Remove thinking/reasoning blocks from model output and unwrap answer channels.

    Handles:
    - <think>...</think> blocks (Qwen, DeepSeek, Gemma, QwQ)
    - <|channel|>analysis<|message|>...<|end|> — reasoning, stripped entirely
    - <|channel|>commentary<|message|>...ANSWER...<|end|> — unwrapped (answer kept)
    - Malformed <|channel|>... (no <|message|>) — stripped (broken reasoning leftovers)
    """
    if not text or ("<think" not in text and "<|channel|>" not in text):
        return text
    # Strip closed <think> blocks first
    text = re.sub(r"<think[\s>][\s\S]*?</think>", "", text)
    # Strip unclosed <think> blocks (model exhausted tokens on thinking, never produced answer)
    text = re.sub(r"<think[\s>][\s\S]*$", "", text)
    # Strip <|channel|>analysis<|message|>...<|end|> reasoning blocks
    text = re.sub(r"<\|channel\|>analysis<\|message\|>[\s\S]*?<\|end\|>", "", text)
    text = re.sub(r"<\|channel\|>analysis<\|message\|>[\s\S]*$", "", text)
    # Unwrap <|channel|>commentary<|message|>...<|end|> — keep inner content
    text = re.sub(r"<\|channel\|>commentary<\|message\|>([\s\S]*?)<\|end\|>", r"\1", text)
    # Strip malformed <|channel|>... without <|message|> (e.g. <|channel|>commentary to=...)
    text = re.sub(r"<\|channel\|>[^<]*$", "", text)
    return text.strip()


# ── Generic reasoning pattern filter ────────────────────────────────────
# Some reasoning models (gpt-oss-20b, QwQ, gemma-4) output chain-of-thought
# as plain text without thinking tags.  These patterns detect common
# reasoning markers and strip everything up to the actual answer.

_REASONING_MARKERS_RE = re.compile(
    r"(?:"
    r"The user (?:asked|is asking|asks|said|wants|wondered)"
    r"|Пользователь (?:спросил|спрашивает|просит|хочет|говорит|спрашивал)"
    r"|(?:^|\n)[ \t]*(?:\*\*)?(?:Analyze|Analyse|Check|Formulate|Identify|Review|Consider|Plan|Commentary)"
    r"(?:\*\*)?[ \t]+[^\n:]{1,80}:"
    r"|(?:Self-Correction|Refinement)[\s:]+"
    r"|(?:I need to|I should|I must|Let me(?!\s+know\b)|Let's(?!\s+get\s+started\b)|"
    r"Мне нужно|Мне следует|Мне необходимо)"
    r"|(?:Final Answer(?: Generation)?(?:\s*\([^)]*\))?|Генерация финального ответа|Финальный ответ)[\s:]*"
    r"|(?:Это (?:вопрос|задача|запрос)|This is a (?:question|task|request))"
    r"|(?:Ответ (?:должен|должна|будет|стоит)|The answer (?:should|must|will))"
    r"|(?:Для (?:этого|данного) (?:вопроса|запроса)|For this (?:question|request))"
    r"|(?:Мой ответ|Моё задание|My (?:answer|task))"
    r"|(?:использовать инструмент|use tool)"
    r")",
    re.IGNORECASE,
)

# Matches markdown plan lines: "** State ...", "** Answer the ...", "** First ..."
# These are model-generated meta-instructions that should not be shown to the user.
_MD_PLAN_LINE_RE = re.compile(r"^\s*\*\*\s+\w", re.MULTILINE)

# Measured 2026-12-06: the universal model sometimes opens with narration about
# the request ("The user is asking …", "The user's request is ambiguous …") even
# with thinking off. One such sentence is below the two-marker threshold, so it
# survived the generic strip. Only the first sentence is removed, and only when a
# real answer remains.
_META_PREAMBLE_RE = re.compile(
    r"^(?:The user(?:'s)?\s+(?:is asking|is requesting|wants|asked|has asked|request(?:\s+(?:is|was))?)"
    r"|User\s+(?:is asking|wants))[^\n]*?[.!:]\s+",
    re.IGNORECASE,
)


def _strip_meta_preamble(text: str) -> str:
    match = _META_PREAMBLE_RE.match(text)
    if not match:
        return text
    rest = text[match.end():].lstrip()
    return rest if len(rest) >= 20 else text


def _looks_structured(text: str) -> bool:
    """Whether the reply is a serialized payload (JSON object/array or a code fence).

    Structured replies — task plans, verifier verdicts, generated code — are never
    chain-of-thought, so a reasoning marker inside them (a plan step starting with
    "Analyze attached images" or "Identify commonalities") must not truncate them.
    """
    head = text.lstrip()
    return head[:1] in "{[" or head.startswith("```")


def _strip_generic_reasoning(text: str) -> str:
    """Strip chain-of-thought reasoning output as plain text (no thinking tags).

    Some reasoning models output step-by-step analysis before the actual answer
    without wrapping it in `` tags.  This function detects common reasoning
    markers (e.g. "Analyze Persona:", "Final Answer Generation:") and returns
    only the text after the last marker.

    Also strips markdown plan lines ("** State the identity...") that some
    models (gemma-4) generate instead of a real answer.

    If no markers are found AND no markdown plan lines exist,
    the text is returned unchanged (avoids false positives).

    If the text is identified as reasoning but stripping would leave an empty
    or very short answer, the original text is returned instead of an empty
    string — better to show raw reasoning than to error out on the user.
    """
    if not text or len(text) < 30:
        return text
    if _looks_structured(text):
        return text

    text = _strip_meta_preamble(text)

    # Check for known reasoning markers
    matches = list(_REASONING_MARKERS_RE.finditer(text))
    if len(matches) >= 2:
        last_match = matches[-1]
        answer = text[last_match.end() :].strip()

        # High marker density in first 200 chars = pure reasoning, no real answer
        # If stripping would leave empty, return original text instead of erroring out
        first_200 = text[:200]
        density = len(list(_REASONING_MARKERS_RE.finditer(first_200)))
        if density >= 3 and len(answer) < 100:
            return text

        # After last marker — if remaining text is short, it's still reasoning
        if len(answer) < 30:
            return text
        return answer

    # Check for markdown plan lines — if ALL non-empty lines start with "** ",
    # the model produced only a plan and no real answer.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines and all(_MD_PLAN_LINE_RE.match(ln) for ln in lines):
        return text

    return text


def _process_stream_chunk(buffer: str, thinking_active: bool) -> tuple[str, str, bool]:
    """Process a streaming chunk, stripping thinking tags.

    Stateful filter that tracks whether we're inside a thinking block.
    Handles partial tags split across multiple streaming chunks.

    Returns (output_text, remaining_buffer, new_thinking_state).
    """
    output = ""

    while buffer:
        if thinking_active:
            close_match = _THINK_CLOSE_RE.search(buffer)
            if close_match:
                buffer = buffer[close_match.end() :]
                thinking_active = False
            else:
                break
        else:
            open_match = _THINK_OPEN_RE.search(buffer)
            if open_match:
                output += buffer[: open_match.start()]
                buffer = buffer[open_match.start() :]
                thinking_active = True
            else:
                safe_len = max(len(buffer) - 30, 0)
                if safe_len > 0:
                    output += buffer[:safe_len]
                    buffer = buffer[safe_len:]
                break

    return output, buffer, thinking_active


# Detector for model output loops (repeated blocks) — guards against runaway
# generation that ignores repeat_penalty and stop tokens, burning max_tokens
# worth of GPU time on duplicated text. Applies to the reasoning stream only.
_REPETITION_WINDOW = 200
_REPETITION_MIN_COUNT = 3
_REPETITION_HOLD = 1500
# Adaptive hold (slow-stream escape): hold-back is sized in CHARS, so on a
# CPU box (~1.6 tok/s) a typical 600-1400 char answer never exceeds it during
# generation and arrives as one block after generation finished. Feeds are
# small on slow streams and large on fast ones, so after
# _HOLD_SHRINK_AFTER_FEEDS feed() calls the hold linearly shrinks towards
# _HOLD_FLOOR as feeds accumulate. Loop detection is unaffected: it still
# needs _REPETITION_WINDOW * _REPETITION_MIN_COUNT chars of history, and the
# post-stream safety net (strip_repetition_loop) cuts anything the smaller
# hold-back let through.
_HOLD_FLOOR = 300
_HOLD_SHRINK_AFTER_FEEDS = 40
_HOLD_SHRINK_PER_FEED = 30  # chars of hold given up per extra feed call
# Detection scans only the tail of the accumulated text, so a huge response
# cannot make per-chunk detection O(n^2).
_REPETITION_SCAN_LIMIT = 4096


def _repetition_cutoff(text: str, scan_limit: int | None = _REPETITION_SCAN_LIMIT) -> int | None:
    """Return the index where a repeated block starts, or None.

    Uses the trailing ``_REPETITION_WINDOW`` chars of the scan window as a
    probe.  A loop is declared when that probe occurs at least
    ``_REPETITION_MIN_COUNT`` times *and* the trailing occurrences are evenly
    spaced (periodic tail): two identical prose fragments further apart are
    far likelier to be a degenerate loop than a legit answer.

    ``scan_limit`` bounds how much of ``text`` is searched (streaming uses a
    small window to keep per-chunk detection O(n); the post-stream safety net
    scans the whole response to cut the loop at its first block).

    Returns the offset of the first probe occurrence within ``scan`` (the
    relative start of the repeating block), or None.
    """
    if len(text) < _REPETITION_WINDOW * _REPETITION_MIN_COUNT:
        return None
    scan = text if scan_limit is None or len(text) <= scan_limit else text[-scan_limit:]
    probe = scan[-_REPETITION_WINDOW:]
    positions: list[int] = []
    start = 0
    while True:
        idx = scan.find(probe, start)
        if idx == -1:
            break
        positions.append(idx)
        start = idx + 1
    if len(positions) < _REPETITION_MIN_COUNT:
        return None
    # The last two spacings must match (periodic repetition).  Comparisons are
    # on identical strings, so a strict equality check is sufficient.
    spacings = [positions[i + 1] - positions[i] for i in range(len(positions) - 1)]
    if len(spacings) >= 2 and spacings[-1] == spacings[-2]:
        return positions[0]
    return None


class _LoopGuard:
    """Streaming hold-back that aborts a looping reasoning response.

    ``_repetition_cutoff()`` can only detect the loop after the repeated block
    has appeared a few times, so the emittable text is held back by
    ``_REPETITION_HOLD`` chars: when the loop is finally spotted, the repeated
    tail is retracted instead of reaching the client.  ``loop_detected`` lets
    the caller abort generation and seed the truncated text downstream.
    """

    def __init__(self, hold: int = _REPETITION_HOLD):
        self._buf = ""
        self._emitted = 0
        self._base_hold = hold
        self._feeds = 0
        self.loop_start = -1  # absolute index into _buf where the loop begins
        self.loop_detected = False

    @property
    def _hold(self) -> int:
        """Current hold-back size: shrinks for slow (many-small-feed) streams.

        Fast GPU streams deliver the answer in a handful of large chunks and
        keep the full hold; slow CPU streams call feed() many times with tiny
        pieces, and the hold linearly shrinks towards _HOLD_FLOOR so visible
        streaming is restored while still retracting a late-detected loop.
        """
        over = self._feeds - _HOLD_SHRINK_AFTER_FEEDS
        if over <= 0:
            return self._base_hold
        shrunk = self._base_hold - over * _HOLD_SHRINK_PER_FEED
        return max(_HOLD_FLOOR, shrunk)

    def feed(self, text: str) -> str:
        """Append streamed text, return the emittable (loop-safe) prefix."""
        self._feeds += 1
        self._buf += text
        if not self.loop_detected:
            cutoff = _repetition_cutoff(self._buf)
            if cutoff is not None:
                # The cutoff is relative to the scan window; translate it to
                # an absolute offset in _buf before truncating.
                self.loop_start = len(self._buf) - min(len(self._buf), _REPETITION_SCAN_LIMIT) + cutoff
                self.loop_detected = True
                self._buf = self._buf[: self.loop_start]
        # Once a loop is found the stream ends right after this chunk, so the
        # whole clean prefix up to loop_start may be released.  Otherwise keep
        # the trailing hold-back so a late loop can be retracted.
        limit = self.loop_start if self.loop_detected else len(self._buf) - self._hold
        if limit < 0:
            limit = 0
        if limit > self._emitted:
            out = self._buf[self._emitted : limit]
            self._emitted = limit
            return out
        return ""

    def flush(self) -> str:
        """Release the hold-back tail (only when the stream ended cleanly)."""
        if self.loop_detected or self._buf is None:
            return ""
        out = self._buf[self._emitted :]
        self._emitted = len(self._buf)
        return out

    def retracted(self) -> int:
        """Chars suppressed at the end of the buffer (the loop tail)."""
        if not self.loop_detected:
            return 0
        return len(self._buf) - self._emitted


def strip_repetition_loop(text: str) -> str:
    """Safety-net: cut a response at the first repeated block (loop).

    Scans the entire response (the loop repeats to the very end, so its probe
    is always present in the tail) and keeps only the clean prefix before the
    first occurrence of the repeating block.
    """
    cutoff = _repetition_cutoff(text, scan_limit=None)
    if cutoff is not None:
        return text[:cutoff].rstrip()
    return text


class _ReasoningStreamFilter:
    """Incremental streaming filter that strips leaked chain-of-thought.

    Some reasoning models leak chain-of-thought as plain text into ``content``
    instead of ``reasoning_content``.  Strategy:

    - no reasoning marker seen → healthy deepseek-split answer, stream freely
      (must not be delayed or buffered);
    - reasoning markers present → reasoning is suspected: hold back output as
      long as the text after the last marker is shorter than ``hold`` chars
      (the answer has likely not started yet).  Once it grows past ``hold``
      we stream it, still holding a ``hold``-char tail so a late marker
      cannot retract the already-visible text;
    - ``flush()`` releases everything after the last marker at stream end.

    ``hold`` trades latency for flicker safety: larger → less flicker but a
    longer pause before the first visible answer tokens.
    """

    def __init__(self, hold: int = 500):
        self._buf = ""
        self._base_hold = hold
        self._feeds = 0
        self._emitted = 0  # position in _buf already handed to the client
        self._structured = False  # a serialized answer: stream it verbatim

    @property
    def _hold(self) -> int:
        """Current hold-back size: shrinks for slow (many-small-feed) streams."""
        over = self._feeds - _HOLD_SHRINK_AFTER_FEEDS
        if over <= 0:
            return self._base_hold
        shrunk = self._base_hold - over * _HOLD_SHRINK_PER_FEED
        return max(_HOLD_FLOOR, shrunk)

    def feed(self, chunk: str) -> str:
        """Append a streamed chunk, return the emittable (stable) text."""
        self._feeds += 1
        self._buf += chunk
        if not self._structured and _looks_structured(self._buf):
            # Serialized answer (plan/verdict/code): stream it verbatim — the
            # marker strip must never mangle a payload.
            self._structured = True
        matches = [] if self._structured else list(_REASONING_MARKERS_RE.finditer(self._buf))
        if not matches:
            # Healthy deepseek-split path: answer streamed freely.
            out = self._buf[self._emitted :]
            self._emitted = len(self._buf)
            return out

        # Reasoning suspected. Only the not-yet-emitted head may be dropped: once
        # the answer has started streaming, a marker appearing inside it must not
        # splice out text already buffered for emission (2026-10-16: a valid JSON
        # plan was shredded this way and reported as unreadable).
        start = self._emitted
        if start == 0:
            start = matches[-1].end()
            # Align the emission with `_strip_generic_reasoning()`'s `.strip()`
            # so the streamed text is a prefix of the stored answer.
            while start < len(self._buf) and self._buf[start].isspace():
                start += 1
        # Do not emit until the candidate answer is `hold` chars long, and keep a
        # `hold`-char tail unreleased while tokens may still change its meaning.
        # Until something is actually emitted, `_emitted` stays untouched so the
        # reasoning head stays droppable.
        if len(self._buf) - start <= self._hold:
            return ""
        safe_end = len(self._buf) - self._hold
        out = self._buf[start:safe_end]
        self._emitted = safe_end
        return out

    def flush(self) -> str:
        """Release the remaining answer once the stream ends (no hold-back)."""
        matches = [] if self._structured else list(_REASONING_MARKERS_RE.finditer(self._buf))
        start = self._emitted
        if start == 0 and matches:
            start = matches[-1].end()
            while start < len(self._buf) and self._buf[start].isspace():
                start += 1
        out = self._buf[start:]
        self._emitted = len(self._buf)
        return out


class AbstractLlamaBackend:
    """Abstract backend for LLM inference."""

    def __init__(self, app=None):
        self.app = app
        self.logger = logging.getLogger(__name__)

    def get_base_url(self) -> str:
        raise NotImplementedError

    def check_availability(self) -> bool:
        raise NotImplementedError

    def chat(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        tool_choice: str | None = None,
    ) -> str | dict[str, Any]:
        raise NotImplementedError

    def chat_stream(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        status_callback: Callable[[str], None] | None = None,
        tool_choice: str | None = None,
        tool_call_started: Callable[[str, str], bool] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> Generator[str | dict[str, Any]]:
        raise NotImplementedError

    def get_embeddings(self, texts: list[str], model: str, config: dict, timeout: int) -> list[list[float]] | None:
        raise NotImplementedError

    def unload_all_models(self) -> bool:
        raise NotImplementedError

    def get_running_models(self) -> list[str]:
        raise NotImplementedError


class DirectLlamaBackend(AbstractLlamaBackend):
    """Direct connection to llama-server."""

    def __init__(self, app=None):
        super().__init__(app)
        self.circuit_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=60)

    def get_base_url(self) -> str:
        url = self.app.config.get("LLAMACPP_URL") if self.app else None
        if not url:
            url = "http://flai-llamacpp:8033"
        return url.rstrip("/")

    def check_availability(self) -> bool:
        try:
            response = requests.get(f"{self.get_base_url()}/v1/models", timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def chat(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        tool_choice: str | None = None,
    ) -> str | dict[str, Any]:
        base_url = self.get_base_url()
        context = config.get("context_length", 4096)
        temp = temperature if temperature is not None else config.get("temperature", 0.7)
        top_p = config.get("top_p", 0.9)
        repeat_penalty = config.get("repeat_penalty", 1.1)

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "max_tokens": context,
            "temperature": temp,
            "top_p": top_p,
            "repeat_penalty": repeat_penalty,
            "stop": ["</s>", "<|eot_id|>"],
        }
        if _thinking_kwargs_needed(model_type):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
        if response_format:
            payload["response_format"] = response_format
        if tool_choice:
            payload["tool_choice"] = tool_choice

        if not self.circuit_breaker.can_execute():
            return _tr("Service temporarily unavailable. Circuit breaker is open after repeated failures.", lang)

        try:
            response = requests.post(f"{base_url}/v1/chat/completions", json=payload, timeout=timeout)
            if response.status_code == 200:
                result = response.json()
                _record_prompt_tokens(result, model_type, lang, messages, tools)
                choices = result.get("choices", [])
                if not choices:
                    return _tr("Model returned empty response", lang)

                message = choices[0].get("message", {})
                content = message.get("content", "")
                tool_calls = message.get("tool_calls")

                if content is None:
                    content = ""

                if tool_calls:
                    self.circuit_breaker.record_success()
                    return {"content": content, "tool_calls": tool_calls}

                for stop_token in ["</s>", "<|eot_id|>"]:
                    if stop_token in content:
                        content = content[: content.index(stop_token)]

                self.circuit_breaker.record_success()
                result = _strip_thinking_tags(content.strip())
                result = _strip_generic_reasoning(result)
                # Repetition loop safety net (applies to reasoning responses).
                if model_type == "reasoning" and len(result) > 100:
                    stripped = strip_repetition_loop(result)
                    if stripped != result:
                        self.logger.warning(
                            f"chat {model_type}: repetition loop detected post-response, "
                            f"{len(result)} chars truncated to {len(stripped)}"
                        )
                        result = stripped
                return result
            else:
                self.circuit_breaker.record_failure()
                self.logger.error(
                    f"chat HTTP {response.status_code} from {model_type}: {response.text[:500] if hasattr(response, 'text') else ''}"
                )
                return _format_user_error(response, lang)
        except requests.exceptions.Timeout:
            self.circuit_breaker.record_failure()
            return _tr(
                "Timeout ({timeout}s) when calling the model. Try increasing timeout in admin panel or simplify your request.",
                lang,
                timeout=timeout,
            )
        except requests.exceptions.ConnectionError:
            self.circuit_breaker.record_failure()
            return _tr("Could not connect to llama-server", lang)
        except Exception as e:
            self.logger.error(f"Error: {e}")
            return _tr("Error", lang) + f": {str(e)}"

    def chat_stream(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        status_callback: Callable[[str], None] | None = None,
        tool_choice: str | None = None,
        tool_call_started: Callable[[str, str], bool] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> Generator[str | dict[str, Any]]:
        base_url = self.get_base_url()
        context = config.get("context_length", 4096)
        temp = temperature if temperature is not None else config.get("temperature", 0.7)
        top_p = config.get("top_p", 0.9)
        repeat_penalty = config.get("repeat_penalty", 1.1)

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
            "max_tokens": _answer_token_budget(messages, tools, context, lang),
            "temperature": temp,
            "top_p": top_p,
            "repeat_penalty": repeat_penalty,
            "stop": ["</s>", "<|eot_id|>"],
        }
        if _thinking_kwargs_needed(model_type):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice

        # Ask the server to include real token usage in the final stream chunk
        payload["stream_options"] = {"include_usage": True}

        if not self.circuit_breaker.can_execute():
            yield _tr("Service temporarily unavailable. Circuit breaker is open after repeated failures.", lang)
            return

        response = None
        try:
            response = requests.post(f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True)
            if response.status_code == 500 and payload.get("tools") and _tool_call_was_unparsable(response):
                # A malformed tool call is a slip of one generation, not of the
                # request: generate the round again with the tools first, and drop
                # the catalogue only when it fails twice.
                self.logger.warning(f"chat_stream: malformed tool call from {model_type}, retrying the round with tools")
                response = requests.post(
                    f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True
                )
                if response.status_code == 500 and payload.get("tools") and _tool_call_was_unparsable(response):
                    self.logger.warning(
                        f"chat_stream: malformed tool call twice from {model_type}, retrying without tools"
                    )
                    payload = _payload_without_tools(payload)
                    response = requests.post(
                        f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True
                    )
            if response.status_code != 200:
                self.circuit_breaker.record_failure()
                self.logger.error(
                    f"chat_stream HTTP {response.status_code} from {model_type}: {response.text[:500] if hasattr(response, 'text') else ''}"
                )
                yield _format_user_error(response, lang)
                return

            self.circuit_breaker.record_success()
            # Model is loaded and SSE headers are back — generation starts.
            if status_callback:
                with contextlib.suppress(Exception):
                    status_callback("generating")
            # Stateful thinking tag filter — strips reasoning blocks
            # from any model type (Qwen, DeepSeek, gpt-oss, etc.)
            _thinking_active = False
            _stream_buffer = ""
            # Incremental plain-text reasoning (chain-of-thought leaked into
            # content) filter — reasoning model streams only.
            _reasoning_stream = _ReasoningStreamFilter() if model_type == "reasoning" else None
            # Textual repetition (loop) detector — reasoning model streams only.
            # Holds output back so a runaway repeat can be retracted, then
            # aborts the stream before the loop reaches the client.
            _loop_guard = _LoopGuard() if model_type == "reasoning" else None
            _loop_aborted = False
            # Real token count reported in final stream chunk (when llama.cpp
            # honors stream_options.include_usage)
            _stream_usage: dict[str, Any] | None = None
            # Accumulate tool calls from streaming chunks
            _tool_calls_by_index: dict[int, dict[str, Any]] = {}
            _tool_call_notified: set[int] = set()
            # "length" means the server stopped at max_tokens: a tool call that
            # arrives in that round may be cut before its JSON closes, and the
            # caller must say so instead of reporting a generic syntax error.
            _finish_reason = ""

            for line in response.iter_lines():
                if stop_check is not None:
                    try:
                        if stop_check():
                            with contextlib.suppress(Exception):
                                response.close()
                            return
                    except Exception:
                        pass
                if not line:
                    continue
                decoded = line.decode("utf-8")
                if not decoded.startswith("data: "):
                    continue
                data_str = decoded[6:]
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                    if not chunk.get("choices") and chunk.get("usage"):
                        _stream_usage = chunk.get("usage")
                        continue
                    choice = (chunk.get("choices") or [{}])[0]
                    if choice.get("finish_reason"):
                        _finish_reason = str(choice.get("finish_reason"))
                    delta = choice.get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        _stream_buffer += content
                        output, _stream_buffer, _thinking_active = _process_stream_chunk(
                            _stream_buffer,
                            _thinking_active,
                        )
                        if output:
                            if _reasoning_stream is not None:
                                filtered = _reasoning_stream.feed(output)
                                if filtered and _loop_guard is not None:
                                    guarded = _loop_guard.feed(filtered)
                                    if guarded:
                                        yield guarded
                                    if _loop_guard.loop_detected:
                                        self.logger.warning(
                                            f"chat_stream {model_type}: textual repetition loop detected "
                                            f"at {_loop_guard.loop_start} chars ({_loop_guard.retracted()} chars suppressed), "
                                            "aborting generation"
                                        )
                                        _loop_aborted = True
                                        break
                                elif filtered:
                                    yield filtered
                            else:
                                yield output
                    # Accumulate tool call deltas
                    tc_deltas = delta.get("tool_calls")
                    if tc_deltas:
                        for tc_delta in tc_deltas:
                            idx = tc_delta.get("index", 0)
                            if idx not in _tool_calls_by_index:
                                func = tc_delta.get("function", {})
                                _tool_calls_by_index[idx] = {
                                    "id": tc_delta.get("id", ""),
                                    "type": "function",
                                    "function": {
                                        "name": func.get("name", ""),
                                        "arguments": func.get("arguments", ""),
                                    },
                                }
                            else:
                                tc = _tool_calls_by_index[idx]
                                func_delta = tc_delta.get("function", {})
                                if func_delta.get("name"):
                                    tc["function"]["name"] += func_delta["name"]
                                if func_delta.get("arguments"):
                                    tc["function"]["arguments"] += func_delta["arguments"]
                                if tc_delta.get("id"):
                                    tc["id"] = tc_delta["id"]
                            name_so_far = _tool_calls_by_index[idx]["function"]["name"]
                            if name_so_far and idx not in _tool_call_notified and tool_call_started is not None:
                                # Called on every delta until it says the label is final:
                                # the name is known first, the format a moment later.
                                args_so_far = _tool_calls_by_index[idx]["function"]["arguments"]
                                try:
                                    if tool_call_started(name_so_far, args_so_far):
                                        _tool_call_notified.add(idx)
                                except Exception:  # noqa: BLE001 - a reporter must not break the stream
                                    _tool_call_notified.add(idx)
                                    self.logger.warning("tool_call_started callback failed", exc_info=True)
                except json.JSONDecodeError:
                    continue
            if _stream_usage:
                _record_prompt_tokens(_stream_usage, model_type, lang, messages, tools)
            # On a detected loop the stream was aborted mid-generation, so the
            # tail buffers must not be flushed (they hold loop content).
            if not _loop_aborted:
                # Flush remaining buffer (non-thinking tail)
                if _stream_buffer and not _thinking_active:
                    if _reasoning_stream is not None:
                        filtered = _reasoning_stream.feed(_stream_buffer)
                        if filtered:
                            if _loop_guard is not None:
                                guarded = _loop_guard.feed(filtered)
                                if guarded:
                                    yield guarded
                            else:
                                yield filtered
                    else:
                        yield _stream_buffer
                # Flush the reasoning hold-back tail (no more markers coming)
                if _reasoning_stream is not None:
                    tail = _reasoning_stream.flush()
                    if tail:
                        yield tail
                # Release the loop-guard hold-back tail (normal stream end).
                if _loop_guard is not None:
                    guarded_tail = _loop_guard.flush()
                    if guarded_tail:
                        yield guarded_tail
            # If tool calls were accumulated, yield them as a dict
            if _tool_calls_by_index:
                tool_calls = [_tool_calls_by_index[i] for i in sorted(_tool_calls_by_index.keys())]
                yield {"type": "tool_calls", "tool_calls": tool_calls, "finish_reason": _finish_reason}
        except requests.exceptions.Timeout:
            self.circuit_breaker.record_failure()
            yield _tr(
                "Timeout ({timeout}s) when calling the model. Try increasing timeout in admin panel or simplify your request.",
                lang,
                timeout=timeout,
            )
        except requests.exceptions.ConnectionError:
            self.circuit_breaker.record_failure()
            yield _tr("Could not connect to llama-server", lang)
        except Exception as e:
            self.logger.error(f"Stream error: {e}")
            yield f"{_tr('Error', lang)}: {str(e)}"
        finally:
            if response is not None:
                response.close()

    def get_embeddings(self, texts: list[str], model: str, config: dict, timeout: int) -> list[list[float]] | None:
        base_url = self.get_base_url()
        payload = {"model": model, "input": texts}
        try:
            response = requests.post(f"{base_url}/v1/embeddings", json=payload, timeout=timeout)
            if response.status_code == 200:
                result = response.json()
                data = result.get("data", [])
                data.sort(key=lambda x: x.get("index", 0))
                return [item["embedding"] for item in data]
            return None
        except Exception as e:
            self.logger.error(f"Embedding error: {e}")
            return None

    def unload_all_models(self) -> bool:
        self.logger.info("Direct backend: unload called")
        return True

    def get_running_models(self) -> list[str]:
        return []


class LlamaSwapBackend(AbstractLlamaBackend):
    """Connection via llama-swap proxy."""

    def __init__(self, app=None) -> None:
        super().__init__(app)
        # Separate circuit breakers per model type — prevents one model's failures
        # (e.g., reasoning OOM) from blocking another model (e.g., chat).
        self._circuit_breakers: dict[str, CircuitBreaker] = {}
        self._degraded_models: set[str] = set()

    def _get_circuit_breaker(self, model_type: str) -> CircuitBreaker:
        """Get or create a circuit breaker for the given model type."""
        if model_type not in self._circuit_breakers:
            self._circuit_breakers[model_type] = CircuitBreaker(failure_threshold=3, recovery_timeout=60)
        return self._circuit_breakers[model_type]

    def _degrade_model_if_needed(self, model_type: str):
        """Degrade model GPU config if circuit breaker opened due to OOM-like errors."""
        if model_type in self._degraded_models:
            return
        try:
            from app.llama_swap_config import LlamaSwapConfigGenerator

            gen = LlamaSwapConfigGenerator(self.app)
            ok = gen.degrade_and_reload(model_type)
            if ok:
                self._degraded_models.add(model_type)
                self.logger.warning(f"{model_type}: degraded GPU config and reloaded llama-swap")
        except Exception as e:
            self.logger.error(f"Failed to degrade {model_type}: {e}")

    def _record_llama_failure(self, model_type: str, degrade: bool = True):
        """Record a circuit-breaker failure; optionally degrade the GPU config.

        Degradation reduces n_gpu_layers so the model fits in available VRAM.
        It must not run for a malformed tool call: that is a generation slip,
        not a memory problem, and rewriting llama-swap to half the layers made
        every later answer slower (measured 2026-12-07).
        """
        cb = self._get_circuit_breaker(model_type)
        cb.record_failure()
        if degrade:
            self._degrade_model_if_needed(model_type)

    def get_base_url(self) -> str:
        url = os.getenv("LLAMA_SWAP_URL")
        if not url:
            url = "http://flai-llamaswap:8080"
        return url.rstrip("/")

    def check_availability(self) -> bool:
        try:
            response = requests.get(f"{self.get_base_url()}/health", timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def call_cpu(
        self,
        messages: list[dict],
        model: str = "merge_cpu",
        temperature: float = 0.1,
        max_tokens: int = 1024,
    ) -> str:
        """CPU-only LLM call — bypasses VRAM management entirely.

        Used for background tasks (fact_merge) that don't need GPU.
        The merge_cpu model runs on CPU with a reduced context window.
        """
        base_url = self.get_base_url()
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        try:
            import httpx

            response = httpx.post(
                f"{base_url}/v1/chat/completions",
                json=payload,
                timeout=300,
            )
            response.raise_for_status()
            data = response.json()
            return str(data["choices"][0]["message"]["content"])
        except Exception as e:
            self.logger.error(f"CPU LLM call failed: {e}")
            return ""

    def chat(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        tool_choice: str | None = None,
    ) -> str | dict[str, Any]:
        base_url = self.get_base_url()
        temp = temperature if temperature is not None else config.get("temperature", 0.7)
        top_p = config.get("top_p", 0.9)
        repeat_penalty = config.get("repeat_penalty", 1.1)

        model_name = model

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "temperature": temp,
            "top_p": top_p,
            "repeat_penalty": repeat_penalty,
            "stop": ["</s>", "<|eot_id|>"],
        }
        if _thinking_kwargs_needed(model_type):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
        if response_format:
            payload["response_format"] = response_format
        if tool_choice:
            payload["tool_choice"] = tool_choice

        # Cap thinking tokens for reasoning model (llama-server build 10603 ignores
        # per-request reasoning_budget; the CLI --reasoning-budget is the primary
        # control, but sending it here doesn't hurt and may help with newer builds).
        if model_type == "reasoning":
            ctx = config.get("context_length", 4096)
            from app.utils import reasoning_budget_tokens

            payload["reasoning_budget"] = reasoning_budget_tokens(ctx)

        self.logger.info(f"LlamaSwapBackend request: model={model}, payload keys={list(payload.keys())}")

        max_retries = 1 if model_type in ("multimodal", "reasoning") else 0

        for attempt in range(max_retries + 1):
            cb = self._get_circuit_breaker(model_type)
            if not cb.can_execute():
                self._degrade_model_if_needed(model_type)
                return _tr("Service temporarily unavailable. Circuit breaker is open after repeated failures.", lang)

            try:
                response = requests.post(f"{base_url}/v1/chat/completions", json=payload, timeout=timeout)
                self.logger.info(f"LlamaSwapBackend response: {response.status_code}")
                if response.status_code == 200:
                    result = response.json()
                    _record_prompt_tokens(result, model_type, lang, messages, tools)
                    choices = result.get("choices", [])
                    if not choices:
                        return _tr("Model returned empty response", lang)

                    message = choices[0].get("message", {})
                    content = message.get("content", "")
                    tool_calls = message.get("tool_calls")

                    if content is None:
                        content = ""

                    if tool_calls:
                        cb.record_success()
                        return {"content": content, "tool_calls": tool_calls}  # type: ignore[return-value]

                    for stop_token in ["</s>", "<|eot_id|>"]:
                        if stop_token in content:
                            content = content[: content.index(stop_token)]

                    cb.record_success()

                    # Measure VRAM after successful model load
                    try:
                        ngl = config.get("n_gpu_layers", -1)
                        ctx_size = config.get("context_length", 4096)
                        from app.resource_manager import get_resource_manager

                        rm = get_resource_manager()
                        rm.measure_model_vram(model_type, model_name, ctx_size, ngl)
                    except Exception:
                        pass

                    result = _strip_thinking_tags(content.strip())
                    result = _strip_generic_reasoning(result)
                    # Repetition loop safety net (applies to reasoning responses).
                    if model_type == "reasoning" and len(result) > 100:
                        stripped = strip_repetition_loop(result)
                        if stripped != result:
                            self.logger.warning(
                                f"chat {model_type}: repetition loop detected post-response, "
                                f"{len(result)} chars truncated to {len(stripped)}"
                            )
                            result = stripped
                    return result
                else:
                    if attempt < max_retries and response.status_code in (500, 502):
                        self.logger.warning(f"chat {response.status_code} on attempt {attempt + 1}, retrying in 5s")
                        time.sleep(5)
                        continue
                    self._record_llama_failure(
                        model_type, degrade=not _tool_call_was_unparsable(response)
                    )
                    err_body = response.text[:500]
                    self.logger.error(f"chat HTTP {response.status_code} from {model_type}: {err_body}")
                    return _format_user_error(response, lang)
            except requests.exceptions.Timeout:
                if attempt < max_retries:
                    self.logger.warning(f"chat timeout on attempt {attempt + 1}, retrying in 2s")
                    time.sleep(2)
                    continue
                self._record_llama_failure(model_type)
                return _tr(
                    "Timeout ({timeout}s) when calling the model. Try increasing timeout in admin panel or simplify your request.",
                    lang,
                    timeout=timeout,
                )
            except requests.exceptions.ConnectionError:
                if attempt < max_retries:
                    self.logger.warning(f"chat connection error on attempt {attempt + 1}, retrying in 2s")
                    time.sleep(2)
                    continue
                self._record_llama_failure(model_type)
                return _tr("Could not connect to llama-swap", lang)
            except Exception as e:
                if attempt < max_retries:
                    self.logger.warning(f"chat error on attempt {attempt + 1}, retrying in 2s: {e}")
                    time.sleep(2)
                    continue
                self.logger.error(f"Error: {e}")
                return f"{_tr('Error', lang)}: {str(e)}"

        # Defensive: if the loop falls through without hitting any of the
        # explicit returns above (e.g. unexpected control flow), return a
        # user-facing error rather than an implicit None.
        return _tr("Internal error: no response from model", lang)

    def chat_stream(
        self,
        messages: list[dict],
        model: str,
        config: dict,
        timeout: int,
        lang: str,
        model_type: str = "multimodal",
        tools: list[dict] | None = None,
        temperature: float | None = None,
        status_callback: Callable[[str], None] | None = None,
        tool_choice: str | None = None,
        tool_call_started: Callable[[str, str], bool] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> Generator[str | dict[str, Any]]:
        base_url = self.get_base_url()
        temp = temperature if temperature is not None else config.get("temperature", 0.7)
        top_p = config.get("top_p", 0.9)
        repeat_penalty = config.get("repeat_penalty", 1.1)
        model_name = model

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            "temperature": temp,
            "top_p": top_p,
            "repeat_penalty": repeat_penalty,
            "stop": ["</s>", "<|eot_id|>"],
        }
        if _thinking_kwargs_needed(model_type):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if tools:
            payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice

        # Ask the server to include real token usage in the final stream chunk
        payload["stream_options"] = {"include_usage": True}

        # Allow reasoning model to use the full context window.
        # With --reasoning_format deepseek, llama.cpp splits output into
        # reasoning_content (thinking) and content (answer). The thinking can
        # be very long — capping max_tokens too low starves the answer.
        # _validate_final_prompt() already ensures the prompt fits within 95%
        # of context, so llama.cpp will stop generation at the context limit.
        if model_type == "reasoning":
            ctx = config.get("context_length", 4096)
            # Let the model use the full context window for generation
            payload["max_tokens"] = ctx
            # Cap the thinking/reasoning token budget. With --reasoning_format
            # deepseek, a complex task can spend the ENTIRE context on
            # reasoning_content and never produce an answer (empty content).
            # Enforcing a thinking budget makes llama.cpp inject the
            # end-of-thinking tag and switch to the actual answer in time.
            payload["reasoning_budget"] = max(1024, int(ctx * 0.4))
        else:
            # A runaway tool call can spend the whole window on one malformed answer;
            # an ordinary answer never needs more than this. The ceiling is bounded
            # by what the prompt leaves in THIS window.
            payload["max_tokens"] = _answer_token_budget(
                messages, tools, config.get("context_length", 4096), lang
            )

        # Reasoning: up to 3 attempts on a transient 502. Under llama-swap JIT
        # loading the model may still be starting on the first request (TTL=1s),
        # so a single retry after 5s is not always enough for the ~30-40s load.
        max_retries = 2 if model_type == "reasoning" else (1 if model_type == "multimodal" else 0)
        response = None

        try:
            for attempt in range(max_retries + 1):
                cb = self._get_circuit_breaker(model_type)
                if not cb.can_execute():
                    self._degrade_model_if_needed(model_type)
                    yield _tr("Service temporarily unavailable. Circuit breaker is open after repeated failures.", lang)
                    return

                try:
                    response = requests.post(
                        f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True
                    )
                    if response.status_code == 500 and payload.get("tools") and _tool_call_was_unparsable(response):
                        # The model drifted into malformed tool syntax — a slip of that
                        # one generation, not of the request. Dropping the catalogue was
                        # the only fallback and it answered a document request with an
                        # apology instead of the file (a 22 KB call the server could not
                        # parse), so the round is generated again with the tools it needs.
                        self.logger.warning(
                            f"chat_stream: malformed tool call from {model_type}, retrying the round with tools"
                        )
                        response = requests.post(
                            f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True
                        )
                        if (
                            response.status_code == 500
                            and payload.get("tools")
                            and _tool_call_was_unparsable(response)
                        ):
                            # Twice in a row is a habit, not luck: answer without tools.
                            self.logger.warning(
                                f"chat_stream: malformed tool call twice from {model_type}, retrying without tools"
                            )
                            payload = _payload_without_tools(payload)
                            response = requests.post(
                                f"{base_url}/v1/chat/completions", json=payload, timeout=timeout, stream=True
                            )
                    if response.status_code != 200:
                        # Retry on 502 (typical transient failure) OR on
                        # "Failed to load image" 400 (race condition when
                        # multimodal model was just reloaded with degraded
                        # n_gpu_layers and is still loading the image stack).
                        is_image_load_400 = False
                        if response.status_code == 400 and model_type == "multimodal":
                            try:
                                err_msg = _extract_error_message(response).lower()
                                is_image_load_400 = "failed to load image" in err_msg
                            except Exception:
                                is_image_load_400 = False
                        if attempt < max_retries and (response.status_code == 502 or is_image_load_400):
                            delay = 5 if response.status_code == 502 else 1
                            reason = "502" if response.status_code == 502 else "image-load-400"
                            self.logger.warning(f"chat_stream {reason} on attempt {attempt + 1}, retrying in {delay}s")
                            time.sleep(delay)
                            continue
                        self._record_llama_failure(
                            model_type, degrade=not _tool_call_was_unparsable(response)
                        )
                        err_body = response.text[:500]
                        self.logger.error(f"chat_stream HTTP {response.status_code} from {model_type}: {err_body}")
                        yield _format_user_error(response, lang)
                        return

                    cb.record_success()

                    # Model is loaded and SSE headers are back — generation
                    # starts (for reasoning models this means the thinking
                    # phase begins, which streams no content tokens).
                    if status_callback:
                        with contextlib.suppress(Exception):
                            status_callback("generating")

                    # Measure VRAM after successful model load
                    try:
                        ngl = config.get("n_gpu_layers", -1)
                        ctx_size = config.get("context_length", 4096)
                        from app.resource_manager import get_resource_manager

                        rm = get_resource_manager()
                        rm.measure_model_vram(model_type, model_name, ctx_size, ngl)
                    except Exception:
                        pass

                    # Stateful thinking tag filter — strips reasoning blocks
                    # from any model type (Qwen, DeepSeek, gpt-oss, etc.)
                    _thinking_active = False
                    _stream_buffer = ""
                    # Incremental plain-text reasoning (chain-of-thought leaked
                    # into content) filter — reasoning model streams only.
                    _reasoning_stream = _ReasoningStreamFilter() if model_type == "reasoning" else None
                    # Textual repetition (loop) detector — reasoning model only.
                    _loop_guard = _LoopGuard() if model_type == "reasoning" else None
                    _loop_aborted = False
                    # Real token count reported in final stream chunk (when
                    # llama.cpp honors stream_options.include_usage)
                    _stream_usage: dict[str, Any] | None = None
                    # Total reasoning_content chars streamed (llama.cpp
                    # --reasoning_format deepseek); kept out of the answer but
                    # logged for debugging.
                    _reasoning_chars = 0
                    # Accumulate tool calls from streaming chunks
                    _tool_calls_by_index: dict[int, dict[str, Any]] = {}
                    _tool_call_notified: set[int] = set()
                    # "length" = stopped at max_tokens; see the DirectLlamaBackend note.
                    _finish_reason = ""

                    for line in response.iter_lines():
                        if stop_check is not None:
                            try:
                                if stop_check():
                                    with contextlib.suppress(Exception):
                                        response.close()
                                    return
                            except Exception:
                                pass
                        if not line:
                            continue
                        decoded = line.decode("utf-8")
                        if not decoded.startswith("data: "):
                            continue
                        data_str = decoded[6:]
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                            if not chunk.get("choices") and chunk.get("usage"):
                                _stream_usage = chunk.get("usage")
                                continue
                            choice = (chunk.get("choices") or [{}])[0]
                            if choice.get("finish_reason"):
                                _finish_reason = str(choice.get("finish_reason"))
                            delta = choice.get("delta", {})
                            reasoned = delta.get("reasoning_content", "")
                            if reasoned:
                                _reasoning_chars += len(reasoned)
                            content = delta.get("content", "")
                            if content:
                                _stream_buffer += content
                                output, _stream_buffer, _thinking_active = _process_stream_chunk(
                                    _stream_buffer,
                                    _thinking_active,
                                )
                                if output:
                                    if _reasoning_stream is not None:
                                        # Chain-of-thought leaked into content:
                                        # emit only the stable (marker-free) prefix,
                                        # holding tail back to avoid flicker.
                                        filtered = _reasoning_stream.feed(output)
                                        if filtered and _loop_guard is not None:
                                            guarded = _loop_guard.feed(filtered)
                                            if guarded:
                                                yield guarded
                                            if _loop_guard.loop_detected:
                                                self.logger.warning(
                                                    f"chat_stream {model_type}: textual repetition loop detected "
                                                    f"at {_loop_guard.loop_start} chars "
                                                    f"({_loop_guard.retracted()} chars suppressed), aborting generation"
                                                )
                                                _loop_aborted = True
                                                break
                                        elif filtered:
                                            yield filtered
                                    else:
                                        yield output
                            # Accumulate tool call deltas
                            tc_deltas = delta.get("tool_calls")
                            if tc_deltas:
                                for tc_delta in tc_deltas:
                                    idx = tc_delta.get("index", 0)
                                    if idx not in _tool_calls_by_index:
                                        func = tc_delta.get("function", {})
                                        _tool_calls_by_index[idx] = {
                                            "id": tc_delta.get("id", ""),
                                            "type": "function",
                                            "function": {
                                                "name": func.get("name", ""),
                                                "arguments": func.get("arguments", ""),
                                            },
                                        }
                                    else:
                                        tc = _tool_calls_by_index[idx]
                                        func_delta = tc_delta.get("function", {})
                                        if func_delta.get("name"):
                                            tc["function"]["name"] += func_delta["name"]
                                        if func_delta.get("arguments"):
                                            tc["function"]["arguments"] += func_delta["arguments"]
                                        if tc_delta.get("id"):
                                            tc["id"] = tc_delta["id"]
                                    name_so_far = _tool_calls_by_index[idx]["function"]["name"]
                                    if (
                                        name_so_far
                                        and idx not in _tool_call_notified
                                        and tool_call_started is not None
                                    ):
                                        args_so_far = _tool_calls_by_index[idx]["function"]["arguments"]
                                        try:
                                            if tool_call_started(name_so_far, args_so_far):
                                                _tool_call_notified.add(idx)
                                        except Exception:  # noqa: BLE001 - a reporter must not break the stream
                                            _tool_call_notified.add(idx)
                                            self.logger.warning(
                                                "tool_call_started callback failed", exc_info=True
                                            )
                        except json.JSONDecodeError:
                            continue
                    if _stream_usage:
                        _record_prompt_tokens(_stream_usage, model_type, lang, messages, tools)
                    if _reasoning_chars:
                        self.logger.info(f"chat_stream reasoning_content chars={_reasoning_chars}")
                    # On a detected loop the stream was aborted mid-generation,
                    # so the tail buffers must not be flushed (loop content).
                    if not _loop_aborted:
                        # Flush remaining buffer
                        if _stream_buffer:
                            if _thinking_active:
                                # Stream ended inside <|channel|>analysis block (no <|end|>).
                                # Strip opening tag, yield whatever remains.
                                _stream_buffer = re.sub(r"^.*?<\|channel\|>analysis<\|message\|>", "", _stream_buffer)
                            if _stream_buffer:
                                if _reasoning_stream is not None:
                                    filtered = _reasoning_stream.feed(_stream_buffer)
                                    if filtered:
                                        if _loop_guard is not None:
                                            guarded = _loop_guard.feed(filtered)
                                            if guarded:
                                                yield guarded
                                        else:
                                            yield filtered
                                else:
                                    yield _stream_buffer
                        # Flush the reasoning hold-back tail (no more markers coming)
                        if _reasoning_stream is not None:
                            tail = _reasoning_stream.flush()
                            if tail:
                                yield tail
                        # Release the loop-guard hold-back tail (normal stream end).
                        if _loop_guard is not None:
                            guarded_tail = _loop_guard.flush()
                            if guarded_tail:
                                yield guarded_tail
                    # If tool calls were accumulated, yield them as a dict
                    if _tool_calls_by_index:
                        tool_calls = [_tool_calls_by_index[i] for i in sorted(_tool_calls_by_index.keys())]
                        yield {"type": "tool_calls", "tool_calls": tool_calls, "finish_reason": _finish_reason}
                    break  # success, exit retry loop
                except requests.exceptions.Timeout:
                    if attempt < max_retries:
                        self.logger.warning(f"chat_stream timeout on attempt {attempt + 1}, retrying in 2s")
                        time.sleep(2)
                        continue
                    self._record_llama_failure(model_type)
                    yield _tr(
                        "Timeout ({timeout}s) when calling the model. Try increasing timeout in admin panel or simplify your request.",
                        lang,
                        timeout=timeout,
                    )
                except requests.exceptions.ConnectionError:
                    if attempt < max_retries:
                        self.logger.warning(f"chat_stream connection error on attempt {attempt + 1}, retrying in 2s")
                        time.sleep(2)
                        continue
                    self._record_llama_failure(model_type)
                    yield _tr("Could not connect to llama-swap", lang)
                    return
                except Exception as e:
                    if attempt < max_retries:
                        self.logger.warning(f"chat_stream error on attempt {attempt + 1}, retrying in 2s: {e}")
                        time.sleep(2)
                        continue
                    self.logger.error(f"Stream error: {e}")
                    yield f"{_tr('Error', lang)}: {str(e)}"
                    return
        finally:
            if response is not None:
                response.close()

    def get_embeddings(self, texts: list[str], model: str, config: dict, timeout: int) -> list[list[float]] | None:
        base_url = self.get_base_url()
        payload = {"model": model, "input": texts}
        try:
            response = requests.post(f"{base_url}/v1/embeddings", json=payload, timeout=timeout)
            self.logger.info(f"Embedding status={response.status_code}")
            if response.status_code == 200:
                result = response.json()
                data = result.get("data", [])
                data.sort(key=lambda x: x.get("index", 0))
                return [item["embedding"] for item in data]
            self.logger.error(f"Embedding failed: {response.text[:200]}")
            return None
        except Exception as e:
            self.logger.error(f"Embedding error: {e}")
            return None

    def unload_all_models(self) -> bool:
        base_url = self.get_base_url()
        try:
            response = requests.post(f"{base_url}/api/models/unload", timeout=30)
            if response.status_code == 200:
                self.logger.info("llama-swap: models unloaded")
                return True
            return False
        except Exception as e:
            self.logger.error(f"Unload error: {e}")
            return False

    def get_running_models(self) -> list[str]:
        base_url = self.get_base_url()
        try:
            response = requests.get(f"{base_url}/running", timeout=10)
            if response.status_code == 200:
                return response.json().get("running", [])  # type: ignore[no-any-return]
            return []
        except Exception:
            return []


class LlamaCppClient:
    """Client for llama-server/llama-swap via backend pattern."""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.available = False
        self.app = app
        self._active_model_type = None
        self.backend: AbstractLlamaBackend

        backend_type = os.getenv("LLAMACP_BACKEND", "llamacpp")

        if backend_type == "llama-swap":
            self.backend = LlamaSwapBackend(app)
            self.logger.info("Using LlamaSwapBackend")
        else:
            self.backend = DirectLlamaBackend(app)
            self.logger.info("Using DirectLlamaBackend")

        if app:
            self.init_app(app)

    def init_app(self, app):
        self.app = app
        self.check_availability()

    def check_availability(self) -> bool:
        self.available = self.backend.check_availability()
        # If multimodal (the always-resident chat model) is preloaded, mark it as
        # active to skip full ensure_vram on the first request.
        if self.available and self._active_model_type is None:
            try:
                swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
                resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=2)
                if resp.status_code == 200:
                    models = resp.json().get("running", [])
                    from app.model_config import get_model_config

                    config = get_model_config("multimodal")
                    model_name = config.get("model_name", "") if config else ""
                    if model_name and any(model_name in m.get("cmd", "") for m in models):
                        self._active_model_type = "multimodal"
                        self.logger.info("check_availability: multimodal model preloaded, marked as active")
            except Exception:
                pass
        if self.available:
            self.logger.info(f"LLM backend available at {self.backend.get_base_url()}")
        else:
            self.logger.warning(f"LLM backend unavailable at {self.backend.get_base_url()}")
        return self.available  # type: ignore[no-any-return]

    def _translate(self, key: str, lang: str = "ru", **kwargs) -> str:
        with current_app.app_context(), force_locale(lang):
            return _(key, **kwargs)  # type: ignore[no-any-return]

    def _validate_prompt(self, messages: list[dict], model_type: str, lang: str) -> str | None:
        config = get_model_config(model_type)
        if not config:
            return None

        max_context = config.get("context_length", 32768)
        hard_limit = int(max_context * 0.95)

        total_tokens = 0
        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, str):
                total_tokens += estimate_tokens(content, model_type, lang)
            elif isinstance(content, list):
                for part in content:
                    if part.get("type") == "text":
                        total_tokens += estimate_tokens(part.get("text", ""), model_type, lang)
                    elif part.get("type") == "image_url":
                        # Vision models tokenize images into many more tokens than
                        # a naive estimate. Qwen3VL uses dynamic tiling which can
                        # produce thousands of vision tokens per image.
                        total_tokens += 4096

        if total_tokens > hard_limit:
            return self._translate("Request too long, please shorten the request", lang)
        return None

    def reset_active_model(self):
        """Invalidate cached active model type when model is unloaded externally."""
        self._active_model_type = None

    def _ensure_vram(self, model_type: str) -> bool:
        """Ensure enough VRAM before a model call.

        Hybrid strategy:
        - For multimodal (always-resident chat model): skip if already active
        - For other types: stateless /running check (safe across workers, ~300ms)
        - Fallback: full unload + reload via ResourceManager
        """
        # === Multimodal skip: multimodal is the router+chat model. When active,
        #     same instance serves router→response without unload/reload ===
        if model_type == "multimodal" and self._active_model_type == "multimodal":
            # Quick sanity check: the model is loaded AND on the card. "Loaded" is
            # not enough — a model llama.cpp could not fit keeps its weights in
            # RAM and answers at a tenth of the speed. The check reads the card at
            # most once a minute, so a chat turn does not pay for it.
            entry = None
            try:
                swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
                resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=2)
                if resp.status_code == 200:
                    models = resp.json().get("running", [])
                    config = get_model_config("multimodal")
                    model_name = config.get("model_name", "") if config else ""
                    entry = next((m for m in models if model_name and model_name in m.get("cmd", "")), None)
                    if entry is not None and self._placement_ok("multimodal", entry):
                        self.logger.debug("VRAM skip: multimodal model already active")
                        return True
            except Exception:
                pass
            # Unloaded externally, or unloaded now because its weights were in
            # RAM — either way the next step has to load it again.
            self.logger.debug("VRAM skip failed: multimodal is not usable as loaded — full reload needed")
            self._active_model_type = None

        # === Stateless check: verify model is loaded via llama-swap + platform ===
        try:
            swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
            resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=3)
            if resp.status_code == 200:
                models = resp.json().get("running", [])
                if len(models) == 1:
                    config = get_model_config(model_type)
                    model_name = config.get("model_name", "") if config else ""
                    if model_name and model_name in models[0].get("cmd", ""):
                        from app.platform_detect import query_free_vram_mb
                        from app.resource_manager import get_resource_manager

                        rm = get_resource_manager()
                        free = query_free_vram_mb(rm.hardware.platform)
                        if free is not None:
                            needed = rm.get_vram_needed_mb(model_type)
                            if free >= needed and self._placement_ok(model_type, models[0]):
                                self._active_model_type = model_type
                                self.logger.debug(
                                    f"VRAM skip: {model_type} already loaded, {free}MB free >= {needed}MB needed"
                                )
                                return True
        except Exception:
            pass

        # === Full ensure_vram: unload + poll ===
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        ok = rm.ensure_vram_for(model_type)
        if ok:
            self._active_model_type = model_type
        else:
            self._active_model_type = None
        return ok

    def _placement_ok(self, model_type: str, entry: dict) -> bool:
        """False when the resident model was unloaded because it was not on the card."""
        from app.resource_manager import get_resource_manager

        if get_resource_manager().resident_placement_ok(model_type, entry):
            return True
        self.logger.info(
            f"{model_type}: the resident model had its weights in RAM — unloaded so the next "
            "request loads it on the card"
        )
        return False

    def chat(
        self,
        messages: list[dict],
        model_type: str = "multimodal",
        lang: str = "ru",
        validate: bool = True,
        tools: list[dict] | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        tool_choice: str | None = None,
    ) -> str | dict[str, Any]:
        if validate:
            error = self._validate_prompt(messages, model_type, lang)
            if error:
                return error

        if not self._ensure_vram(model_type):
            return _tr("GPU memory unavailable. Please try again.", lang)

        config = get_model_config(model_type)
        if not config:
            return self._translate("Model configuration missing", lang)

        model = config.get("model_name")
        if not model:
            return self._translate("Model for {model_type} not configured", lang, model_type=model_type)

        timeout = config.get("timeout", 300)
        return self.backend.chat(
            messages,
            model,
            config,
            timeout,
            lang,
            model_type=model_type,
            tools=tools,
            temperature=temperature,
            response_format=response_format,
            tool_choice=tool_choice,
        )

    def chat_stream(
        self,
        messages: list[dict],
        model_type: str = "multimodal",
        lang: str = "ru",
        validate: bool = True,
        tools: list[dict] | None = None,
        temperature: float | None = None,
        ensure_vram: bool = True,
        status_callback: Callable[[str], None] | None = None,
        tool_choice: str | None = None,
        tool_call_started: Callable[[str, str], bool] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> Generator[str | dict[str, Any]]:
        if validate:
            error = self._validate_prompt(messages, model_type, lang)
            if error:
                yield error
                return

        if ensure_vram and not self._ensure_vram(model_type):
            yield _tr("GPU memory unavailable. Please try again.", lang)
            return

        config = get_model_config(model_type)
        if not config:
            yield self._translate("Model configuration missing", lang)
            return

        model = config.get("model_name")
        if not model:
            yield self._translate("Model for {model_type} not configured", lang, model_type=model_type)
            return

        timeout = config.get("timeout", 600)
        stream_kwargs: dict[str, Any] = {
            "model_type": model_type,
            "tools": tools,
            "temperature": temperature,
            "status_callback": status_callback,
            "tool_choice": tool_choice,
            "tool_call_started": tool_call_started,
        }
        if stop_check is not None:
            stream_kwargs["stop_check"] = stop_check
        yield from self.backend.chat_stream(
            messages,
            model,
            config,
            timeout,
            lang,
            **stream_kwargs,
        )

    def chat_with_image(self, text: str, image_base64: str, model_type: str = "multimodal", lang: str = "ru") -> str:
        image_content = image_base64 if image_base64.startswith("data:") else f"data:image/jpeg;base64,{image_base64}"

        messages = [
            {
                "role": "user",
                "content": [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": image_content}}],
            }
        ]
        return self.chat(messages, model_type=model_type, lang=lang)  # type: ignore[return-value]

    @staticmethod
    def _image_url_parts(images: list[str]) -> list[dict[str, Any]]:
        """Build one image_url content part per image, adding the data-URL
        prefix where missing. llama-server (build b10991) accepts several
        image_url parts in one message — mtmd renders each of them."""
        parts: list[dict[str, Any]] = []
        for image in images:
            url = image if image.startswith("data:") else f"data:image/jpeg;base64,{image}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
        return parts

    def chat_with_images(self, text: str, images: list[str], model_type: str = "multimodal", lang: str = "ru") -> str:
        """Send text together with several images in ONE user message."""
        content: list[dict[str, Any]] = [{"type": "text", "text": text}, *self._image_url_parts(images)]
        messages = [{"role": "user", "content": content}]
        return self.chat(messages, model_type=model_type, lang=lang)  # type: ignore[return-value]

    def chat_with_images_stream(
        self, text: str, images: list[str], model_type: str = "multimodal", lang: str = "ru"
    ) -> Generator[str]:
        """Streaming variant of chat_with_images."""
        content: list[dict[str, Any]] = [{"type": "text", "text": text}, *self._image_url_parts(images)]
        messages = [{"role": "user", "content": content}]
        yield from self.chat_stream(messages, model_type=model_type, lang=lang, ensure_vram=False)  # type: ignore[misc]

    def chat_with_image_stream(
        self, text: str, image_base64: str, model_type: str = "multimodal", lang: str = "ru"
    ) -> Generator[str]:
        """Streaming variant of chat_with_image."""
        yield from self.chat_with_images_stream(text, [image_base64], model_type=model_type, lang=lang)

    def get_embeddings(
        self, texts: list[str], model_type: str = "embedding", lang: str = "ru"
    ) -> list[list[float]] | None:
        self.logger.info(f"get_embeddings called with {len(texts)} texts, model_type={model_type}")
        config = get_model_config(model_type)
        if not config:
            self.logger.error(f"get_embeddings: no config for {model_type}")
            return None

        # Use model_type (module name like 'embedding') as model identifier for llama-swap
        # This maps to the 'id' field in llama-swap config
        model = model_type
        if not model:
            return None

        # Embeddings used to rely on llama-swap's group swap to make room; with
        # co-residency the group no longer evicts, so the embedding load goes
        # through the same measured decision as every other model call.
        if not self._ensure_vram(model_type):
            self.logger.warning("get_embeddings: VRAM unavailable for the embedding model")
            return None

        timeout = config.get("timeout", 120)
        self.logger.info(f"get_embeddings: calling backend with model={model}")
        result = self.backend.get_embeddings(texts, model, config, timeout)
        self.logger.info(f"get_embeddings: result type={type(result)}, len={len(result) if result else None}")
        return result  # type: ignore[no-any-return]

    def call(
        self,
        messages: list[dict],
        model_type: str = "multimodal",
        stream: bool = False,
        lang: str = "ru",
        validate: bool = True,
        tools: list[dict] | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        tool_choice: str | None = None,
    ) -> str | dict[str, Any] | Generator[str | dict[str, Any]]:
        if stream:
            return self.chat_stream(
                messages,
                model_type=model_type,
                lang=lang,
                validate=validate,
                tools=tools,
                temperature=temperature,
                tool_choice=tool_choice,
            )
        return self.chat(
            messages,
            model_type=model_type,
            lang=lang,
            validate=validate,
            tools=tools,
            temperature=temperature,
            response_format=response_format,
            tool_choice=tool_choice,
        )

    def unload_all_models(self) -> bool:
        return self.backend.unload_all_models()

    def get_running_models(self) -> list[str]:
        return self.backend.get_running_models()
