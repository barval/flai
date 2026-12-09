"""Per-type queue counters: wait and run time, averaged by the reader."""

import pytest

from app.monitoring.system import queue_stats_rows

pytestmark = pytest.mark.unit


def test_averages_come_from_the_sums_and_the_count():
    raw = {
        "image_gen": {"count": "2", "wait_ms": "1000", "run_ms": "4000", "last_wait_ms": "700", "last_ms": "1800"},
    }

    rows = queue_stats_rows(raw)

    assert rows == [
        {
            "type": "image_gen",
            "count": 2,
            "avg_wait_ms": 500,
            "avg_run_ms": 2000,
            "last_wait_ms": 700,
            "last_run_ms": 1800,
        }
    ]


def test_the_longest_wait_is_first():
    raw = {
        "fast": {"count": "5", "wait_ms": "500", "run_ms": "500"},
        "video": {"count": "1", "wait_ms": "9000", "run_ms": "2000"},
    }

    assert [row["type"] for row in queue_stats_rows(raw)] == ["video", "fast"]


def test_a_type_with_no_completed_task_is_skipped():
    raw = {"ghost": {"count": "0", "wait_ms": "0", "run_ms": "0"}}

    assert queue_stats_rows(raw) == []


def test_a_malformed_row_is_skipped_instead_of_breaking_the_table():
    raw = {"broken": {"count": "nope"}, "ok": {"count": "1", "wait_ms": "100", "run_ms": "200"}}

    assert [row["type"] for row in queue_stats_rows(raw)] == ["ok"]
