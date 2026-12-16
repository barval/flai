"""
Resource Manager — adaptive GPU/CPU/RAM management.

Detects available hardware resources at startup and computes optimal
configuration for llama-server and sd-cli to prevent OOM errors.

Monitors VRAM/RAM usage in real-time and provides gating logic so that
fast-worker tasks don't collide with slow-worker GPU operations.
"""

import contextlib
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests

from app.config import setting

logger = logging.getLogger(__name__)

# Per-module KV cache cost (MB per token, q4_0 quantization) — calibrated
# against nvidia-smi measurements on RTX 5060 Ti at ctx=16384:
#   multimodal: (7912 − 4795(weights) − 1105(mmproj) − 400(overhead)) / 16384 ≈ 0.098
#   reasoning:  (13084 − 11135(weights·moe) − 619(overhead)) / 16384 ≈ 0.081
# Old single-value 0.12 produced −751 MB error for multimodal (missing mmproj)
# and +636 MB for reasoning.
KV_PER_TOKEN_MB: dict[str, float] = {
    "multimodal": 0.10,
    "reasoning": 0.08,
    "embedding": 0.05,
}

# Grace on top of a module's own timeout before its busy flag is abandoned.
BUSY_FLAG_MARGIN_S = 120.0

# A CUDA context and its torch allocator (the LTX wrapper's ~3.5-4 GB, a Whisper
# worker's ~0.5 GB) survive torch.cuda.empty_cache(); anything above this is a
# live process that an unload still has to release, not an idle worker.
IDLE_CUDA_RESERVED_MB = 512
# A music sidecar that released its weights still reports what torch keeps in its
# pool (measured 2026-12-01: ~180 MB after /v1/unload, 2.2 GB after a failed init).
# Below this the process holds nothing worth a release call.
MUSIC_IDLE_CUDA_MB = 512
# The isolator's model lives in a child process and exists only while that child
# runs, so between requests it holds nothing on the card at all. Anything below
# this is the sidecar's own runtime, not a render worth a release call.
VOICE_ISOLATION_IDLE_CUDA_MB = 512


class HardwareInfo:
    """Detected hardware capabilities."""

    def __init__(self) -> None:
        self.total_vram_mb: int = 0
        self.available_vram_mb: int = 0
        self.used_vram_mb: int = 0
        self.total_ram_mb: int = 0
        self.available_ram_mb: int = 0
        self.cpu_count: int = 0
        self.cpu_name: str = ""
        self.gpu_name: str = "unknown"
        self.cuda_detected: bool = False
        # "cuda" | "vulkan" | "none": a Vulkan card is a GPU without being CUDA,
        # and image generation is the caller that needs exactly that distinction.
        self.accelerator: str = "none"
        self.cuda_version: str = ""
        self.platform: str = "cpu"


# A resident model whose share of the card falls below this fraction of its own
# estimate is not on the GPU. llama.cpp keeps the weights in RAM when the card
# could not hold them at load time, and llama-swap never reloads a model whose
# ttl is 0 — measured, a multimodal model placed that way generated 11 tok/s
# instead of 75 (prefill 49 instead of 933) for eight hours, with nothing in the
# log. The floor is well below 1.0 because the estimate ignores the rest of the
# card and because other processes legitimately share it.
PLACEMENT_FLOOR = 0.6
# One unload attempt per model per window: an unload/reload cycle takes seconds,
# so a minute is enough to stop a storm, and a ten-minute window once held a
# correct verdict back while the model ran at 6.7 tok/s.
PLACEMENT_RETRY_SECONDS = 60
# How often the card is read to verify a placement. The chat path asks on every
# message, and reading the card spawns a subprocess: once a minute is enough for
# a placement, which does not change from one message to the next.
PLACEMENT_CHECK_SECONDS = 60


def placement_is_degraded(expected_mb: int, used_vram_mb: int | None) -> bool:
    """True when a lone resident occupies far less VRAM than its own estimate."""
    if not expected_mb or not used_vram_mb or used_vram_mb <= 0:
        return False
    return used_vram_mb < expected_mb * PLACEMENT_FLOOR


def _moe_cpu_layers(deficit_mb: float, weights_full_mb: float, block_count: int) -> int:
    """How many layers' routed experts go to the CPU (``--n-cpu-moe N``).

    The flag takes a *layer* count. Routed experts are ~93 % of a Qwen MoE's
    weights (Qwen4: 32.2B of 34.5B), so one layer's share is
    ``weights_full_mb * 0.93 / block_count``. The earlier code multiplied the
    expert count (256) by the offloaded fraction, which asked llama.cpp to keep
    the experts of 20-50 layers in RAM where 2-12 cover the deficit.
    """
    if block_count <= 0 or weights_full_mb <= 0 or deficit_mb <= 0:
        return 0
    per_layer_mb = max(1.0, weights_full_mb * 0.93 / block_count)
    return max(1, min(block_count, int(deficit_mb / per_layer_mb) + 1))


class ResourceManager:
    """Manages GPU/CPU/RAM resources and computes optimal model configurations.

    Usage:
        rm = ResourceManager()
        rm.detect_hardware()
        config = rm.compute_llamacpp_config('multimodal')
        # config['n_gpu_layers'] -> adaptive value
        # config['can_run_parallel'] -> whether fast-worker can proceed
    """

    def __init__(self) -> None:
        self.hardware = HardwareInfo()
        self._lock = threading.Lock()
        self._sd_busy = False  # True while sd-cli is actively using GPU
        self._sd_busy_since = 0.0
        self._video_busy = False  # True while ltx-video is actively using GPU
        self._video_busy_since = 0.0
        self._vram_wait_busy = False  # True during an ensure_vram_for unload+wait cycle
        self._rlm_busy = False  # True for the whole duration of an RLM analysis
        self._vram_poll_timer: threading.Timer | None = None
        self._vram_poll_interval = 60  # seconds
        self._shutdown_event = threading.Event()
        # LTX-Video unload cache: skip repeat HTTP unload within 30s
        self._last_ltx_unload_at: float = 0.0
        # LTX-Video hang detection: 3 consecutive timeouts -> docker restart
        self._ltx_unload_consecutive_timeouts: int = 0
        self._ltx_restart_initiated_at: float = 0.0
        # Measured KV cost per token, cached for a minute: compute_llamacpp_config
        # runs on every admin action and the value only changes with a new sample.
        self._measured_kv_cache: dict[str, tuple[float, float | None]] = {}
        # Card usage with no llama model resident (desktop, drivers). A
        # measurement is the model's only after this is subtracted; otherwise
        # the desktop is counted twice and the gate demands memory that can
        # never be free (measured 2026-12-06: 15 432 MB needed, 15 067 free).
        self._idle_vram_mb: int | None = None
        # Last time a module was asked for, used as the LRU order when a new
        # model needs room and co-residency is allowed.
        self._model_last_used: dict[str, float] = {}
        # Why the last ensure_vram_for() refused, so the caller can show a
        # localized reason instead of the generic "GPU memory unavailable".
        self.last_refusal: dict[str, Any] | None = None
        # When a model was last reloaded because it sat in RAM instead of VRAM.
        self._placement_retry_at: dict[str, float] = {}
        # When the card was last read to verify a placement.
        self._placement_checked_at: dict[str, float] = {}

    # ── Hardware detection ──

    def detect_hardware(self) -> HardwareInfo:
        """Detect VRAM, RAM, CPU at startup."""
        hw = self.hardware
        hw.cpu_count = os.cpu_count() or 1
        hw.cpu_name = self._detect_cpu_name()

        # Detect RAM
        hw.total_ram_mb = self._detect_total_ram_mb()
        hw.available_ram_mb = self._detect_available_ram_mb()

        # Detect GPU via platform_detect (vendor-agnostic: nvidia/amd/intel/cpu)
        try:
            from app.platform_detect import get_platform_info

            info = get_platform_info()
            hw.platform = info.platform
            hw.gpu_name = info.gpu_name
            hw.total_vram_mb = info.total_vram_mb
            hw.used_vram_mb = info.used_vram_mb
            hw.available_vram_mb = info.available_vram_mb
            hw.cuda_detected = info.cuda_detected
            hw.accelerator = info.accelerator
            hw.cuda_version = info.cuda_version
            if hw.cuda_detected:
                logger.info(
                    f"GPU detected: {hw.gpu_name} ({hw.platform}), "
                    f"VRAM: {hw.total_vram_mb}MB total, "
                    f"{hw.available_vram_mb}MB available, "
                    f"{hw.used_vram_mb}MB used"
                )
            else:
                logger.info(f"No GPU detected ({hw.platform}) — running CPU-only mode")
        except Exception as e:
            logger.warning(f"GPU detection failed: {e}")
            hw.platform = "cpu"
            hw.cuda_detected = False
            hw.accelerator = "none"

        self.hardware = hw
        self._start_vram_polling()
        return hw  # type: ignore[no-any-return]

    def _start_vram_polling(self):
        """Start background VRAM polling."""
        if not self.hardware.cuda_detected:
            return
        self._poll_vram()

    def _poll_vram(self):
        """Query available VRAM via platform_detect and update hardware info."""
        try:
            from app.platform_detect import get_platform_info

            info = get_platform_info(self.hardware.platform)
            if info.total_vram_mb > 0:
                self.hardware.available_vram_mb = info.available_vram_mb
                self.hardware.used_vram_mb = info.used_vram_mb
        except Exception:
            pass
        # Reschedule next poll to keep available_vram_mb fresh (Bug A6 fix)
        if self._vram_poll_interval > 0 and not self._shutdown_event.is_set():
            self._vram_poll_timer = threading.Timer(self._vram_poll_interval, self._poll_vram)
            self._vram_poll_timer.daemon = True
            self._vram_poll_timer.start()

    def _record_idle_vram(self) -> None:
        """Remember the card's baseline usage while no llama model is resident."""
        if self.hardware.total_vram_mb and self.hardware.available_vram_mb is not None:
            self._idle_vram_mb = max(0, self.hardware.total_vram_mb - self.hardware.available_vram_mb)

    def refresh_runtime(self) -> None:
        """Re-read runtime resource stats (RAM, VRAM, CPU) on demand.

        Called by the admin Hardware tab refresh button so that stale
        startup-time values (notably available RAM) are updated live.
        """
        self.hardware.cpu_count = os.cpu_count() or 1
        self.hardware.cpu_name = self._detect_cpu_name()
        self.hardware.total_ram_mb = self._detect_total_ram_mb()
        self.hardware.available_ram_mb = self._detect_available_ram_mb()
        try:
            from app.platform_detect import get_platform_info

            info = get_platform_info(self.hardware.platform)
            if info.total_vram_mb > 0:
                self.hardware.available_vram_mb = info.available_vram_mb
                self.hardware.used_vram_mb = info.used_vram_mb
        except Exception:
            pass

    def _detect_total_ram_mb(self) -> int:
        """Get total system RAM in MB."""
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024  # kB → MB
        except Exception:
            pass
        # Fallback
        try:
            import resource

            return resource.getrlimit(resource.RLIMIT_AS)[0] // (1024 * 1024)
        except Exception:
            return 8192  # Assume 8GB

    def _detect_available_ram_mb(self) -> int:
        """Get available system RAM in MB."""
        try:
            with open("/proc/meminfo") as f:
                total = avail = 0
                for line in f:
                    if line.startswith("MemTotal:"):
                        total = int(line.split()[1]) // 1024
                    elif line.startswith("MemAvailable:"):
                        avail = int(line.split()[1]) // 1024
                return avail if avail > 0 else total
        except Exception:
            return 4096  # Assume 4GB free

    def _detect_cpu_name(self) -> str:
        """Get CPU model name from /proc/cpuinfo."""
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except Exception:
            pass
        return ""

    # Safety caps removed — iterative degradation in compute_llamacpp_config()
    # dynamically computes n_gpu_layers from actual model file_size, block_count,
    # ctx_size, and measured VRAM.  Hardcoded per-tier caps caused OOM-free models
    # (e.g. 9 GB IQ2_XXS) to be needlessly offloaded to CPU on 16 GB GPUs.

    # ── Adaptive config computation ──

    def kv_per_token_for(self, model_type: str) -> float | None:
        """KV cost per token of this model, from its own GGUF shapes (q4_0).

        ``blocks * kv_heads * (key_len + value_len) * bytes`` — the arithmetic
        llama.cpp itself uses, so it follows whatever model the admin picks.
        None when the metadata cache has no shapes for it.
        """
        try:
            from app.model_config import get_model_config
            from app.utils import get_gguf_models_cached
            from app.vram_probe import kv_per_token_from_metadata

            config = get_model_config(model_type) or {}
            model_name = config.get("model_name") or ""
            meta = get_gguf_models_cached("/models").get(model_name.replace(".gguf", ""), {})
            return kv_per_token_from_metadata(meta)
        except Exception as e:
            logger.debug(f"kv_per_token_for[{model_type}]: {e}")
            return None

    def estimate_cpu_ram_mb(self, model_type: str) -> int:
        """RAM the CPU-offloaded part of a model needs (weights + buffers).

        With partial offload llama.cpp keeps the layers that are not on the GPU
        mapped from the GGUF file; they are read from RAM on every forward pass,
        so an estimate larger than the available RAM means paging from disk
        (10-100× slower) or an OOM kill on the KV allocation, not a clean error.
        Zero when every layer is on the GPU.
        """
        try:
            from app.model_config import get_model_config
            from app.utils import get_gguf_models_cached

            if model_type not in ("multimodal", "reasoning", "embedding", "universal"):
                return 0
            config = get_model_config(model_type) or {}
            model_name = str(config.get("model_name") or "").replace(".gguf", "")
            meta = get_gguf_models_cached("/models").get(model_name, {})
            file_mb = float(meta.get("file_size_mb") or 0)
            blocks = int(meta.get("block_count") or 0)
            cfg = self.compute_llamacpp_config(model_type)
            ngl = cfg.get("n_gpu_layers", -1)
            ncm = int(cfg.get("n_cpu_moe", 0) or 0)
            from app.vram_estimate import is_qwen4_model, ple_table_mb

            # Qwen4 with every layer on the GPU still needs its n-gram table in
            # RAM; without this term the estimate answers 0 while 11.5 GB is
            # actually resident, and the gate lets the host run out of memory.
            table_mb = ple_table_mb(model_name) if is_qwen4_model(model_name) else 0

            if ncm > 0 and blocks:
                # Only the routed experts are anonymous memory that must fit.
                # The n-gram table is mmap-backed and reclaimable, so charging it
                # against free RAM refused a load the host can serve (measured
                # 2026-12-12: 17 772 MB estimated against 14 728 MB available).
                return int(file_mb * 0.93 * (ncm / blocks)) + 400
            if ngl == -1 or not file_mb or not blocks:
                return table_mb
            ratio = min(1.0, max(0, int(ngl)) / blocks)
            return int(file_mb * (1.0 - ratio)) + 400 + table_mb
        except Exception as e:
            logger.debug(f"estimate_cpu_ram_mb[{model_type}]: {e}")
            return 0

    RAM_BUDGETS_MB = {"whisper": 2000, "memory_embed": 1024, "postgres": 1024, "kokoro": 2000, "reranker": 1000}

    def ram_need_for(self, service: str) -> int:
        """Resident RAM a non-llama service needs, overridable per deployment."""
        env = {
            "whisper": "WHISPER_RAM_MB",
            "slm": "SLM_RAM_MB",
            "postgres": "POSTGRES_RAM_MB",
            "kokoro": "KOKORO_RAM_MB",
            "reranker": "RERANKER_RAM_MB",
        }.get(service, f"{service.upper()}_RAM_MB")
        return int(os.getenv(env, str(self.RAM_BUDGETS_MB.get(service, 1024))))

    def _refresh_ram(self) -> None:
        self.hardware.available_ram_mb = self._detect_available_ram_mb()
        if not self.hardware.total_ram_mb:
            self.hardware.total_ram_mb = self._detect_total_ram_mb()

    def ensure_ram_for(self, service: str, needed_mb: int | None = None) -> bool:
        """Make room in RAM for a non-llama service (Whisper, SLM, Postgres).

        The biggest lever is the llama models: they only hold RAM as mapped file
        pages, and their weights live in VRAM on a GPU host, so unloading them is
        cheap and frees gigabytes. If that is not enough, the caller gets ``False``
        and a recorded reason instead of a silent swap storm.
        """
        needed = int(needed_mb or self.ram_need_for(service))
        reserve = int(setting("RAM_RESERVE_MB", 1024))
        self.last_refusal = None
        self._refresh_ram()
        if self.hardware.available_ram_mb >= needed + reserve:
            return True

        logger.warning(
            f"ensure_ram_for [{service}]: need {needed}MB + {reserve}MB reserve, "
            f"{self.hardware.available_ram_mb}MB free — unloading idle LLMs"
        )
        with contextlib.suppress(Exception):
            self.unload_llamacpp_model()
        self._refresh_ram()
        if self.hardware.available_ram_mb >= needed + reserve:
            return True

        self.last_refusal = {
            "code": "service_ram_short",
            "service": service,
            "needed_mb": needed,
            "available_mb": self.hardware.available_ram_mb,
        }
        logger.error(
            f"ensure_ram_for [{service}]: still short after unloading LLMs — "
            f"{self.hardware.available_ram_mb}MB free, need {needed + reserve}MB"
        )
        return False

    def _resident_modules(self, swap_url: str) -> list[dict[str, Any]]:
        """Models currently in VRAM, with the footprint and the last request time.

        The footprint is what ``get_vram_needed_mb()`` reports — a measured value
        when one exists for this model and window, the analytical estimate
        otherwise, so an unmeasured resident is budgeted conservatively.
        """
        import requests

        try:
            resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=3)
            items = resp.json().get("running", []) if resp.status_code == 200 else []
        except Exception as e:
            logger.debug(f"_resident_modules: {e}")
            return []

        resident: list[dict[str, Any]] = []
        for item in items:
            name = str(item.get("name") or "")
            if name not in ("reasoning", "multimodal", "embedding", "reranker"):
                continue
            resident.append(
                {
                    "name": name,
                    "mb": self.get_vram_needed_mb(name),
                    "last_used": self._model_last_used.get(name, 0.0),
                }
            )

        if os.getenv("WHISPER_GPU", "").strip().lower() in ("1", "true", "yes"):
            resident.append(
                {
                    "name": "whisper",
                    "mb": self.get_vram_needed_mb("whisper"),
                    "last_used": self._model_last_used.get("whisper", 0.0),
                }
            )
        return resident

    def _eviction_plan(self, model_type: str, needed_mb: int, loaded: list[dict[str, Any]]) -> list[str]:
        """Which residents have to go before ``model_type`` can load.

        ``VRAM_CO_RESIDENCY=off`` restores the old all-or-nothing behaviour. In
        ``auto`` the plan keeps every resident that still leaves room for the new
        model plus the headroom a long prompt needs; the least recently used ones
        go first, one at a time.
        """
        mode = str(setting("VRAM_CO_RESIDENCY", "auto")).strip().lower()
        if mode in ("off", "0", "false", "no") or not self.hardware.total_vram_mb:
            return [entry["name"] for entry in loaded]

        from app.vram_probe import DEFAULT_HEADROOM_MB, plan_unloads

        headroom = int(setting("VRAM_HEADROOM_MB", DEFAULT_HEADROOM_MB))
        from app.universal_mode import entry_name

        return plan_unloads(
            loaded,
            needed_mb=needed_mb,
            total_mb=self.hardware.total_vram_mb,
            headroom_mb=headroom,
            # ``loaded`` carries llama-swap entry names, and in single-model mode
            # both roles are served by the ``universal`` entry — protecting the
            # module name instead would schedule a reload before every message.
            protect={entry_name(model_type)},
        )

    def measured_total_mb(self, model_type: str) -> int | None:
        """Footprint measured for this exact model at this exact window.

        Written by ``flask vram-probe --store`` after a real load. A row from a
        different model, a different window or a card that no longer exists is
        ignored — a stale number is worse than the analytical estimate.
        """
        try:
            from app.database import get_vram_estimate
            from app.model_config import get_model_config

            config = get_model_config(model_type) or {}
            model_name = (config.get("model_name") or "").replace(".gguf", "")
            ctx_size = int(config.get("context_length") or 0)
            row = get_vram_estimate(model_type) or {}
            measured = int(row.get("measured_vram_mb") or 0)
            if not measured or not ctx_size:
                return None
            if (row.get("model_name") or "").replace(".gguf", "") != model_name:
                return None
            if int(row.get("context_length") or 0) != ctx_size:
                return None
            if self.hardware.total_vram_mb and measured > self.hardware.total_vram_mb:
                return None
            # A row that leaves less than the configured headroom cannot be a
            # model footprint this card can load: it is a card-wide number that
            # still includes the desktop (measured 2026-12-06).
            headroom = int(setting("VRAM_HEADROOM_MB", 1200))
            if self.hardware.total_vram_mb and measured + headroom > self.hardware.total_vram_mb:
                return None
            # A row can record a failed placement: `measure_model_vram` reads the
            # card, and a model whose weights stayed in RAM is simply not there.
            # Live, 2026-11-05: a 3 230 MB row for Qwen3VL at 32 768 (4 917
            # writes) made get_vram_needed_mb() promise 3 230 MB, so a card
            # holding 2 587 MB looked healthy and the misplaced model was never
            # reloaded — the estimate kept reproducing its own evidence.
            floor_mb = self.model_weights_mb(model_type)
            if floor_mb and measured < floor_mb:
                logger.debug(
                    f"measured_total_mb[{model_type}]: stored {measured}MB is below the model's own "
                    f"{floor_mb}MB of files — a degraded placement, not a footprint; ignoring it"
                )
                return None
            return measured
        except Exception as e:
            logger.debug(f"measured_total_mb[{model_type}]: {e}")
            return None

    def compute_llamacpp_config(self, model_type: str) -> dict[str, Any]:
        """Compute optimal llama-server parameters for given model type.

        Returns dict with:
            n_gpu_layers: how many layers to put on GPU (-1 = all)
            ctx_size: context window size
            cache_capacity: model cache limit
            offload_to_cpu: whether to offload KQV cache to CPU
            cache_type_k: KV cache type for K
            cache_type_v: KV cache type for V
            n_cpu_moe: number of MoE experts to offload to CPU (0 = all on GPU)
        """
        from app.utils import get_gguf_models_cached

        hw = self.hardware
        total_vram = hw.total_vram_mb

        # Get model configuration from database to determine actual file size
        from app.model_config import get_model_config

        model_name = None
        config = None
        try:
            config = get_model_config(model_type)
            if config:
                model_name = config.get("model_name") or config.get("model")
        except Exception:
            pass

        # Context length: from DB config, fallback 8192 (matches default in result dict)
        ctx_size = config.get("context_length") if config else None
        if not ctx_size:
            ctx_size = 8192

        # Try to get model size from GGUF cache
        file_size_mb = None
        block_count = None
        expert_count = 0
        supports_mtp = False
        model_info: dict = {}
        if model_name:
            try:
                gguf_cache = get_gguf_models_cached("/models")
                model_info = gguf_cache.get(model_name.replace(".gguf", ""), {})
                if model_info:
                    file_size_mb = model_info.get("file_size_mb")
                    block_count = model_info.get("block_count")
                    expert_count = model_info.get("expert_count") or 0
                    supports_mtp = model_info.get("supports_mtp", False)
            except Exception:
                pass

        # Fallback to approximate sizes if cache data unavailable
        model_vram = {
            "multimodal": 5000,
            "reasoning": 10000,
            "embedding": 2000,
        }

        # Use actual file size if available, otherwise use fallback estimate
        needed = int(file_size_mb * 1.2) if file_size_mb is not None else model_vram.get(model_type, 3000)
        if supports_mtp:
            needed = int(needed * 1.15)

        # mmproj (vision encoder) is loaded fully into VRAM by llama-server and
        # does NOT scale with n_gpu_layers — account for it as a fixed constant
        # for the multimodal module.
        from app.utils import get_mmproj_size_mb

        mmproj_mb = get_mmproj_size_mb(model_name) if (model_type in ("multimodal", "universal") and model_name) else 0

        # How much VRAM to reserve for other operations (sd-cli, overhead).
        # The 2 GB default matches the historical 85% share. A host that raises
        # VRAM_FIT_PERCENT (it only runs FLAI) gets the difference back: the share
        # is the policy, the reserve is its arithmetic.
        try:
            from app.vram_estimate import vram_fit_ratio

            fit_ratio = vram_fit_ratio()
        except Exception:  # noqa: BLE001 — a settings read must not break the config
            fit_ratio = 0.95
        reserve = 2000 if fit_ratio <= 0.85 else max(400, int(total_vram * (1.0 - fit_ratio)))

        # What the model actually occupies: the weights (scaled by the share of
        # layers kept on the GPU), the KV cache at this window and the compute
        # buffers. The vision encoder is fixed and is already subtracted from
        # ``available_for_model``.
        #
        # The old placement divided the budget by ``file_size * 1.2`` and then
        # added the KV cache, the buffers and the projector to that same number
        # — a footprint counted twice, so a model that fits was trimmed anyway.
        # Measured on Qwen3.6-35B at a 24 576 window: the card held 12 611 MB of
        # 16 311 and the estimator still moved 2 of 40 layers and 12 of 256
        # experts to the CPU, which cost half the throughput (51.8 t/s against
        # 105–119 with every layer on the card).
        moe_factor = 0.95 if expert_count > 0 else 1.0
        # Qwen4 keeps its MTP head in a separate file that ships only on request;
        # charging 15% for a head that is not loaded pushed the fitter into
        # offloading layers of a model that fits (measured 14 084 MB at 24 576).
        is_qwen4 = str((model_info or {}).get("architecture") or "").lower() == "qwen4exp"
        mtp_factor = 1.15 if supports_mtp and not is_qwen4 else 1.0
        weights_full_mb = float(file_size_mb or 0) * moe_factor * mtp_factor
        kv_per_token = self.kv_per_token_for(model_type) or KV_PER_TOKEN_MB.get(model_type, 0.12)
        kv_mb = ctx_size * kv_per_token
        overhead_mb = max(400, int((file_size_mb or 0) * 0.05 + ctx_size * 0.002))
        model_total_mb = weights_full_mb + kv_mb + overhead_mb

        # Qwen4's analytic footprint is ~1.2-1.7 GB short of the card: the MTP
        # draft context keeps its own KV and compute buffers, and the hybrid KV
        # is ~1.85x what kv_per_token_from_metadata() derives from the
        # sparse-attention shapes. Measured 2026-12-12 with GSQ-RCO IQ3_XXS:
        # 15 392 MiB at 131 072 with 12 expert layers on the CPU, while the
        # unadjusted formula saw 15 592 MiB *without* any offload. Charged only
        # for qwen4exp, so a model that fits (Qwen3.6) is not degraded.
        if is_qwen4:
            kv_mb *= 1.85
            model_total_mb = (
                weights_full_mb + kv_mb + overhead_mb + 1500 + int(0.004 * ctx_size)
            )

        is_moe = expert_count > 0

        flash_attn_default = hw.cuda_detected

        result = {
            "n_gpu_layers": -1,  # default: all on GPU
            "ctx_size": ctx_size,
            "cache_capacity": 4096,
            "offload_kqv": False,
            "flash_attn": flash_attn_default,
            "cache_type_k": "q4_0",
            "cache_type_v": "q4_0",
            "n_cpu_moe": 0,
            "warning": "",
        }

        if hw.accelerator == "none":
            # No device at all. An NVIDIA card whose memory could not be read also
            # lands here, as it always did.
            result["n_gpu_layers"] = 0
            result["flash_attn"] = False
            result["warning"] = "No GPU detected — running CPU-only mode"
            return result

        # Calculate n_gpu_layers based on available VRAM and model requirements
        # mmproj always occupies VRAM (independent of n_gpu_layers), so it shrinks
        # the budget available for the main model layers.
        available_for_model = max(0, total_vram - reserve - mmproj_mb)
        if block_count is not None and block_count > 0 and weights_full_mb > 0:
            if model_total_mb <= available_for_model:
                result["n_gpu_layers"] = -1  # the whole model fits, KV and buffers included
            elif is_moe:
                # Keep every attention layer on the GPU and move routed experts
                # only: `--n-cpu-moe N` takes a layer count, not an expert count,
                # and whole-layer offload costs far more (measured 46.8 t/s
                # against 102.5 at 128K on GSQ-RCO IQ3_XXS).
                deficit_mb = max(0.0, model_total_mb - available_for_model)
                result["n_cpu_moe"] = _moe_cpu_layers(deficit_mb, weights_full_mb, block_count)
                result["warning"] = f"{result['n_cpu_moe']}/{block_count} expert layers on CPU"
            else:
                # Only the weights scale with the layer count; KV and buffers stay.
                room_mb = max(0.0, available_for_model - kv_mb - overhead_mb)
                layer_ratio = min(1.0, room_mb / weights_full_mb)
                result["n_gpu_layers"] = max(1, int(block_count * layer_ratio))
                result["offload_kqv"] = True
                result["warning"] = (
                    f"Model partially offloaded ({result['n_gpu_layers']}/{block_count} layers on GPU)"
                )
        elif model_total_mb + reserve + mmproj_mb > total_vram:
            # Model doesn't fit fully — reduce layers based on estimate
            result["n_gpu_layers"] = max(10, int(available_for_model / needed * 32))
            result["offload_kqv"] = True
            result["cache_capacity"] = 2048
            result["warning"] = (
                f"Model {model_type} ({needed}MB) partially offloaded to CPU. Performance may be reduced."
            )

        if total_vram >= 24000:
            # 24GB+ (RTX 3090/4090) — everything fits
            result["cache_capacity"] = 8192
        elif total_vram >= 16000:
            # 16GB (RTX 4060 Ti / 4070) — tight
            if (
                result["n_gpu_layers"] == -1
                and result["n_cpu_moe"] == 0
                and model_total_mb > available_for_model
            ):
                # Override if we didn't catch it above
                result["n_gpu_layers"] = max(10, int(available_for_model / max(model_total_mb, 1) * 32))
                result["offload_kqv"] = True
                result["cache_capacity"] = 2048
        elif total_vram >= 8000:
            # 8 GB — most models need CPU offloading. Only this tier trades the
            # context for speed: the 12 GB tier keeps its 24 576 window now that
            # the 35B runs there with a small, deliberate CPU offload.
            if result["n_gpu_layers"] == -1 and result["n_cpu_moe"] == 0:
                result["n_gpu_layers"] = 10
            result["offload_kqv"] = True
            if total_vram < 10000:
                result["ctx_size"] = 4096
            result["cache_capacity"] = 1024
            result["warning"] = f"Limited VRAM ({total_vram}MB) — heavy CPU offloading"
        else:
            # <8GB, or a card that reported no memory at all: plan on the CPU.
            # The two are not the same message — an unreadable Vulkan heap is not
            # a small card, and telling the user it is sends them to buy RAM.
            result["n_gpu_layers"] = 0
            result["warning"] = (
                "GPU detected but it reported no usable VRAM — planning all layers on CPU"
                if not total_vram
                else f"Very limited VRAM ({total_vram}MB) — CPU-only mode"
            )

        # Degradation: ensure model fits in available VRAM BEFORE loading
        # Iteratively reduce n_gpu_layers if estimated VRAM exceeds capacity
        if result["n_gpu_layers"] != 0 and block_count and result["n_cpu_moe"] == 0:
            effective_ngl: int = result["n_gpu_layers"]  # type: ignore[assignment]
            if effective_ngl == -1:
                effective_ngl = block_count
            while effective_ngl > 0:
                ratio = min(1.0, effective_ngl / block_count) if block_count > 0 else 1.0
                est_total = weights_full_mb * ratio + kv_mb + overhead_mb
                if est_total <= available_for_model or effective_ngl == 0:
                    break
                effective_ngl = max(0, effective_ngl - max(1, block_count // 8))
            if effective_ngl != result["n_gpu_layers"]:
                if effective_ngl == -1 if result["n_gpu_layers"] == -1 else False:
                    pass
                result["n_gpu_layers"] = effective_ngl if effective_ngl < block_count else -1
                if result["n_gpu_layers"] != -1:
                    result["offload_kqv"] = True
                    result["warning"] = (
                        f"Auto-degraded: n_gpu_layers={result['n_gpu_layers']}/{block_count} "
                        f"to fit VRAM ({est_total + mmproj_mb:.0f}MB model + {reserve}MB reserve "
                        f"> {total_vram}MB)"
                    )

        # Partial offload keeps the remaining layers in RAM (read on every
        # forward pass). Say so before the model is ever loaded — the admin
        # panel shows this warning, and the runtime check refuses a load that
        # cannot fit at all.
        final_ngl = result["n_gpu_layers"]
        if hw.available_ram_mb and block_count and final_ngl not in (-1, None):
            cpu_ratio = 1.0 - min(1.0, max(0, int(final_ngl)) / block_count)
            cpu_ram_mb = int((file_size_mb or 0) * cpu_ratio) + 400
            if cpu_ram_mb > hw.available_ram_mb - 1024:
                note = f"CPU-offloaded layers need ~{cpu_ram_mb}MB RAM, {hw.available_ram_mb}MB available"
                result["warning"] = f"{result['warning']}; {note}" if result["warning"] else note

        return result

    # ── Dynamic VRAM estimation ──

    def _model_size_parts(self, model_type: str, model_name: str | None = None) -> tuple[float, float, float]:
        """(weights on the card, vision encoder, model file size) in MB.

        One source for the two callers that need the model's own size: the VRAM
        estimate, and the floor below which a "measurement" cannot be the model.
        """
        from app.utils import get_gguf_models_cached, get_mmproj_size_mb

        if model_name is None:
            from app.model_config import get_model_config

            config = get_model_config(model_type)
            model_name = config.get("model_name", "") if config else ""

        gguf_info = get_gguf_models_cached("/models").get(model_name.replace(".gguf", ""), {})
        file_size_mb = gguf_info.get("file_size_mb") or 0
        block_count = gguf_info.get("block_count") or 0
        expert_count = gguf_info.get("expert_count") or 0
        supports_mtp = gguf_info.get("supports_mtp", False)

        # Fallback block_count when GGUF metadata missing
        if block_count == 0:
            default_blocks = {"reasoning": 40, "multimodal": 36, "embedding": 12}
            block_count = default_blocks.get(model_type, 30)

        # Fallback file_size when GGUF metadata missing
        if file_size_mb == 0:
            default_sizes = {"reasoning": 12000, "multimodal": 5000, "embedding": 2000}
            file_size_mb = default_sizes.get(model_type, 3000)

        # n_gpu_layers from the same logic used for llama-swap config
        try:
            rm_config = self.compute_llamacpp_config(model_type)
            ngl = rm_config.get("n_gpu_layers", -1)
            ncm = int(rm_config.get("n_cpu_moe", 0) or 0)
        except Exception:
            ngl = -1
            ncm = 0
        if ngl == -1 and block_count:
            ngl = block_count
        elif ngl is None:
            ngl = block_count or 1

        moe_factor = 0.95 if (expert_count or 0) > 0 else 1.0
        qwen4_arch = str(gguf_info.get("architecture") or "").lower() == "qwen4exp"
        mtp_factor = 1.15 if supports_mtp and not qwen4_arch else 1.0
        ratio = min(1.0, ngl / block_count) if (block_count or 0) > 0 else 1.0
        weights_mb = (file_size_mb or 0) * ratio * moe_factor * mtp_factor
        if ncm and block_count:
            weights_mb *= 1.0 - 0.93 * min(1.0, ncm / block_count)

        # mmproj (vision encoder) is resident in VRAM regardless of n_gpu_layers.
        mmproj_mb = get_mmproj_size_mb(model_name) if (model_type in ("multimodal", "universal") and model_name) else 0
        return weights_mb, mmproj_mb, file_size_mb

    def model_weights_mb(self, model_type: str) -> int:
        """VRAM the model's own files occupy — the floor of any real placement.

        A card holding less than this is not running the model: llama.cpp leaves
        whatever does not fit in RAM, so a smaller number describes a failed
        placement, never the model.
        """
        weights_mb, mmproj_mb, _file_size_mb = self._model_size_parts(model_type)
        return int(weights_mb + mmproj_mb)

    def get_vram_needed_mb(self, model_type: str, ctx_size: int | None = None) -> int:
        """Compute VRAM needed for a model from GGUF metadata + DB config.

        Reads model file size and layer count from GGUF cache,
        context_length from model_configs, and n_gpu_layers from
        compute_llamacpp_config().  Returns total estimated MB.
        """
        from app.model_config import get_model_config

        if model_type == "whisper":
            # Whisper is not managed by llama-swap: its footprint is the CUDA
            # context of the ASR container, configured by the deployment.
            return int(os.getenv("WHISPER_VRAM_MB", "3000"))

        measured = self.measured_total_mb(model_type)
        if measured and ctx_size is None:
            return measured

        config = get_model_config(model_type)
        model_name = config.get("model_name", "") if config else ""

        # Context length: prefer explicit argument, then DB config, then fallback
        if ctx_size is None:
            ctx_size = config.get("context_length") if config else 4096
        if not ctx_size:
            ctx_size = 4096

        weights_mb, mmproj_mb, file_size_mb = self._model_size_parts(model_type, model_name)

        # KV cache estimate (q4_0): the module constant until a real measurement
        # of this model at this window exists, then the measured value.
        kv_per_token = self.kv_per_token_for(model_type) or KV_PER_TOKEN_MB.get(model_type, 0.12)
        kv_mb = ctx_size * kv_per_token

        overhead = max(400, int(file_size_mb * 0.05 + ctx_size * 0.002))

        total = int(weights_mb + kv_mb + overhead + mmproj_mb)

        # NOTE: measured VRAM from model_vram_estimates is intentionally NOT used
        # here. In the pre-v10.0 architecture multiple llama.cpp models were often
        # co-resident, so the "measured" value attributed the GPU-wide usage of
        # several loaded models to a single module (e.g. multimodal ≈ 10367 MB when
        # the chat model was also resident). This inflated estimate made
        # ensure_vram_for() reserve too much and caused spurious partial offloads.
        # Since v10.0 keeps only ONE llama.cpp model resident at a time (multimodal
        # XOR reasoning), the GGUF formula above is accurate and reliable.

        return max(total, 100)

    # ── Unified VRAM guarantee ──

    def ensure_vram_for(self, model_type: str, needed_mb: int | None = None, timeout: int | None = None) -> bool:
        """Ensure VRAM is available for the given model type.

        1. If the needed model is already loaded — return True immediately
        2. Unload ALL llama.cpp models via llama-swap
        3. Unload video pipeline
        4. Poll /running until 0 models remain
        5. Poll platform VRAM until needed_mb is free

        Returns True when the model is already loaded or VRAM is confirmed available.
        Returns False on timeout (model not loaded and VRAM insufficient).

        ``timeout`` bounds a genuinely stuck GPU only — it is NOT a "give up on
        a busy GPU" switch. The default comes from ``VRAM_WAIT_TIMEOUT_S``
        (120 s) because one load/unload cycle of a 12 GB model outlives a 15 s
        deadline: live evidence shows two 15 s timeouts at 8789 MB free and the
        very next attempt freeing 15301 MB in 245 ms, while the task died with
        «GPU memory unavailable» for a GPU that was merely busy.
        """
        self.last_refusal = None
        if needed_mb is None:
            needed_mb = self.get_vram_needed_mb(model_type)
        if timeout is None:
            timeout = int(setting("VRAM_WAIT_TIMEOUT_S", 120))

        # CPU platform has no GPU memory to manage — nothing to wait for.
        if self.hardware.platform == "cpu":
            logger.info(f"ensure_vram_for [{model_type}]: CPU platform — no GPU memory to wait for")
            return True

        llamacpp_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")

        # 1. Check if needed model is already loaded — skip unload if so
        try:
            resp_check = requests.get(f"{llamacpp_url}/running", timeout=2)
            if resp_check.status_code == 200:
                running = resp_check.json().get("running", [])
                if len(running) == 1:
                    cmd = running[0].get("cmd", "")
                    from app.model_config import get_model_config

                    config = get_model_config(model_type)
                    model_name = config.get("model_name", "") if config else ""
                    if model_name and model_name in cmd and not self._reload_if_misplaced(
                        model_type, needed_mb, running[0]
                    ):
                        # Needed model already loaded on the card — VRAM is already
                        # allocated, no unload/reload needed. Skip the VRAM threshold
                        # check, which stale measured_vram_mb entries inflate.
                        logger.info(f"ensure_vram_for [{model_type}]: model already loaded — skipping")
                        return True
        except Exception:
            pass

        # Partial offload moves the remaining layers into RAM. If even the
        # weights do not fit there, starting the server means paging from disk
        # or an OOM kill — refuse with a precise reason instead.
        cpu_ram_mb = self.estimate_cpu_ram_mb(model_type)
        if cpu_ram_mb and self.hardware.available_ram_mb and cpu_ram_mb > self.hardware.available_ram_mb:
            logger.error(
                f"ensure_vram_for [{model_type}]: {cpu_ram_mb}MB of CPU-offloaded layers "
                f"do not fit in {self.hardware.available_ram_mb}MB of available RAM"
            )
            self.last_refusal = {
                "code": "ram_short",
                "needed_mb": cpu_ram_mb,
                "available_mb": self.hardware.available_ram_mb,
            }
            return False

        # Model not loaded or a different one is active. Decide what has to go:
        # with co-residency allowed, residents that still fit next to the new
        # model stay warm, and only the least recently used ones are evicted —
        # one by one, stopping as soon as the new model fits.
        self._model_last_used[model_type] = time.time()
        loaded = self._resident_modules(llamacpp_url)
        plan = self._eviction_plan(model_type, needed_mb, loaded)

        # Sidecars that hold the card outside llama-swap must give it back before
        # the fit decision, not only when a full unload is chosen: with a 14.5 GB
        # default model the music sidecar's 5 GB (or its 2.2 GB residual context)
        # is the difference between a load and "failed to allocate CUDA0 buffer".
        self.release_music_vram(needed_mb)
        self.release_voice_isolation_vram(needed_mb)

        if not plan:
            self._poll_vram()
            if self.hardware.available_vram_mb >= needed_mb:
                if not loaded:
                    self._record_idle_vram()
                logger.info(
                    f"ensure_vram_for [{model_type}]: {needed_mb}MB fits next to "
                    f"{[m['name'] for m in loaded]} — keeping them resident"
                )
                return True
            logger.info(
                f"ensure_vram_for [{model_type}]: residents fit on paper, but only "
                f"{self.hardware.available_vram_mb}MB is free — falling back to a full unload"
            )

        with self._lock:
            self._vram_wait_busy = True
        try:
            if plan:
                logger.info(
                    f"ensure_vram_for [{model_type}]: unloading {plan} "
                    f"(need {needed_mb}MB, keeping {[m['name'] for m in loaded if m['name'] not in plan]})"
                )
                for model_id in plan:
                    self.unload_llamacpp_model(llamacpp_url, model_id=model_id)
            else:
                logger.info(f"ensure_vram_for [{model_type}]: unloading all models, need {needed_mb}MB")
                self.unload_llamacpp_model(llamacpp_url)
                # The sidecars were already released above, before the fit
                # decision; this branch only has to drop the llama models.

            # 2. Unload video pipeline
            with contextlib.suppress(Exception):
                self.unload_video_pipeline()

            keep = {m["name"] for m in loaded if plan and m["name"] not in plan}

            # 3+4. Poll /running + platform VRAM until sufficient
            seen_empty = False
            deadline = time.time() + timeout
            while time.time() < deadline:
                models: list[dict[str, Any]] = []
                try:
                    resp = requests.get(f"{llamacpp_url}/running", timeout=5)
                    if resp.status_code == 200:
                        models = resp.json().get("running", [])
                except Exception:
                    pass

                if models:
                    raw_names = [m.get("name") for m in models if m.get("name") not in keep]
                    unexpected = [str(name or "") for name in raw_names]
                    # Anything in /running that we did not keep was spawned by an
                    # external actor (watchdog, dry-load) AFTER our unload — it
                    # will not go away on its own, and the POST is idempotent.
                    if unexpected:
                        if seen_empty:
                            logger.warning(
                                f"ensure_vram_for [{model_type}]: models reappeared during VRAM wait "
                                f"({raw_names}) — unloading again"
                            )
                        else:
                            logger.debug(
                                f"ensure_vram_for [{model_type}]: {raw_names} still active — re-issuing unload"
                            )
                        for model_id in unexpected:
                            self.unload_llamacpp_model(llamacpp_url, model_id=model_id)
                        time.sleep(2)
                        continue
                    if not seen_empty:
                        logger.debug(
                            f"ensure_vram_for [{model_type}]: keeping {keep} resident during the wait"
                        )
                seen_empty = True

                self._poll_vram()
                free = self.hardware.available_vram_mb
                if free >= needed_mb:
                    if not models:
                        self._record_idle_vram()
                    logger.info(f"ensure_vram_for [{model_type}]: {free}MB free >= {needed_mb}MB needed — OK")
                    return True

                logger.debug(f"ensure_vram_for [{model_type}]: {free}MB free, need {needed_mb}MB — waiting...")
                time.sleep(2)

            logger.error(
                f"ensure_vram_for [{model_type}]: TIMEOUT after {timeout}s — "
                f"{self.hardware.available_vram_mb}MB free, need {needed_mb}MB"
            )
            self.last_refusal = {
                "code": "vram_timeout",
                "needed_mb": needed_mb,
                "available_mb": self.hardware.available_vram_mb,
            }
            return False
        finally:
            with self._lock:
                self._vram_wait_busy = False

    # ── Runtime gating ──

    def mark_sd_busy(self):
        """Signal that sd-cli started using GPU."""
        with self._lock:
            self._sd_busy = True
            self._sd_busy_since = time.time()

    def mark_sd_idle(self):
        """Signal that sd-cli finished."""
        with self._lock:
            self._sd_busy = False

    def mark_video_busy(self):
        """Signal that ltx-video started using GPU."""
        with self._lock:
            self._video_busy = True
            self._video_busy_since = time.time()

    def mark_video_idle(self):
        """Signal that ltx-video finished using GPU."""
        with self._lock:
            self._video_busy = False

    def mark_rlm_busy(self):
        """Signal that an RLM analysis holds the resident reasoning model."""
        with self._lock:
            self._rlm_busy = True

    def mark_rlm_idle(self):
        """Signal that an RLM analysis finished."""
        with self._lock:
            self._rlm_busy = False

    def is_gpu_busy(self) -> bool:
        """True while a GPU transaction is in progress (SD, video, VRAM wait, RLM analysis).

        The watchdog checks this before health-checking llama-swap models:
        a health check spawned during an ensure_vram_for wait would reload
        the very model being unloaded and starve the wait (VRAM race).

        ``_sd_busy``/``_video_busy`` self-heal: both are raised before the
        module's own timeout window, so a flag older than that window cannot be a
        live transaction — it was left behind by a crash and would otherwise
        block every queued task for the life of the process.
        """
        with self._lock:
            self._expire_stale_busy_flags()
            return bool(self._sd_busy or self._video_busy or self._vram_wait_busy or self._rlm_busy)

    def _busy_flag_limit(self, kind: str) -> float:
        """Age after which a busy flag of ``kind`` («sd»/«video») is abandoned."""
        if kind == "sd":
            return self._env_timeout_s("SD_CPP_TIMEOUT", 900.0) + BUSY_FLAG_MARGIN_S
        return self._env_timeout_s("LTX_VIDEO_TIMEOUT", 600.0) + BUSY_FLAG_MARGIN_S

    @staticmethod
    def _env_timeout_s(name: str, default: float) -> float:
        """Read a timeout from the environment, falling back on a bad value."""
        try:
            return float(os.getenv(name, "") or default)
        except (TypeError, ValueError):
            return default

    def _expire_stale_busy_flags(self) -> None:
        """Clear SD/video busy flags left behind by a crashed transaction.

        Called with ``self._lock`` held.
        """
        now = time.time()
        if self._sd_busy and now - self._sd_busy_since > self._busy_flag_limit("sd"):
            logger.warning("Stale SD busy flag cleared — the transaction never finished")
            self._sd_busy = False
        if self._video_busy and now - self._video_busy_since > self._busy_flag_limit("video"):
            logger.warning("Stale video busy flag cleared — the transaction never finished")
            self._video_busy = False

    # ── llama.cpp model management ──

    def unload_video_pipeline(self) -> bool:
        """Unload the LTX-Video pipeline from VRAM via /v1/unload.

        Retries on failure and verifies that VRAM was actually freed by polling
        nvidia-smi after the unload. If the POST succeeds but VRAM stays high,
        retries the unload up to 3 times (CUDA deallocation can be lazy).

        Optimizations (v8.9+):
          - Pre-flight GET /v1/vram_info: if pipeline not loaded, skip HTTP entirely
            (avoids 8s × 8 polls of waiting when nothing needs unloading)
          - Success condition is clamped to total - 1GB so it's reachable when
            free_before is already near total
          - 30s result cache: repeated calls within window skip the whole flow
            (eliminates double-call between _process_image_chat_task and
            ensure_vram_for for the same request)
          - 3 consecutive HTTP timeouts trigger docker restart of flai-ltxvideo
            via the mounted /var/run/docker.sock
        """
        ltx_url = os.getenv("LTX_VIDEO_WRAPPER_URL", "http://flai-ltxvideo:7872")

        # Cache: skip repeat unload if it succeeded within the last 30s
        if time.time() - self._last_ltx_unload_at < 30:
            return True

        # Pre-flight: ask ltxvideo if pipeline is loaded at all
        # /v1/vram_info is cheap and side-effect-free; a wrapper that has served
        # nothing yet skips the 8×1s polling loop.
        #
        # "No pipeline" is NOT "nothing to release": the wrapper drops its
        # pipeline after every generation but keeps the worker's CUDA context
        # (~3.5-4 GB measured), and only /v1/unload — which recycles that worker
        # — releases it. Skipping on _pipeline alone left the card short for the
        # full 120 s gate wait and made the next chat request queue behind it
        # (2026-11-29). The process's own reservation is the honest signal; a
        # wrapper too old to report it gets the unload, because correctness here
        # costs seconds and the wrong answer costs two minutes.
        try:
            resp = requests.get(f"{ltx_url.rstrip('/')}/v1/vram_info", timeout=2)
            if resp.status_code == 200:
                info = resp.json()
                pipeline_loaded = bool(info.get("pipeline_loaded", False))
                reserved = info.get("process_reserved_mb")
                if (
                    not pipeline_loaded
                    and isinstance(reserved, (int, float))
                    and reserved <= IDLE_CUDA_RESERVED_MB
                ):
                    logger.debug(
                        f"LTX-Video pipeline not loaded and worker holds "
                        f"{reserved}MB — skipping unload"
                    )
                    self._last_ltx_unload_at = time.time()
                    self._ltx_unload_consecutive_timeouts = 0
                    return True
        except requests.ConnectionError:
            logger.debug("LTX-Video container is not reachable — nothing to unload")
            return True
        except Exception as e:
            logger.debug(f"LTX-Video pre-flight check failed: {e}")
            # Continue with regular flow on pre-flight failure (container may be
            # alive but slow to respond)

        self._poll_vram()
        free_before = self.hardware.available_vram_mb
        total = self.hardware.total_vram_mb

        for attempt in range(3):
            try:
                resp = requests.post(f"{ltx_url.rstrip('/')}/v1/unload", timeout=30)
                if resp.status_code != 200:
                    logger.warning(f"LTX-Video unload HTTP {resp.status_code} (attempt {attempt + 1})")
                    if attempt < 2:
                        time.sleep(3)
                    continue
            except Exception as e:
                logger.warning(f"Error unloading LTX-Video (attempt {attempt + 1}): {e}")
                if "timed out" in str(e).lower() or "timeout" in str(e).lower():
                    self._ltx_unload_consecutive_timeouts += 1
                    if self._ltx_unload_consecutive_timeouts >= 3:
                        self._maybe_restart_ltx_video()
                if attempt < 2:
                    time.sleep(3)
                continue

            # HTTP 200 received — reset hang counter
            self._ltx_unload_consecutive_timeouts = 0

            # Success target: either +3000 MB freed OR total-1GB reached
            # (the latter is the physical ceiling when LTX-Video was small
            # relative to total VRAM, or wasn't loaded at all). The wrapper's
            # own reservation dropping to zero is the exact signal, and it does
            # not depend on what else shares the card.
            target = min(total - 1000, free_before + 3000)
            for _ in range(8):
                self._poll_vram()
                if self.hardware.available_vram_mb >= target:
                    logger.info(
                        f"LTX-Video pipeline unloaded — VRAM freed "
                        f"({free_before}MB → {self.hardware.available_vram_mb}MB)"
                    )
                    self._last_ltx_unload_at = time.time()
                    return True
                if self._ltx_worker_idle(ltx_url):
                    logger.info("LTX-Video worker recycled — CUDA context released")
                    self._last_ltx_unload_at = time.time()
                    return True
                time.sleep(0.5)
            logger.warning(
                f"LTX-Video unload returned 200 but VRAM did not free "
                f"(was {free_before}MB, now {self.hardware.available_vram_mb}MB, "
                f"total {total}MB, target {target}MB) — attempt {attempt + 1}/3"
            )
            if attempt < 2:
                time.sleep(2)

        return False

    @staticmethod
    def _ltx_worker_idle(ltx_url: str) -> bool:
        """True when the wrapper reports neither a pipeline nor a live context.

        The unload returns its 200 before the worker actually exits, so the
        caller cannot treat the response itself as proof. A wrapper that does
        not report its reservation answers False, which keeps the caller on its
        VRAM-delta criterion instead of trusting silence.
        """
        try:
            resp = requests.get(f"{ltx_url.rstrip('/')}/v1/vram_info", timeout=2)
            if resp.status_code != 200:
                return False
            info = resp.json()
        except Exception:
            return False
        reserved = info.get("process_reserved_mb")
        if not isinstance(reserved, (int, float)):
            return False
        return not info.get("pipeline_loaded", False) and reserved <= IDLE_CUDA_RESERVED_MB

    def _maybe_restart_ltx_video(self) -> None:
        """If LTX-Video container is unresponsive (3 consecutive timeouts), restart it.

        Uses the Docker socket mounted at /var/run/docker.sock in
        docker-compose.gpu.yml:27. Rate-limited to 1 restart per 5 minutes
        to avoid a restart loop.
        """
        if time.time() - self._ltx_restart_initiated_at < 300:
            return
        self._ltx_restart_initiated_at = time.time()

        logger.error("LTX-Video unresponsive: 3 consecutive timeouts. Restarting container.")
        self._restart_ltx_container()

    def _force_restart_ltx_video(self) -> None:
        """Force-restart LTX-Video to free CUDA context overhead (~3 GB).

        A fallback, not the normal path: ``unload_video_pipeline()`` now asks
        the wrapper to recycle its worker, and the video task restarts the
        container only when that unload did not free the memory (an old wrapper,
        or an unresponsive process). Cancelling a running generation also
        restarts here, because the process itself must die.
        """
        logger.warning("Force-restarting LTX-Video container to free CUDA context")
        self._restart_ltx_container()

    def music_vram_info(self) -> dict[str, Any] | None:
        """What the music sidecar holds, or ``None`` when it has no contract."""
        url = str(setting("MUSIC_URL", "")).rstrip("/")
        if not url:
            return None
        try:
            resp = requests.get(f"{url}/v1/vram_info", timeout=3)
            if resp.status_code != 200:
                return None
            payload = (resp.json() or {}).get("data")
            return payload if isinstance(payload, dict) else None
        except Exception:
            return None

    def unload_music_model(self) -> bool:
        """Ask the sidecar to drop its weights; the process and context stay."""
        url = str(setting("MUSIC_URL", "")).rstrip("/")
        if not url:
            return False
        try:
            resp = requests.post(f"{url}/v1/unload", timeout=120)
            if resp.status_code == 200:
                logger.info("flai-music: weights unloaded through /v1/unload")
                return True
            logger.warning(f"flai-music unload failed: HTTP {resp.status_code}")
        except Exception as exc:  # noqa: BLE001 - an older image has no route
            logger.debug(f"flai-music unload unavailable: {exc}")
        return False

    def release_music_vram(self, needed_mb: int = 0) -> None:
        """Give the card back from the music sidecar, cheapest step first.

        Measured 2026-12-01: the weights are ~4.7 GB, the process keeps ~2.2 GB of
        CUDA context after an unload, and a container restart drops both but costs
        9.2 s and forces the next song through a full cold start. So the unload is
        tried first and the restart happens only when the remainder is too big for
        the model that needs the card — the arithmetic that distinguishes a 16 GB
        installation from a 24 GB one. An image without the route falls back to the
        restart, which is what every earlier release did.
        """
        if not setting("MUSIC_URL", ""):
            return

        info = self.music_vram_info()
        if (
            info is not None
            and not info.get("models_loaded")
            and not info.get("lm_loaded")
            and int(info.get("cuda_allocated_mb") or 0) < MUSIC_IDLE_CUDA_MB
        ):
            logger.debug("flai-music holds no model and no meaningful context — nothing to release")
            return
        if info is not None:
            logger.info(
                f"flai-music holds {info.get('cuda_allocated_mb')}MB "
                f"(models_loaded={info.get('models_loaded')}) — releasing"
            )

        if self.unload_music_model():
            deadline = time.time() + 10
            while time.time() < deadline:
                self._poll_vram()
                if self.hardware.available_vram_mb >= needed_mb:
                    logger.info(
                        f"flai-music: unload freed enough for {needed_mb}MB "
                        f"({self.hardware.available_vram_mb}MB available) — no restart"
                    )
                    return
                time.sleep(0.5)
            logger.info(
                f"flai-music: unload left {self.hardware.available_vram_mb}MB available "
                f"for {needed_mb}MB — restarting to drop the CUDA context"
            )
        self.restart_music_container()

    def voice_isolation_vram_info(self) -> dict[str, Any] | None:
        """What the isolator holds, or ``None`` when it has no contract."""
        if not setting("VOICE_ISOLATION_URL", ""):
            return None
        from modules import voice_isolation

        return voice_isolation.vram_info()

    def unload_voice_isolation(self) -> bool:
        """End a running isolation, if one is running.

        The sidecar runs its model in a child process, so an unload is the same
        action as cancel: nothing stays resident afterwards.
        """
        if not setting("VOICE_ISOLATION_URL", ""):
            return False
        from modules import voice_isolation

        if voice_isolation.unload():
            logger.info("flai-voice-isolator: running child ended through /v1/unload")
            return True
        return False

    def release_voice_isolation_vram(self, needed_mb: int = 0) -> None:
        """Give the card back from the isolator, by fact rather than by container.

        Unlike the music sidecar there is no restart step: the model is a child
        process and its memory goes away with it. A sidecar without the contract
        reports ``None`` and is left untouched — the caller's own VRAM wait then
        behaves exactly as it did before the contract existed.
        """
        info = self.voice_isolation_vram_info()
        if info is None:
            return
        if (
            not info.get("models_loaded")
            and not info.get("busy")
            and int(info.get("cuda_allocated_mb") or 0) < VOICE_ISOLATION_IDLE_CUDA_MB
        ):
            logger.debug("flai-voice-isolator holds nothing — no release needed")
            return
        logger.info(
            f"flai-voice-isolator holds {info.get('cuda_allocated_mb')}MB "
            f"(busy={info.get('busy')}) — ending the running child"
        )
        if not self.unload_voice_isolation():
            return
        deadline = time.time() + 10
        while time.time() < deadline:
            self._poll_vram()
            if self.hardware.available_vram_mb >= needed_mb:
                logger.info(
                    f"flai-voice-isolator: unload freed enough for {needed_mb}MB "
                    f"({self.hardware.available_vram_mb}MB available)"
                )
                return
            time.sleep(0.5)

    def restart_music_container(self) -> None:
        """Restart flai-music to release the CUDA context it holds.

        The sidecar has no unload endpoint, so a finished song leaves ~5.5 GB on
        the card. Measured: a chat request after a song timed out at
        ``ensure_vram_for`` with 10 259 MB free against the 14 165 MB the
        multimodal model needs.
        """
        try:
            state = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", "flai-music"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if state.returncode != 0 or state.stdout.strip() != "true":
                return
            result = subprocess.run(
                ["docker", "restart", "flai-music"],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode == 0:
                logger.info("flai-music restarted to release GPU memory")
            else:
                logger.warning(f"Music restart failed (rc={result.returncode}): {result.stderr}")
        except FileNotFoundError:
            logger.error("Docker CLI not found in container — cannot restart flai-music")
        except Exception as exc:  # noqa: BLE001 - best effort, never break a task
            logger.warning(f"Music restart failed: {exc}")

    def _restart_whisper_container(self) -> bool:
        """Restart flai-whisper to release the VRAM its CUDA context holds.

        The image is third-party and has no unload route, so a restart is the
        only way to free the card. It is reported as a restart: an unload that
        never happened made the caller believe the model had left VRAM in place.
        """
        try:
            result = subprocess.run(
                ["docker", "restart", "flai-whisper"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0:
                logger.info("flai-whisper restarted to release GPU memory")
                return True
            logger.error(f"Whisper restart failed (rc={result.returncode}): {result.stderr}")
        except FileNotFoundError:
            logger.error("Docker CLI not found in container — cannot restart flai-whisper")
        except Exception as e:
            logger.error(f"Failed to restart flai-whisper: {e}")
        return False

    def _restart_ltx_container(self) -> None:
        """Restart the flai-ltxvideo container via Docker socket."""
        try:
            result = subprocess.run(
                ["docker", "restart", "flai-ltxvideo"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode == 0:
                logger.info("flai-ltxvideo restart initiated via docker CLI")
                self._ltx_unload_consecutive_timeouts = 0
                self._last_ltx_unload_at = 0.0
            else:
                logger.error(f"Docker restart failed (rc={result.returncode}): {result.stderr}")
        except FileNotFoundError:
            logger.error("Docker CLI not found in container — cannot restart flai-ltxvideo")
        except Exception as e:
            logger.error(f"Failed to restart flai-ltxvideo: {e}")

    def estimate_video_vram_needed(
        self,
        width: int | None = None,
        height: int | None = None,
        num_frames: int | None = None,
        backend: str | None = None,
    ) -> int:
        """VRAM threshold for the active video backend (MB).

        Wan is computed from the clip size (its footprint grows visibly between
        480p and 720p). LTX resolution order:
          1. Measured peak from previous successful gen (model_vram_estimates table)
          2. Query ltxvideo's /v1/vram_info endpoint for component file sizes
             (text_encoder stays on CPU per ltx_wrapper.py:159)
          3. Compute from local filesystem (if /app/models is mounted)
          4. Env var LTX_VIDEO_VRAM_MB fallback (default 8500)
        """
        if str(backend or os.getenv("VIDEO_BACKEND", "ltx")).strip().lower() == "wan":
            from app.vram_estimate import wan_video_vram_mb

            total = self.hardware.total_vram_mb
            return wan_video_vram_mb(
                width if width is not None else 832,
                height if height is not None else 480,
                num_frames if num_frames is not None else 121,
                encoder_out_of_vram=isinstance(total, int) and 0 < total < 12_000,
            )

        try:
            from app.database import get_vram_estimate

            measured = get_vram_estimate("ltx-video")
            if measured and measured.get("measured_vram_mb"):
                return int(measured["measured_vram_mb"])
        except Exception as e:
            logger.debug(f"Could not load measured VRAM for ltx-video: {e}")

        # Try querying ltxvideo for component sizes (works without /app/models mount)
        try:
            ltx_url = os.getenv("LTX_VIDEO_WRAPPER_URL", "http://flai-ltxvideo:7872")
            resp = requests.get(f"{ltx_url.rstrip('/')}/v1/vram_info", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                sizes = data.get("component_sizes_mb", {})
                transformer_mb = sizes.get("transformer", 0)
                upscaler_mb = sizes.get("upscaler", 0)
                if transformer_mb > 0:
                    persistent_mb = transformer_mb + upscaler_mb
                    peak_mb = int(persistent_mb * 1.15)
                    logger.info(
                        f"LTX-Video estimated peak VRAM (from ltxvideo): {peak_mb} MB "
                        f"(transformer={transformer_mb}MB, upscaler={upscaler_mb}MB)"
                    )
                    return peak_mb
        except Exception as e:
            logger.debug(f"Could not query ltxvideo /v1/vram_info: {e}")

        # Fallback: compute from local filesystem
        models_dir = Path(os.getenv("LTX_MODELS_DIR", "/app/models"))
        transformer_path = models_dir / "ltxv-2b-0.9.8-distilled.safetensors"
        upscaler_path = models_dir / "ltxv-spatial-upscaler-0.9.8.safetensors"

        transformer_bytes = transformer_path.stat().st_size if transformer_path.exists() else 0
        upscaler_bytes = upscaler_path.stat().st_size if upscaler_path.exists() else 0

        if transformer_bytes == 0:
            return int(setting("LTX_VIDEO_VRAM_MB", 8500))

        persistent_bytes = transformer_bytes + upscaler_bytes
        peak_mb = int(persistent_bytes * 1.15 // (1024 * 1024))
        logger.info(
            f"LTX-Video estimated peak VRAM (from local fs): {peak_mb} MB "
            f"(transformer={transformer_bytes // 1024**2}MB, upscaler={upscaler_bytes // 1024**2}MB)"
        )
        return peak_mb

    def _sole_running_model(self, model_name: str) -> dict[str, Any] | None:
        """The ``/running`` entry when exactly one model is resident and it is this one.

        ``None`` also covers a shared card and an unreadable list: in both cases
        the card-wide number cannot be attributed to this model alone.
        """
        if not model_name:
            return None
        try:
            url = str(setting("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")).rstrip("/")
            response = requests.get(f"{url}/running", timeout=3)
            if response.status_code != 200:
                return None
            running: list[dict[str, Any]] = response.json().get("running", [])
        except Exception:
            return None
        if len(running) != 1:
            return None
        entry = running[0]
        if model_name not in str(entry.get("cmd", "")):
            return None
        return entry

    def resident_placement_ok(self, model_type: str, entry: dict[str, Any] | None = None) -> bool:
        """True when the resident model occupies the card; False when it was unloaded.

        The chat path asks this before it serves a message, so a model whose
        weights stayed in RAM is not asked to answer at a tenth of the speed. The
        card is read at most once per ``PLACEMENT_CHECK_SECONDS``.
        """
        expected_mb = self.get_vram_needed_mb(model_type)
        return not self._reload_if_misplaced(model_type, expected_mb, entry or {})

    def _reload_if_misplaced(self, model_type: str, expected_mb: int, entry: dict[str, Any]) -> bool:
        """Unload a resident model that llama.cpp left in RAM, so it loads again.

        A model is loaded by whatever requests it, and llama-swap does not evict
        what already answers — so a placement decided once (while another model
        held the card) lasts until the model is evicted for some other reason.
        Returns True when the model was unloaded and the caller must not treat it
        as ready.
        """
        # A model that is still loading has uploaded only part of its weights:
        # reading the card now calls a healthy load a failed placement and
        # unloads it in the middle of the upload (measured live: 932 MB of a
        # 7 597 MB model, seen while the same load was still running).
        if (entry or {}).get("state") not in (None, "ready"):
            return False
        now = time.time()
        if now - self._placement_checked_at.get(model_type, 0.0) < PLACEMENT_CHECK_SECONDS:
            return False
        self._placement_checked_at[model_type] = now
        self._poll_vram()
        used = self.hardware.total_vram_mb - self.hardware.available_vram_mb
        if not placement_is_degraded(expected_mb, used):
            return False
        return self._unload_misplaced(model_type, entry, used, expected_mb)

    def _unload_misplaced(
        self, model_type: str, entry: dict[str, Any], used_mb: int, expected_mb: int
    ) -> bool:
        """Unload a model that is not on the card, at most once per retry window.

        Nothing is unloaded when the model cannot fit the card at all — then a
        reload would land in the same remainder. The comparison is against the
        card itself, not against the free space *now*: this model is the only
        resident (both callers check ``/running`` first), so unloading it returns
        its own share, and counting the model against itself refused every reload
        — measured 2026-11-10, the reasoning model held 7 095 MB of an estimated
        9 627 MB while "only 9 216 MB is free", and the answer took 176 s.
        """
        now = time.time()
        if now - self._placement_retry_at.get(model_type, 0.0) < PLACEMENT_RETRY_SECONDS:
            return False
        total_mb = self.hardware.total_vram_mb
        if total_mb and expected_mb > total_mb:
            self._placement_retry_at[model_type] = now
            logger.warning(
                f"placement [{model_type}]: {used_mb}MB on the card for an estimated {expected_mb}MB, "
                f"but the card holds only {total_mb}MB — reloading would land in the same remainder"
            )
            return False
        self._placement_retry_at[model_type] = now
        self._placement_checked_at[model_type] = now
        logger.warning(
            f"placement [{model_type}]: the resident model holds {used_mb}MB of VRAM for an "
            f"estimated {expected_mb}MB — llama.cpp kept the weights in RAM (partial offload). "
            "Unloading it so the next request loads it on the card."
        )
        self._unload_running_model(entry)
        return True

    @staticmethod
    def _unload_running_model(entry: dict[str, Any]) -> None:
        url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080").rstrip("/")
        name = entry.get("model") or entry.get("name") or ""
        try:
            requests.post(f"{url}/api/models/unload", json={"model": name}, timeout=30)
        except Exception as e:
            logger.warning(f"Unload of the misplaced model {name!r} failed: {e}")

    def ensure_vram_for_reasoning(self, needed_mb: int | None = None) -> bool:
        """Ensure sufficient VRAM for reasoning model.
        Delegates to ensure_vram_for() with dynamic VRAM estimate.
        """
        if not self.hardware.cuda_detected:
            return True
        return self.ensure_vram_for("reasoning", needed_mb)

    def measure_model_vram(self, module: str, model_name: str, ctx_size: int, ngl: int) -> None:
        """Measure actual VRAM consumption after a model loads and store in DB.

        Called from llamacpp_client after a successful model response to track
        real VRAM usage per model type, which feeds into the admin panel display.
        For ltx-video the model_name is the pipeline config and ctx_size/ngl are unused.

        Two things make the number trustworthy. It is only this model's when no
        other model is resident: with two of them the card-wide figure belongs to
        neither, which is what the old comment about inflated estimates
        described. And a model holding less than its own files is not measured at
        all — it is unloaded, because that is a placement that failed, and
        storing it taught the estimator that a 5.9 GB model costs 2.9 GB (4 917
        such writes on 2026-11-05).
        """
        try:
            entry = self._sole_running_model(model_name)
            if entry is None:
                return
            from app.database import upsert_vram_estimate

            self._poll_vram()
            after_free = self.hardware.available_vram_mb
            total = self.hardware.total_vram_mb
            baseline = self._idle_vram_mb

            if total > 0 and after_free > 0:
                used = total - after_free
                if baseline is None:
                    logger.debug(f"VRAM measurement [{module}]: no idle baseline yet — not stored")
                    return
                model_used = used - baseline
                if model_used <= 0:
                    return
                used = model_used
                floor_mb = self.model_weights_mb(module)
                if floor_mb and used < floor_mb:
                    self._unload_misplaced(module, entry, used, floor_mb)
                    return
                upsert_vram_estimate(
                    module=module,
                    model_name=model_name,
                    context_length=ctx_size,
                    n_gpu_layers=ngl,
                    measured_mb=used,
                )
                logger.info(f"VRAM measurement [{module}]: {used}MB used ({after_free}MB free / {total}MB total)")
        except Exception as e:
            logger.debug(f"VRAM measurement failed for {module}: {e}")

    def measure_video_vram_peak(self, model_name: str = "ltxv-2b-0.9.8-distilled") -> None:
        """Record peak VRAM during/after video generation.

        Called from queue after a successful video gen. Reads current VRAM usage
        and stores it as a measurement for the ltx-video module, so future
        estimate_video_vram_needed() returns the real value.
        """
        try:
            self._poll_vram()
            free = self.hardware.available_vram_mb
            total = self.hardware.total_vram_mb
            if total > 0 and free > 0:
                from app.database import upsert_vram_estimate

                upsert_vram_estimate(
                    module="ltx-video",
                    model_name=model_name,
                    context_length=0,
                    n_gpu_layers=0,
                    measured_mb=total - free,
                )
                logger.info(f"VRAM measurement [ltx-video]: {total - free}MB used ({free}MB free / {total}MB total)")
        except Exception as e:
            logger.debug(f"Video VRAM measurement failed: {e}")

    def unload_llamacpp_model(self, llamacpp_url: str | None = None, model_id: str | None = None) -> bool:
        """Force LLM backend to unload its model from VRAM.

        With ``model_id`` only that model leaves VRAM (llama-swap
        ``POST /api/models/unload/:model_id``), which is what the co-residency
        policy needs: free exactly enough for the next model and keep the rest
        warm. Without it every model is unloaded, the pre-SD behaviour.

        Returns True if unload was successful or not needed.
        """
        import os

        if model_id == "whisper":
            # The ASR image is third-party: no unload route exists, so only a
            # container restart releases the CUDA context. This is the single
            # documented exception to the sidecar lifecycle contract, and the
            # return value says whether the restart happened rather than
            # pretending the model left VRAM on its own.
            restarted = self._restart_whisper_container()
            logger.info("whisper: VRAM freed by restarting flai-whisper (the image has no unload route)")
            return restarted

        backend_type = os.getenv("LLAMACP_BACKEND", "llamacpp")

        if backend_type == "llama-swap":
            swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
            try:
                url = f"{swap_url.rstrip('/')}/api/models/unload"
                if model_id:
                    url = f"{url}/{model_id}"
                resp = requests.post(url, timeout=30)
                if resp.status_code == 200:
                    logger.info(f"llama-swap: unloaded {model_id or 'all models'}")
                    return True
                logger.warning(f"llama-swap unload failed: {resp.status_code}")
                return False
            except Exception as e:
                logger.warning(f"Error unloading llama-swap models: {e}")
                return False

        if not llamacpp_url:
            llamacpp_url = "http://flai-llamacpp:8033"

        try:
            resp = requests.get(f"{llamacpp_url.rstrip('/')}/v1/models", timeout=5)
            if resp.status_code != 200:
                logger.warning("Cannot get llama.cpp model list")
                return False

            models = resp.json().get("data", [])
            loaded_model = None
            for m in models:
                if m.get("status", {}).get("value") == "loaded":
                    loaded_model = m["id"]
                    break

            if not loaded_model:
                logger.info("No llama.cpp model loaded — VRAM already free")
                return True

            resp = requests.post(f"{llamacpp_url.rstrip('/')}/models/unload", json={"model": loaded_model}, timeout=30)
            if resp.status_code == 200:
                logger.info(f"Unloaded llama.cpp model: {loaded_model}")
                return True
            else:
                logger.warning(f"Failed to unload llama.cpp model: {resp.status_code} {resp.text[:200]}")
                return False
        except Exception as e:
            logger.warning(f"Error unloading llama.cpp model: {e}")
            return False

    def get_status(self) -> dict[str, Any]:
        """Get current resource status for debugging/health check."""
        import os

        status = {
            "gpu_name": self.hardware.gpu_name,
            "cuda_detected": self.hardware.cuda_detected,
            "cuda_version": self.hardware.cuda_version,
            "platform": self.hardware.platform,
            "total_vram_mb": self.hardware.total_vram_mb,
            "available_vram_mb": self.hardware.available_vram_mb,
            "total_ram_mb": self.hardware.total_ram_mb,
            "available_ram_mb": self.hardware.available_ram_mb,
            "cpu_count": self.hardware.cpu_count,
            "cpu_name": self.hardware.cpu_name,
            "sd_busy": self._sd_busy,
            "video_busy": self._video_busy,
        }

        backend_type = os.getenv("LLAMACP_BACKEND", "llamacpp")
        if backend_type == "llama-swap":
            try:
                swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
                resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    status["loaded_models"] = data.get("running", [])
            except Exception:
                pass

        return status

    def log_gpu_memory(self, tag: str = "") -> dict[str, int]:
        """Query and log current GPU memory via nvidia-smi.

        Returns dict with total_mb and free_mb (0 if query fails).
        """
        result = {"total_mb": 0, "free_mb": 0}
        try:
            swap_url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
            resp = requests.get(f"{swap_url.rstrip('/')}/running", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                loaded = data.get("running", [])
                mem_info = data.get("vram", {})
                total = mem_info.get("total", 0)
                free = mem_info.get("free", 0)
                if total and free:
                    result = {"total_mb": total // (1024 * 1024), "free_mb": free // (1024 * 1024)}
                    logger.info(
                        f"GPU memory [{'after ' + tag if tag else 'status'}]: "
                        f"{result['free_mb']}MB free / {result['total_mb']}MB total, "
                        f"loaded models: {loaded}"
                    )
        except Exception:
            # Fallback: query via platform_detect
            try:
                from app.platform_detect import query_vram

                used, total = query_vram(self.hardware.platform)
                if total and total > 0:
                    free = max(0, total - used) if used is not None else total
                    result = {"total_mb": total, "free_mb": free}
                    logger.info(
                        f"GPU memory [platform_detect{' after ' + tag if tag else ''}]: {free}MB free / {total}MB total"
                    )
            except Exception:
                logger.warning("Could not query GPU memory")
        return result


# Global singleton
_resource_manager: ResourceManager | None = None
_rm_lock = threading.Lock()


def get_resource_manager() -> ResourceManager:
    """Get the global ResourceManager singleton."""
    global _resource_manager
    if _resource_manager is None:
        with _rm_lock:
            if _resource_manager is None:
                _resource_manager = ResourceManager()
                _resource_manager.detect_hardware()
    return _resource_manager
