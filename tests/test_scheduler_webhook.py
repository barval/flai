"""Scheduler webhook: per-user destination, retry, timestamp and dead letter."""

import pytest

from app import scheduler_webhook

pytestmark = pytest.mark.unit


class _Response:
    def __init__(self, status: int = 204):
        self.status_code = status


def test_the_account_destination_wins_over_the_installation_setting(monkeypatch):
    calls = []
    monkeypatch.setattr(
        scheduler_webhook, "_endpoint", lambda item: ("http://own", "own-secret")
    )
    monkeypatch.setattr(
        scheduler_webhook.requests,
        "post",
        lambda url, **kwargs: calls.append((url, kwargs["headers"])) or _Response(),
    )

    assert scheduler_webhook.notify_now({"user_id": "alice"}, "text", 1) is True
    assert calls[0][0] == "http://own"


def test_the_timestamp_is_covered_by_the_signature(monkeypatch):
    captured = {}

    def _post(url, **kwargs):
        captured.update(kwargs["headers"])
        return _Response()

    monkeypatch.setattr(scheduler_webhook.requests, "post", _post)
    body = b'{"kind": "reminder"}'

    assert scheduler_webhook._post("http://hook", "s3cret", body) is True
    timestamp = captured["X-FLAI-Timestamp"]
    expected = scheduler_webhook.sign("s3cret", timestamp.encode("utf-8") + b"." + body)
    assert captured["X-FLAI-Signature"] == expected


def test_three_attempts_then_the_dead_letter(monkeypatch):
    attempts = []
    dead = []
    monkeypatch.setattr(scheduler_webhook, "_post", lambda url, secret, body: attempts.append(url) or False)
    monkeypatch.setattr(
        scheduler_webhook, "_push_dead_letter", lambda url, body, count: dead.append((url, count))
    )
    monkeypatch.setattr(scheduler_webhook.time, "sleep", lambda seconds: None)

    assert scheduler_webhook._deliver_with_retry("http://hook", "", b"{}") is False

    assert len(attempts) == len(scheduler_webhook.RETRY_DELAYS_S) == 3
    assert dead == [("http://hook", 3)]


def test_the_first_success_stops_the_retries(monkeypatch):
    attempts = []
    monkeypatch.setattr(
        scheduler_webhook,
        "_post",
        lambda url, secret, body: attempts.append(url) or len(attempts) == 2,
    )
    monkeypatch.setattr(scheduler_webhook.time, "sleep", lambda seconds: None)

    assert scheduler_webhook._deliver_with_retry("http://hook", "", b"{}") is True
    assert len(attempts) == 2


def test_the_dead_letter_is_bounded(monkeypatch):
    class _Pipe:
        def __init__(self):
            self.trimmed = None

        def lpush(self, key, entry):
            self.key = key
            self.entry = entry

        def ltrim(self, key, start, end):
            self.trimmed = (key, start, end)

        def execute(self):
            return None

    class _Client:
        def __init__(self):
            self.pipe = _Pipe()

        def pipeline(self):
            return self.pipe

        def close(self):
            return None

    client = _Client()
    monkeypatch.setattr("app.api_bridge.get_redis_client", lambda: client)

    scheduler_webhook._push_dead_letter("http://hook", b'{"x": 1}', 3)

    assert client.pipe.trimmed == (scheduler_webhook.DEAD_LETTER_KEY, 0, scheduler_webhook.DEAD_LETTER_CAP - 1)
    assert "http://hook" in client.pipe.entry
