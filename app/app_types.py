# app/app_types.py
"""Typed Flask subclass for FLAI's runtime attributes.

``create_app`` returns a plain ``flask.Flask`` cast to this type. The cast is
a typing-only seam: it lets mypy see ``app.modules`` and ``app.request_queue``
without subclassing at runtime or touching every caller.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from flask import Flask, current_app

if TYPE_CHECKING:
    from app.queue import RedisRequestQueue


class FlaiApp(Flask):
    modules: dict[str, Any]
    request_queue: RedisRequestQueue
    wsgi_app: Callable[..., Any]
    _monitoring_stop_event: threading.Event
    _monitoring_thread: threading.Thread | None
    _last_task_time: float
    _slm_watcher_stop: threading.Event
    _slm_watcher_thread: threading.Thread | None
    _merge_last_queued: float
    _watchdog_stop: threading.Event
    _watchdog_thread: threading.Thread | None


def current_flai_app() -> FlaiApp:
    return cast(FlaiApp, current_app)
