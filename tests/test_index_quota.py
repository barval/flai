"""Daily indexing caps and lowest-priority indexing queue class."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app import index_budget

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


class _Redis:
    def __init__(self):
        self.values: dict[str, int] = {}

    def get(self, key):
        return self.values.get(key)

    def incr(self, key):
        self.values[key] = int(self.values.get(key) or 0) + 1
        return self.values[key]

    def expire(self, key, ttl):
        return True


def _app(redis_client=None, **config):
    defaults = {"INDEX_DAILY_LIMIT": 2, "OCR_DAILY_PAGES": 2}
    defaults.update(config)
    return SimpleNamespace(
        config=defaults,
        request_queue=SimpleNamespace(redis=_Redis() if redis_client is None else redis_client),
    )


def test_document_daily_quota_stops_the_third_document(monkeypatch):
    monkeypatch.setattr(index_budget, "_day", lambda app: "2026-12-19")
    app = _app()
    assert index_budget.document_quota_allowed(app, "alice")[0] is True
    index_budget.charge_document(app, "alice")
    index_budget.charge_document(app, "alice")
    allowed, used, limit = index_budget.document_quota_allowed(app, "alice")
    assert (allowed, used, limit) == (False, 2, 2)
    assert index_budget.charge_document(app, "bob") == 1


def test_document_quota_resets_on_a_new_day(monkeypatch):
    day = {"value": "2026-12-19"}
    monkeypatch.setattr(index_budget, "_day", lambda app: day["value"])
    app = _app(INDEX_DAILY_LIMIT=1)
    index_budget.charge_document(app, "alice")
    assert index_budget.document_quota_allowed(app, "alice")[0] is False
    day["value"] = "2026-12-20"
    assert index_budget.document_quota_allowed(app, "alice")[0] is True


def test_ocr_daily_pages_cap_and_zero_disables(monkeypatch):
    monkeypatch.setattr(index_budget, "_day", lambda app: "2026-12-19")
    app = _app()
    assert index_budget.charge_ocr_page(app, "alice") is True
    assert index_budget.charge_ocr_page(app, "alice") is True
    assert index_budget.charge_ocr_page(app, "alice") is False
    unlimited = _app(OCR_DAILY_PAGES=0)
    for _ in range(5):
        assert index_budget.charge_ocr_page(unlimited, "alice") is True


def test_limits_snapshot_reports_usage(monkeypatch):
    monkeypatch.setattr(index_budget, "_day", lambda app: "2026-12-19")
    app = _app()
    index_budget.charge_document(app, "alice")
    index_budget.charge_ocr_page(app, "alice")
    snap = index_budget.limits_snapshot(app, "alice")
    assert snap["documents"] == {"used": 1, "limit": 2}
    assert snap["ocr_pages"] == {"used": 1, "limit": 2}


def test_indexing_requests_are_forced_to_the_lowest_queue_class():
    queue = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    assert "indexing_types = (" in queue
    assert 'task["user_class"] = 5' in queue
    assert '"user_class": 5,  # Lowest priority' in queue
