"""Lifecycle routes for the voice isolator sidecar.

The music sidecar answers the same two routes (``services/music/flai_contract.py``),
so ``resource_manager`` can decide what a media service holds by asking it
instead of inferring it from the container type. The isolator holds nothing
between requests — the CLI runs in a child process and its CUDA memory goes away
with it — so an idle service reports zero and ``/v1/unload`` only ever ends a
running child.

The routes are registered by the real sidecar with two callables, which keeps
this module free of the model, torch and the request handling in ``app.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flask import Flask, jsonify


def _cuda_usage_mb() -> tuple[int, int, int]:
    """(allocated, reserved, device total) in MB, or zeros without CUDA.

    The CPU image has no torch at all and the CUDA image imports it lazily, so a
    missing torch is the normal CPU answer, not an error.
    """
    try:
        import torch

        if not torch.cuda.is_available():
            return 0, 0, 0
        allocated = int(torch.cuda.memory_allocated() / (1024 * 1024))
        reserved = int(torch.cuda.memory_reserved() / (1024 * 1024))
        total = int(torch.cuda.get_device_properties(0).total_memory / (1024 * 1024))
        return allocated, reserved, total
    except Exception:  # noqa: BLE001 - a CPU host is the expected path
        return 0, 0, 0


def register_lifecycle(
    app: Flask,
    *,
    is_busy: Callable[[], bool],
    cancel_active: Callable[[], bool],
) -> None:
    """Add ``GET /v1/vram_info`` and ``POST /v1/unload`` to the sidecar.

    ``is_busy`` says whether a child process is running right now; the model is
    only resident while it is. ``cancel_active`` ends that child and reports
    whether there was one, exactly what ``/cancel`` already does.
    """

    @app.get("/v1/vram_info")
    def vram_info() -> Any:
        busy = bool(is_busy())
        allocated, reserved, total = _cuda_usage_mb()
        return jsonify(
            {
                "data": {
                    "models_loaded": busy,
                    "busy": busy,
                    "lm_loaded": False,
                    "cuda_allocated_mb": allocated,
                    "cuda_reserved_mb": reserved,
                    "device_total_mb": total,
                },
                "code": 200,
                "error": None,
            }
        )

    @app.post("/v1/unload")
    def unload() -> Any:
        cancelled = bool(cancel_active())
        return jsonify(
            {
                "data": {"unloaded": True, "cancelled": cancelled},
                "code": 200,
                "error": None,
            }
        )
