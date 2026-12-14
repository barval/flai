# app/llama_swap_config.py
"""
LlamaSwapConfigGenerator - generates config.yaml for llama-swap from model_configs.

This module reads FLAI model configurations from the database and generates
a YAML configuration file for llama-swap proxy.
"""

import logging
import os
from typing import Any

from app.config import APP_VERSION, setting
from app.model_config import get_model_config

logger = logging.getLogger(__name__)

MODELS_DIR = os.getenv("MODELS_DIR", "/models")
CONFIG_DIR = os.getenv("LLAMA_SWAP_CONFIG_DIR", "/config")
CONFIG_FILE = os.getenv("LLAMA_SWAP_CONFIG_FILE", "llama-swap.yaml")

# Progressive degradation steps: fraction of original n_gpu_layers
DEGRADATION_STEPS = [0.75, 0.50, 0.25, 0.0]

DEFAULT_TTL = {
    # llama-swap: ttl=0 means "never unload", ttl=N means "unload after N seconds idle"
    "embedding": 1,  # unload 1 second after response (fast: ~500 MB, reload is instant)
    "reasoning": 10,  # unload 10 seconds after response (long enough to survive VRAM check → gen race)
    "multimodal": 0,  # never unload — always resident (router + chat + vision)
    # Single-model mode: one model serves every LLM role, so it must stay warm —
    # evicting it costs a 11-14 GB reload on the next message of any kind.
    "universal": 0,
}

GROUP_SETTINGS = {
    "embedding": {"group": "llm_fast"},
    "reasoning": {"group": "llm_fast"},
    "multimodal": {"group": "llm_fast"},
    "universal": {"group": "llm_fast"},
    "merge_cpu": {"group": "cpu_only"},
}


class LlamaSwapConfigGenerator:
    """Generator for llama-swap configuration from FLAI model_configs."""

    def __init__(self, app=None) -> None:
        self.app = app
        self.logger = logging.getLogger(__name__)
        # Per-model degradation tracking: {module: step_index}
        self._degradations: dict[str, int] = {}

    def degrade_model(self, module: str) -> int | None:
        """Move to next degradation step for a model. Returns new ngl or None if CPU-only."""
        current = self._degradations.get(module, 0)
        next_step = current + 1
        if next_step >= len(DEGRADATION_STEPS):
            self.logger.warning(f"{module}: already at max degradation, cannot degrade further")
            return None
        self._degradations[module] = next_step
        fraction = DEGRADATION_STEPS[next_step]
        original_ngl = self._get_original_ngl(module)
        if original_ngl is None:
            return None
        new_ngl = 0 if fraction == 0.0 else max(1, int(original_ngl * fraction))
        self.logger.warning(f"{module}: degraded to n_gpu_layers={new_ngl} (step {next_step}, {fraction * 100:.0f}%)")
        return new_ngl

    def _get_original_ngl(self, module: str) -> int | None:
        """Get the original (non-degraded) n_gpu_layers for a module.

        Returns the concrete layer count (never -1) so degradation math works correctly.
        """
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            config = rm.compute_llamacpp_config(module)
            ngl = config.get("n_gpu_layers", -1)
            if ngl == -1:
                from app.utils import get_gguf_models_cached

                mc = get_model_config(module)
                if mc:
                    model_name = mc.get("model_name")
                    if model_name:
                        cache = get_gguf_models_cached("/models")
                        info = cache.get(model_name.replace(".gguf", ""), {})
                        block_count = info.get("block_count")
                        if block_count:
                            return block_count  # type: ignore[no-any-return]
                defaults = {"embedding": 12, "reasoning": 48, "multimodal": 32}
                return defaults.get(module, 32)
            return ngl  # type: ignore[no-any-return]
        except Exception:
            return None

    def get_model_path(self, module: str, model_name: str) -> str | None:
        """Get full path to GGUF model file."""
        config = get_model_config(module)
        if not config:
            return None

        # Strip .gguf extension if present in model_name to avoid doubling
        if model_name and model_name.endswith(".gguf"):
            model_name = model_name[:-5]

        model_path = config.get("model_path")
        if model_path:
            if os.path.isabs(model_path):
                return model_path  # type: ignore[no-any-return]
            return os.path.join(MODELS_DIR, model_path)  # type: ignore[no-any-return]

        if model_name:
            import glob

            gguf_in_dir = os.path.join(MODELS_DIR, model_name, model_name + ".gguf")
            if os.path.exists(gguf_in_dir):
                self.logger.info(f"Found model file for {module}: {gguf_in_dir}")
                return gguf_in_dir

            direct_gguf = os.path.join(MODELS_DIR, model_name + ".gguf")
            if os.path.exists(direct_gguf):
                self.logger.info(f"Found model file for {module}: {direct_gguf}")
                return direct_gguf

            if os.path.isdir(os.path.join(MODELS_DIR, model_name)):
                possible_dir = os.path.join(MODELS_DIR, model_name)
                gguf_patterns = [os.path.join(possible_dir, "*.gguf")]
                for gp in gguf_patterns:
                    # glob() returns readdir order, not a sorted one: a projector
                    # sitting next to the shards was picked as the model (measured
                    # 2026-12-12, GSQ-RCO: `-m mmproj-...gguf` and 156 layers).
                    # Skip projectors and start from the first shard, never a
                    # second one.
                    matches = [
                        m
                        for m in glob.glob(gp)
                        if not os.path.basename(m).lower().startswith("mmproj")
                    ]
                    if matches:
                        matches.sort()
                        self.logger.info(f"Found model file for {module}: {matches[0]}")
                        return matches[0]

            # Fallback: glob search across all subdirectories
            # Handles cases where directory name differs from model_name
            # e.g. model_name="qwen35-4b-instruct-mtp-mxfp4" in dir "Qwen3.5-4B-Instruct-MTP-MXFP4"
            fallback_name = model_name + ".gguf"
            for root, _dirs, files in os.walk(MODELS_DIR):
                if fallback_name in files:
                    found = os.path.join(root, fallback_name)
                    self.logger.info(f"Found model file for {module} (fallback): {found}")
                    return found

            self.logger.warning(f"Model {model_name} not found in {MODELS_DIR}")

        return None

    def get_mmproj_path(self, module: str, model_path: str, model_name: str | None = None) -> str | None:
        """Vision projector for a multimodal or universal model, if it has one."""
        if not model_path or module not in ("multimodal", "universal"):
            return None

        from app.universal_mode import find_mmproj

        found = find_mmproj(model_path, model_name)
        if found:
            self.logger.info(f"Found mmproj for {module}: {found}")
            return found

        self.logger.warning(f"No mmproj found for {model_path}")
        return None

    def _cpu_swap_enabled(self) -> bool:
        """Whether llama-swap must keep only one of the three models loaded.

        A CPU host can hold both big models when the RAM allows it — then the
        models stay resident and alternate without a reload, and llama-swap must
        not evict behind the TTL policy's back. When they do not fit, the swap is
        the only guard against loading both into RAM.
        """
        return self._platform_is_cpu() and not self._cpu_models_coexist()

    def _platform_is_cpu(self) -> bool:
        try:
            from app.resource_manager import get_resource_manager

            return get_resource_manager().hardware.platform == "cpu"
        except Exception:
            return os.getenv("FLAI_PLATFORM", "").strip().lower() == "cpu"

    @staticmethod
    def _total_ram_mb() -> int:
        try:
            with open("/proc/meminfo", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024
        except (OSError, ValueError):
            pass
        return 0

    @staticmethod
    def _model_file_mb(module: str) -> int:
        """On-disk size of the module's model, from the GGUF cache."""
        try:
            from app.model_config import get_model_config as _get_config
            from app.utils import get_gguf_models_cached

            config = _get_config(module) or {}
            name = str(config.get("model_name") or "").replace(".gguf", "")
            meta = get_gguf_models_cached("/models").get(name, {})
            return int(meta.get("file_size_mb") or 0)
        except Exception:
            return 0

    def _single_model_mode(self) -> bool:
        """One universal model serves chat, vision and reasoning."""
        from app.universal_mode import is_enabled

        return is_enabled()

    def _llm_modules(self) -> list[str]:
        """LLM entries llama-swap must manage, in the order they are emitted.

        Two-model mode keeps the historical order so the generated file does not
        churn when nothing changed; single-model mode replaces the pair with one
        entry and leaves the embedding model where it was.
        """
        if self._single_model_mode():
            return ["embedding", "universal"]
        return ["embedding", "reasoning", "multimodal"]

    def _gpu_models_coexist(self) -> bool:
        """True when the card can hold all three models at once.

        On 16 GB it cannot (7 648 + 11 577 + 1 209 MB + headroom), so the
        reasoning model keeps its short TTL and yields the card. On a 24 GB card
        it fits, and there is no reason to reload 11.6 GB after every answer —
        the arbiter will still evict it when a video or image needs the card.
        """
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            total_vram = int(rm.hardware.total_vram_mb or 0)
            if total_vram <= 0:
                return False
            needed = sum(rm.get_vram_needed_mb(module) for module in self._llm_modules())
            headroom = int(setting("VRAM_HEADROOM_MB", 1200))
            return bool(needed and needed + headroom <= total_vram)
        except Exception:
            return False

    def _cpu_models_coexist(self) -> bool:
        """True when the CPU host can hold the chat and reasoning models at once.

        Measured on the live CPU tier, that is the difference between reloading
        11 GB from disk on every reasoning answer and never reloading it. The
        reserve covers the services that are always resident (Whisper, SLM,
        Postgres, Qdrant, Redis) plus the OS.
        """
        if self._single_model_mode():
            # One model serves every role; nothing to hold next to it but the
            # embedding model, which is small.
            return True
        total_ram = self._total_ram_mb()
        multimodal_mb = self._model_file_mb("multimodal")
        reasoning_mb = self._model_file_mb("reasoning")
        reserve_mb = int(setting("CPU_RAM_RESERVE_MB", 4096))
        return bool(total_ram and reasoning_mb and multimodal_mb + reasoning_mb + reserve_mb <= total_ram)

    def _cpu_ttl(self, module: str) -> int:
        """TTL policy for a host without a GPU.

        There is no VRAM to free, so unloading a model only costs the reload. The
        chat model stays resident as before; the embedding model is small and used
        on every search; the reasoning model stays resident only when the RAM can
        hold it next to the chat model with room for the OS — otherwise it waits
        ``CPU_REASONING_TTL`` seconds (10 minutes) before giving its RAM back.
        """
        if module in ("multimodal", "universal", "embedding"):
            return 0
        if module != "reasoning":
            return DEFAULT_TTL.get(module, 300)

        total_ram = self._total_ram_mb()
        multimodal_mb = self._model_file_mb("multimodal")
        reasoning_mb = self._model_file_mb("reasoning")
        reserve_mb = int(setting("CPU_RAM_RESERVE_MB", 4096))
        fits = self._cpu_models_coexist()
        # Fits: the swap group stops the chat model when reasoning starts, so the
        # cheap reload is the small chat model — keep the big one warm.
        # Does not fit: the two never coexist anyway (the llm_fast group swaps
        # them), so the big model must not sit on RAM the host cannot spare.
        ttl = 0 if fits else int(setting("CPU_REASONING_TTL", 60))
        self.logger.info(
            f"CPU TTL policy for reasoning: multimodal {multimodal_mb}MB + reasoning {reasoning_mb}MB "
            f"+ reserve {reserve_mb}MB vs RAM {total_ram}MB -> ttl={ttl} ({'fits' if fits else 'does not fit'})"
        )
        return ttl

    def get_ttl(self, module: str) -> int:
        """Get TTL for model from config or use the platform default."""
        config = get_model_config(module)
        if not config:
            return self._cpu_ttl(module) if self._platform_is_cpu() else DEFAULT_TTL.get(module, 300)

        ttl = config.get("ttl")
        if ttl is not None:
            return ttl  # type: ignore[no-any-return]

        if self._platform_is_cpu():
            return self._cpu_ttl(module)
        if module == "reasoning" and self._gpu_models_coexist():
            # Everything fits on the card: keep it warm, the arbiter owns eviction.
            return 0
        return DEFAULT_TTL.get(module, 300)

    def get_ctx_size(self, module: str) -> int:
        """Get context size for model."""
        config = get_model_config(module)
        if not config:
            return 4096 if module != "reasoning" else 8192
        ctx = config.get("context_length")
        self.logger.info(f"get_ctx_size({module}): config ctx = {repr(ctx)}")
        # Handle None, empty string, 0, or "None" string
        if ctx is None or str(ctx) in ("", "0", "None"):
            # Set sensible defaults per model type
            if module == "embedding":
                result = 2048
            elif module == "reasoning":
                result = 32768
            elif module == "multimodal":
                result = 8192
            else:
                result = 4096
            self.logger.info(f"get_ctx_size({module}): using default {result}")
            return result
        try:
            result = int(ctx)
            self.logger.info(f"get_ctx_size({module}): using DB value {result}")
            return result
        except (ValueError, TypeError):
            self.logger.warning(f"get_ctx_size({module}): invalid ctx {repr(ctx)}, using default")
            return 4096 if module != "reasoning" else 8192

    def build_merge_cpu_entry(self) -> dict[str, Any] | None:
        """Build CPU-only model entry for fact_merge (same model as multimodal, runs on CPU)."""
        config = get_model_config("multimodal")
        if not config:
            self.logger.warning("No multimodal config for merge_cpu")
            return None

        model_name = config.get("model_name")
        model_path = self.get_model_path("multimodal", model_name)
        if not model_path:
            self.logger.warning("No model_path for merge_cpu")
            return None

        ctx_size = self.app.config.get("MERGE_CONTEXT_SIZE", 4096) if self.app else 4096

        cmd_parts = [
            "llama-server",
            "--port",
            "${PORT}",
            "-m",
            model_path,
            "--host",
            "0.0.0.0",
            "--ctx-size",
            str(ctx_size),
            "--n-gpu-layers",
            "0",
            "--flash-attn",
            "off",
            "--jinja",
            "--reasoning_format",
            "none",
        ]

        entry = {
            "cmd": " ".join(cmd_parts),
            "ttl": 1,
            "name": "merge_cpu",
            "aliases": [model_name] if model_name else [],
            "group": "cpu_only",
        }

        self.logger.info(f"Built model entry for merge_cpu: {entry}")
        return {"merge_cpu": entry}

    RERANKER_PATH = "/models/bge-reranker-v2-m3-Q4_K_M.gguf"

    def reranker_path(self) -> str | None:
        """The GGUF the admin chose for the reranker, else the legacy file.

        The model is a normal ``model_configs`` row (module ``reranker``), so
        the file may be renamed, moved into a subdirectory, or swapped for
        another cross-encoder without touching code.
        """
        try:
            config = get_model_config("reranker") or {}
        except Exception:  # noqa: BLE001 — the entry is optional, never fatal
            config = {}
        model_name = str(config.get("model_name") or "").strip()
        if not model_name:
            return self.RERANKER_PATH if os.path.exists(self.RERANKER_PATH) else None
        path = self.get_model_path("reranker", model_name)
        if path and os.path.exists(path):
            return path
        self.logger.warning(f"Reranker model not found on disk: {model_name}")
        return None

    def reranker_ctx_size(self) -> int:
        """Context window for the cross-encoder (a query plus one passage)."""
        try:
            config = get_model_config("reranker") or {}
            return max(512, int(config.get("context_length") or 2048))
        except Exception:  # noqa: BLE001
            return 2048

    def build_reranker_entry(self) -> dict[str, Any] | None:
        """CPU-only cross-encoder used to rerank the top RAG candidates.

        It runs on the llama-swap host like merge_cpu: no VRAM, no GPU queue
        slot, so a search never waits behind a chat request. Registered only
        when the GGUF is present, so installations without it are unaffected.
        """
        path = self.reranker_path()
        if not path:
            return None
        cmd_parts = [
            "llama-server",
            "--port",
            "${PORT}",
            "-m",
            path,
            "--host",
            "0.0.0.0",
            "--ctx-size",
            str(self.reranker_ctx_size()),
            "--n-gpu-layers",
            "0",
            "--flash-attn",
            "off",
            "--reranking",
            "--reasoning_format",
            "none",
            "--jinja",
        ]
        entry = {
            "cmd": " ".join(cmd_parts),
            "ttl": 0,  # keep it resident: it is small, CPU-only and used on every search
            "name": "reranker",
            "group": "cpu_only",
            "unlisted": True,
        }
        self.logger.info(f"Built model entry for reranker: {entry}")
        return {"reranker": entry}

    def build_model_entry(self, module: str, ngl_override: int | None = None) -> dict[str, Any] | None:
        """Build llama-swap model entry from FLAI model config."""
        config = get_model_config(module)
        if not config:
            self.logger.warning(f"No config for module {module}")
            return None

        model_name = config.get("model_name")
        if not model_name:
            self.logger.warning(f"No model_name for module {module}")
            return None

        model_path = self.get_model_path(module, model_name)
        if not model_path:
            self.logger.warning(f"No model_path for {module} ({model_name})")
            return None

        mmproj = (
            self.get_mmproj_path(module, model_path, model_name)
            if module in ("multimodal", "universal")
            else None
        )

        # Use module type as name for proper routing in llama-swap
        # This ensures requests with model=<module_type> are routed correctly
        entry = {
            "cmd": self.build_cmd(module, model_path, mmproj, ngl_override=ngl_override),
            "ttl": self.get_ttl(module),
            "name": module,  # Use module type (embedding, chat, etc.) as name
        }

        # Add aliases for backward compatibility with model_name
        entry["aliases"] = [model_name]

        group_info = GROUP_SETTINGS.get(module, {}).get("group")
        if group_info and group_info != "default":
            entry["group"] = group_info

        self.logger.info(f"Built model entry for {module}: {entry}")
        return {module: entry}

    def build_cmd(
        self, module: str, model_path: str, mmproj: str | None = None, ngl_override: int | None = None
    ) -> str:
        """Build llama-server command for model."""
        ctx_size = self.get_ctx_size(module)

        cmd_parts = [
            "llama-server",
            "--port",
            "${PORT}",
            "-m",
            model_path,
            "--host",
            "0.0.0.0",
        ]

        # Qwen4's second shard is the per-layer n-gram table, not weights: it
        # belongs in RAM while the transformer stays on the card. Without this
        # override llama.cpp offloads transformer layers instead, which measured
        # 2026-12-05 both slower and pointless.
        from app.vram_estimate import is_qwen4_model, ple_table_mb, split_siblings

        is_qwen4 = is_qwen4_model(os.path.basename(model_path))
        if is_qwen4:
            siblings = split_siblings(model_path)
            engram = next(
                (f for f in os.listdir(os.path.dirname(model_path)) if f.lower().startswith("engram") and f.endswith(".gguf")),
                None,
            ) if os.path.isdir(os.path.dirname(model_path)) else None
            if engram and len(siblings) < 2:
                cmd_parts.extend(["--ple", os.path.join(os.path.dirname(model_path), engram)])
            # The tensor is `per_layer_token_embd.weight`: llama.cpp b13186 matches
            # the full name, so the bare prefix moved nothing and the 11.5 GB table
            # stayed on the card, OOM-ing the vision projector (measured 2026-12-12).
            cmd_parts.extend(["-ot", r"per_layer_token_embd.weight=CPU"])
            self.logger.info(f"Qwen4 model: n-gram table pinned to CPU ({ple_table_mb(os.path.basename(model_path))} MB)")

        # Add ctx-size only if valid (for non-embedding models)
        # Embedding models can work without ctx-size or with default
        if ctx_size and ctx_size > 0:
            cmd_parts.extend(["--ctx-size", str(ctx_size)])

        if module == "embedding":
            cmd_parts.append("--embeddings")
            # Add batch-size for embedding models to handle larger texts
            # --batch-size is logical, --ubatch-size is physical (default 512)
            # RAG chunks can have up to ~550 tokens, so set both to 2048
            cmd_parts.extend(["--batch-size", "2048", "--ubatch-size", "2048"])

        if module in ("reasoning", "universal"):
            if module == "reasoning":
                # gpt-oss models use native MXFP4 with auto reasoning format;
                # Qwen3.6 and similar reasoning models use deepseek format.
                model_lower = os.path.basename(model_path).lower().replace(".gguf", "") if model_path else ""
                if "gpt-oss" in model_lower:
                    cmd_parts.extend(["--reasoning_format", "auto"])
                else:
                    cmd_parts.extend(["--reasoning_format", "deepseek"])
            # Cap thinking tokens via CLI (llama-server build 10603 ignores the
            # per-request `reasoning_budget` field). Without it the model can burn
            # the whole context on reasoning and never emit an answer. The
            # universal entry serves the reasoning role too: measured 2026-12-06,
            # one Rubik's-cube request spent 84 198 characters of reasoning twice
            # and returned nothing because this branch covered only `reasoning`.
            if ctx_size and ctx_size > 0:
                from app.utils import reasoning_budget_tokens

                cmd_parts.extend(["--reasoning-budget", str(reasoning_budget_tokens(ctx_size))])
                # End the thinking block with a sentence instead of a silent stop
                # (llama-server injects it before the end-of-thinking tag). Single
                # quotes keep the words inside one argv entry after YAML parsing.
                cmd_parts.extend(
                    ["--reasoning-budget-message", "'Thinking budget reached. Stop analysing and answer now.'"]
                )
        elif module == "multimodal":
            cmd_parts.extend(["--reasoning_format", "none"])

        if mmproj:
            cmd_parts.extend(["--mmproj", mmproj])

        # Apply adaptive GPU config from ResourceManager
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            config = rm.compute_llamacpp_config(module)

            # Compute effective ngl BEFORE flash-attn — flash-attn must be
            # disabled when partial offloading (ngl != -1 and ngl != 0)
            # because flash-attn CUDA kernels crash (SIGABRT) on Blackwell
            # GPUs when layers are split between CPU and GPU.
            ngl = ngl_override if ngl_override is not None else config.get("n_gpu_layers", -1)
            is_cpu = ngl == 0
            partial_offload = ngl is not None and ngl > 0

            if config.get("flash_attn") and not is_cpu and not partial_offload:
                cmd_parts.extend(["--flash-attn", "on"])

            # MTP speculative decoding — auto-detected from GGUF metadata
            from app.utils import get_gguf_models_cached

            gguf_cache = get_gguf_models_cached("/models")
            model_key = os.path.basename(model_path).replace(".gguf", "") if model_path else ""
            # Qwen4's MTP head is built into the main file (`nextn_predict_layers`),
            # not a separate download: measured 2026-12-05, the draft context costs
            # nothing in VRAM (13 521 MB) and lifts generation from 89.1 to 122.0 t/s.
            if gguf_cache.get(model_key, {}).get("supports_mtp") and not is_cpu:
                cmd_parts.extend(["--spec-type", "draft-mtp"])

            if ngl is not None:
                # Always explicit: llama-server's default is "auto", which decides
                # by free VRAM at load time and silently keeps most layers in RAM
                # when something else is resident — measured live at 1.9 GB VRAM
                # and 5.5 GB RSS for a model that was fully offloaded before.
                cmd_parts.extend(["--n-gpu-layers", str(ngl)])

            if config.get("offload_kqv") and not is_cpu:
                cmd_parts.append("--kv-offload")

            n_cpu_moe = config.get("n_cpu_moe", 0)
            if n_cpu_moe and n_cpu_moe > 0:
                cmd_parts.extend(["--n-cpu-moe", str(n_cpu_moe)])

            if not is_cpu:
                ck = config.get("cache_type_k", "q4_0")
                cv = config.get("cache_type_v", "q4_0")
                cmd_parts.extend(["--cache-type-k", ck, "--cache-type-v", cv])
        except Exception:
            pass

        # Prometheus metrics on the backend port (llama-server /metrics). The web
        # app can scrape it inside the Docker network; it is never published.
        cmd_parts.append("--metrics")

        # Enable Jinja templating for native tool calling support (Qwen3, etc.)
        cmd_parts.append("--jinja")

        return " ".join(cmd_parts)

    def generate_yaml(self, ngl_overrides: dict[str, int] | None = None) -> str:
        """Generate full llama-swap YAML configuration.

        Args:
            ngl_overrides: Per-module n_gpu_layers override, e.g. {"reasoning": 10}.
        """
        ngl_overrides = ngl_overrides or {}
        lines = [
            f"# Generated by FLAI v{APP_VERSION}",
            "",
            "logLevel: info",
            f"startPort: {os.getenv('LLAMA_SWAP_START_PORT', '10001')}",
            "",
        ]

        # Exactly one arbiter decides what stays in memory:
        # - GPU: `ensure_vram_for()` (measured footprints, LRU eviction), so the
        #   group must NOT swap behind its back — otherwise a RAG search evicts
        #   the chat model even when both fit.
        # - CPU: there is no VRAM accounting, so llama-swap's one-at-a-time swap
        #   is the only guard against loading two models into RAM.
        groups: dict[str, dict[str, Any]] = {
            "llm_fast": {
                "swap": self._cpu_swap_enabled(),
                "exclusive": False,
                "models": self._llm_modules(),
            },
            "cpu_only": {
                "swap": False,
                # The CPU group must not evict GPU models and must survive their
                # loading: the reranker is queried on every search, and a reload
                # costs ~1.6 s per query.
                "exclusive": False,
                "persistent": True,
                "models": ["merge_cpu"],
            },
        }

        if self.reranker_path():
            groups["cpu_only"]["models"].append("reranker")

        lines.append("groups:")
        for group_name, group_config in groups.items():
            models_list = ", ".join(group_config["models"])
            if not group_config.get("swap", True):
                lines.append(f"  {group_name}:")
                lines.append("    swap: false")
                if group_config.get("exclusive") is False:
                    lines.append("    exclusive: false")
                if group_config.get("persistent"):
                    lines.append("    persistent: true")
                lines.append(f"    members: [{models_list}]")
            else:
                lines.append(f"  {group_name}:")
                lines.append(f"    members: [{models_list}]")
        lines.append("")

        lines.append("models:")

        seen_aliases: set[str] = set()
        for module in self._llm_modules():
            ngl_override = ngl_overrides.get(module)
            entry = self.build_model_entry(module, ngl_override=ngl_override)
            if not entry:
                continue

            model_entry = entry[module]

            # Deduplicate aliases — llama-swap rejects duplicate aliases across models.
            # When two modules use the same GGUF file, only the first keeps its alias.
            original_aliases = model_entry.get("aliases", [])
            model_entry["aliases"] = [a for a in original_aliases if a not in seen_aliases]
            seen_aliases.update(original_aliases)

            lines.append(f"  {module}:")
            for key, value in model_entry.items():
                if isinstance(value, dict):
                    for dk, dv in value.items():
                        if isinstance(dv, bool):
                            lines.append(f"    {dk}: {'true' if dv else 'false'}")
                        elif isinstance(dv, str):
                            lines.append(f'    {dk}: "{dv}"')
                        else:
                            lines.append(f"    {dk}: {dv}")
                elif isinstance(value, str):
                    multiline = value.count("\n") > 0
                    if multiline:
                        lines.append(f"    {key}: |")
                        for vline in value.split("\n"):
                            lines.append(f"      {vline}")
                    else:
                        lines.append(f'    {key}: "{value}"')
                elif isinstance(value, bool):
                    lines.append(f"    {key}: {'true' if value else 'false'}")
                else:
                    lines.append(f"    {key}: {value}")

        # CPU-only model for background fact_merge (no GPU lock needed)
        merge_cpu_entry = self.build_merge_cpu_entry()
        if merge_cpu_entry:
            model_entry = merge_cpu_entry["merge_cpu"]
            # Deduplicate aliases — same check as main models loop
            original_aliases = model_entry.get("aliases", [])
            model_entry["aliases"] = [a for a in original_aliases if a not in seen_aliases]
            lines.append("  merge_cpu:")
            for key, value in model_entry.items():
                if isinstance(value, str):
                    lines.append(f'    {key}: "{value}"')
                elif isinstance(value, bool):
                    lines.append(f"    {key}: {'true' if value else 'false'}")
                elif isinstance(value, list):
                    lines.append(f"    {key}: {value}")
                else:
                    lines.append(f"    {key}: {value}")

        reranker_entry = self.build_reranker_entry()
        if reranker_entry:
            entry = reranker_entry["reranker"]
            lines.append("  reranker:")
            for key, value in entry.items():
                if isinstance(value, str):
                    lines.append(f'    {key}: "{value}"')
                elif isinstance(value, bool):
                    lines.append(f"    {key}: {'true' if value else 'false'}")
                else:
                    lines.append(f"    {key}: {value}")

        return "\n".join(lines)

    def write_config(self, path: str | None = None) -> bool:
        """Write config to file.

        Args:
            path: Optional config file path.
        """
        config_path = path or os.path.join(CONFIG_DIR, CONFIG_FILE)

        config_dir = os.path.dirname(config_path)
        if config_dir and not os.path.exists(config_dir):
            try:
                os.makedirs(config_dir, exist_ok=True)
                self.logger.info(f"Created config directory: {config_dir}")
            except Exception as e:
                self.logger.error(f"Failed to create config directory: {e}")
                return False

        yaml_content = self.generate_yaml()

        # Skip writing when the content is identical: llama-swap runs with
        # -watch-config and reloads on every write, which shuts down running
        # model groups mid-request (500 "group is shutting down").
        try:
            with open(config_path) as f:
                if f.read() == yaml_content:
                    return True
        except OSError:
            pass

        try:
            with open(config_path, "w") as f:
                f.write(yaml_content)
            self.logger.info(f"Wrote llama-swap config to {config_path}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to write config: {e}")
            return False

    def signal_reload(self) -> bool:
        """Signal llama-swap to reload config.

        With -watch-config flag enabled, llama-swap automatically polls for config changes.
        After signaling, polls /running until a model appears (config picked up).
        """
        import time

        import requests

        url = os.getenv("LLAMA_SWAP_URL", "http://flai-llamaswap:8080").rstrip("/")

        try:
            response = requests.post(f"{url}/reload", timeout=10)
            if response.status_code not in (200, 404):
                self.logger.warning(f"llama-swap reload returned {response.status_code}")
                return False
        except requests.exceptions.RequestException as e:
            self.logger.warning(f"Could not signal llama-swap reload: {e}")
            return False

        self.logger.info("llama-swap reload signaled, waiting for config pick-up...")

        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                r = requests.get(f"{url}/running", timeout=2)
                if r.status_code == 200:
                    running = r.json().get("running", [])
                    if running:
                        self.logger.info(f"llama-swap reloaded: {len(running)} model(s) running")
                        return True
            except Exception:
                pass
            time.sleep(0.5)

        self.logger.warning("llama-swap did not reload config within 5s")
        return True  # config was written, reload will happen eventually

    def degrade_and_reload(self, module: str) -> bool:
        """Degrade one model's GPU usage and reload llama-swap config.

        Falls back to CPU-only (ngl=0) for the degraded model when max degradation reached.
        Returns True if degradation was applied and reload signaled.
        """
        ngl = self.degrade_model(module)
        if ngl is None:
            if self._degradations.get(module, 0) >= len(DEGRADATION_STEPS) - 1:
                self.logger.warning(f"{module}: degraded to CPU-only (ngl=0)")
                ngl = 0
            else:
                return False

        overrides: dict[str, int] = {}
        for mod, step in self._degradations.items():
            frac = DEGRADATION_STEPS[step]
            orig = self._get_original_ngl(mod)
            if orig is not None:
                if frac == 0.0:
                    overrides[mod] = 0
                else:
                    overrides[mod] = max(1, int(orig * frac))
        overrides[module] = ngl

        new_yaml = self.generate_yaml(ngl_overrides=overrides)
        config_path = os.path.join(CONFIG_DIR, CONFIG_FILE)
        try:
            with open(config_path, "w") as f:
                f.write(new_yaml)
            self.logger.info(f"Wrote degraded config to {config_path} (module={module}, ngl={ngl})")
        except Exception as e:
            self.logger.error(f"Failed to write degraded config: {e}")
            return False

        self.signal_reload()
        return True


def generate_and_write(app=None) -> bool:
    """Generate GPU config and write it."""
    generator = LlamaSwapConfigGenerator(app)
    return generator.write_config()
