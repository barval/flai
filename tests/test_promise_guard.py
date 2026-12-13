"""An announced background task must be created, not merely claimed."""

from __future__ import annotations

import pytest

from app.queue import _promises_action

pytestmark = pytest.mark.unit


def test_a_claimed_background_task_is_a_promise():
    """Measured 2026-12-13: no task existed, the answer said it was scheduled."""
    assert _promises_action("Фоновая задача поставлена на 16:35 сегодня.")
    assert _promises_action("Я создал фоновую задачу и она уже выполняется.")
    assert _promises_action("A background task has been created for this.")


def test_an_ordinary_answer_is_not_a_promise():
    assert not _promises_action("12,5 % от 148 500 = 18 562,5")
    assert not _promises_action("Вот что нашлось в договоре: штраф 12,5 %.")
