"""A daily GPU allowance per account.

Three media subsystems and the voice isolator share one card, and the queue is
strictly sequential: without an allowance one active person occupies the card
for the evening while everybody else waits, and the queue cannot say why. The
counter is per login and per day in Redis, charged in GPU seconds — the time the
worker actually spent on the task, not the file size or the wait in the queue.

A check happens before the work starts, so a request is refused instead of being
finished and then billed. Each type carries a reserve: a ten-minute video must
not start on the last ten seconds of a budget. The charge afterwards is the
measured wall time of the task, and it is the only place the number comes from.

``0`` minutes disables the ceiling, which is also the default: a single-user
installation has nobody to share the card with.
"""

from __future__ import annotations

from typing import Any

# Task types that spend the card. Chat and reasoning are deliberately absent:
# they are what the person is waiting for, and a budget that can block a
# question would make the installation unusable rather than fair.
BUDGETED_TYPES: tuple[str, ...] = (
    "image_gen",
    "image_edit",
    "video",
    "music_gen",
    "voice_isolate",
    "rlm_analysis",
    "media_mux",
)

# What a task of this type is expected to cost, so it is refused before it
# starts rather than after it has spent the last of the budget. Measured values
# from docs/BENCHMARKS.md and docs/VIDEO.md, rounded up.
RESERVE_SECONDS: dict[str, int] = {
    "image_gen": 120,
    "image_edit": 120,
    "video": 900,
    "music_gen": 300,
    "voice_isolate": 120,
    "rlm_analysis": 600,
    "media_mux": 120,
}

_TTL_S = 2 * 24 * 3600


def budget_type(task: dict[str, Any]) -> str:
    """The type of a queue task, wherever the caller put it."""
    return str(task.get("type") or (task.get("data") or {}).get("type") or "")


def _key(login: str, day: str) -> str:
    return f"gpu_budget:seconds:{login}:{day}"


def used_seconds(redis: Any, login: str, day: str) -> int:
    """GPU seconds this account has spent today."""
    if not login:
        return 0
    return int(redis.get(_key(login, day)) or 0)


def check(redis: Any, login: str, task_type: str, limit_minutes: int, day: str) -> tuple[bool, int]:
    """May this task start? Returns ``(allowed, used_seconds)``.

    The reserve is counted, not the expected length: a request that cannot be
    afforded even at its smallest is refused now, and the real cost is charged
    when it finishes.
    """
    limit_seconds = int(limit_minutes) * 60
    if limit_seconds <= 0:
        return True, 0
    used = used_seconds(redis, login, day)
    reserve = RESERVE_SECONDS.get(task_type, 60)
    return used + reserve <= limit_seconds, used


def charge(redis: Any, login: str, task_type: str, seconds: float, day: str) -> int:
    """Add the measured time to today's counter and return the new total."""
    if not login or task_type not in BUDGETED_TYPES:
        return 0
    key = _key(login, day)
    try:
        total = int(redis.incrby(key, max(0, int(round(seconds)))))
        redis.expire(key, _TTL_S)
    except Exception:  # noqa: BLE001 - a counter must never fail a completed task
        return 0
    return total


def remaining_seconds(redis: Any, login: str, limit_minutes: int, day: str) -> int | None:
    """What is left today, or ``None`` when the ceiling is off."""
    if int(limit_minutes) <= 0:
        return None
    return max(0, int(limit_minutes) * 60 - used_seconds(redis, login, day))
