"""In-process Prometheus histograms for queue timing detail.

The existing ``/metrics`` endpoint reports queue depth and process health. These
two families answer the next question an operator asks: which stage is slow
inside a request, and how long a task waited for the GPU lock. Values live in
the single web worker process (the same process that runs the queue workers and
serves ``/metrics``), so no external dependency is needed.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

STAGE_BUCKETS: tuple[float, ...] = (
    0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0
)
GPU_LOCK_WAIT_BUCKETS: tuple[float, ...] = (
    0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0
)

_lock = threading.Lock()


@dataclass
class _HistEntry:
    buckets: list[int] = field(default_factory=list)
    total: float = 0.0
    count: int = 0


_stage_hist: dict[str, _HistEntry] = {}
_gpu_wait_hist: dict[str, _HistEntry] = {}
_active_stages: dict[str, tuple[str, float]] = {}


def reset() -> None:
    """Drop all observations and active stage clocks (tests, diagnostics)."""
    with _lock:
        _stage_hist.clear()
        _gpu_wait_hist.clear()
        _active_stages.clear()


def _observe(hist: dict[str, _HistEntry], label: str, seconds: float, buckets: tuple[float, ...]) -> None:
    value = max(0.0, float(seconds)) if seconds == seconds else 0.0
    entry = hist.setdefault(label, _HistEntry(buckets=[0] * len(buckets)))
    for index, bound in enumerate(buckets):
        if value <= bound:
            entry.buckets[index] += 1
            break
    entry.total += value
    entry.count += 1


def observe_stage(stage: str, seconds: float) -> None:
    label = str(stage or "unknown")
    with _lock:
        _observe(_stage_hist, label, seconds, STAGE_BUCKETS)


def observe_gpu_lock_wait(worker: str, seconds: float) -> None:
    label = str(worker or "unknown")
    with _lock:
        _observe(_gpu_wait_hist, label, seconds, GPU_LOCK_WAIT_BUCKETS)


def stage_transition(task_id: str, stage: str) -> None:
    """Record that a task entered a progress stage; close the previous one."""
    if not task_id or not stage:
        return
    with _lock:
        previous = _active_stages.get(task_id)
        if previous is None:
            _active_stages[task_id] = (stage, time.monotonic())
            return
        previous_stage, started = previous
        if previous_stage == stage:
            return
        now = time.monotonic()
        _observe(_stage_hist, previous_stage, now - started, STAGE_BUCKETS)
        _active_stages[task_id] = (stage, now)
        if len(_active_stages) > 5000:
            # A crashed task can leave its last stage open; keep memory bounded.
            for old_key in sorted(_active_stages)[:1000]:
                _active_stages.pop(old_key, None)


def stage_done(task_id: str) -> None:
    """Close the current stage of a finished task."""
    if not task_id:
        return
    with _lock:
        previous = _active_stages.pop(task_id, None)
        if previous is None:
            return
        previous_stage, started = previous
        _observe(_stage_hist, previous_stage, time.monotonic() - started, STAGE_BUCKETS)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_bound(bound: float) -> str:
    return "+Inf" if bound == float("inf") else f"{bound:g}"


def _render_histogram(
    name: str,
    help_text: str,
    label_name: str,
    buckets: tuple[float, ...],
    hist: dict[str, _HistEntry],
) -> list[str]:
    lines = [
        f"# HELP {name} {help_text}",
        f"# TYPE {name} histogram",
    ]
    for label in sorted(hist):
        entry = hist[label]
        escaped = _escape_label(label)
        cumulative = 0
        for index, bound in enumerate(buckets):
            cumulative += entry.buckets[index]
            lines.append(
                f'{name}_bucket{{{label_name}="{escaped}",le="{_format_bound(bound)}"}} {cumulative}'
            )
        lines.append(f'{name}_bucket{{{label_name}="{escaped}",le="+Inf"}} {entry.count}')
        lines.append(f'{name}_sum{{{label_name}="{escaped}"}} {entry.total:.6f}')
        lines.append(f'{name}_count{{{label_name}="{escaped}"}} {entry.count}')
    return lines


def render_prometheus() -> list[str]:
    """Text lines for ``/metrics`` (families are declared even before the first sample)."""
    with _lock:
        stage_hist = {key: _HistEntry(list(value.buckets), value.total, value.count) for key, value in _stage_hist.items()}
        wait_hist = {key: _HistEntry(list(value.buckets), value.total, value.count) for key, value in _gpu_wait_hist.items()}
    lines: list[str] = []
    lines.extend(
        _render_histogram(
            "flai_stage_duration_seconds",
            "Duration of request pipeline stages in seconds",
            "stage",
            STAGE_BUCKETS,
            stage_hist,
        )
    )
    lines.append("")
    lines.extend(
        _render_histogram(
            "flai_gpu_lock_wait_seconds",
            "Time a queue task waited for the GPU lock in seconds",
            "worker",
            GPU_LOCK_WAIT_BUCKETS,
            wait_hist,
        )
    )
    return lines
