"""A media step asks its own goal, not the whole request.

Measured 2026-11-27: the camera step of "look at the living room, describe it and
save the description" received the task title — the entire request — and the
description came back with "I cannot create files" appended, which the checkpoint
then accepted.
"""

import pytest

from app.tasks.executor import TaskExecutor

pytestmark = pytest.mark.unit


def test_the_step_goal_wins_over_the_request():
    task = {"title": 'посмотри что в гостиной и сохрани в документ "Гостиная.txt"'}
    step = {"goal": "Камера: сделай снимок гостиной и опиши всё, что видно"}

    assert TaskExecutor._step_question(task, step) == step["goal"]


def test_the_request_is_the_fallback_when_a_step_has_no_goal():
    assert TaskExecutor._step_question({"title": "посмотри что в гостиной"}, {"goal": ""}) == "посмотри что в гостиной"
