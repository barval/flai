# tests/test_llamacpp_client.py
"""Tests for LlamaCppClient error handling.

Verifies that:
- `_format_user_error` always returns strings starting with "⚠️ "
- llama.cpp error messages are extracted from the JSON body (e.g. "Failed to load image")
- Direct chat/chat_stream with HTTP 400 yields "⚠️ Failed to load image or audio file"
  (not a generic "HTTP error 400")
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from app.llamacpp_client import (
    _extract_error_message,
    _format_user_error,
)


@pytest.fixture(autouse=True)
def _no_degrade_on_failure(monkeypatch):
    """The streaming tests mock HTTP; on a CPU deployment a failed attempt
    degrades the model and posts an unload, which inflates the request count
    (measured 2026-12-07 on the lenovo CPU install). These tests exercise the
    stream, not degradation."""
    monkeypatch.setattr("app.llamacpp_client.LlamaSwapBackend._degrade_model_if_needed", lambda self, model_type: None)


class TestReasoningStreamFilter:
    """Incremental plain-text reasoning strip for reasoning-model streams."""

    def _stream(self, text, step=50, hold=500):
        from app.llamacpp_client import _ReasoningStreamFilter

        f = _ReasoningStreamFilter(hold=hold)
        parts = []
        for i in range(0, len(text), step):
            out = f.feed(text[i : i + step])
            if out:
                parts.append(out)
        tail = f.flush()
        if tail:
            parts.append(tail)
        return "".join(parts)

    def test_clean_answer_passes_through_unchanged(self):
        """Healthy deepseek-split path: content has no markers → exact copy."""
        answer = "Просто исправь страницу, вот готовый код: <div>ok</div>"
        assert self._stream(answer) == answer

    def test_leaked_cot_is_stripped(self):
        """Plain-text CoT with markers before the answer is stripped."""
        cot = (
            "Let me review the user request carefully. "
            "The user asked us to fix the white screen issue. "
            "We must output only corrected HTML file content. "
            "Final Answer: <div>fixed</div> this is the answer to show"
        )
        result = self._stream(cot)
        assert "Let me review" not in result
        assert "The user asked" not in result
        assert "<div>fixed</div>" in result

    def test_long_reasoning_between_markers_held_back(self):
        """Reasoning chunks between markers are not streamed out early."""
        reasoning = "I should check the requirements. " * 3
        answer = "The answer to display starts here and continues for a while."
        full = reasoning + answer
        result = self._stream(full)
        assert "The answer to display" in result
        assert reasoning not in result

    def test_no_retraction_after_emit(self):
        """Emitted prefix never shortens — no flicker."""
        from app.llamacpp_client import _ReasoningStreamFilter

        f = _ReasoningStreamFilter(hold=50)
        emitted = ""
        text = (
            "Let me think about this. The user asked something. "
            + "x" * 300
            + "This is the real answer now. "
            + "x" * 200
        )
        for i in range(0, len(text), 30):
            out = f.feed(text[i : i + 30])
            if out:
                emitted += out
            # Once text is emitted, the current candidate (stripped buffer)
            # must always START with what we already emitted.
            from app.llamacpp_client import _strip_generic_reasoning

            candidate = _strip_generic_reasoning(f._buf)
            assert candidate.startswith(emitted)  # no retraction
        f.flush()

    def test_marker_inside_the_answer_does_not_splice_it(self):
        """A marker phrase in the answer body must not drop buffered text.

        Regression (2026-10-16): the filter moved ``start`` forward to the last
        marker, permanently discarding the text buffered between ``_emitted``
        and that marker, so the streamed answer came out spliced.
        """
        cot = "Let me think about this. "
        answer = "first part of the answer. " * 10 + "Review the columns. " + "second part of the answer. " * 10
        text = cot + answer
        out = self._stream(text, step=20, hold=100)
        assert text.endswith(out), "the stream must stay a contiguous suffix of the reply"
        assert "first part of the answer." in out
        assert "second part of the answer." in out

    def test_json_answer_is_streamed_unchanged(self):
        """A serialized answer full of marker phrases survives the stream intact.

        Regression (2026-10-16): the task-plan JSON carried "Analyze attached
        images…" / "Identify commonalities…" in its title and goals; the marker
        strip spliced it and the planner reported an unreadable plan.
        """
        plan = (
            '{"title": "Analyze attached images for similarities and differences", "steps": ['
            '{"seq": 1, "goal": "Extract a detailed description of everything visible plus all text '
            'in aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png.", "tool": "vision", '
            '"checkpoint_criteria": "described.", "user_input_expected": false}, '
            '{"seq": 2, "goal": "Identify commonalities and differences between the four images", '
            '"tool": "llm", "checkpoint_criteria": "compared.", "user_input_expected": false}]}'
        )
        assert self._stream(plan, step=7) == plan


class TestStripGenericReasoningStructured:
    """The non-stream twin must never cut a structured (serialized) answer."""

    def test_json_answer_is_returned_unchanged(self):
        from app.llamacpp_client import _strip_generic_reasoning

        plan = (
            '{"title": "Analyze attached images for similarities and differences", "steps": ['
            '{"goal": "Identify commonalities and differences between the four images", '
            '"tool": "llm", "checkpoint_criteria": "compared."}]}'
        )
        assert _strip_generic_reasoning(plan) == plan

    def test_fenced_json_answer_is_returned_unchanged(self):
        from app.llamacpp_client import _strip_generic_reasoning

        fenced = (
            '```json\n{"verdict": true, "explanation": "Analyze the chart. Review the columns and the '
            'legend — they agree with each other across all four files."}\n```'
        )
        assert _strip_generic_reasoning(fenced) == fenced

    def test_plain_text_cot_is_still_stripped(self):
        from app.llamacpp_client import _strip_generic_reasoning

        cot = (
            "Let me review the user request carefully. "
            "The user asked to fix the white screen. "
            "Final Answer: here is the corrected page that the user sees — it replaces the empty white "
            "screen the user reported and it renders the whole application correctly after the fix lands."
        )
        out = _strip_generic_reasoning(cot)
        assert "Let me review" not in out
        assert "here is the corrected page" in out

    def test_english_greeting_capability_list_is_not_stripped(self):
        """A normal greeting with capability bullets must survive the strip.

        Regression (2026-12-23): verbs like "Analyze documents" and "Plan tasks"
        were treated as leaked chain-of-thought markers, so the greeting was cut
        down to the tail after the last marker.
        """
        from app.llamacpp_client import _strip_generic_reasoning

        greeting = (
            "Hello! I'm FLAI, a self-hosted AI assistant that runs on your own hardware. "
            "I can help you with many tasks:\n"
            "- Analyze your documents and extract key facts from them\n"
            "- Review code and explain what it does in plain language\n"
            "- Plan your tasks and set reminders for later\n"
            "- Check facts on the web and summarize the results for you\n"
            "Let me know which of these sounds useful and we can get started right away on your first request."
        )
        assert _strip_generic_reasoning(greeting) == greeting

    def test_line_heading_reasoning_markers_are_still_stripped(self):
        """Line-anchored reasoning headings with a colon still count as CoT."""
        from app.llamacpp_client import _strip_generic_reasoning

        cot = (
            "Analyze the user's request: they want a short summary of the report.\n"
            "Final Answer: the report shows steady growth across all four regions and the outlook is stable."
        )
        out = _strip_generic_reasoning(cot)
        assert "Analyze the user's request" not in out
        assert out.startswith("the report shows steady growth")


class TestEnglishMetaPreamble:
    """Measured 2026-12-06: the universal model sometimes opens an answer with
    narration about the request instead of the answer itself. The first sentence
    is removed; the real answer stays."""

    def test_the_user_is_asking_preamble_is_stripped(self):
        from app.llamacpp_client import _strip_generic_reasoning

        text = (
            "The user is asking about a place name that doesn't exactly match any known city. "
            "There is no city called Mglinov; the closest real place is Muglinov in Ostrava."
        )
        out = _strip_generic_reasoning(text)
        assert not out.startswith("The user")
        assert "Mglinov" in out and "Muglinov" in out

    def test_the_users_request_preamble_is_stripped(self):
        from app.llamacpp_client import _strip_generic_reasoning

        text = (
            "The user's request is ambiguous — they asked me to create a JSON file with project "
            "settings, but the content of those settings isn't specified. I created a minimal structure."
        )
        out = _strip_generic_reasoning(text)
        assert not out.startswith("The user")
        assert "minimal structure" in out

    def test_an_answer_that_mentions_the_user_is_kept(self):
        from app.llamacpp_client import _strip_generic_reasoning

        text = "The user guide explains how to reset the device. Follow its steps in order."
        assert _strip_generic_reasoning(text) == text


class TestExtractErrorMessage:
    """Pure-function tests for _extract_error_message."""

    def test_extracts_message_from_nested_error(self):
        resp = MagicMock()
        resp.json.return_value = {"error": {"code": 400, "message": "Failed to load image or audio file"}}
        resp.text = json.dumps(resp.json.return_value)
        assert _extract_error_message(resp) == "Failed to load image or audio file"

    def test_extracts_message_from_flat_error(self):
        resp = MagicMock()
        resp.json.return_value = {"error": "something went wrong"}
        resp.text = json.dumps(resp.json.return_value)
        assert _extract_error_message(resp) == "something went wrong"

    def test_falls_back_to_raw_text_on_invalid_json(self):
        resp = MagicMock()
        resp.json.side_effect = ValueError("not json")
        resp.text = "<html>500 Internal Server Error</html>"
        assert _extract_error_message(resp) == "<html>500 Internal Server Error</html>"

    def test_falls_back_when_error_field_missing(self):
        resp = MagicMock()
        resp.json.return_value = {"choices": []}
        resp.text = json.dumps(resp.json.return_value)
        assert _extract_error_message(resp) == json.dumps({"choices": []})

    def test_handles_empty_text(self):
        """Empty body returns empty string; the caller (e.g. _format_user_error)
        is responsible for falling back to a generic 'HTTP error' message."""
        resp = MagicMock()
        resp.json.side_effect = Exception("no body")
        resp.text = ""
        assert _extract_error_message(resp) == ""


class TestFormatUserError:
    """Pure-function tests for _format_user_error."""

    def test_starts_with_warning_prefix(self):
        resp = MagicMock()
        resp.json.return_value = {"error": {"message": "Failed to load image"}}
        resp.text = json.dumps(resp.json.return_value)
        out = _format_user_error(resp, "en")
        assert out.startswith("⚠️ ")
        assert "Failed to load image" in out

    def test_does_not_double_prefix(self):
        """If the extracted message already starts with ⚠️, don't add it again."""
        resp = MagicMock()
        resp.json.return_value = {"error": {"message": "⚠️ already prefixed"}}
        resp.text = json.dumps(resp.json.return_value)
        out = _format_user_error(resp, "en")
        # Should be exactly one "⚠️ " prefix
        assert out.count("⚠️") == 1
        assert out == "⚠️ already prefixed"

    def test_falls_back_to_translated_generic(self):
        """When extraction yields nothing, use translated generic fallback."""
        resp = MagicMock()
        resp.status_code = 502
        resp.json.side_effect = Exception("no body")
        resp.text = ""
        out = _format_user_error(resp, "ru")
        assert out.startswith("⚠️ ")
        # Russian generic fallback contains "HTTP" and the status code
        assert "502" in out

    def test_failed_to_load_image_is_translated(self, test_app):
        """The llama-server 'Failed to load image or audio file' error must be
        mapped to a localized message, not passed through raw in Russian (the
        multi-image fallback final step sends an empty image → HTTP 400)."""
        from app.llamacpp_client import _translate_llama_swap_error

        raw = "Failed to load image or audio file"
        with test_app.app_context():
            out = _translate_llama_swap_error(raw, "ru")
        assert out != raw
        # Must not contain the raw English phrase; ru output should carry Cyrillic.
        assert "Failed to load image or audio file" not in out

    def test_no_router_for_requested_model_is_translated(self, test_app):
        """The llama-swap 'no router for requested model' error must be mapped
        to a localized message — after a watchdog run dropped multimodal from
        the generated config, the raw English error reached the user in a
        Russian profile (incident 2026-10-09)."""
        from app.llamacpp_client import _translate_llama_swap_error

        raw = "no router for requested model"
        with test_app.app_context():
            out = _translate_llama_swap_error(raw, "ru")
        assert out != raw
        assert "no router for requested model" not in out
        # Russian output should carry Cyrillic.
        assert sum(1 for ch in out if ord(ch) > 127) > 0


class TestChatStreamYieldsWarningPrefix:
    """Integration: LlamaSwapBackend.chat_stream yields ⚠️-prefixed error on HTTP 400."""

    def test_chat_stream_http_400_yields_warning_prefix(self):
        with patch("app.llamacpp_client.requests.post") as mock_post:
            mock_response = MagicMock()
            mock_response.status_code = 400
            mock_response.json.return_value = {
                "error": {
                    "code": 400,
                    "message": "Failed to load image or audio file",
                    "type": "invalid_request_error",
                }
            }
            mock_response.text = json.dumps(mock_response.json.return_value)
            mock_post.return_value = mock_response

            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                gen = backend.chat_stream(
                    [{"role": "user", "content": "test"}],
                    model="multimodal",
                    config={"temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
                    timeout=120,
                    lang="en",
                    model_type="multimodal",
                )
                tokens = list(gen)

        assert len(tokens) == 1
        assert tokens[0].startswith("⚠️")
        assert "Failed to load image" in tokens[0]

    def test_chat_stream_502_yields_warning_prefix(self):
        with patch("app.llamacpp_client.requests.post") as mock_post:
            mock_response = MagicMock()
            mock_response.status_code = 502
            mock_response.json.return_value = {"error": "Bad Gateway"}
            mock_response.text = json.dumps(mock_response.json.return_value)
            mock_post.return_value = mock_response

            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                gen = backend.chat_stream(
                    [{"role": "user", "content": "test"}],
                    model="multimodal",
                    config={"temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
                    timeout=120,
                    lang="en",
                    model_type="multimodal",
                )
                tokens = list(gen)

        assert len(tokens) == 1
        assert tokens[0].startswith("⚠️")
        assert "Bad Gateway" in tokens[0]

    def test_chat_stream_image_load_400_retries_once(self):
        """HTTP 400 with 'Failed to load image' triggers a 3s retry, then yields ⚠️."""
        with (
            patch("app.llamacpp_client.requests.post") as mock_post,
            patch("app.llamacpp_client.time.sleep") as mock_sleep,
        ):
            mock_response = MagicMock()
            mock_response.status_code = 400
            mock_response.json.return_value = {"error": {"message": "Failed to load image or audio file"}}
            mock_response.text = json.dumps(mock_response.json.return_value)
            mock_post.return_value = mock_response

            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                gen = backend.chat_stream(
                    [{"role": "user", "content": "test"}],
                    model="multimodal",
                    config={"temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
                    timeout=120,
                    lang="en",
                    model_type="multimodal",
                )
                tokens = list(gen)

        # 1st attempt fails, 1s sleep, 2nd attempt fails, then yields ⚠️
        assert mock_post.call_count == 2
        assert mock_sleep.called
        assert any(call[0][0] == 1 for call in mock_sleep.call_args_list)
        assert len(tokens) == 1
        assert tokens[0].startswith("⚠️")

    def test_chat_stream_non_image_400_does_not_retry(self):
        """HTTP 400 WITHOUT 'Failed to load image' does NOT trigger a retry."""
        with (
            patch("app.llamacpp_client.requests.post") as mock_post,
            patch("app.llamacpp_client.time.sleep") as mock_sleep,
        ):
            mock_response = MagicMock()
            mock_response.status_code = 400
            mock_response.json.return_value = {"error": {"message": "Invalid request body"}}
            mock_response.text = json.dumps(mock_response.json.return_value)
            mock_post.return_value = mock_response

            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                gen = backend.chat_stream(
                    [{"role": "user", "content": "test"}],
                    model="multimodal",
                    config={"temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
                    timeout=120,
                    lang="en",
                    model_type="multimodal",
                )
                tokens = list(gen)

        # Only 1 attempt, no retry
        assert mock_post.call_count == 1
        assert not mock_sleep.called
        assert len(tokens) == 1
        assert tokens[0].startswith("⚠️")
        assert "Invalid request body" in tokens[0]


class TestAdaptiveHold:
    """Slow streams (CPU) must not buffer the whole answer behind the hold-back.

    Regression: on a CPU box (~1.6 tok/s) typical reasoning answers (600-1400
    chars) never exceed the 1500-char loop-guard hold during generation, so
    the entire response arrived as one block after generation finished.
    The hold must shrink adaptively while generation is still running.
    """

    def test_loop_guard_shrinks_hold_when_stream_is_slow(self):
        """Feeding text slowly (many small feeds) must release a prefix."""
        from app.llamacpp_client import _LoopGuard

        g = _LoopGuard()
        # 300 feeds of 2 chars = 600 chars total, well under the 1500 hold.
        # The adaptive shrink must open the window long before the end.
        released = 0
        for _ in range(0, 600, 2):
            out = g.feed("ab")
            released += len(out)
        assert released > 0, "nothing streamed for a 600-char slow answer"

    def test_loop_guard_keeps_hold_for_fast_streams(self):
        """A few big chunks (fast GPU stream) keep the full hold-back."""
        from app.llamacpp_client import _LoopGuard

        g = _LoopGuard()
        # 1400 chars in 2 large chunks: still under hold, must hold everything.
        out = g.feed("x" * 700) + g.feed("x" * 700)
        assert out == ""

    def test_loop_guard_still_detects_loop(self):
        """Loop detection keeps working after the hold has shrunk."""
        from app.llamacpp_client import _LoopGuard

        g = _LoopGuard()
        block = "Повторяющийся блок текста для проверки петли. " * 20  # > 3x window
        emitted = g.feed(block[:200])
        for i in range(200, len(block), 10):
            emitted += g.feed(block[i : i + 10])
            if g.loop_detected:
                break
        assert g.loop_detected
        # The emitted prefix must be shorter than the full block (loop tail
        # retracted), proving detection still fires with a shrunk hold.
        assert len(emitted) < len(block)

    def test_loop_guard_hold_floor(self):
        """The shrunk hold never goes below the floor (300 chars)."""
        from app.llamacpp_client import _LoopGuard

        g = _LoopGuard()
        # Many tiny feeds: after adaptive shrink (floor=300), a 250-char
        # answer must still be held entirely; and at floor the limit is
        # len(buf) - 300, so 250 chars emit nothing.
        released = 0
        for _ in range(125):
            released += len(g.feed("ab"))
        assert released == 0, "250 chars must stay behind the floor hold"

    def test_reasoning_filter_shrinks_hold_when_stream_is_slow(self):
        """_ReasoningStreamFilter with markers must stream on slow feeds too."""
        from app.llamacpp_client import _ReasoningStreamFilter

        f = _ReasoningStreamFilter()
        marker = "The user asked something. "
        # Slow stream: marker + 900 chars of answer in 2-char feeds.
        text = marker + "y" * 900
        released = 0
        for i in range(0, len(text), 2):
            released += len(f.feed(text[i : i + 2]))
        released += len(f.flush())
        assert released >= 900, "answer must stream out on a slow feed"
        assert "y" * 100 in text  # sanity


class TestChatStreamReasoningTailFlush:
    """The loop-guard hold-back tail must be flushed on a clean reasoning stream.

    Regression: LlamaSwapBackend used to flush _ReasoningStreamFilter but not
    _LoopGuard, silently dropping the last ~1500 chars (or the whole answer when
    it was shorter than the hold) on every clean reasoning response.
    """

    def _sse_lines(self, chunks):
        for chunk in chunks:
            yield f"data: {json.dumps(chunk)}\n\n".encode()
        yield b"data: [DONE]\n\n"

    def _run_chat_stream(self, chunks):
        from app.llamacpp_client import LlamaSwapBackend

        with patch("app.llamacpp_client.requests.post") as mock_post:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.iter_lines.return_value = self._sse_lines(chunks)
            mock_post.return_value = mock_response

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                gen = backend.chat_stream(
                    [{"role": "user", "content": "test"}],
                    model="reasoning",
                    config={
                        "temperature": 0.7,
                        "top_p": 0.9,
                        "repeat_penalty": 1.6,
                        "context_length": 4096,
                    },
                    timeout=120,
                    lang="en",
                    model_type="reasoning",
                )
                return [t for t in gen if isinstance(t, str)]

    def test_short_answer_is_not_dropped(self):
        """A clean answer shorter than the loop hold must arrive in full."""
        answer = "Выводы из предоставленных данных: краткий ответ модели"
        tokens = self._run_chat_stream([{"choices": [{"delta": {"content": answer, "reasoning_content": None}}]}])
        joined = "".join(tokens)
        assert answer in joined

    def test_long_answer_tail_is_kept(self):
        """A long answer must not lose its trailing hold-back tail."""
        answer = " ".join(
            f"Новость №{i}: компания {chr(65 + i % 26)} объявила о выпуске {i}-го по счёту отчёта. " for i in range(60)
        )
        tokens = self._run_chat_stream([{"choices": [{"delta": {"content": answer, "reasoning_content": None}}]}])
        joined = "".join(tokens)
        assert joined == answer
        assert answer[-50:] in joined


class TestErrorSizeAndToolCallFallback:
    """The live failure of 2026-11-18: a malformed tool call returned 76 KB of JSON."""

    def _response(self, status, payload):
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = payload
        resp.text = json.dumps(payload)
        return resp

    def test_a_huge_server_message_becomes_one_short_sentence(self):
        huge = "x" * 70000
        resp = self._response(500, {"error": {"code": 500, "message": huge}})

        out = _format_user_error(resp, "ru")

        assert out.startswith("⚠️ ")
        assert len(out) <= 300
        assert out.endswith("…")

    def test_a_malformed_tool_call_is_translated_not_dumped(self, test_app):
        from app.llamacpp_client import _translate_llama_swap_error

        message = (
            "Failed to parse tool call arguments as JSON: [json.exception.parse_error.101] "
            "parse error at line 1, column 85156: syntax error while parsing value"
        )

        out = _translate_llama_swap_error(message, "ru")

        assert "85156" not in out
        assert "tool call" in out.lower() or "инструмент" in out.lower()

    def test_the_generation_is_bounded(self):
        with patch("app.llamacpp_client.requests.post") as mock_post:
            mock_post.return_value = self._response(500, {"error": {"message": "boom"}})
            from app.llamacpp_client import MAX_STREAM_TOKENS, LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                list(
                    backend.chat_stream(
                        [{"role": "user", "content": "test"}],
                        model="m",
                        config={"context_length": 24576},
                        timeout=60,
                        lang="en",
                        model_type="multimodal",
                    )
                )

            sent = mock_post.call_args.kwargs["json"]
            assert sent["max_tokens"] == MAX_STREAM_TOKENS

    def test_a_broken_tool_call_is_retried_with_the_tools(self):
        broken = self._response(
            500,
            {"error": {"code": 500, "message": "Failed to parse tool call arguments as JSON: column 85156"}},
        )
        answer = MagicMock()
        answer.status_code = 200
        answer.iter_lines.return_value = [
            b'data: {"choices":[{"delta":{"content":"ok"}}]}',
            b"data: [DONE]",
        ]

        with patch("app.llamacpp_client.requests.post", side_effect=[broken, answer]) as mock_post:
            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                tokens = list(
                    backend.chat_stream(
                        [{"role": "user", "content": "test"}],
                        model="m",
                        config={"context_length": 24576},
                        timeout=60,
                        lang="en",
                        model_type="multimodal",
                        tools=[{"type": "function", "function": {"name": "t"}}],
                    )
                )

        assert mock_post.call_count == 2
        # The catalogue stays: dropping it answered a document request with an
        # apology instead of the file (measured: a 22 KB call the server refused).
        assert "tools" in mock_post.call_args_list[1].kwargs["json"]
        assert "ok" in "".join(str(token) for token in tokens)

    def test_a_tool_call_broken_twice_falls_back_to_an_answer_without_tools(self):
        broken = self._response(
            500,
            {"error": {"code": 500, "message": "Failed to parse tool call arguments as JSON: column 85156"}},
        )
        answer = MagicMock()
        answer.status_code = 200
        answer.iter_lines.return_value = [
            b'data: {"choices":[{"delta":{"content":"ok"}}]}',
            b"data: [DONE]",
        ]

        with patch("app.llamacpp_client.requests.post", side_effect=[broken, broken, answer]) as mock_post:
            from app.llamacpp_client import LlamaSwapBackend

            backend = LlamaSwapBackend()
            cb = MagicMock()
            cb.can_execute.return_value = True
            with patch.object(backend, "_get_circuit_breaker", return_value=cb):
                list(
                    backend.chat_stream(
                        [{"role": "user", "content": "test"}],
                        model="m",
                        config={"context_length": 24576},
                        timeout=60,
                        lang="en",
                        model_type="multimodal",
                        tools=[{"type": "function", "function": {"name": "t"}}],
                    )
                )

        assert mock_post.call_count == 3
        assert "tools" in mock_post.call_args_list[1].kwargs["json"]
        assert "tools" not in mock_post.call_args_list[2].kwargs["json"]


@pytest.mark.unit
def test_an_oversized_tool_call_names_the_document_limit():
    """A 400 KB document call is rejected by the request parser before the
    writer's 256 KB check; the message must still name the limit (M9)."""
    from app.llamacpp_client import _translate_llama_swap_error

    message = _translate_llama_swap_error("Failed to parse tool call arguments", "en")
    assert "256 KB" in message


@pytest.mark.unit
def test_a_malformed_tool_call_does_not_degrade_the_model():
    """A JSON slip is not a VRAM problem; degrading halves every later answer."""
    from unittest.mock import Mock

    from app.llamacpp_client import LlamaSwapBackend

    backend = object.__new__(LlamaSwapBackend)
    breaker = Mock()
    degrade = Mock()
    backend._get_circuit_breaker = lambda model_type: breaker
    backend._degrade_model_if_needed = degrade

    backend._record_llama_failure("multimodal", degrade=False)

    breaker.record_failure.assert_called_once()
    degrade.assert_not_called()


@pytest.mark.unit
def test_the_http_failure_path_skips_degradation_for_a_malformed_tool_call():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "llamacpp_client.py").read_text(encoding="utf-8")

    assert source.count("degrade=not _tool_call_was_unparsable(response)") == 2
