"""FLAI's lifecycle contract on top of the ACE-Step API server.

The upstream server can load a model (`POST /v1/init`), restore one that training
unloaded (`POST /v1/reinitialize`) and unload a LoRA adapter — but nothing releases
the DiT, the VAE, the text encoder or the 0.6B LM. FLAI's resource manager needs the
same shape the LTX sidecar already answers, so it can decide by fact instead of by
container type: ask how much the sidecar holds, then ask it to give the memory back.

The module sits beside the upstream app rather than inside it. `acestep.api_server`
builds the FastAPI object at import time and loads the models in its lifespan, so the
two routes are added to that object and uvicorn serves it. Nothing upstream is
patched: an upstream bump that renames `app.state.handler` fails here, loudly, instead
of silently changing behaviour.

Measured 2026-12-01 on the reference card: after the weights are dropped the process
still holds about 2.2 GB of CUDA context. That is why a 16 GB installation still
restarts the container before loading a 13.5 GB chat model, while a 24 GB card can
keep both.
"""

from __future__ import annotations

import gc
import logging

import torch
from fastapi import Depends

from acestep.api.http.auth import verify_api_key
from acestep.api_server import _wrap_response
from acestep.api_server import app
from acestep.training_v2.model_loader import unload_models

logger = logging.getLogger("flai.contract")

_MEGABYTE = 1024 * 1024


def _handler():
    return getattr(app.state, "handler", None)


def _llm_handler():
    return getattr(app.state, "llm_handler", None)


def _megabytes(value: int | float) -> int:
    return int(round(float(value) / _MEGABYTE))


def _release(handler, attribute: str, label: str, unloaded: list[str]) -> None:
    """Drop one component's weights and hand its VRAM back right away.

    `unload_models` moves the model to the CPU before deleting it, which costs a
    RAM spike the size of the component; running it one component at a time keeps
    that spike bounded and lets `empty_cache` return each block before the next.
    """
    component = getattr(handler, attribute, None)
    if component is None:
        return
    try:
        unload_models(component)
    except Exception:  # noqa: BLE001 - a half-released component still leaves the handler usable
        logger.exception("[contract] could not release %s", label)
    setattr(handler, attribute, None)
    unloaded.append(label)


@app.get("/v1/vram_info")
async def vram_info(_: None = Depends(verify_api_key)):
    """What the sidecar currently holds, so the caller can plan an eviction."""
    handler = _handler()
    llm = _llm_handler()

    allocated_mb = reserved_mb = total_mb = 0
    if torch.cuda.is_available():
        allocated_mb = _megabytes(torch.cuda.memory_allocated())
        reserved_mb = _megabytes(torch.cuda.memory_reserved())
        total_mb = _megabytes(torch.cuda.get_device_properties(0).total_memory)

    return _wrap_response(
        {
            "models_loaded": getattr(handler, "model", None) is not None,
            "lm_loaded": bool(getattr(llm, "llm_initialized", False)),
            "cuda_allocated_mb": allocated_mb,
            "cuda_reserved_mb": reserved_mb,
            "device_total_mb": total_mb,
        }
    )


@app.post("/v1/unload")
async def unload_service(_: None = Depends(verify_api_key)):
    """Release every model the sidecar loaded, keeping the process alive.

    The card is reclaimed but the process keeps its CUDA context (~2.2 GB measured),
    so this is the cheap half of a restart: the next `/v1/init` pays ~18 s of model
    loading instead of a full container start plus the same loading.
    """
    handler = _handler()
    llm = _llm_handler()
    unloaded: list[str] = []

    if handler is not None:
        _release(handler, "text_encoder", "text_encoder", unloaded)
        _release(handler, "vae", "vae", unloaded)
        _release(handler, "model", "dit", unloaded)
        handler.text_tokenizer = None
        # `last_init_params` is kept on purpose: `/v1/init` and `/v1/reinitialize`
        # rebuild the same service from it.

    if llm is not None and getattr(llm, "llm_initialized", False):
        try:
            llm.unload()
            unloaded.append("lm")
        except Exception:  # noqa: BLE001
            logger.exception("[contract] could not release the LM")

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.ipc_collect()

    logger.info("[contract] unloaded %s", unloaded or "nothing")
    return _wrap_response({"unloaded": unloaded, "models_loaded": False})
