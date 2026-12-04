"""The daily GPU allowance, and the two places the queue consults it."""

from pathlib import Path

from app.gpu_budget import (
    BUDGETED_TYPES,
    RESERVE_SECONDS,
    budget_type,
    charge,
    check,
    remaining_seconds,
)


class FakeRedis:
    """Only what the counter uses: get, incrby, expire."""

    def __init__(self):
        self.data: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    def get(self, key):
        return self.data.get(key)

    def incrby(self, key, amount):
        self.data[key] = int(self.data.get(key, 0)) + int(amount)
        return self.data[key]

    def expire(self, key, ttl):
        self.ttl[key] = ttl


def test_a_task_type_is_read_from_either_place():
    assert budget_type({"type": "video"}) == "video"
    assert budget_type({"data": {"type": "image_gen"}}) == "image_gen"
    assert budget_type({}) == ""


def test_the_ceiling_is_off_at_zero():
    redis = FakeRedis()
    assert check(redis, "alice", "video", 0, "2026-12-04") == (True, 0)
    assert remaining_seconds(redis, "alice", 0, "2026-12-04") is None
    # charge() itself is unconditional: the queue is what skips it when the
    # ceiling is off, so the counter cannot grow on an installation that has none.
    assert redis.data == {}


def test_a_task_is_refused_before_it_spends_the_last_minute():
    redis = FakeRedis()
    # 10 minutes of allowance, 9 already spent: a video reserves 15 minutes.
    redis.data["gpu_budget:seconds:alice:2026-12-04"] = 9 * 60
    allowed, used = check(redis, "alice", "video", 10, "2026-12-04")
    assert allowed is False
    assert used == 9 * 60
    # A one-minute image still fits in what is left.
    allowed, _ = check(redis, "alice", "image_gen", 10, "2026-12-04")
    assert allowed is False  # its own reserve is 2 minutes, 9 + 2 > 10

    redis.data["gpu_budget:seconds:alice:2026-12-04"] = 7 * 60
    allowed, _ = check(redis, "alice", "image_gen", 10, "2026-12-04")
    assert allowed is True


def test_the_measured_time_is_what_is_charged():
    redis = FakeRedis()
    assert charge(redis, "alice", "image_gen", 74.6, "2026-12-04") == 75
    assert charge(redis, "alice", "image_gen", 20, "2026-12-04") == 95
    assert redis.ttl["gpu_budget:seconds:alice:2026-12-04"] == 2 * 24 * 3600


def test_chat_is_not_budgeted():
    redis = FakeRedis()
    assert "reasoning_task" not in BUDGETED_TYPES
    assert "text" not in BUDGETED_TYPES
    assert charge(redis, "alice", "reasoning_task", 600, "2026-12-04") == 0


def test_every_budgeted_type_has_a_reserve():
    assert set(BUDGETED_TYPES) == set(RESERVE_SECONDS)


def test_the_queue_checks_before_and_charges_after():
    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    dispatch = source.split("def _process_request(", 1)[1].split("if task_type ==", 1)[0]
    assert "_gpu_budget_refusal" in dispatch
    single = source.split("def _process_single_task(", 1)[1].split("def _worker_loop_fast", 1)[0]
    assert "_charge_gpu_budget" in single
    assert "started_at = time.time()" in single


def test_the_popup_reports_the_ceiling_is_off(test_app, monkeypatch):
    import app.config as config

    client = test_app.test_client()
    with client.session_transaction() as sess:
        sess["login"] = "alice"
    monkeypatch.setattr(config, "setting", lambda key, default=None: 0 if key == "GPU_BUDGET_MINUTES_PER_DAY" else default)

    response = client.get("/api-keys/gpu-budget")

    assert response.status_code == 200
    assert response.get_json() == {"enabled": False}


def test_the_popup_refuses_an_anonymous_caller(test_app):
    client = test_app.test_client()
    assert client.get("/api-keys/gpu-budget").status_code == 401


def test_the_popup_asks_for_the_remaining_share():
    root = Path(__file__).resolve().parents[1]
    script = (root / "app" / "static" / "js" / "api-keys.js").read_text(encoding="utf-8")
    markup = (root / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    assert "/api-keys/gpu-budget" in script
    assert "gpu-budget-section" in script and "gpu-budget-section" in markup
    assert "remainingTemplate" in script
