"""VRAM/RAM fit estimation helpers shared by the admin Models tab and Model Hub.

Extracted verbatim from app/routes/admin.py (v12.2) so Model Hub can reuse the
same tier classification without importing route code. app/routes/admin.py
re-exports these names for backward compatibility — no behavior changes.
"""

import os
import re

import requests
from flask_babel import gettext as _


def _find_gguf_path(name: str, models_dir: str = "/models") -> str | None:
    """Find a GGUF file by name (with or without .gguf suffix), searching
    the models directory and any subdirectories."""
    if not name.endswith(".gguf"):
        name = name + ".gguf"
    full = os.path.join(models_dir, name)
    if os.path.exists(full):
        return full
    for root, _dirs, files in os.walk(models_dir):
        for f in files:
            if f == name:
                return os.path.join(root, f)
    return None


def _get_actual_vram_mb() -> tuple[int | None, int | None]:
    """Return (used_vram_mb, total_vram_mb) from platform_detect, or (None, None)."""
    try:
        from app.platform_detect import get_platform_info
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        info = get_platform_info(rm.hardware.platform)
        if info.total_vram_mb > 0:
            return info.used_vram_mb, info.total_vram_mb
    except Exception:
        pass
    return None, None


def _platform_has_gpu() -> bool:
    """True when a usable GPU (nonzero VRAM) is detected."""
    return _get_actual_vram_mb()[1] not in (None, 0)


def _estimate_model_vram(
    file_size_mb: float,
    block_count: int,
    ngl: int,
    expert_count: int = 0,
    ctx_size: int = 8192,
    cache_type: str = "q4_0",
    supports_mtp: bool = False,
    mmproj_size_mb: float = 0,
    kv_per_token: float | None = None,
) -> dict:
    """Estimate VRAM usage for a model with given parameters.

    Returns dict with model_vram_mb, kv_cache_mb, compute_mb, total_mb, ngl.
    """
    # Model weights on GPU (layers * per-layer estimate)
    # For MoE: experts stay on CPU, ~95% of per-layer weight is dense (attention + FFN gate/up/down)
    moe_factor = 0.95 if expert_count > 0 else 1.0
    # MTP draft prediction layers add ~15% overhead to model weights in VRAM
    mtp_factor = 1.15 if supports_mtp else 1.0
    ratio = min(1.0, ngl / block_count) if block_count > 0 else 1.0
    model_vram = file_size_mb * ratio * moe_factor * mtp_factor

    # KV cache estimate — calibrated against empirical measurements.
    # Per-token KV cache (MB) with q4_0 compression, averaged across model sizes.
    # The caller may pass the per-module calibrated value (see KV_PER_TOKEN_MB in
    # resource_manager.py); otherwise fall back to the old generic constants.
    if kv_per_token is None:
        if cache_type in ("q4_0", "q4_1"):
            kv_per_token = 0.04
        elif cache_type in ("q8_0",):
            kv_per_token = 0.08
        else:  # f16 default
            kv_per_token = 0.16
    kv_cache_mb = ctx_size * kv_per_token

    # Compute buffers (scratch space)
    compute_mb = 400

    # mmproj (vision encoder) is resident in VRAM regardless of n_gpu_layers
    total_mb = model_vram + kv_cache_mb + compute_mb + mmproj_size_mb

    return {
        "model_vram_mb": round(model_vram, 1),
        "kv_cache_mb": round(kv_cache_mb, 1),
        "compute_mb": compute_mb,
        "mmproj_mb": round(mmproj_size_mb, 1),
        "total_mb": round(total_mb, 1),
        "ngl": ngl,
        "ratio": round(ratio, 3),
        "moe_factor": moe_factor,
        "mtp_factor": mtp_factor,
    }


# Bytes per cached value in llama.cpp: q4_0 keeps 32 values in 18 bytes, q8_0 in
# 34, f16 keeps a plain half per value.
_KV_BYTES_PER_VALUE = {"q4_0": 0.5625, "q4_1": 0.5625, "q8_0": 1.0625, "f16": 2.0, "bf16": 2.0}


def _kv_per_token_for_module(module: str, cache_type: str = "q4_0", model_name: str = "") -> float:
    """Per-token KV cache cost (MB) of the model that is actually selected.

    Computed from the GGUF shapes — ``blocks × kv_heads × (key + value) × bytes``
    — so it follows whatever the admin picks: measured on the live card, the
    reasoning model needs 0.022 MB/token where the old module constant said 0.08
    (+1.4 GB of phantom VRAM in the fit verdict), and the multimodal model needs
    0.0396 where it said 0.10 (+2 GB). The module constant stays as a fallback
    for models without metadata.
    """
    if cache_type in _KV_BYTES_PER_VALUE and model_name:
        try:
            from app.utils import get_gguf_models_cached
            from app.vram_probe import kv_per_token_from_metadata

            meta = get_gguf_models_cached("/models").get(model_name.replace(".gguf", ""), {})
            value = kv_per_token_from_metadata(meta, bytes_per_value=_KV_BYTES_PER_VALUE[cache_type])
            if value:
                return value
        except Exception:
            pass

    from app.resource_manager import KV_PER_TOKEN_MB

    if module in KV_PER_TOKEN_MB:
        return KV_PER_TOKEN_MB[module]
    if cache_type in ("q4_0", "q4_1"):
        return 0.04
    if cache_type in ("q8_0",):
        return 0.08
    return 0.16


def _get_total_ram_mb() -> int:
    """Get total system RAM in MB from /proc/meminfo (Linux) or psutil fallback."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    try:
        import psutil

        return psutil.virtual_memory().total // (1024 * 1024)  # type: ignore[no-any-return]
    except Exception:
        return 0


def _get_free_ram_mb() -> int:
    """Get currently available system RAM in MB (/proc/meminfo MemAvailable).

    Used as the offload budget for "GPU+CPU" / "CPU" fit tiers: a model only
    counts as launchable in mixed mode when its non-GPU resident portion fits
    into the RAM that is actually free right now.
    """
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    try:
        import psutil

        avail = psutil.virtual_memory().available  # type: ignore[attr-defined]
        return int(avail) // (1024 * 1024)
    except Exception:
        return 0


def _swap_running_models() -> list[str]:
    """Names of models currently resident in llama-swap via /running.

    llama-swap may return a list of strings or a list of model dicts
    (with a 'model'/'name' field). Empty list when llama-swap is not
    reachable or the direct backend is used.
    """
    if os.getenv("LLAMACP_BACKEND", "llamacpp") != "llama-swap":
        return []
    swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
    import re

    try:
        resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=2)
        if resp.status_code == 200:
            items = resp.json().get("running", []) or []
            names = []
            for it in items:
                if isinstance(it, str):
                    names.append(it)
                elif isinstance(it, dict):
                    # Prefer the GGUF path from cmd (e.g. "-m /models/X/Y.gguf"),
                    # which is what the gguf_models_cache is keyed on.
                    cmd = it.get("cmd") or ""
                    m = re.search(r"-m\s+(\S+\.gguf)", cmd)
                    if m:
                        names.append(m.group(1).rsplit("/", 1)[-1])
                    else:
                        names.append(it.get("name") or it.get("model") or "")
            return [n for n in names if n]
    except Exception:
        pass
    return []


def _get_llama_swap_running_ram_mb() -> int:
    """RAM (MB) held by llama-swap models that are currently loaded.

    A model selected in the Model Hub replaces whatever is resident right now,
    so this memory counts as free for the fit calculation.
    """
    from app.utils import get_gguf_models_cached

    running = _swap_running_models()
    if not running:
        return 0
    cache = get_gguf_models_cached("/models")
    total = 0
    for name in running:
        meta = cache.get(str(name).replace(".gguf", ""), {})
        size = meta.get("file_size_mb") or 0
        if size:
            total += int(size)
    return total


# Thresholds for tier classification (tuned for 8/12/16+ GB GPU tiers)
def _largest_fitting_ctx(
    vram_budget_mb: float,
    model_vram_mb: float,
    compute_mb: float,
    mmproj_mb: float,
    kv_per_token: float,
    floor: int = 2048,
    step: int = 1024,
) -> int | None:
    """Largest context window at which the model still fits fully on the GPU.

    KV cache grows linearly with the window and cannot be offloaded layer by
    layer the way weights can, so an oversized window is its own failure mode:
    the model fits, the window does not. Returns None when even ``floor`` does
    not fit, or when the model itself already exceeds the budget.
    """
    if kv_per_token <= 0:
        return None
    room = vram_budget_mb - model_vram_mb - compute_mb - mmproj_mb
    if room < floor * kv_per_token:
        return None
    largest = int(room / kv_per_token / step) * step
    return largest if largest >= floor else None


DEFAULT_VRAM_FIT_PERCENT = 95
# vram_needed / total_vram <= this share => good. The share is a setting because
# a host that only runs FLAI can give the model more of the card than one with a
# desktop on it; measured 2026-12-11, a 128k Qwen3.6 window fits at 14 831 MiB of
# 16 311 but the fixed 85% budget called it a CPU offload. 95 is the default: the
# 16 GB IQ3_XXS at 131 072 and the 24 GB Q4_K_M at 131 072 both miss an 85 %
# budget by 129–383 MB and would offload a layer for nothing.
def vram_fit_ratio() -> float:
    """The share of total VRAM a full-GPU load may use, as a fraction."""
    from app.config import setting

    try:
        percent = float(setting("VRAM_FIT_PERCENT", DEFAULT_VRAM_FIT_PERCENT) or DEFAULT_VRAM_FIT_PERCENT)
    except (TypeError, ValueError):
        percent = DEFAULT_VRAM_FIT_PERCENT
    return max(0.5, min(1.0, percent / 100.0))
TIER_RAM_HEADROOM_MB = 2048  # 2GB OS/other reserved


def _classify_model_fit(
    model_name: str,
    context_length: int,
    file_size_mb: float | None = None,
    block_count: int | None = None,
    module: str = "multimodal",
    kv_heads: int | None = None,
    head_dim: int | None = None,
) -> dict:
    """Classify whether a model can be loaded and in what mode.

    Three tiers:
    - good: fits fully in VRAM
    - cpu_offload: needs partial CPU offload (degrade n_gpu_layers)
    - impossible: doesn't fit even with full CPU offload (not enough RAM)

    Returns dict with tier, can_save, ngl_recommended, message, and metadata.
    """
    from app.utils import get_gguf_models_cached

    # Defaults for unknown model
    model_key = model_name.replace(".gguf", "")
    cache = get_gguf_models_cached("/models")
    cached = cache.get(model_key, {})

    # Prefer passed-in values, fall back to cache
    if file_size_mb is None:
        file_size_mb = cached.get("file_size_mb")
    if block_count is None:
        block_count = cached.get("block_count")

    arch_max_ctx = cached.get("context_length")
    ngl_total = block_count or 32

    total_vram = _get_actual_vram_mb()[1]
    has_gpu = _platform_has_gpu()
    if total_vram is None or total_vram <= 0:
        total_vram = 0
    total_ram = _get_total_ram_mb()
    # RAM held by currently resident llama-swap models counts as free: selecting
    # a new model replaces them, so their memory becomes available again.
    free_ram_mb = _get_free_ram_mb() + _get_llama_swap_running_ram_mb()

    # If model is not in cache and we don't have file_size, try reading from GGUF file
    if not file_size_mb or not block_count:
        gguf_path = _find_gguf_path(model_name)
        if gguf_path and os.path.exists(gguf_path):
            file_size_mb = os.path.getsize(gguf_path) / (1024 * 1024)
            try:
                import gguf

                reader = gguf.GGUFReader(gguf_path)
                arch = None
                for key in reader.fields:
                    if "." in key and not key.startswith("GGUF") and not key.startswith("general"):
                        arch = key.split(".")[0]
                        break
                if arch:
                    bc_key = f"{arch}.block_count"
                    if bc_key in reader.fields:
                        raw_val = reader.fields[bc_key].parts[-1]
                        if hasattr(raw_val, "tolist"):
                            arr = raw_val.tolist()
                            block_count = int(arr[0]) if isinstance(arr, list) and len(arr) == 1 else int(raw_val)  # type: ignore[arg-type]
                        else:
                            block_count = int(raw_val) if raw_val is not None else None
            except Exception:
                pass

    # If model is still not resolvable, block save
    if not file_size_mb or not block_count:
        return {
            "tier": "unknown",
            "can_save": False,
            "ngl_recommended": ngl_total,
            "ngl_total": ngl_total,
            "vram_mb": 0,
            "file_mb": 0,
            "kv_cache_mb": 0,
            "total_vram_mb": total_vram,
            "system_ram_mb": total_ram,
            "free_ram_mb": free_ram_mb,
            "platform": "gpu" if has_gpu else "cpu",
            "arch_max_ctx": arch_max_ctx,
            "message": _("Model metadata not found. Run 'Refresh models' first."),
        }

    file_mb = float(file_size_mb)

    # Qwen4 keeps its per-layer n-gram table in system RAM, never in VRAM, and
    # its MTP head is a separate file that is not loaded: the panel must charge
    # the table to RAM and must not charge the MTP factor to the weights.
    qwen4 = str(cached.get("architecture") or "").lower() == "qwen4exp"
    ple_mb = ple_table_mb(model_name) if qwen4 else 0
    mtp_enabled = bool(cached.get("supports_mtp", False)) and not qwen4

    # 1. Compute VRAM needed for current context (with full GPU offload)
    from app.utils import get_mmproj_size_mb

    mmproj_mb = get_mmproj_size_mb(model_name) if module in ("multimodal", "universal") else 0
    # A model that is not on disk (Model Hub) has no GGUF cache entry: the repo's
    # config.json carries the KV shapes, so the estimate can still use them.
    kv_per_token = None
    if kv_heads and head_dim and block_count:
        from app.vram_probe import kv_per_token_from_metadata

        kv_per_token = kv_per_token_from_metadata(
            {
                "block_count": int(block_count),
                "head_count_kv": int(kv_heads),
                "key_length": int(head_dim),
                "value_length": int(head_dim),
                "full_attention_interval": cached.get("full_attention_interval"),
            }
        )
    if not kv_per_token:
        kv_per_token = _kv_per_token_for_module(module, "q4_0", model_name)

    est = _estimate_model_vram(
        file_size_mb=file_mb,
        block_count=block_count,
        ngl=ngl_total,
        expert_count=0 if qwen4 else (cached.get("expert_count") or 0),
        ctx_size=max(int(context_length), 1),
        supports_mtp=mtp_enabled,
        mmproj_size_mb=mmproj_mb,
        kv_per_token=kv_per_token,
    )
    vram_full_mb = int(est["total_mb"])
    kv_cache_mb = int(est["kv_cache_mb"])

    # A real measurement of this model at this window already contains the
    # compute buffers the formula only approximates; it wins when it is current.
    try:
        from app.database import get_vram_estimate

        row = get_vram_estimate(module, model_name=model_name) or {}
        same_model = (row.get("model_name") or "").replace(".gguf", "") == str(model_name).replace(".gguf", "")
        same_window = int(row.get("context_length") or 0) == int(context_length)
        candidate = int(row.get("measured_vram_mb") or 0)
        if same_model and same_window and candidate and (not total_vram or candidate <= total_vram):
            vram_full_mb = candidate
    except Exception:
        pass

    # 2. Tier classification
    # On a GPU-less host a model can only be "CPU" (fits in free RAM) or
    # "impossible" — never "good", since there is no VRAM to fit into.
    if not has_gpu:
        # The whole model lives in RAM: weights + KV cache + compute buffers.
        # The PLE table is resident even with every transformer layer on the GPU.
        needed = int(file_mb + kv_cache_mb + 400 + ple_mb)
        ram_budget = max(0, free_ram_mb - TIER_RAM_HEADROOM_MB)
        kv_per_token = (kv_cache_mb / context_length) if context_length else 0
        ctx_fit = _largest_fitting_ctx(
            ram_budget, file_mb + ple_mb, 400, mmproj_mb, float(kv_per_token)
        )
        if ctx_fit is not None and ctx_fit < int(context_length) and needed > ram_budget:
            return {
                "tier": "cpu_offload",
                "can_save": True,
                "ngl_recommended": 0,
                "ngl_total": ngl_total,
                "vram_mb": vram_full_mb,
                "file_mb": round(file_mb, 1),
                "kv_cache_mb": kv_cache_mb,
                "total_vram_mb": 0,
                "system_ram_mb": total_ram,
                "free_ram_mb": free_ram_mb,
                "platform": "cpu",
                "arch_max_ctx": arch_max_ctx,
                "ctx_recommended": ctx_fit,
                "message": _(
                    "⚠ Fits only with a smaller context: {fit} instead of {requested} "
                    "({kv} MB of KV cache at the requested window)."
                ).format(fit=ctx_fit, requested=int(context_length), kv=kv_cache_mb),
            }
        if needed <= ram_budget:
            tier = "cpu_offload"
            ngl_recommended = 0
            can_save = True
            message = _("⚠ Runs on CPU only: {needed} MB needed, {free} MB free RAM.").format(
                needed=needed, free=free_ram_mb
            )
        else:
            tier = "impossible"
            ngl_recommended = 0
            can_save = False
            message = _("✗ Model cannot be loaded. Needs {needed} MB (file + KV cache), free RAM {free} MB.").format(
                needed=needed, free=free_ram_mb
            )
        return {
            "tier": tier,
            "can_save": can_save,
            "ngl_recommended": ngl_recommended,
            "ngl_total": ngl_total,
            "vram_mb": vram_full_mb,
            "file_mb": round(file_mb, 1),
            "kv_cache_mb": kv_cache_mb,
            "total_vram_mb": 0,
            "system_ram_mb": total_ram,
            "free_ram_mb": free_ram_mb,
            "platform": "cpu",
            "arch_max_ctx": arch_max_ctx,
            "message": message,
        }

    vram_budget = total_vram * vram_fit_ratio()
    ram_budget = max(0, free_ram_mb - TIER_RAM_HEADROOM_MB)

    # Qwen4's n-gram table is resident in RAM even when every layer is on the
    # GPU. If it cannot fit in the free RAM, no context or ngl makes the model
    # launchable — say so before suggesting a smaller window.
    if ple_mb > ram_budget:
        return {
            "tier": "impossible",
            "can_save": False,
            "ngl_recommended": 0,
            "ngl_total": ngl_total,
            "vram_mb": vram_full_mb,
            "file_mb": round(file_mb, 1),
            "kv_cache_mb": kv_cache_mb,
            "total_vram_mb": total_vram,
            "system_ram_mb": total_ram,
            "free_ram_mb": free_ram_mb,
            "platform": "gpu",
            "arch_max_ctx": arch_max_ctx,
            "message": _(
                "✗ Model cannot be loaded. Its n-gram table needs {table} MB of RAM, available {free} MB."
            ).format(table=ple_mb, free=free_ram_mb),
        }

    if vram_full_mb <= vram_budget:
        tier = "good"
        ngl_recommended = ngl_total
        message = _("✓ Fits in VRAM: {vram} MB / {total} MB").format(vram=vram_full_mb, total=total_vram)
        can_save = True
    else:
        # An oversized window is its own failure mode: KV cannot be offloaded
        # layer by layer, so check whether a smaller window makes the model fit
        # fully before falling back to a partial CPU offload of the weights.
        kv_per_token = (kv_cache_mb / context_length) if context_length else 0
        ctx_fit = _largest_fitting_ctx(
            vram_budget, est["model_vram_mb"], 400, mmproj_mb, float(kv_per_token)
        )
        if ctx_fit is not None and ctx_fit < int(context_length):
            tier = "cpu_offload"
            ngl_recommended = ngl_total
            can_save = True
            message = _(
                "⚠ Fits only with a smaller context: {fit} instead of {requested} "
                "({kv} MB of KV cache at the requested window)."
            ).format(fit=ctx_fit, requested=int(context_length), kv=kv_cache_mb)
            return {
                "tier": tier,
                "can_save": can_save,
                "ngl_recommended": ngl_recommended,
                "ngl_total": ngl_total,
                "vram_mb": vram_full_mb,
                "file_mb": round(file_mb, 1),
                "kv_cache_mb": kv_cache_mb,
                "total_vram_mb": total_vram,
                "system_ram_mb": total_ram,
                "free_ram_mb": free_ram_mb,
                "platform": "gpu",
                "arch_max_ctx": arch_max_ctx,
                "ctx_recommended": ctx_fit,
                "message": message,
            }

        # Try to find the largest ngl where both VRAM and RAM fit.
        # weights_on_gpu = file × (ngl/ngl_total)
        # weights_on_ram = file × (1 - ngl/ngl_total) = file - weights_on_gpu
        # kv is in VRAM (or partially in RAM; we treat as VRAM-side for safety)
        # overhead (compute buffers) is on GPU.
        # mmproj (vision encoder) is always resident in VRAM, regardless of ngl.
        # Find ngl_max such that:
        #   weights_on_gpu + kv + overhead + mmproj <= vram_budget
        #   file - weights_on_gpu + overhead <= ram_budget
        # Solving for weights_on_gpu:
        #   weights_on_gpu <= vram_budget - kv - overhead - mmproj
        #   file - weights_on_gpu <= ram_budget - overhead
        #   weights_on_gpu >= file - (ram_budget - overhead)
        vram_for_weights = vram_budget - kv_cache_mb - 400 - mmproj_mb
        ram_for_weights = ram_budget - 400 - ple_mb
        max_gpu_weights = min(vram_for_weights, file_mb)
        # We need: file_mb - gpu_weights <= ram_for_weights → gpu_weights >= file_mb - ram_for_weights
        min_gpu_weights = max(0, file_mb - ram_for_weights)

        if max_gpu_weights <= min_gpu_weights:
            # No ngl value makes both sides fit
            needed = int(file_mb + kv_cache_mb + ple_mb)
            tier = "impossible"
            ngl_recommended = 0
            message = _(
                "✗ Model cannot be loaded. Needs {needed} MB RAM (file + KV cache), available {total} MB."
            ).format(needed=needed, total=total_ram)
            can_save = False
        else:
            # Pick a value within the feasible range. Use min for stability
            # (less GPU usage → less likely to OOM on other tasks).
            gpu_weights = max(min_gpu_weights, min(max_gpu_weights, vram_for_weights))
            ratio = gpu_weights / file_mb if file_mb else 0
            ngl_recommended = max(1, int(ngl_total * ratio))
            cpu_layers = ngl_total - ngl_recommended
            tier = "cpu_offload"
            message = _(
                "⚠ Partial CPU offload: {ngl}/{total_layers} layers on GPU, {cpu} on RAM. ~5-10× slower."
            ).format(ngl=ngl_recommended, total_layers=ngl_total, cpu=cpu_layers)
            can_save = True

    return {
        "tier": tier,
        "can_save": can_save,
        "ngl_recommended": ngl_recommended,
        "ngl_total": ngl_total,
        "vram_mb": vram_full_mb,
        "file_mb": round(file_mb, 1),
        "kv_cache_mb": kv_cache_mb,
        "total_vram_mb": total_vram,
        "system_ram_mb": total_ram,
        "free_ram_mb": free_ram_mb,
        "platform": "gpu",
        "arch_max_ctx": arch_max_ctx,
        "message": message,
    }


# ── Wan 2.2 TI2V 5B video footprint ──
# Latent volume: VAE stride 16 spatially and 4 temporally (4n+1 frames).
# Measured on the live 16 GB card (nvidia-smi polled every 2 s during the run):
# 832×480×121 at 4 steps peaked at 15 340 MB of card-wide usage, i.e. ~15.0 GB
# for the pipeline. The fixed part is the Q4 transformer (3.4 GB) + Wan VAE
# (0.4 GB) + umt5-xxl encoder (6.0 GB, loaded to the GPU by default) + CUDA
# context; the remainder scales with the latent volume. The same slope puts
# 640×384×121 at ~13.0 GB and 720p (1280×704×121) at ~21 GB — both measured
# against the same base, which is why 720p needs --offload-to-cpu on 16 GB.
WAN_VIDEO_VRAM_BASE_MB = 9_800
WAN_VIDEO_VRAM_MB_PER_LATENT_UNIT = 0.1075
# The umt5-xxl text encoder is ~6 GB of that base. Below 12 GB of VRAM the
# sd.cpp wrapper streams it from RAM instead (--offload-to-cpu), which is what
# makes a full 480p clip possible on an 8 GB card at the cost of speed.
WAN_VIDEO_TEXT_ENCODER_MB = 6_000


def wan_video_vram_mb(
    width: int, height: int, num_frames: int, encoder_out_of_vram: bool = False
) -> int:
    """Estimated peak VRAM (MB) for one Wan 2.2 5B clip at the given size."""
    latents = (
        max(1, int(width) // 16)
        * max(1, int(height) // 16)
        * max(1, (int(num_frames) - 1) // 4 + 1)
    )
    base = WAN_VIDEO_VRAM_BASE_MB - (WAN_VIDEO_TEXT_ENCODER_MB if encoder_out_of_vram else 0)
    return int(base + latents * WAN_VIDEO_VRAM_MB_PER_LATENT_UNIT)


# Measured on the reference 16 GB card (nvidia-smi every 200 ms, 2026-11-21):
# ACE-Step 1.5 2B turbo + 0.6B LM idles at ~5 500 MB and peaks at 6 887 MB for a
# 30 s song (6 851 MB at 30 s, 6 867 MB at 40 s, 6 861 MB at 60 s — the fixed
# part dominates). The delta above the 30 s song is ~30 MB per 10 s of audio.
MUSIC_VRAM_BASE_MB = 6_900
MUSIC_VRAM_MB_PER_10S = 30
MUSIC_VRAM_CAP_MB = 8_000


# Measured 2026-12-04 on a 16 GB card, 20 s clip, --precision fp32: the isolation
# peak follows the render chunk, not the recording. (chunk seconds, card-wide MB)
VOICE_ISOLATION_CHUNK_MB: tuple[tuple[float, int], ...] = (
    (0.5, 1200),
    (1.0, 2200),
    (2.0, 3200),
    (4.0, 4800),
    (8.0, 8500),
)


def voice_isolation_vram_mb(chunk_seconds: float = 0.0) -> int:
    """Measured peak for one isolation call, chosen by its render chunk.

    ``0`` means the checkpoint default (8 s). A chunk that was not measured is
    charged at the next larger one, so an unmeasured value can never reserve less
    than the call might take. Above 8 s the peak is charged as the 8 s row: no
    measurement exists there and the checkpoint's own default is the ceiling.
    """
    if chunk_seconds <= 0:
        return VOICE_ISOLATION_CHUNK_MB[-1][1]
    for chunk, mb in VOICE_ISOLATION_CHUNK_MB:
        if chunk_seconds <= chunk:
            return mb
    return VOICE_ISOLATION_CHUNK_MB[-1][1]


def music_vram_mb(duration_s: int = 30) -> int:
    """Estimated peak VRAM (MB) for one ACE-Step 1.5 song of the given length."""
    extra = max(0, int(duration_s) - 30) // 10 * MUSIC_VRAM_MB_PER_10S
    return min(MUSIC_VRAM_CAP_MB, MUSIC_VRAM_BASE_MB + extra)


# Qwen4's second GGUF shard is not transformer weights: it holds only the
# per-layer n-gram table (`per_layer_token_embd`, 20.5 billion values). Llama.cpp
# keeps it in system RAM with `-ot per_layer_token_embd\.weight=CPU`, and the transformer
# stays on the card. Treating the shard as weights doubles the VRAM estimate and
# makes the fitter offload real layers; treating it as nothing hides 11.5 GB of
# RAM. These helpers keep both numbers honest.
_SPLIT_RE = re.compile(r"^(?P<prefix>.+)-(?P<num>\d{4,5})-of-(?P<total>\d{4,5})\.gguf$", re.IGNORECASE)


def is_qwen4_model(model_name: str, cache: dict | None = None) -> bool:
    """True when the GGUF declares Qwen4's architecture.

    Read from the GGUF cache (``architecture``), which the scanner fills from
    the file header, so no file is opened here.
    """
    try:
        if cache is None:
            from app.utils import get_gguf_models_cached

            cache = get_gguf_models_cached("/models")
        meta = cache.get(str(model_name).replace(".gguf", "")) or {}
        return str(meta.get("architecture") or "").lower() == "qwen4exp"
    except Exception:  # noqa: BLE001 - an unknown model is simply not Qwen4
        return False


def split_siblings(model_path: str) -> list[str]:
    """Every GGUF of the same multi-part set as ``model_path``, in order."""
    import glob
    import os as _os

    base = _os.path.basename(model_path)
    match = _SPLIT_RE.match(base)
    if not match:
        return [model_path]
    pattern = _os.path.join(_os.path.dirname(model_path), f"{match.group('prefix')}-*-of-{match.group('total')}.gguf")
    return sorted(glob.glob(pattern))


def ple_table_mb_for_path(model_path: str) -> int:
    """Size of the per-layer n-gram table shipped as the last shard (MB)."""
    import os as _os

    files = split_siblings(model_path)
    if len(files) < 2:
        return 0
    try:
        return int(_os.path.getsize(files[-1]) / (1024 * 1024))
    except OSError:
        return 0


def ple_table_mb(model_name: str, models_dir: str = "/models") -> int:
    """The table's size for a model named in the config, found under ``/models``."""
    import glob
    import os as _os

    name = str(model_name).replace(".gguf", "")
    matches = sorted(glob.glob(_os.path.join(models_dir, "**", name + ".gguf"), recursive=True))
    if not matches:
        return 0
    return ple_table_mb_for_path(matches[0])
