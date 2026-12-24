# tests/test_queue.py
"""Tests for Redis request queue."""

import hashlib
import hmac
import json
import time
from unittest.mock import MagicMock, Mock, patch

import pytest


def _ready_queue_defaults(redis):
    """The sorted-set half of the ready queue, silent on a Mock client.

    An unset Mock is truthy and not an int: a worker would unpack it as
    (key, member, score) and int() of it raises, so every fixture states the
    empty answer explicitly.
    """
    redis.bzpopmin.return_value = None
    redis.zcard.return_value = 0
    redis.zrange.return_value = []
    redis.zrangebyscore.return_value = []
    redis.zcount.return_value = 0
    redis.zadd.return_value = 1
    redis.zrem.return_value = 1
    redis.incr.return_value = 1
    redis.type.return_value = "none"
    pipe = redis.pipeline.return_value
    if pipe is not None:
        pipe.zadd.return_value = 1
    return redis


@pytest.mark.unit
class TestRedisRequestQueue:
    """Test cases for RedisRequestQueue class."""

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        """Prevent worker threads from starting during tests."""
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        """Create mock Flask app.

        ``_process_single_task`` runs the request inside ``with app.app_context()``
        and its error path reads ``app.modules["base"]`` for the localized text, so
        a bare Mock is not enough: the task would die on the context manager before
        the test could observe anything.
        """
        from contextlib import nullcontext

        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        app.app_context.return_value = nullcontext()
        base = Mock()
        base._ = Mock(side_effect=lambda msg, lang="ru": msg)
        app.modules = {"base": base}
        return app

    @pytest.fixture
    def mock_redis(self):
        """Create mock Redis client."""
        redis = Mock()
        redis.blpop.return_value = None
        redis.llen.return_value = 0
        redis.hlen.return_value = 0
        redis.scard.return_value = 0
        redis.hincrby.return_value = 1
        # Default: nothing is cancelled (a Mock exists() would be truthy and
        # every task would look cancelled to the pre-processing guard).
        redis.exists.return_value = 0
        pipe = Mock()
        pipe.hincrby.return_value = 1
        pipe.execute.return_value = [1, 1]
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    def test_rag_context_keeps_every_retrieved_chunk(self, mock_app, mock_redis):
        """The 15-chunk cap dropped the tail of the retrieved list.

        On a resume those were the current employer and two previous jobs, while
        the assembled context still used only ~12 % of the model window.
        """
        from contextlib import nullcontext

        from app.queue import RedisRequestQueue

        chunks = [
            {"doc_id": "d1", "chunk_index": i, "filename": "cv.pdf", "text": f"chunk {i}"}
            for i in range(20)
        ]
        scores = [0.40 - i * 0.004 for i in range(20)]
        fake_rag = Mock()
        fake_rag.available = True
        fake_rag.search.return_value = (chunks, scores)
        mock_app.modules = {"rag": fake_rag}
        mock_app.config = {**mock_app.config, "RAG_RELEVANCE_THRESHOLD_DEFAULT": 0.3}

        with (
            patch("app.queue.redis.from_url", return_value=mock_redis),
            patch("app.queue.force_locale", lambda *a, **k: nullcontext()),
            patch("flask_babel.gettext", lambda text: text),
        ):
            queue = RedisRequestQueue(mock_app)
            with (
                patch.object(queue, "_requeue_reasoning_task") as requeue,
                patch.object(queue, "_publish_stream_event"),
            ):
                queue._process_rag_task("q", "sess", "user", "ru", "neutral", task={"id": "t"})

        context = requeue.call_args.kwargs["rag_context"]
        assert context.count("[Source: cv.pdf") == 20, "every retrieved chunk belongs in the context"

    def test_serialize_creates_hmac_signature(self, mock_app, mock_redis):
        """Test that _serialize creates proper HMAC signature."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)

            data = {"test": "data", "user_id": "test_user"}
            result = queue._serialize(data)

            # Result should be JSON
            wrapper = json.loads(result)
            assert "data" in wrapper
            assert "sig" in wrapper

            # Verify signature
            expected_sig = hmac.new(
                mock_app.config["SECRET_KEY"].encode("utf-8"), wrapper["data"].encode("utf-8"), hashlib.sha256
            ).hexdigest()
            assert wrapper["sig"] == expected_sig

    def test_deserialize_verifies_signature(self, mock_app, mock_redis):
        """Test that _deserialize verifies HMAC signature."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)

            # Create valid serialized data
            original_data = {"test": "data"}
            serialized = queue._serialize(original_data)

            # Deserialize should work
            result = queue._deserialize(serialized)
            assert result == original_data

    def test_deserialize_rejects_tampered_data(self, mock_app, mock_redis):
        """Test that _deserialize rejects tampered data."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)

            # Create valid serialized data
            serialized = queue._serialize({"test": "data"})
            wrapper = json.loads(serialized)

            # Tamper with data
            wrapper["data"] = json.dumps({"tampered": "data"})
            tampered_serialized = json.dumps(wrapper)

            # Deserialize should return None for tampered data
            result = queue._deserialize(tampered_serialized)
            assert result is None

    def test_get_user_queue_counts_empty(self, mock_app, mock_redis):
        """Test get_user_queue_counts with empty queue."""
        from app.queue import RedisRequestQueue

        mock_redis.llen.return_value = 0

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
            user_count, total_count = queue.get_user_queue_counts("test_user")

            assert user_count == 0
            assert total_count == 0

    def test_add_request_creates_task(self, mock_app, mock_redis):
        """Test that add_request creates and queues a task."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)

            request_id, position = queue.add_request(
                user_id="test_user",
                session_id="test-session-id",
                request_data={"type": "text", "text": "Hello"},
                user_class=2,
                lang="ru",
            )

            # ZADD + HINCRBY should be called atomically via pipeline
            pipe = mock_redis.pipeline.return_value
            assert pipe.zadd.called
            assert pipe.hincrby.called
            assert pipe.execute.called

    def test_processing_ttl_covers_task_timeouts(self, mock_app, mock_redis):
        """processing_ttl must cover the longest configured task timeout (CPU builds).

        Otherwise long image/video tasks outlive the slow_processing_requests hash
        TTL and the lightning bolt disappears from the sidebar mid-task.
        """
        from app.queue import RedisRequestQueue

        mock_app.config.update(
            {
                "QUEUE_MAX_WAIT_TIME": 300,
                "SD_CLI_TIMEOUT": 3600,
                "LLM_TIMEOUT": 600,
                "LTX_VIDEO_TIMEOUT": 600,
                "SD_CPP_TIMEOUT": 1800,
            }
        )

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
            queue._process_request = Mock(return_value={"session_id": "s1"})  # type: ignore[method-assign]
            queue._publish_result_event = Mock()  # type: ignore[method-assign]
            queue._publish_result_event = Mock()  # type: ignore[method-assign]
            queue._ready_for_task = Mock(return_value=True)  # type: ignore[method-assign]
            queue._cleanup_vram_after_task = Mock()  # type: ignore[method-assign]

            task = {"id": "t1", "user_id": "u1", "session_id": "s1", "type": "text", "timestamp": time.time()}
            queue._process_single_task(task, "slow_processing_requests")

        # First expire call is on slow_processing_requests (processing TTL).
        ttl_calls = [c.args[1] for c in mock_redis.expire.call_args_list]
        assert len(ttl_calls) >= 1
        assert (
            ttl_calls[0]
            >= max(
                mock_app.config["SD_CLI_TIMEOUT"],
                mock_app.config["LLM_TIMEOUT"],
                mock_app.config["LTX_VIDEO_TIMEOUT"],
                mock_app.config["SD_CPP_TIMEOUT"],
            )
            + 120
        )

    def test_strip_generic_reasoning_strips_leaked_cot(self, mock_app, mock_redis):
        """Queue safety-net strip removes plain-text CoT leaked into content."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
            leaked = (
                "Let me review the user request carefully. "
                "The user asked to fix the white screen. "
                "Final Answer: here is the corrected HTML file that the user "
                "sees. It must replace the empty white screen the user "
                'reported. <div class="app"><div class="header">FLAI</div>'
                '<div class="content">the app now renders correctly</div>'
                "</div> and there is enough text here."
            )
            result = queue._strip_generic_reasoning(leaked)
            assert "Let me review" not in result
            assert "The user asked" not in result
            assert "here is the corrected HTML" in result

    def test_strip_generic_reasoning_leaves_clean_answer(self, mock_app, mock_redis):
        """Clean answer without reasoning markers passes through unchanged."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
            clean = "Готово, вот исправленный код: <div>ok</div>"
            assert queue._strip_generic_reasoning(clean) == clean


@pytest.mark.unit
class TestWorkerStartGuard:
    """CLI processes must not start queue workers; start_worker is idempotent.

    Regression: `docker exec flai-web flask admin-password ...` loaded the app,
    started fast/slow worker threads (daemon=False), and then hung forever:
    the CLI process silently became a second queue consumer alongside gunicorn,
    stealing tasks (its logs went to the lost docker-exec stdout) and serving
    them with a stale app state — searches returned ⚠️ "0 results" with no
    trace in docker logs.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        """Prevent real worker threads from starting during tests."""
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.hlen.return_value = 0
        return _ready_queue_defaults(redis)

    def test_start_workers_false_does_not_start_worker(self, mock_app, mock_redis):
        """RedisRequestQueue(app, start_workers=False) must not call start_worker()."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app, start_workers=False)
        mock_app.logger.info.assert_any_call("RedisRequestQueue: workers NOT started (CLI/non-server process)")
        assert not hasattr(queue, "_workers_started")

    def test_start_worker_is_idempotent(self, mock_app, mock_redis):
        """A second start_worker() call must not spawn duplicate workers."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app, start_workers=False)
            # Simulate the first start_worker() run (the autouse fixture patched
            # start_worker on the class, so call the internals directly).
            queue._shutdown_event = __import__("threading").Event()
            queue._workers_started = True
            with patch("app.queue.threading.Thread") as thread_cls:
                thread_cls.return_value = Mock()
                # Second call must be a no-op thanks to the _workers_started guard.
                RedisRequestQueue.start_worker(queue)
                assert thread_cls.call_count == 0  # no new threads on retry

    def test_stop_workers_without_start_returns_cleanly(self, mock_app, mock_redis):
        """stop_workers() must not crash when workers were never started (CLI atexit path)."""
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app, start_workers=False)
        assert hasattr(queue, "_shutdown_event")
        queue.stop_workers(timeout=3)  # wsgi.py atexit calls this on CLI exit
        assert not hasattr(queue, "_fast_worker_thread")

    def test_is_cli_process_detects_flask(self):
        """_is_cli_process() is True when argv[0] ends with 'flask'."""
        from app import _is_cli_process

        with patch("app.sys.argv", ["/usr/local/bin/flask", "admin-password", "x"]):
            assert _is_cli_process() is True
        with patch("app.sys.argv", ["/usr/local/bin/gunicorn", "-c", "gunicorn_config.py", "wsgi:app"]):
            assert _is_cli_process() is False
        with patch("app.sys.argv", ["wsgi.py"]):
            assert _is_cli_process() is False


@pytest.mark.unit
class TestMultimodalStageProgress:
    """Multimodal-stream paths must publish task_progress stages.

    Image+text chat and simple chat answered directly by the multimodal model
    previously showed no emoji status / seconds counter while the model was
    working (especially slow on CPU). The stage is emitted up front and the
    frontend auto-removes it on the first stream_token.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        """Prevent worker threads from starting during tests."""
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        pipe = Mock()
        pipe.execute.return_value = []
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    def _make_queue(self, mock_app, mock_redis, base=None, multimodal=None):
        """RedisRequestQueue stub with SSE/result methods mocked away."""
        from app.queue import RedisRequestQueue

        mock_app.modules = {"base": base or Mock(), "multimodal": multimodal or Mock()}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._publish_stream_token = Mock()
        queue._save_and_respond = Mock(return_value={})
        queue._build_error_response = Mock()
        queue._is_task_cancelled = Mock(return_value=False)
        queue._get_model_name = Mock(return_value="test-model")
        return queue

    def test_image_chat_stream_publishes_analyzing_image(self, mock_app, mock_redis):
        """Image+text chat publishes 'analyzing_image' until the first token."""
        multimodal = Mock()
        multimodal.available = True
        multimodal.validate_image.return_value = (True, None)
        multimodal.process_image_with_text_stream = Mock(return_value=iter(["Analyzed image"]))

        queue = self._make_queue(mock_app, mock_redis, multimodal=multimodal)
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        queue._process_image_chat_task_stream(
            task,
            "data:image/png;base64,AAAA",
            "image/png",
            "photo.png",
            "What is in this photo?",
            "s1",
            "2026-09-17 12:00:00",
            "ru",
            "u1",
        )

        queue._publish_stream_event.assert_any_call(task, "task_progress", {"stage": "analyzing_image"})

    def test_image_chat_stream_publishes_stage_without_text(self, mock_app, mock_redis):
        """Image-only chat (no text) also publishes 'analyzing_image'."""
        multimodal = Mock()
        multimodal.available = True
        multimodal.validate_image.return_value = (True, None)
        multimodal.process_image_with_text_stream = Mock(return_value=iter(["Analyzed image"]))

        queue = self._make_queue(mock_app, mock_redis, multimodal=multimodal)
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        queue._process_image_chat_task_stream(
            task,
            "data:image/png;base64,AAAA",
            "image/png",
            "photo.png",
            "",
            "s1",
            "2026-09-17 12:00:00",
            "ru",
            "u1",
        )

        queue._publish_stream_event.assert_any_call(task, "task_progress", {"stage": "analyzing_image"})

    @pytest.mark.requires_db
    def test_chat_with_tools_stream_publishes_thinking(self, mock_app, mock_redis):
        """Streaming simple chat publishes 'reasoning_thinking' before generation."""
        base = Mock()
        base.llamacpp = Mock()
        base.llamacpp.chat_stream = Mock(return_value=iter(["Hello"]))
        base._get_context_for_model.return_value = ""

        queue = self._make_queue(mock_app, mock_redis, base=base)
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        with (
            patch("app.queue.format_prompt", return_value="system"),
            patch("app.queue.get_tool_definitions", return_value=None),
            patch("app.queue.MAX_TOOL_ITERATIONS", 1),
            patch("modules.base.get_style_instruction", return_value=""),
            patch("modules.base.response_language_name", return_value="Russian"),
        ):
            queue._process_chat_with_tools(
                task, "hello", "2026-09-17 12:00:00", "s1", "u1", "ru", "neutral", stream=True
            )

        queue._publish_stream_event.assert_any_call(task, "task_progress", {"stage": "reasoning_thinking"})

    @pytest.mark.requires_db
    def test_chat_with_tools_non_streaming_skips_thinking(self, mock_app, mock_redis):
        """Non-streaming chat must NOT publish a progress stage (no removal event)."""
        base = Mock()
        base.llamacpp = Mock()
        base.llamacpp.chat.return_value = "Hello"
        base._get_context_for_model.return_value = ""

        queue = self._make_queue(mock_app, mock_redis, base=base)
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        with (
            patch("app.queue.format_prompt", return_value="system"),
            patch("app.queue.get_tool_definitions", return_value=None),
            patch("app.queue.MAX_TOOL_ITERATIONS", 1),
            patch("modules.base.get_style_instruction", return_value=""),
            patch("modules.base.response_language_name", return_value="Russian"),
        ):
            queue._process_chat_with_tools(
                task, "hello", "2026-09-17 12:00:00", "s1", "u1", "ru", "neutral", stream=False
            )

        events = [call.args[1] for call in queue._publish_stream_event.call_args_list]
        assert "context_usage" in events, "the badge is filled after a non-streaming answer"
        assert not any(event in ("task_progress", "reasoning_thinking") for event in events)


@pytest.mark.unit
class TestReasoningWebRouting:
    """The reasoning_web action enriches a reasoning answer with a web search.

    The router may classify a complex follow-up that also needs fresh internet
    data as [-REASONING-WEB-]; such a request reuses the search pipeline
    (SearXNG on the fast worker) and then reasons over the collected results,
    preserving the session history. A degraded search falls back to plain
    reasoning instead of hard-failing.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        """Prevent worker threads from starting during tests."""
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        pipe = Mock()
        pipe.execute.return_value = []
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    def _make_queue(self, mock_app, mock_redis, router_result):
        from app.queue import RedisRequestQueue

        base = Mock()
        base.process_message.return_value = router_result
        mock_app.modules = {"base": base}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._build_error_response = Mock(return_value={"error": "⚠️ boom"})
        queue._save_and_respond = Mock(return_value={})
        queue._get_model_name = Mock(return_value="test-model")
        queue._process_chat_with_tools = Mock(return_value={})
        queue._process_search_task = Mock(return_value={"status": "queued"})
        queue._requeue_reasoning_task = Mock(return_value={"status": "queued"})
        return queue

    def test_reasoning_web_routes_through_search(self, mock_app, mock_redis):
        """reasoning_web runs the web-search pipeline (which requeues reasoning)."""
        queue = self._make_queue(
            mock_app,
            mock_redis,
            {"action": "reasoning_web", "query": "analyze current inflation", "needs_reasoning": True},
        )
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        queue._route_text_action(
            "analyze current inflation", "s1", "u1", "2026-09-17 12:00:00", "ru", "neutral", 2, task, True
        )

        queue._process_search_task.assert_called_once_with(
            "analyze current inflation",
            "s1",
            "u1",
            "ru",
            "neutral",
            task=task,
            graceful=True,
            reasoning_query="analyze current inflation",
        )
        queue._requeue_reasoning_task.assert_not_called()

    def test_reasoning_web_falls_back_to_plain_reasoning_when_search_fails(self, mock_app, mock_redis):
        """A failed/empty search degrades to plain reasoning, not a hard error."""
        queue = self._make_queue(
            mock_app,
            mock_redis,
            {"action": "reasoning_web", "query": "analyze current inflation", "needs_reasoning": True},
        )
        queue._process_search_task.return_value = {"status": "no_search"}
        task = {"id": "t1", "user_id": "u1", "session_id": "s1"}

        queue._route_text_action(
            "analyze current inflation", "s1", "u1", "2026-09-17 12:00:00", "ru", "neutral", 2, task, True
        )

        queue._requeue_reasoning_task.assert_called_once_with(
            "analyze current inflation", "s1", "u1", "ru", "neutral", user_class=2, skip_rag=True
        )


@pytest.mark.unit
class TestHistoryRouting:
    """The history action searches past conversations on the fast worker,
    then re-queues a reasoning task with the found fragments as context.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        """Prevent worker threads from starting during tests."""
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        pipe = Mock()
        pipe.execute.return_value = []
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    def _make_queue(self, mock_app, mock_redis, router_result):
        from app.queue import RedisRequestQueue

        base = Mock()
        base.process_message.return_value = router_result
        mock_app.modules = {"base": base}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._build_error_response = Mock(return_value={"error": "⚠️ boom"})
        queue._save_and_respond = Mock(return_value={})
        queue._get_model_name = Mock(return_value="test-model")
        queue._process_chat_with_tools = Mock(return_value={})
        queue._requeue_reasoning_task = Mock(return_value={"status": "queued"})
        return queue

    def test_history_routes_through_process_history_task(self, mock_app, mock_redis):
        """The router's history action is handled by _process_history_task."""
        queue = self._make_queue(
            mock_app,
            mock_redis,
            {"action": "history", "query": "когда мы обсуждали ламинат", "needs_reasoning": False},
        )
        queue._process_history_task = Mock(return_value={"status": "queued"})
        task = {"id": "t1", "user_id": "u1", "session_id": "s1", "data": {"current_message_id": 42}}

        queue._route_text_action(
            "когда мы обсуждали ламинат", "s1", "u1", "2026-09-17 12:00:00", "ru", "neutral", 2, task, True
        )

        queue._process_history_task.assert_called_once_with(
            "когда мы обсуждали ламинат",
            "s1",
            "u1",
            "ru",
            "neutral",
            task=task,
            current_message_id=42,
            current_session_id="s1",
            history_message_chars=20000,
            reasoning_query="когда мы обсуждали ламинат",
        )
        queue._requeue_reasoning_task.assert_not_called()

    def test_history_overview_uses_overview_retrieval_without_query_phrase_matching(self, mock_app, mock_redis):
        """The router's overview marker selects representative history from all sessions."""
        queue = self._make_queue(
            mock_app,
            mock_redis,
            {"action": "history", "query": "*", "needs_reasoning": False},
        )
        queue._process_history_task = Mock(return_value={"status": "queued"})
        task = {"id": "t1", "user_id": "u1", "session_id": "s1", "data": {"current_message_id": 42}}

        queue._route_text_action(
            "Summarize what we discussed across conversations", "s1", "u1", "now", "en", "neutral", 2, task, True
        )

        queue._process_history_task.assert_called_once_with(
            "*",
            "s1",
            "u1",
            "en",
            "neutral",
            task=task,
            current_message_id=42,
            current_session_id="s1",
            history_message_chars=20000,
            reasoning_query="Summarize what we discussed across conversations",
        )

    def test_process_history_task_requeues_with_context(self, mock_app, mock_redis):
        """Found fragments are passed to the reasoning task with rag_source=history."""
        from app.queue import RedisRequestQueue

        base = Mock()
        base.process_message.return_value = {"action": "history", "query": "ламинат", "needs_reasoning": False}
        mock_app.modules = {"base": base}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._requeue_reasoning_task = Mock(return_value={"status": "queued"})

        with (
            patch(
                "modules.history.search_history",
                return_value=[
                    {"session_title": "Ремонт", "role": "user", "text": "обсуждали ламинат", "timestamp": None},
                ],
            ) as history_search,
            patch("modules.history.format_history_context", return_value="[1. Ремонт] обсуждали ламинат"),
        ):
            queue._process_history_task(
                "ламинат",
                "s1",
                "u1",
                "ru",
                "neutral",
                task={"id": "t1"},
                current_message_id=17,
                current_session_id="s1",
            )

        history_search.assert_called_once_with(
            "u1",
            "ламинат",
            limit=5,
            exclude_message_id=17,
            exclude_session_id="s1",
            max_message_chars=20000,
        )

        queue._requeue_reasoning_task.assert_called_once()
        kwargs = queue._requeue_reasoning_task.call_args.kwargs
        assert kwargs["rag_source"] == "history"
        assert "ламинат" in kwargs["rag_context"]

    def test_process_history_task_falls_back_empty(self, mock_app, mock_redis):
        """No matches degrade to plain reasoning (skip_rag), not an error."""
        from app.queue import RedisRequestQueue

        base = Mock()
        mock_app.modules = {"base": base}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._requeue_reasoning_task = Mock(return_value={"status": "queued"})

        with (
            patch("modules.history.search_history", return_value=[]),
            patch("modules.history.get_history_overview", return_value="Overview from past session") as overview_search,
            patch("modules.history.format_history_context", return_value=""),
        ):
            queue._process_history_task("несуществующее", "s1", "u1", "ru", "neutral", current_session_id="s1")

        overview_search.assert_called_once_with("u1", exclude_message_id=None, max_chars=5000, exclude_session_id="s1")

        queue._requeue_reasoning_task.assert_called_once()
        kwargs = queue._requeue_reasoning_task.call_args.kwargs
        assert kwargs.get("rag_source") == "history"
        assert kwargs.get("rag_context") == "Overview from past session"


class TestSearchQueryNormalization:
    """A decimal amount makes SearXNG return 0 organic results (converter widget).

    The search layer retries with the amount stripped, while the reasoning model
    still receives the original question (with the amount) so it can compute.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        pipe = Mock()
        pipe.execute.return_value = []
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    def _make_queue(self, mock_app, mock_redis, search):
        from app.queue import RedisRequestQueue

        base = Mock()
        base.get_search_context_limit.return_value = 10000
        base._ = Mock(return_value="⚠️ unavailable")
        mock_app.modules = {"base": base, "search": search}
        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._publish_stream_event = Mock()
        queue._build_error_response = Mock(return_value={"error": "⚠️ boom"})
        queue._requeue_reasoning_task = Mock(return_value={"status": "queued"})
        return queue

    def test_retries_with_decimal_stripped_and_keeps_original_for_reasoning(self, mock_app, mock_redis, monkeypatch):
        monkeypatch.setattr("app.tavily_keys.get_tavily_key", lambda login: "tvly-key")
        search = Mock()
        search.available = True
        search.search_with_fallback.side_effect = lambda q, lang="ru", **kw: (
            ([], "searxng") if "3.31" in q else ([{"title": "t", "url": "u", "content": "x"}], "searxng")
        )
        search.search.side_effect = lambda q, lang="ru", **kw: (
            [] if "3.31" in q else [{"title": "t", "url": "u", "content": "x"}]
        )
        search.format_results_context.side_effect = lambda res, **kw: ("x" * 4000) if res else ""
        queue = self._make_queue(mock_app, mock_redis, search)
        original = "перевести £3293.31 по текущему курсу в рубли"
        question = "переведи по текущему курсу в рубли £ 3,293.31"

        queue._process_search_task(original, "s1", "u1", "ru", "neutral", reasoning_query=question)

        # First call goes through search_with_fallback (not search.search)
        # search.search is only called for the simplified-query retry
        assert search.search_with_fallback.call_args.args[0] == original
        assert [c.args[0] for c in search.search.call_args_list] == ["перевести по текущему курсу в рубли"]
        assert queue._requeue_reasoning_task.call_args.args[0] == question


@pytest.mark.unit
class TestApiEmbeddingTask:
    """The public embeddings endpoint reaches the embedding model through the queue.

    A Flask route must never call the embedding model directly, so the task type
    has to be classified for the worker that holds the GPU lock.
    """

    @staticmethod
    def _queue(modules=None, embeddings=None):
        from app.queue import RedisRequestQueue

        q = RedisRequestQueue.__new__(RedisRequestQueue)
        app = Mock()
        app.config = {}
        app.logger = Mock()
        base = Mock()
        base._ = Mock(side_effect=lambda msg, lang="ru": msg)
        app.modules = {"base": base}
        if modules:
            app.modules.update(modules)
        q.app = app
        if embeddings is not None:
            rag = modules["rag"]
            rag._get_batch_embeddings = Mock(return_value=embeddings)
        return q

    @staticmethod
    def _task(texts):
        return {
            "id": "task-1",
            "user_id": "u1",
            "session_id": "",
            "lang": "en",
            "data": {"type": "api_embedding", "input": texts},
        }

    def test_api_embedding_maps_to_the_embedding_model(self):
        from app.queue import RedisRequestQueue

        q = RedisRequestQueue.__new__(RedisRequestQueue)
        task = {"type": "api_embedding", "data": {"type": "api_embedding"}}
        assert q._get_model_for_task(task) == "embedding"

    def test_api_embedding_is_classified_fast(self):
        from app.queue import RedisRequestQueue

        q = RedisRequestQueue.__new__(RedisRequestQueue)
        assert q._classify_task({"data": {"type": "api_embedding"}}) == "fast"

    def test_api_embedding_model_is_held_by_the_gpu_lock(self):
        from app.queue import _GPU_LOCK_MODELS, RedisRequestQueue

        q = RedisRequestQueue.__new__(RedisRequestQueue)
        model = q._get_model_for_task({"data": {"type": "api_embedding"}})
        # The worker takes the lock by asking this constant, so membership is the
        # property that matters; asserting on the loop's source text broke the
        # moment the tuple was factored out.
        assert model in _GPU_LOCK_MODELS
        assert "embedding" in _GPU_LOCK_MODELS

    def test_document_indexing_is_held_by_the_gpu_lock(self):
        """Indexing embeds every chunk; a concurrent chat must not unload it."""
        from app.queue import _GPU_LOCK_MODELS, RedisRequestQueue

        q = RedisRequestQueue.__new__(RedisRequestQueue)
        for task in (
            {"type": "index_document", "data": {"type": "index_document"}},
            {"type": "reindex_all_embeddings", "data": {"type": "reindex_all_embeddings"}},
        ):
            model = q._get_model_for_task(task)
            assert model == "embedding"
            assert model in _GPU_LOCK_MODELS

    def test_api_embedding_processor_returns_one_vector_per_input(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[[0.1, 0.2], [0.3, 0.4]])

        result = q._process_api_embedding_task(self._task(["first", "second"]))

        assert result["status"] == "completed"
        assert result["embeddings"] == [[0.1, 0.2], [0.3, 0.4]]
        assert result["model"] == "embedding"
        rag._get_batch_embeddings.assert_called_once_with(["first", "second"])

    def test_api_embedding_processor_rejects_empty_input(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[])

        result = q._process_api_embedding_task(self._task([]))

        assert result["is_error"] is True
        assert result["error"].startswith("⚠️ ")
        rag._get_batch_embeddings.assert_not_called()

    def test_api_embedding_processor_rejects_non_string_members(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[])

        result = q._process_api_embedding_task(self._task(["ok", 7]))

        assert result["is_error"] is True
        rag._get_batch_embeddings.assert_not_called()

    def test_api_embedding_processor_errors_when_rag_unavailable(self):
        rag = Mock()
        rag.available = False
        q = self._queue({"rag": rag}, embeddings=[[0.1]])

        result = q._process_api_embedding_task(self._task(["hello"]))

        assert result["is_error"] is True
        assert result["error"].startswith("⚠️ ")
        rag._get_batch_embeddings.assert_not_called()

    def test_api_embedding_processor_errors_when_rag_missing(self):
        q = self._queue()

        result = q._process_api_embedding_task(self._task(["hello"]))

        assert result["is_error"] is True
        assert result["error"].startswith("⚠️ ")

    def test_api_embedding_processor_rejects_failed_vector(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[[0.1, 0.2], None])

        result = q._process_api_embedding_task(self._task(["first", "second"]))

        assert result["is_error"] is True
        assert "embeddings" not in result
        assert "response" not in result

    def test_api_embedding_dispatch_reaches_processor(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[[0.5]])
        q._process_api_embedding_task = Mock(return_value={"status": "completed", "embeddings": [[0.5]]})

        result = q._process_request(self._task(["hello"]))

        assert result == {"status": "completed", "embeddings": [[0.5]]}
        q._process_api_embedding_task.assert_called_once()

    def test_api_embedding_opens_no_usage_account(self):
        rag = Mock()
        rag.available = True
        q = self._queue({"rag": rag}, embeddings=[[0.5]])

        with patch("app.queue.begin_usage_account") as begin:
            q._process_request(self._task(["hello"]))

        begin.assert_not_called()


@pytest.mark.unit
class TestApiImageEditTask:
    def test_api_edit_has_a_dedicated_slow_queue_type(self):
        from app.queue import RedisRequestQueue

        queue = RedisRequestQueue.__new__(RedisRequestQueue)
        task = {"type": "api_image_edit", "data": {"type": "image", "file_type": "image/png", "text": "edit"}}
        assert queue._classify_task(task) == "slow"

    def test_api_edit_reserves_the_multimodal_model(self):
        from app.queue import RedisRequestQueue

        queue = RedisRequestQueue.__new__(RedisRequestQueue)
        assert queue._get_model_for_task({"type": "api_image_edit", "data": {"type": "image"}}) == "multimodal"

    def test_api_edit_dispatches_to_the_existing_worker_handler(self):
        from app.queue import RedisRequestQueue

        queue = RedisRequestQueue.__new__(RedisRequestQueue)
        queue.app = Mock()
        queue.app._last_task_time = None
        base = Mock()
        base._ = lambda message, lang="en": message
        queue.app.modules = {"base": base, "resource_manager": Mock()}
        queue._process_image_edit_task = Mock(return_value={"status": "completed"})
        queue._process_image_chat_task = Mock(side_effect=AssertionError("API image edit used the chat handler"))
        task = {
            "id": "api-edit-1",
            "type": "api_image_edit",
            "user_id": "alice",
            "session_id": "session-1",
            "lang": "en",
            "user_class": 2,
            "data": {
                "type": "image",
                "text": "make it blue",
                "file_data": "AAAA",
                "file_type": "image/png",
                "file_name": "source.png",
                "response_style": "neutral",
            },
        }
        queue._process_request(task)
        queue._process_image_edit_task.assert_called_once_with(
            "make it blue",
            "AAAA",
            "image/png",
            "session-1",
            "alice",
            "en",
            "neutral",
            task=task,
        )


@pytest.mark.unit
class TestWaitForVramDeadline:
    """A busy GPU must be waited out, never reported as «GPU memory unavailable».

    The queue carried its own hardcoded 30 s VRAM deadline beside the resource
    manager's 15 s one: whichever expired first turned a GPU that was merely
    still unloading a 12 GB model into a failed task step.
    """

    def _queue(self, monkeypatch, timeout_s, free_mb_after=None):
        from app.queue import RedisRequestQueue

        app = Mock()
        app.config = {
            "REDIS_URL": "redis://localhost:6379/0",
            "SECRET_KEY": "test-secret-key",
            "LLAMA_SWAP_URL": "http://swap:8080",
            "VRAM_WAIT_TIMEOUT_S": timeout_s,
        }
        app.logger = Mock()
        app.modules = {}
        clock = {"t": 1000.0}

        def _sleep(seconds):
            clock["t"] += seconds

        rm = Mock()
        rm.hardware.platform = "nvidia"
        rm.hardware.available_vram_mb = 100
        rm.estimate_video_vram_needed.return_value = 8500
        monkeypatch.setattr("app.queue.time.time", lambda: clock["t"])
        monkeypatch.setattr("app.queue.time.sleep", _sleep)
        monkeypatch.setattr("app.resource_manager.get_resource_manager", lambda: rm)
        running = Mock(status_code=200)
        running.json.return_value = {"running": []}
        monkeypatch.setattr("requests.get", lambda *a, **k: running)

        def _free(platform):
            if free_mb_after is not None and clock["t"] - 1000.0 >= free_mb_after:
                return 20000
            return 100

        monkeypatch.setattr("app.platform_detect.query_free_vram_mb", _free)
        with (
            patch("app.queue.RedisRequestQueue.start_worker"),
            patch("app.queue.redis.from_url", return_value=Mock()),
        ):
            queue = RedisRequestQueue(app)
        queue._unload_llamacpp_models = Mock()
        return queue, clock

    def test_it_gives_up_at_the_configured_deadline(self, monkeypatch):
        queue, clock = self._queue(monkeypatch, timeout_s=5)

        assert queue._wait_for_vram(needed_mb=8000) is False
        waited = clock["t"] - 1000.0
        assert 4.5 <= waited <= 6.5, f"the configured 5 s deadline must be honoured, waited {waited}"

    def test_it_waits_out_a_busy_gpu_beyond_30s(self, monkeypatch):
        queue, clock = self._queue(monkeypatch, timeout_s=120, free_mb_after=45)

        assert queue._wait_for_vram(needed_mb=8000) is True
        assert clock["t"] - 1000.0 >= 45, "the wait must outlast the old 30 s deadline"

    def test_wait_for_vram_full_honours_the_same_deadline(self, monkeypatch):
        queue, clock = self._queue(monkeypatch, timeout_s=5)

        assert queue._wait_for_vram_full() is False
        assert 4.5 <= clock["t"] - 1000.0 <= 6.5


@pytest.mark.unit
class TestCancellationOfChatRequests:
    """A deleted or stopped chat must stop consuming the GPU.

    Live incident (2026-10-20 00:41–00:45 MSK): the user deleted a chat whose
    ``rlm_analysis`` was already running; the request held the GPU and
    ``_gpu_lock`` for another 85 s, the task created right after could not start
    (its gate requires a free GPU), and the answer was written into the deleted
    session — one orphan row in ``messages``. Deleting a chat cancelled nothing
    at all, and a request still waiting in a queue list was not cancellable even
    by the ■ button (``cancel_task`` only looked at the processing hashes).
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        # MagicMock: _process_single_task enters app.app_context().
        app = MagicMock()
        app.config = {
            "REDIS_URL": "redis://localhost:6379/0",
            "SECRET_KEY": "test-secret-key",
            "QUEUE_MAX_WAIT_TIME": 300,
            "REDIS_RESULT_TTL": 3600,
        }
        app.logger = Mock()
        base = Mock()
        base._ = lambda message, lang="en", **kw: message  # noqa: ARG005
        app.modules = {"base": base}
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        redis.llen.return_value = 0
        redis.hlen.return_value = 0
        redis.hincrby.return_value = 1
        # Nothing is cancelled by default (a Mock exists() would be truthy and
        # every task would look cancelled to the pre-processing guard).
        redis.exists.return_value = 0
        pipe = Mock()
        pipe.hincrby.return_value = 1
        pipe.execute.return_value = [1, 1]
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    @pytest.fixture
    def queue_env(self, mock_app, mock_redis):
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._process_request = Mock(return_value={"session_id": "s1"})
        queue._cleanup_vram_after_task = Mock()
        return queue, mock_redis

    @staticmethod
    def _chat_task(task_id="t1", session_id="s1"):
        return {
            "id": task_id,
            "user_id": "u1",
            "session_id": session_id,
            "type": "text",
            "lang": "ru",
            "timestamp": time.time(),
        }

    def test_cancel_task_finds_a_request_waiting_in_a_queue_list(self, queue_env):
        """■ must work while the request is still queued — the old lookup only
        scanned the processing hashes and answered 404 for a waiting request."""
        queue, redis = queue_env
        payload = queue._serialize(self._chat_task("q-1"))
        redis.hexists.return_value = False
        slow_ready = queue._ready_key(queue.slow_queue_key)
        redis.zrange.side_effect = lambda key, start, end, **kwargs: [payload] if key == slow_ready else []

        assert queue.cancel_task("q-1") is True
        redis.setex.assert_any_call("task:cancel:q-1", 300 + 120, "1")

    def test_a_request_cancelled_while_queued_never_runs(self, queue_env):
        """The flag must be honoured before the work starts, not only in stream."""
        queue, redis = queue_env
        redis.exists.side_effect = lambda key: 1 if key == "task:cancel:t1" else 0

        queue._process_single_task(self._chat_task("t1"), "slow_processing_requests")

        queue._process_request.assert_not_called()
        assert redis.hset.call_args_list, "a cancellation envelope must be stored for the poller"
        stored = redis.hset.call_args_list[0].args
        assert (
            "cancelled" in queue._deserialize(stored[2])["status"] or queue._deserialize(stored[2])["status"] == "error"
        )

    def test_cancel_session_tasks_flags_the_session_and_its_requests(self, queue_env):
        """Deleting a chat has to reach BOTH the running request (per-id flag,
        polled by the stream loops) and the waiting ones (queue lists)."""
        queue, redis = queue_env
        running = queue._serialize(self._chat_task("run-1", "s1"))
        queued = [
            queue._serialize(self._chat_task("q-1", "s1")),
            queue._serialize(self._chat_task("q-2", "other")),
        ]
        redis.hvals.side_effect = lambda key: [running] if key == queue.slow_processing_key else []
        slow_ready = queue._ready_key(queue.slow_queue_key)
        redis.zrange.side_effect = lambda key, start, end, **kwargs: queued if key == slow_ready else []

        assert queue.cancel_session_tasks("s1") == 2

        redis.setex.assert_any_call("session:cancelled:s1", 300 + 120, "1")
        redis.setex.assert_any_call("task:cancel:run-1", 300 + 120, "1")
        redis.setex.assert_any_call("task:cancel:q-1", 300 + 120, "1")
        flagged = [c.args[0] for c in redis.setex.call_args_list]
        assert "task:cancel:q-2" not in flagged, "another session's request must survive"

    def test_a_request_of_a_deleted_chat_never_runs(self, queue_env):
        """A requeued child of a deleted chat is enqueued AFTER the delete: only
        the session flag can catch it, and it must be checked before the work."""
        queue, redis = queue_env
        redis.exists.side_effect = lambda key: 1 if key == "session:cancelled:s1" else 0

        queue._process_single_task(self._chat_task("t2"), "slow_processing_requests")

        queue._process_request.assert_not_called()

    def test_an_uncancelled_request_runs_normally(self, queue_env):
        """The guard must not touch live work."""
        queue, redis = queue_env
        redis.exists.side_effect = lambda key: 0

        queue._process_single_task(self._chat_task("t3"), "slow_processing_requests")

        queue._process_request.assert_called_once()


@pytest.mark.unit
class TestBackgroundTaskQueueHandling:
    """Invisible background jobs must neither time out nor surface in chat.

    Measured 2026-12-24: a memory_extract_task queued behind music and a
    five-minute reasoning turn waited 527.9 s, was cancelled by
    QUEUE_MAX_WAIT_TIME=300, and its error reached the user's chat as a
    ⚠️ system message right after the real answer. Its pending task also
    decremented the user counter that it had never incremented.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    @pytest.fixture
    def mock_app(self):
        app = MagicMock()
        app.config = {
            "REDIS_URL": "redis://localhost:6379/0",
            "SECRET_KEY": "test-secret-key",
            "QUEUE_MAX_WAIT_TIME": 300,
            "REDIS_RESULT_TTL": 3600,
        }
        app.logger = Mock()
        base = Mock()
        base._ = lambda message, lang="en", **kw: message  # noqa: ARG005
        app.modules = {"base": base}
        return app

    @pytest.fixture
    def mock_redis(self):
        redis = Mock()
        redis.blpop.return_value = None
        redis.llen.return_value = 0
        redis.hlen.return_value = 0
        redis.hincrby.return_value = 1
        redis.exists.return_value = 0
        pipe = Mock()
        pipe.hincrby.return_value = 1
        pipe.execute.return_value = [1, 1]
        redis.pipeline.return_value = pipe
        return _ready_queue_defaults(redis)

    @pytest.fixture
    def queue_env(self, mock_app, mock_redis):
        from app.queue import RedisRequestQueue

        with patch("app.queue.redis.from_url", return_value=mock_redis):
            queue = RedisRequestQueue(mock_app)
        queue._process_request = Mock(return_value={"session_id": "s1"})  # type: ignore[method-assign]
        queue._cleanup_vram_after_task = Mock()  # type: ignore[method-assign]
        queue._publish_result_event = Mock()  # type: ignore[method-assign]
        return queue, mock_redis

    @staticmethod
    def _memory_task(task_id="m1", timestamp=None):
        return {
            "id": task_id,
            "user_id": "u1",
            "session_id": "s1",
            "type": "memory_extract_task",
            "user_class": 3,
            "lang": "ru",
            "timestamp": time.time() if timestamp is None else timestamp,
            "data": {"type": "memory_extract_task", "query": "hi", "response": "hello"},
        }

    def test_background_task_is_not_cancelled_by_queue_wait_timeout(self, queue_env):
        queue, redis = queue_env
        redis.exists.side_effect = lambda key: 0

        queue._process_single_task(
            self._memory_task(timestamp=time.time() - 600), "background_processing_requests"
        )

        queue._process_request.assert_called_once()
        queue._publish_result_event.assert_not_called()
        assert not any(
            call.args and call.args[0] == queue.results_key and "error" in str(call.args[2])
            for call in redis.hset.call_args_list
        )

    def test_background_task_result_is_never_published_to_chat(self, queue_env, mock_app):
        from app.queue import RedisRequestQueue

        queue, _ = queue_env
        with patch("app.queue.get_events_publisher") as publisher_getter:
            RedisRequestQueue._publish_result_event(
                queue, self._memory_task(), "error", {"error": "boom", "session_id": "s1"}
            )
            publisher_getter.assert_not_called()

    def test_dropped_background_task_does_not_touch_user_counters(self, queue_env):
        queue, redis = queue_env
        redis.exists.side_effect = lambda key: 1 if key == "session:cancelled:s1" else 0
        pipe = redis.pipeline.return_value

        queue._process_single_task(self._memory_task("m2"), "background_processing_requests")

        queue._process_request.assert_not_called()
        pipe.hincrby.assert_not_called()
        queue._publish_result_event.assert_not_called()


@pytest.mark.unit
class TestQueueTimeoutLocalization:
    def test_queue_errors_are_translated_without_an_active_app_context(self):
        """The pre-processing queue branches run outside any Flask app context.

        TranslationMixin._() returned the English msgid when current_app was
        missing, so a Russian profile got "Request cancelled - too long in
        queue (527.9s)" measured 2026-12-24.
        """
        from pathlib import Path

        from flask import Flask
        from flask_babel import Babel

        from app.mixins import TranslationMixin
        from app.queue import RedisRequestQueue

        class _Base(TranslationMixin):
            pass

        translations = str(Path(__file__).resolve().parent.parent / "translations")
        app = Flask(__name__)
        app.config.update(
            REDIS_URL="redis://localhost:6379/0",
            SECRET_KEY="test-secret-key",
            QUEUE_MAX_WAIT_TIME=300,
            REDIS_RESULT_TTL=3600,
            BABEL_TRANSLATION_DIRECTORIES=translations,
        )
        Babel(app, locale_selector=lambda: "en")
        app.modules = {"base": _Base()}

        redis = _ready_queue_defaults(Mock())
        redis.llen.return_value = 0
        redis.hlen.return_value = 0
        redis.hincrby.return_value = 1
        redis.exists.return_value = 0
        pipe = Mock()
        pipe.hincrby.return_value = 1
        pipe.execute.return_value = [1, 1]
        redis.pipeline.return_value = pipe

        with patch("app.queue.RedisRequestQueue.start_worker"), patch(
            "app.queue.redis.from_url", return_value=redis
        ):
            queue = RedisRequestQueue(app)
        queue._publish_result_event = Mock()  # type: ignore[method-assign]

        task = {
            "id": "t-old",
            "user_id": "u1",
            "session_id": "s1",
            "type": "text",
            "lang": "ru",
            "timestamp": time.time() - 600,
        }
        queue._process_single_task(task, "slow_processing_requests")

        queue._publish_result_event.assert_called_once()
        error = queue._publish_result_event.call_args.args[2]["error"]
        assert "Запрос отменён" in error
        assert "Request cancelled" not in error

        queue._publish_result_event.reset_mock()
        redis.exists.side_effect = lambda key: 1 if key == "task:cancel:t-cancel" else 0
        queue._process_single_task(
            {
                "id": "t-cancel",
                "user_id": "u1",
                "session_id": "s1",
                "type": "text",
                "lang": "ru",
                "timestamp": time.time(),
            },
            "slow_processing_requests",
        )
        queue._publish_result_event.assert_called_once()
        error = queue._publish_result_event.call_args.args[2]["error"]
        assert error == "Задача отменена"


@pytest.mark.unit
class TestErrorMessagePersistence:
    """A failed step of a FLAI Task must not become an orphan chat message.

    The sub-task of a step runs with the task id as its queue session, so
    ``_build_error_response`` used to persist «⚠️ …» into ``messages`` under that
    id. Nothing reads those rows (the task view renders steps) and they were
    never deleted — 15 orphans in a live database.
    """

    @pytest.fixture(autouse=True)
    def _no_workers(self):
        with patch("app.queue.RedisRequestQueue.start_worker"):
            yield

    def _queue(self):
        from app.queue import RedisRequestQueue

        app = MagicMock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        with patch("app.queue.redis.from_url", return_value=Mock()):
            return RedisRequestQueue(app)

    def test_a_task_step_error_is_not_persisted_as_a_chat_message(self):
        queue = self._queue()
        with patch("app.tasks.store.get_task", return_value={"id": "t1"}), patch("app.db.save_message") as save:
            result = queue._build_error_response("t1", "boom", 1.0, "ru")

        save.assert_not_called()
        assert result["is_error"] is True
        assert result["message_id"] is None
        assert result["error"] == "⚠️ boom"

    def test_a_chat_error_is_still_persisted(self):
        queue = self._queue()
        with patch("app.tasks.store.get_task", return_value=None), patch("app.db.save_message", return_value=7) as save:
            result = queue._build_error_response("s1", "boom", 1.0, "ru")

        save.assert_called_once()
        assert result["message_id"] == 7


@pytest.mark.unit
class TestTaskStepErrorMessageNotPersistedGuards:
    """The lookup must never break the error response itself."""

    def test_a_failing_lookup_still_saves_the_message(self):
        from app.queue import RedisRequestQueue

        app = MagicMock()
        app.config = {"REDIS_URL": "redis://localhost:6379/0", "SECRET_KEY": "test-secret-key"}
        app.logger = Mock()
        with patch("app.queue.RedisRequestQueue.start_worker"), patch("app.queue.redis.from_url", return_value=Mock()):
            queue = RedisRequestQueue(app)
        with (
            patch("app.tasks.store.get_task", side_effect=RuntimeError("db down")),
            patch("app.db.save_message", return_value=3) as save,
        ):
            result = queue._build_error_response("s1", "boom", 1.0, "ru")

        save.assert_called_once()
        assert result["message_id"] == 3


@pytest.mark.unit
def test_a_file_transcription_is_fast_even_with_an_unknown_mime():
    """An audio upload sent as octet-stream must not reach the slow lane.

    Measured 2026-12-07 (F31): the task had no ``audio/*`` file_type, fell
    through to the slow default and blocked that lane for more than three hours
    while the GPU sat idle and Whisper was never called.
    """
    from app.queue import RedisRequestQueue

    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    task = {"data": {"type": "transcribe_audio", "file_type": "application/octet-stream"}}
    assert queue._classify_task(task) == "fast"
