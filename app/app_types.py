# app/app_types.py
"""Typed Flask subclass for FLAI's runtime attributes.

``create_app`` returns a plain ``flask.Flask`` cast to this type. The cast is
a typing-only seam: it lets mypy see ``app.modules`` and ``app.request_queue``
without subclassing at runtime or touching every caller.

``modules`` is a ``TypedDict`` rather than ``dict[str, BaseModule]`` because
the modules have no common base class: ``SlmModule``, ``SearchModule``,
``CamModule``, ``AudioModule``, ``MultimodalModule``, ``SdCppModule``,
``TTSModule`` and ``VideoModule`` all derive from ``TranslationMixin``, while
``RagModule``, ``RlmModule``, ``CrawlerModule`` and ``MusicModule`` derive from
nothing at all. A single value type would therefore have been a lie for every
key but ``base``, and a union would have needed a narrowing at each of the 174
lookups. One row per key keeps ``app.modules["rag"].search(...)`` precise and
``.get("slm")`` optional without a cast.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypedDict, cast

from flask import Flask, current_app

if TYPE_CHECKING:
    from app.queue import RedisRequestQueue
    from modules.audio import AudioModule
    from modules.base import BaseModule
    from modules.cam import CamModule
    from modules.crawler import CrawlerModule
    from modules.multimodal import MultimodalModule
    from modules.music import MusicModule
    from modules.rag import RagModule
    from modules.rlm import RlmModule
    from modules.sd_cpp import SdCppModule
    from modules.search import SearchModule
    from modules.slm import SlmModule
    from modules.tts import TTSModule
    from modules.video import VideoModule


class ModuleMap(TypedDict, total=False):
    """Every key ``create_app`` puts into ``app.modules``, with its exact type.

    There is no common base class — the modules share behaviour, not ancestry,
    and a ``dict[str, BaseModule]`` would have been a lie the moment the first
    ``SlmModule`` was stored. One key per row keeps a lookup precise; ``base``
    and the three always-present modules are still optional because the build
    is incremental and tests construct partial apps.
    """

    base: BaseModule
    multimodal: MultimodalModule
    rlm: RlmModule
    crawler: CrawlerModule
    image: SdCppModule
    video: VideoModule
    music: MusicModule
    cam: CamModule
    rag: RagModule
    audio: AudioModule
    slm: SlmModule
    tts: TTSModule
    search: SearchModule


class FlaiApp(Flask):
    modules: ModuleMap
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
