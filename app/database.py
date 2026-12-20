"""PostgreSQL database abstraction layer.

This module provides the database connection and initialization
for the FLAI application using PostgreSQL.

DATABASE_URL must be set in .env:
    DATABASE_URL=postgresql://user:pass@host:5432/flai
"""

import logging
import os
import threading
from collections import deque
from contextlib import contextmanager, suppress

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise ValueError("DATABASE_URL must be set in .env (postgresql://user:pass@host:5432/flai)")
if not DATABASE_URL.startswith("postgresql://") and not DATABASE_URL.startswith("postgres://"):
    raise ValueError(f"Only PostgreSQL is supported. Got: {DATABASE_URL}")

logger.info(f"Using PostgreSQL database: {DATABASE_URL}")

# ── Context-window auto-fit (GPU deployments) ────────────────────────────
# v11.4: the seed and context migrations pick the largest window that (a) does
# not exceed the model's architectural max (read from GGUF metadata) and (b)
# fits fully into VRAM, instead of blindly bumping to fixed values that can
# OOM or force partial offload on smaller cards. Goals are tiered by VRAM:
#   24 GB   — multimodal 32768 / reasoning 32768
#   16 GB   — multimodal 32768 / reasoning 24576  (reasoning 32768 needs 24 GB)
#   8–12 GB — multimodal 16384 / reasoning 16384  (16384 is the vision floor)
# Unknown VRAM keeps the previous defaults (32768 / 24576).
# (min_vram_mb, multimodal_goal, reasoning_goal)
_GPU_CTX_GOALS: tuple[tuple[int, int, int], ...] = (
    (24000, 32768, 32768),
    (16000, 32768, 24576),
    (8192, 16384, 16384),
)
_GPU_CTX_FALLBACK = (32768, 24576)
# Steps to try when the goal does not fit fully in VRAM (largest first).
_GPU_CTX_STEPS = (32768, 24576, 16384, 8192)


# ── Single-model ("universal") mode ──────────────────────────────────────
# A fresh install runs one model for chat, vision and reasoning when the
# hardware can hold one. Measured: Qwen3.6-35B IQ3_XXS takes 15 005 MiB of a
# 16 311 MiB card at 131 072 tokens and 97–98 t/s; Q2_K_XL holds 24 576 tokens
# on a 12 GB card with ~10 % of the layers in RAM; the CPU tier needs 11.3 GB
# of RAM at 8 192 tokens. Below 11 GB VRAM and below 15 GB RAM the pair stays:
# on 8 GB the unified model is 2.3x slower than the small model it replaces.
#
# The 16 GB tier moved from Q2_K_XL to IQ3_XXS (measured 2026-12-12): one quant
# step better at ~10 % lower throughput, and the same projector serves both.
# The 12 GB tier keeps Q2_K_XL and accepts the partial offload — the user chose
# the 35B quality over the gemma model that fits fully. The 24 GB tier keeps
# Qwen3.6 at Q4: Qwen4 has no published quant that both fits and beats it there.
# The project default is Qwen4 GSQ-RCO IQ3_XXS wherever it can hold the tier's
# window. Its 14.5 GiB transformer fits a 16 GB card at 128K with twelve expert
# layers in RAM (measured 15 392 MiB, 102.5 t/s) and a 24 GB card at 256K with
# every layer on the GPU (20.5 GiB estimated). The per-layer n-gram table stays
# in system RAM and costs 10.7 GiB, so a Qwen4 tier brings 32 GB of RAM; below
# that the Qwen3.6 row stays (it has no table).
_UNIVERSAL_SEED = {
    24000: "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS",
    15000: "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS",
}
_UNIVERSAL_SEED_QWEN36 = {
    24000: "Qwen3.6-35B-A3B-UD-Q4_K_M",
    15000: "Qwen3.6-35B-A3B-UD-IQ3_XXS",
    11000: "Qwen3.6-35B-A3B-UD-Q2_K_XL",
}
_CPU_UNIVERSAL_SEED = "Qwen3.6-35B-A3B-UD-Q2_K_XL"
_CPU_UNIVERSAL_MIN_RAM_MB = 15000
# Qwen4 keeps its 10.7 GiB n-gram table in RAM; 32 GB is the tier's guarantee.
_QWEN4_MIN_RAM_MB = 30000
# The reasoning model of the pair follows the same VRAM tier, so a two-model
# install (--two-models, or a host that cannot run universal) points its fallback
# rows at the file the deploy script actually downloaded.
_PAIR_REASONING_SEED: tuple[tuple[int, str], ...] = (
    (24000, "Qwen3.6-35B-A3B-UD-Q4_K_M"),
    (15000, "Qwen3.6-35B-A3B-UD-IQ3_XXS"),
    (0, "Qwen3.6-35B-A3B-UD-Q2_K_XL"),
)


def _pair_reasoning_model(total_vram_mb: int) -> str:
    for min_vram, name in _PAIR_REASONING_SEED:
        if total_vram_mb >= min_vram:
            return name
    return "Qwen3.6-35B-A3B-UD-Q2_K_XL"


def _legacy_universal_ctx(total_vram_mb: int) -> int:
    """Window the pre-v13.9 seed gave the universal row on this tier.

    The context migration raises a row to the new default only when it still
    holds this value: a window the user picked by hand (65 535 on a 16 GB card
    measured 2026-12-12) must survive an upgrade.
    """
    for min_vram, _multimodal, reasoning in _GPU_CTX_GOALS:
        if total_vram_mb >= min_vram:
            return reasoning
    return _GPU_CTX_FALLBACK[1]

# Context window a fresh universal row starts with. 16 and 24 GB cards hold
# 131 072 with every layer on the GPU (the 16 GB figure is measured); 12 GB
# holds 24 576 with a small CPU offload. A 32 GB CPU machine reports ~31 GB
# usable, so 30 000 is the "32 GB" line rather than 32 768.
_UNIVERSAL_CTX_GOALS: tuple[tuple[int, int], ...] = (
    (24000, 131072),
    (15000, 131072),
    (11000, 24576),
)
# Qwen4's smaller transformer leaves the room for 256K on a 24 GB card with
# every layer on the GPU; the 16 GB tier keeps 128K.
_QWEN4_CTX_GOALS: tuple[tuple[int, int], ...] = (
    (24000, 262144),
    (15000, 131072),
    (11000, 24576),
)
_UNIVERSAL_CTX_FALLBACK = 16384
_CPU_CTX_BY_RAM: tuple[tuple[int, int], ...] = (
    (30000, 32768),
    (22000, 16384),
    (15000, 8192),
)


def _universal_ctx_goal(
    is_cpu: bool, total_vram_mb: int, total_ram_mb: int, model_name: str = ""
) -> int:
    """Default window for the universal row on this hardware and model."""
    if is_cpu:
        goals = _CPU_CTX_BY_RAM
    elif "Qwen4" in (model_name or ""):
        goals = _QWEN4_CTX_GOALS
    else:
        goals = _UNIVERSAL_CTX_GOALS
    value = total_ram_mb if is_cpu else total_vram_mb
    for threshold, goal in goals:
        if value >= threshold:
            return goal
    return 8192 if is_cpu else _UNIVERSAL_CTX_FALLBACK


def _universal_seed_model(is_cpu: bool) -> str | None:
    """Model a fresh install should run in single-model mode, if any.

    The file and its projector must already be on disk — enabling a mode whose
    weights are missing would leave llama-swap with nothing to start. Hardware
    decides the tier; the deployment script downloads exactly that pair.
    """
    from app.universal_mode import find_mmproj

    if is_cpu:
        if _total_ram_mb() < _CPU_UNIVERSAL_MIN_RAM_MB:
            return None
        candidates = [_CPU_UNIVERSAL_SEED]
    else:
        vram = _gpu_total_vram_mb()
        # Qwen4 needs its 10.7 GiB n-gram table in system RAM; a host that does
        # not bring 32 GB keeps the Qwen3.6 tier instead of swapping the table.
        qwen4_ok = _total_ram_mb() >= _QWEN4_MIN_RAM_MB and vram >= 15000
        table = _UNIVERSAL_SEED if qwen4_ok else _UNIVERSAL_SEED_QWEN36
        candidates = [name for min_vram, name in sorted(table.items(), reverse=True) if vram >= min_vram]

    for name in candidates:
        path = _find_gguf_file(name)
        if path and find_mmproj(path, name):
            return name
    return None


def _total_ram_mb() -> int:
    """Total system RAM in MB from /proc/meminfo (Linux) or psutil fallback."""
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


def _gpu_total_vram_mb() -> int:
    """Total VRAM in MB for the current platform, or 0 when undetectable."""
    try:
        from app.platform_detect import query_vram

        _used, total = query_vram()
        return total or 0
    except Exception:
        return 0


def _find_gguf_file(model_name: str, models_dir: str = "/models") -> str | None:
    """Locate a GGUF file by model name (with or without .gguf suffix)."""
    base = model_name[:-5] if model_name.endswith(".gguf") else model_name
    for candidate in (
        os.path.join(models_dir, base + ".gguf"),
        os.path.join(models_dir, base, base + ".gguf"),
    ):
        if os.path.exists(candidate):
            return candidate
    if not os.path.isdir(models_dir):
        return None
    for root, _dirs, files in os.walk(models_dir):
        for f in files:
            if f == base + ".gguf":
                return os.path.join(root, f)
    return None


_GGUF_FIXED_SIZES = {
    0: 1,  # UINT8
    1: 1,  # INT8
    2: 2,  # UINT16
    3: 2,  # INT16
    4: 4,  # UINT32
    5: 4,  # INT32
    6: 4,  # FLOAT32
    7: 1, 10: 8, 11: 8, 12: 8,  # BOOL, UINT64, INT64, FLOAT64
}
_GGUF_SUFFIX_FIELDS = {
    "block_count": "block_count",
    "expert_count": "expert_count",
    "attention.head_count_kv": "head_count_kv",
    "attention.key_length": "key_length",
    "attention.value_length": "value_length",
    "full_attention_interval": "full_attention_interval",
    "context_length": "arch_max_ctx",
}


def _gguf_read_string(handle) -> str:
    import struct

    length = struct.unpack("<Q", handle.read(8))[0]
    raw: bytes = handle.read(length)
    return raw.decode("utf-8", "replace")


def _gguf_skip_value(handle, value_type: int) -> None:
    import struct

    if value_type in _GGUF_FIXED_SIZES:
        handle.seek(_GGUF_FIXED_SIZES[value_type], 1)
        return
    if value_type == 8:  # string
        length = struct.unpack("<Q", handle.read(8))[0]
        handle.seek(length, 1)
        return
    if value_type == 9:  # array
        element_type = struct.unpack("<I", handle.read(4))[0]
        count = struct.unpack("<Q", handle.read(8))[0]
        if element_type in _GGUF_FIXED_SIZES:
            handle.seek(_GGUF_FIXED_SIZES[element_type] * count, 1)
            return
        if element_type == 8:
            for _ in range(count):
                length = struct.unpack("<Q", handle.read(8))[0]
                handle.seek(length, 1)
            return
    raise ValueError(f"unsupported GGUF metadata type {value_type}")


def _gguf_read_int(handle, value_type: int) -> int | None:
    import struct

    formats = {
        0: "<B",
        1: "<b",
        2: "<H",
        3: "<h",
        4: "<I",
        5: "<i",
        7: "<B",
        10: "<Q",
        11: "<q",
    }
    if value_type in formats:
        size = struct.calcsize(formats[value_type])
        return int(struct.unpack(formats[value_type], handle.read(size))[0])
    if value_type == 9:  # an array with one scalar value (head_count_kv etc.)
        element_type = struct.unpack("<I", handle.read(4))[0]
        count = struct.unpack("<Q", handle.read(8))[0]
        if count == 1 and element_type in formats:
            return _gguf_read_int(handle, element_type)
        if element_type in _GGUF_FIXED_SIZES:
            handle.seek(_GGUF_FIXED_SIZES[element_type] * count, 1)
            return None
        if element_type == 8:
            for _ in range(count):
                length = struct.unpack("<Q", handle.read(8))[0]
                handle.seek(length, 1)
            return None
    _gguf_skip_value(handle, value_type)
    return None


def _read_gguf_meta(model_name: str, models_dir: str = "/models") -> dict:
    """Read the GGUF header fields the context fitter needs, without loading
    the whole file.

    ``gguf.GGUFReader`` builds every metadata field (including the tokenizer
    arrays) and took 4-7 s per model — ~17 s inside ``init_db`` on startup.
    Only a handful of scalar keys before the tokenizer section are needed; the
    rest is skipped by seeking over the value bytes.
    """
    path = _find_gguf_file(model_name, models_dir)
    if not path:
        return {}
    meta: dict = {"file_size_mb": os.path.getsize(path) / (1024 * 1024)}
    try:
        import struct

        with open(path, "rb") as handle:
            header = handle.read(24)
            if len(header) < 24 or header[:4] != b"GGUF":
                return meta
            kv_count = struct.unpack_from("<Q", header, 16)[0]
            arch: str | None = None
            for _ in range(kv_count):
                key = _gguf_read_string(handle)
                value_type = struct.unpack("<I", handle.read(4))[0]
                if key == "general.architecture" and value_type == 8:
                    arch = _gguf_read_string(handle)
                    continue
                if arch and key.startswith(arch + "."):
                    suffix = key[len(arch) + 1 :]
                    if suffix in _GGUF_SUFFIX_FIELDS:
                        value = _gguf_read_int(handle, value_type)
                        if value is not None:
                            meta[_GGUF_SUFFIX_FIELDS[suffix]] = value
                        continue
                    if suffix == "nextn_predict_layers":
                        value = _gguf_read_int(handle, value_type)
                        if value is not None:
                            meta["supports_mtp"] = value > 0
                        continue
                if arch and key.startswith("tokenizer.") and "block_count" in meta and "arch_max_ctx" in meta:
                    break
                _gguf_skip_value(handle, value_type)
    except Exception:
        pass
    return meta


def _autofit_context(
    module: str,
    model_name: str,
    goal: int,
    total_vram_mb: int,
    total_ram_mb: int,
    meta: dict,
) -> int:
    """Pick the largest context window that fits fully in VRAM.

    Caps the tier goal by the model's architectural max, then steps down
    through common sizes until the full-GPU VRAM footprint fits. Returns the
    goal (arch-capped) when nothing fits — the normal degradation path
    (reduce n_gpu_layers) still applies, but a smaller KV cache is preferred
    whenever possible.
    """
    from app.resource_manager import KV_PER_TOKEN_MB

    arch_max: int | None = meta.get("arch_max_ctx")
    # The vision module needs at least 16384 context for full image token counts.
    floor = 16384 if module == "multimodal" else _GPU_CTX_STEPS[3]
    candidates = [g for g in (goal, *_GPU_CTX_STEPS) if floor <= g <= goal and (arch_max is None or g <= arch_max)]
    if not candidates:
        # arch_max below the floor — use arch_max itself (best effort).
        if arch_max is not None:
            return max(0, arch_max if module == "multimodal" else min(goal, arch_max))
        return goal

    file_size_mb = meta.get("file_size_mb")
    if not file_size_mb:
        # No metadata on disk — keep the goal without VRAM-guessing.
        return candidates[0]
    file_mb = float(file_size_mb)
    moe_factor = 0.95 if meta.get("expert_count") else 1.0
    qwen4 = str(meta.get("architecture") or "").lower() == "qwen4exp"
    mtp_factor = 1.15 if meta.get("supports_mtp") and not qwen4 else 1.0
    model_vram = file_mb * moe_factor * mtp_factor  # full GPU offload (ngl=all)

    mmproj_mb = 0
    if module == "multimodal":
        try:
            from app.utils import get_mmproj_size_mb

            mmproj_mb = get_mmproj_size_mb(model_name)
        except Exception:
            mmproj_mb = 0

    # KV per token from the model's own shapes (q4_0), not a per-module constant:
    # the reasoning model needs 0.022 MB/token while the multimodal one needs
    # 0.0396, and a CPU-only host pays the same number out of RAM.
    from app.vram_probe import kv_per_token_from_metadata

    kv_per_token = kv_per_token_from_metadata(meta) or KV_PER_TOKEN_MB.get(module, 0.08)
    from app.vram_estimate import vram_fit_ratio

    vram_budget = (total_vram_mb or 0) * vram_fit_ratio()
    ram_budget = (total_ram_mb * 0.70) - 2048

    for ctx in candidates:
        kv_cache_mb = ctx * kv_per_token
        vram_full = model_vram + kv_cache_mb + 400 + mmproj_mb
        if total_vram_mb > 0 and vram_full > vram_budget:
            continue
        # Even fully offloaded to RAM the model must leave room for the OS.
        if total_ram_mb > 0 and file_mb + kv_cache_mb + mmproj_mb > ram_budget:
            continue
        return ctx
    # Nothing fits fully — the model needs partial CPU offload anyway, so
    # shrinking the KV cache won't make it fit; keep the (arch-capped) goal
    # and let the usual n_gpu_layers degradation handle the offload.
    return candidates[0]


def get_db_connection():
    """Get a PostgreSQL connection with RealDictCursor (dict-like results)."""
    import psycopg2
    from psycopg2.extras import RealDictCursor

    url = DATABASE_URL.replace("postgres://", "postgresql://")
    conn = psycopg2.connect(url)
    conn.set_session(autocommit=False)
    conn.cursor_factory = RealDictCursor
    return conn


# One web worker holds a handful of long-lived connections (HTTP threads,
# queue workers, executor, scheduler and monitoring); opening a new PostgreSQL
# connection on every get_db() call cost a backend fork per query — the Tasks
# executor alone asked for three connections a second. Connections are reused
# LIFO and a broken one is discarded instead of returning to the pool.
_POOL_MAX_CONNECTIONS = 16
_POOL_ACQUIRE_TIMEOUT_S = 30.0


def _connection_is_closed(conn: object) -> bool:
    """True for a closed real psycopg2 connection; test doubles are open."""
    closed = getattr(conn, "closed", 0)
    return isinstance(closed, int) and closed != 0


class _ConnectionPool:
    """Small thread-safe pool whose creator is ``get_db_connection`` itself.

    The creator is looked up on every checkout so a test that patches
    ``get_db_connection`` gets fresh connections instead of leaking the
    previous mock database across tests.
    """

    def __init__(self, max_connections: int = _POOL_MAX_CONNECTIONS, timeout: float = _POOL_ACQUIRE_TIMEOUT_S):
        self._max = max_connections
        self._timeout = timeout
        self._idle: deque[object] = deque()
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(max_connections)
        self._creator: object | None = None

    def _close_quietly(self, conn: object) -> None:
        with suppress(Exception):
            conn.close()  # type: ignore[attr-defined]

    def _drop_idle_if_creator_changed(self) -> None:
        creator = get_db_connection
        stale: list[object] = []
        with self._lock:
            if self._creator is not None and self._creator is not creator:
                stale = list(self._idle)
                self._idle.clear()
            self._creator = creator
        for conn in stale:
            self._close_quietly(conn)

    def acquire(self) -> object:
        self._drop_idle_if_creator_changed()
        if not self._semaphore.acquire(timeout=self._timeout):
            raise RuntimeError(
                f"Database connection pool exhausted ({self._max} connections, waited {self._timeout:.0f}s)"
            )
        try:
            conn: object | None = None
            with self._lock:
                while self._idle:
                    candidate = self._idle.pop()
                    if not _connection_is_closed(candidate):
                        conn = candidate
                        break
                    self._close_quietly(candidate)
            if conn is not None:
                return conn
            return get_db_connection()
        except BaseException:
            self._semaphore.release()
            raise

    def release(self, conn: object, broken: bool = False) -> None:
        try:
            if broken or _connection_is_closed(conn):
                self._close_quietly(conn)
                return
            with self._lock:
                if self._creator is get_db_connection and len(self._idle) < self._max:
                    self._idle.append(conn)
                    return
            self._close_quietly(conn)
        finally:
            self._semaphore.release()


_connection_pool = _ConnectionPool()


@contextmanager
def get_db():
    """Context manager for pooled database connections.

    Usage:
        with get_db() as conn:
            c = conn.cursor()
            c.execute('SELECT 1')
            row = c.fetchone()  # dict-like
    """
    conn = None
    broken = False
    try:
        conn = _connection_pool.acquire()
        yield conn
        conn.commit()  # type: ignore[attr-defined]
    except Exception:
        if conn is not None:
            try:
                conn.rollback()  # type: ignore[attr-defined]
            except Exception:
                broken = True
        raise
    finally:
        if conn is not None:
            _connection_pool.release(conn, broken=broken)


def ensure_kg_schema(c):
    """Knowledge-graph tables (v13.2).

    The graph is derived data: it is rebuilt from documents, so these tables
    carry no history of their own and every path that deletes a document
    deletes its rows here as well.
    """
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_nodes (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            normalized TEXT NOT NULL,
            lemmas TEXT[] NOT NULL DEFAULT '{}',
            description TEXT DEFAULT '',
            pagerank REAL DEFAULT 0,
            community INTEGER,
            source_kind TEXT NOT NULL DEFAULT 'document',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, normalized, kind)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_lemmas ON kg_nodes USING GIN (lemmas)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_occurrences (
            node_id UUID NOT NULL,
            user_id TEXT NOT NULL,
            doc_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            mention_text TEXT DEFAULT '',
            PRIMARY KEY (node_id, doc_id, chunk_index)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_occurrences_doc ON kg_occurrences (user_id, doc_id)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_edges (
            id BIGSERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            src_id UUID NOT NULL,
            dst_id UUID NOT NULL,
            predicate TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            doc_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            evidence TEXT DEFAULT '',
            source_kind TEXT NOT NULL DEFAULT 'document',
            UNIQUE (user_id, src_id, dst_id, predicate)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_src ON kg_edges (user_id, src_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_dst ON kg_edges (user_id, dst_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_edges_doc ON kg_edges (user_id, doc_id)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_doc_vectors (
            doc_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            vector REAL[] NOT NULL,
            dim INTEGER NOT NULL,
            embedding_model TEXT DEFAULT '',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_doc_vectors_user ON kg_doc_vectors (user_id)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_doc_edges (
            user_id TEXT NOT NULL,
            src_doc_id TEXT NOT NULL,
            dst_doc_id TEXT NOT NULL,
            score REAL NOT NULL,
            PRIMARY KEY (user_id, src_doc_id, dst_doc_id)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_build_state (
            doc_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            chunks_total INTEGER NOT NULL DEFAULT 0,
            chunks_done INTEGER NOT NULL DEFAULT 0,
            model TEXT DEFAULT '',
            error TEXT DEFAULT '',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_kg_build_state_user ON kg_build_state (user_id, status)")
    # Extraction quality proxies: what the model proposed and what survived the
    # evidence check, accumulated per document while a build runs.
    for column in ("entities_found", "relations_found", "relations_kept"):
        c.execute(f"ALTER TABLE kg_build_state ADD COLUMN IF NOT EXISTS {column} INTEGER NOT NULL DEFAULT 0")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kg_doc_layer (
            user_id TEXT PRIMARY KEY,
            vectors INTEGER NOT NULL DEFAULT 0,
            rebuilt_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


def ensure_memory_schema(c):
    """Typed personal facts (v13.3).

    Separate from the knowledge graph on purpose: the graph is rebuilt from
    documents and can be thrown away, while these facts are the only record of
    what the user said about themselves and are erased with the account.
    """
    # Typed personal facts. The triple makes a contradiction a lookup instead of
    # a judgement, and the interval is what answers a question about the past —
    # "where did I live in 2024" cannot be answered from a creation timestamp.
    c.execute("""
        CREATE TABLE IF NOT EXISTS memory_facts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT 'user',
            predicate TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            sentence TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'profile',
            confidence REAL NOT NULL DEFAULT 0.5,
            source TEXT NOT NULL DEFAULT 'llm_extract',
            valid_from TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            valid_until TIMESTAMPTZ,
            superseded_by UUID,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, subject, predicate, value_norm)
        )
    """)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_facts_active ON memory_facts (user_id, predicate) "
        "WHERE valid_until IS NULL"
    )
    # Free-text memories: notes, the always-injected profile block and its
    # closed history. These were the SuperLocalMemory daemon's SQLite rows; they
    # now live in PostgreSQL beside the typed facts.
    c.execute("""
        CREATE TABLE IF NOT EXISTS memory_entries (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id TEXT NOT NULL,
            text TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'note',
            source TEXT NOT NULL DEFAULT 'manual',
            confidence REAL NOT NULL DEFAULT 0.7,
            session_id TEXT,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            embedding JSONB,
            embedding_model TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            archived_at TIMESTAMPTZ,
            archive_reason TEXT,
            merged_into TEXT
        )
    """)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_entries_active "
        "ON memory_entries (user_id, created_at DESC) WHERE archived_at IS NULL"
    )


def init_db():
    """Initialize the PostgreSQL database (create tables)."""
    from app.db import invalidate_branding_cache

    invalidate_branding_cache()
    _init_postgresql()


def _init_postgresql():
    """Initialize PostgreSQL schema."""
    conn = get_db_connection()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS user_sessions (
            user_id TEXT PRIMARY KEY,
            last_session_id TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            title TEXT,
            model_name TEXT DEFAULT 'auto',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id SERIAL PRIMARY KEY,
            session_id TEXT,
            role TEXT,
            content TEXT,
            file_data TEXT,
            file_type TEXT,
            file_name TEXT,
            file_path TEXT,
            model_name TEXT,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            response_time TEXT,
            mm_time TEXT,
            gen_time TEXT,
            mm_model TEXT,
            gen_model TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            filename TEXT,
            file_size INTEGER,
            file_ext TEXT,
            file_path TEXT,
            index_status TEXT,
            indexed_at TIMESTAMP,
            indexing_started_at TIMESTAMP,
            embedding_model TEXT,
            description_model TEXT,
            uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # Content-addressed storage for documents: one physical file per SHA-256,
    # referenced by every user who uploaded the same content. Deleting one
    # document only drops a reference; the file goes away with the last one (a
    # shared blob is storage, not a share). The ALTERs must follow the CREATE
    # TABLE documents above: on a fresh database the column does not exist yet.
    c.execute("""
        CREATE TABLE IF NOT EXISTS document_blobs (
            sha256 TEXT PRIMARY KEY,
            file_path TEXT NOT NULL,
            size_bytes BIGINT NOT NULL DEFAULT 0,
            mime TEXT,
            refcount INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        ALTER TABLE documents ADD COLUMN IF NOT EXISTS blob_sha256 TEXT;
        ALTER TABLE documents ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'upload';
        ALTER TABLE documents ADD COLUMN IF NOT EXISTS stored_bytes BIGINT DEFAULT 0;
    """)
    # Read-only sharing: the owner keeps the document, its file and its index
    # points, and every recipient only gains the right to read it (search,
    # preview, download). Deleting a document deletes its shares with it.
    c.execute("""
        CREATE TABLE IF NOT EXISTS document_shares (
            document_id TEXT NOT NULL,
            owner_login TEXT NOT NULL,
            shared_with TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (document_id, shared_with)
        );
        CREATE INDEX IF NOT EXISTS idx_document_shares_shared_with ON document_shares(shared_with);
        CREATE INDEX IF NOT EXISTS idx_document_shares_document ON document_shares(document_id);
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'documents' AND column_name = 'description_model') THEN
                ALTER TABLE documents ADD COLUMN description_model TEXT;
            END IF;
        END
        $migrate$
    """)
    # v13.6: every state a generated document has been in. A text document's source is the
    # file itself; a rendered .docx/.xlsx/.pdf keeps the body it was drawn from, because that
    # body is the only thing that can be re-rendered — a PDF is a drawing, not text. Versions
    # are not charged to the quota: they are bounded per document and small next to the files.
    c.execute("""
        CREATE TABLE IF NOT EXISTS document_versions (
            id UUID PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            format TEXT NOT NULL DEFAULT 'md',
            content TEXT NOT NULL DEFAULT '',
            rows JSONB,
            sheets JSONB,
            note TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (document_id, version)
        )
    """)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_document_versions_document"
        " ON document_versions (document_id, version DESC)"
    )
    c.execute("""
        CREATE TABLE IF NOT EXISTS document_folders (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            name TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'documents' AND column_name = 'folder_id') THEN
                ALTER TABLE documents ADD COLUMN folder_id TEXT;
            END IF;
        END
        $migrate$
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS session_groups (
            id TEXT PRIMARY KEY,
            user_id TEXT,
            name TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = current_schema() AND table_name = 'session_folders'
            ) THEN
                IF EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = current_schema() AND table_name = 'session_groups'
                ) THEN
                    IF NOT EXISTS (SELECT 1 FROM session_groups LIMIT 1) THEN
                        DROP TABLE session_groups;
                        ALTER TABLE session_folders RENAME TO session_groups;
                    ELSE
                        INSERT INTO session_groups (id, user_id, name, created_at)
                        SELECT id, user_id, name, created_at FROM session_folders
                        ON CONFLICT (id) DO NOTHING;
                        DROP TABLE session_folders;
                    END IF;
                ELSE
                    ALTER TABLE session_folders RENAME TO session_groups;
                END IF;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_class WHERE relkind = 'i' AND relname = 'idx_session_folders_user_name')
               AND NOT EXISTS (SELECT 1 FROM pg_class WHERE relkind = 'i' AND relname = 'idx_session_groups_user_name') THEN
                ALTER INDEX idx_session_folders_user_name RENAME TO idx_session_groups_user_name;
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relname = 'session_groups' AND c.conname = 'session_folders_pkey'
            ) AND NOT EXISTS (
                SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relname = 'session_groups' AND c.conname = 'session_groups_pkey'
            ) THEN
                ALTER TABLE session_groups RENAME CONSTRAINT session_folders_pkey TO session_groups_pkey;
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relname = 'session_groups' AND c.conname = 'session_folders_id_not_null'
            ) AND NOT EXISTS (
                SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relname = 'session_groups' AND c.conname = 'session_groups_id_not_null'
            ) THEN
                ALTER TABLE session_groups RENAME CONSTRAINT session_folders_id_not_null TO session_groups_id_not_null;
            END IF;
        END
        $migrate$
    """)
    c.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_session_groups_user_name
        ON session_groups (user_id, lower(name))
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id UUID PRIMARY KEY,
            user_id TEXT NOT NULL,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_push_subscriptions_user
        ON push_subscriptions (user_id)
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'chat_sessions' AND column_name = 'folder_id')
               AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'chat_sessions' AND column_name = 'group_id') THEN
                ALTER TABLE chat_sessions RENAME COLUMN folder_id TO group_id;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'chat_sessions' AND column_name = 'group_id') THEN
                ALTER TABLE chat_sessions ADD COLUMN group_id TEXT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'chat_sessions' AND column_name = 'pinned') THEN
                ALTER TABLE chat_sessions ADD COLUMN pinned BOOLEAN NOT NULL DEFAULT FALSE;
            END IF;
        END
        $migrate$
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS session_visits (
            user_id TEXT,
            session_id TEXT,
            last_visit TIMESTAMP,
            PRIMARY KEY (user_id, session_id)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS model_configs (
            module TEXT PRIMARY KEY,
            model_name TEXT,
            context_length INTEGER,
            temperature REAL,
            top_p REAL,
            timeout INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            service_url TEXT,
            model_path TEXT,
            aliases TEXT,
            group_name TEXT DEFAULT 'default',
            ttl INTEGER DEFAULT 0,
            preload BOOLEAN DEFAULT FALSE,
            repeat_penalty REAL DEFAULT 1.1
        )
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'model_configs' AND column_name = 'repeat_penalty') THEN
                ALTER TABLE model_configs ADD COLUMN repeat_penalty REAL DEFAULT 1.1;
            END IF;
        END
        $migrate$
    """)
    # Fix default for reasoning — should be 1.15, not 1.1
    # NOTE: ::real cast is needed because real != numeric (1.1 vs 1.100000023841858)
    c.execute("""
        UPDATE model_configs SET repeat_penalty = 1.15::real
        WHERE module = 'reasoning' AND (repeat_penalty IS NULL OR repeat_penalty = 1.1::real)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_storage (
            user_id TEXT PRIMARY KEY,
            used_bytes INTEGER DEFAULT 0,
            limit_bytes BIGINT
        )
    """)
    c.execute("ALTER TABLE user_storage ADD COLUMN IF NOT EXISTS limit_bytes BIGINT")
    c.execute("""
        CREATE TABLE IF NOT EXISTS storage_snapshots (
            id BIGSERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            taken_at TIMESTAMPTZ NOT NULL,
            used_bytes BIGINT NOT NULL DEFAULT 0
        )
    """)
    c.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_storage_snapshots_hour
        ON storage_snapshots (user_id, taken_at)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS system_samples (
            id BIGSERIAL PRIMARY KEY,
            taken_at TIMESTAMPTZ NOT NULL,
            cpu_pct REAL,
            ram_used_mb INTEGER,
            ram_total_mb INTEGER,
            gpu_pct REAL,
            vram_used_mb INTEGER,
            vram_total_mb INTEGER
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_system_samples_time ON system_samples (taken_at)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS monitoring_archive (
            id BIGSERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            occurred_at TIMESTAMPTZ NOT NULL,
            out_tokens BIGINT NOT NULL DEFAULT 0,
            in_tokens BIGINT NOT NULL DEFAULT 0,
            file_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_monitoring_archive_user_time
        ON monitoring_archive (user_id, occurred_at)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS web_requests (
            id BIGSERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            provider TEXT,
            request_count INTEGER NOT NULL DEFAULT 1,
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_web_requests_user_time
        ON web_requests (user_id, occurred_at)
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_web_requests_time ON web_requests (occurred_at)
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp)
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_documents_uploaded_at ON documents(uploaded_at)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS rag_chunks (
            id BIGSERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            doc_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            filename TEXT,
            text TEXT NOT NULL
        )
    """)
    c.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_rag_chunks_doc_chunk
        ON rag_chunks (user_id, doc_id, chunk_index)
    """)
    # The generated tsv column and its GIN index served ts_rank_cd. BM25 over
    # lemmas replaced that search and nothing reads the column, so it costs an
    # to_tsvector and an index update on every chunk write for no reader.
    c.execute("DROP INDEX IF EXISTS idx_rag_chunks_tsv")
    c.execute("ALTER TABLE rag_chunks DROP COLUMN IF EXISTS tsv")
    # BM25 over lemmatized words replaced ts_rank_cd (which has no IDF); the
    # column is filled by _store_chunks and by `flask rag-lemmatize-chunks`
    # for chunks indexed before the change.
    c.execute("""
        ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS lemmas TEXT[]
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_rag_chunks_lemmas ON rag_chunks USING GIN (lemmas)
    """)
    # BM25 needs three corpus-wide numbers per query (chunk count, average
    # lemma count, per-term document frequency). Counting them over
    # rag_chunks on every search is linear in the corpus; these two tables hold
    # the same numbers, refreshed when a document's chunks change.
    c.execute("""
        CREATE TABLE IF NOT EXISTS rag_stats (
            user_id TEXT PRIMARY KEY,
            n_chunks INTEGER NOT NULL,
            avgdl DOUBLE PRECISION NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS rag_term_df (
            user_id TEXT NOT NULL,
            term TEXT NOT NULL,
            df INTEGER NOT NULL,
            PRIMARY KEY (user_id, term)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS settings_audit (
            id BIGSERIAL PRIMARY KEY,
            key TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            updated_by TEXT,
            changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    c.execute("""
        CREATE INDEX IF NOT EXISTS idx_settings_audit_time ON settings_audit (changed_at)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS slm_import_progress (
            user_id TEXT PRIMARY KEY,
            last_message_id INTEGER NOT NULL DEFAULT 0,
            total_imported INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Create indexes
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_session_timestamp ON messages(session_id, timestamp)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_role ON messages(role)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_user_id ON user_sessions(user_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_session_visits_user_session ON session_visits(user_id, session_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_id ON chat_sessions(user_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_documents_user_id ON documents(user_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_documents_index_status ON documents(index_status)")

    ensure_kg_schema(c)
    ensure_memory_schema(c)

    # Seed default model_configs if not present.
    # CPU mode seeds the light pair (Qwen3VL-4B + gpt-oss-20b); a CPU host with
    # enough RAM also gets the universal row (Q2_K_XL). GPU mode seeds the tier's
    # universal model and a pair that reuses the same file, so switching universal
    # off in the panel never points at a model that was not downloaded.
    is_cpu = os.getenv("FLAI_PLATFORM", "").strip().lower() == "cpu"
    c.execute("SELECT COUNT(*) as cnt FROM model_configs")
    if c.fetchone()["cnt"] == 0:
        total_vram_mb = 0 if is_cpu else _gpu_total_vram_mb()
        total_ram_mb = _total_ram_mb()
        universal_model = _universal_seed_model(is_cpu)
        # Where universal mode fits, the pair rows reuse the same file: a user who
        # switches it off must not land on a model the deploy script never
        # downloaded (no spare Qwen3VL-8B on a 12/16 GB host).
        if is_cpu:
            multimodal_model = universal_model or "Qwen3VL-4B-Instruct-Q4_K_M"
            reasoning_model = universal_model or "gpt-oss-20b-mxfp4"
            mm_ctx = rz_ctx = 8192
        else:
            # The pair is the fallback, not the default: the 8 GB tier is the only
            # one that still runs it with its own two files.
            if universal_model:
                multimodal_model = reasoning_model = universal_model
            else:
                multimodal_model = (
                    "Qwen3VL-8B-Instruct-Q4_K_M" if total_vram_mb >= 11000 else "Qwen3VL-4B-Instruct-Q4_K_M"
                )
                reasoning_model = _pair_reasoning_model(total_vram_mb)
            mm_goal, rz_goal = _GPU_CTX_FALLBACK
            for min_vram, mm_g, rz_g in _GPU_CTX_GOALS:
                if total_vram_mb >= min_vram:
                    mm_goal, rz_goal = mm_g, rz_g
                    break
            mm_ctx = _autofit_context(
                "multimodal",
                multimodal_model,
                mm_goal,
                total_vram_mb,
                total_ram_mb,
                _read_gguf_meta(multimodal_model),
            )
            rz_ctx = _autofit_context(
                "reasoning",
                reasoning_model,
                rz_goal,
                total_vram_mb,
                total_ram_mb,
                _read_gguf_meta(reasoning_model),
            )
        c.execute(
            """
            INSERT INTO model_configs
                (module, model_name, context_length, temperature, top_p, timeout, service_url, repeat_penalty)
            VALUES
                ('multimodal', %s, %s, 0.7, 0.9, 120, 'http://flai-llamacpp:8033', 1.1),
                ('reasoning', %s, %s, 0.7, 0.9, 120, 'http://flai-llamacpp:8033', 1.15),
                ('embedding', 'bge-m3-Q8_0', 512, NULL, NULL, 120, 'http://flai-llamacpp:8033', NULL)
        """,
            (multimodal_model, mm_ctx, reasoning_model, rz_ctx),
        )

        # Single-model mode is the default wherever one model fits: it removes
        # the measured 14 s swap between the pair on a 16 GB card.
        if universal_model:
            universal_goal = _universal_ctx_goal(is_cpu, total_vram_mb, total_ram_mb, universal_model)
            u_ctx = _autofit_context(
                "universal",
                universal_model,
                universal_goal,
                total_vram_mb,
                total_ram_mb,
                _read_gguf_meta(universal_model),
            )
            c.execute(
                """
                INSERT INTO model_configs
                    (module, model_name, context_length, temperature, top_p, timeout, service_url, repeat_penalty)
                VALUES ('universal', %s, %s, 0.7, 0.9, 300, 'http://flai-llamacpp:8033', 1.15)
                ON CONFLICT (module) DO NOTHING
                """,
                (universal_model, u_ctx),
            )

    # Reranker (v12.7): a CPU-only cross-encoder whose GGUF is selectable like any
    # other module. Seeded on every start so upgrades get the row too; a NULL
    # model_name keeps the entry out of llama-swap until a file is chosen.
    c.execute(
        """
        INSERT INTO model_configs (module, model_name, context_length, temperature, top_p, timeout, service_url, repeat_penalty)
        VALUES ('universal', NULL, 24576, 0.7, 0.9, 300, 'http://flai-llamacpp:8033', 1.15)
        ON CONFLICT (module) DO NOTHING
        """
    )

    c.execute(
        """
        INSERT INTO model_configs (module, model_name, context_length, timeout, service_url)
        VALUES ('reranker', NULL, 2048, 10, 'http://flai-llamacpp:8033')
        ON CONFLICT (module) DO NOTHING
        """
    )

    # Point an unset reranker at the legacy file once, so the Models card opens
    # with a selected model and its metadata instead of an empty dropdown.
    legacy_reranker = "/models/bge-reranker-v2-m3-Q4_K_M.gguf"
    if os.path.exists(legacy_reranker):
        c.execute(
            "UPDATE model_configs SET model_name = %s "
            "WHERE module = 'reranker' AND (model_name IS NULL OR model_name = '')",
            (os.path.basename(legacy_reranker)[: -len(".gguf")],),
        )

    # model_vram_estimates — stores computed estimates and actual VRAM measurements per model
    c.execute("""
        CREATE TABLE IF NOT EXISTS model_vram_estimates (
            module TEXT NOT NULL,
            model_name TEXT NOT NULL DEFAULT 'unknown',
            context_length INTEGER,
            n_gpu_layers INTEGER,
            estimated_vram_mb INTEGER,
            measured_vram_mb INTEGER,
            measurement_count INTEGER DEFAULT 0,
            last_measured_at TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (module, model_name)
        )
    """)

    # Migration: PK (module) → (module, model_name).
    # Older deployments had PRIMARY KEY (module) and allowed model_name=NULL,
    # which caused "phantom" measurements to leak between models in the same module.
    c.execute("""
        DO $migrate$
        DECLARE
            pk_cols TEXT;
            has_model_name_col BOOLEAN;
        BEGIN
            -- Drop old single-column PK if it exists
            SELECT string_agg(a.attname, ',' ORDER BY a.attnum) INTO pk_cols
            FROM pg_constraint c
            JOIN pg_class t ON c.conrelid = t.oid
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
            WHERE t.relname = 'model_vram_estimates' AND c.contype = 'p';

            IF pk_cols = 'module' THEN
                -- Backfill NULL model_names before tightening the schema
                UPDATE model_vram_estimates SET model_name = 'unknown' WHERE model_name IS NULL;
                -- If the unknown group already exists for this module, merge: keep the row
                -- with most measurements, delete the duplicates.
                DELETE FROM model_vram_estimates a
                USING model_vram_estimates b
                WHERE a.module = b.module
                  AND a.model_name = 'unknown' AND b.model_name = 'unknown'
                  AND a.ctid <> b.ctid
                  AND (a.measurement_count, a.updated_at) < (b.measurement_count, b.updated_at);
                ALTER TABLE model_vram_estimates DROP CONSTRAINT model_vram_estimates_pkey;
                ALTER TABLE model_vram_estimates ALTER COLUMN model_name SET DEFAULT 'unknown';
                ALTER TABLE model_vram_estimates ALTER COLUMN model_name SET NOT NULL;
                ALTER TABLE model_vram_estimates ADD PRIMARY KEY (module, model_name);
            END IF;

            -- Make model_name NOT NULL if it isn't already (in case PK migration
            -- was skipped because PK was already composite from a fresh install)
            SELECT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'model_vram_estimates'
                  AND column_name = 'model_name' AND is_nullable = 'YES'
            ) INTO has_model_name_col;

            IF has_model_name_col THEN
                UPDATE model_vram_estimates SET model_name = 'unknown' WHERE model_name IS NULL;
                ALTER TABLE model_vram_estimates ALTER COLUMN model_name SET DEFAULT 'unknown';
                ALTER TABLE model_vram_estimates ALTER COLUMN model_name SET NOT NULL;
            END IF;
        END
        $migrate$
    """)

    # Add response_style column to messages table
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'response_style') THEN
                ALTER TABLE messages ADD COLUMN response_style TEXT DEFAULT 'neutral';
            END IF;
        END
        $migrate$
    """)

    # Add completion_tokens column to messages table
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'completion_tokens') THEN
                ALTER TABLE messages ADD COLUMN completion_tokens INTEGER;
            END IF;
        END
        $migrate$
    """)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'model_type') THEN
                ALTER TABLE messages ADD COLUMN model_type TEXT;
            END IF;
        END
        $migrate$
    """)

    # Add prompt_tokens column to messages table (real input token counter)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'prompt_tokens') THEN
                ALTER TABLE messages ADD COLUMN prompt_tokens INTEGER;
            END IF;
        END
        $migrate$
    """)

    # Add context_tokens column to messages table: the real prompt size of the
    # answer's last LLM call (the context badge). prompt_tokens stays the billed
    # sum of every call in the request, so the two must not share a column.
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'context_tokens') THEN
                ALTER TABLE messages ADD COLUMN context_tokens INTEGER;
            END IF;
        END
        $migrate$
    """)

    # v11.3: rolling session summary columns (chat thread compression)
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'chat_sessions' AND column_name = 'summary') THEN
                ALTER TABLE chat_sessions ADD COLUMN summary TEXT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'chat_sessions' AND column_name = 'summary_upto_id') THEN
                ALTER TABLE chat_sessions ADD COLUMN summary_upto_id INTEGER;
            END IF;
        END
        $migrate$
    """)

    # v13.5 scheduler: which system chat a session is (recreated on demand when the
    # user deletes it), and which item a delivered message belongs to.
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'chat_sessions' AND column_name = 'scheduler_kind') THEN
                ALTER TABLE chat_sessions ADD COLUMN scheduler_kind TEXT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'scheduler_item_id') THEN
                ALTER TABLE messages ADD COLUMN scheduler_item_id UUID;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'scheduler_kind') THEN
                ALTER TABLE messages ADD COLUMN scheduler_kind TEXT;
            END IF;
        END
        $migrate$
    """)

    # v14.2 message branching: each message is a child of the previous message on its
    # branch; chat_sessions.active_leaf_id names the visible tip. Existing linear rows
    # are folded into a parent chain and the newest row becomes the active leaf.
    c.execute("""
        DO $migrate$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'messages' AND column_name = 'parent_id') THEN
                ALTER TABLE messages ADD COLUMN parent_id INTEGER;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                          WHERE table_name = 'chat_sessions' AND column_name = 'active_leaf_id') THEN
                ALTER TABLE chat_sessions ADD COLUMN active_leaf_id INTEGER;
            END IF;
        END
        $migrate$
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages (parent_id)")
    c.execute("""
        WITH ordered AS (
            SELECT id,
                   LAG(id) OVER (PARTITION BY session_id ORDER BY timestamp ASC, id ASC) AS prev_id
            FROM messages
        )
        UPDATE messages m
        SET parent_id = o.prev_id
        FROM ordered o
        WHERE m.id = o.id AND m.parent_id IS NULL AND o.prev_id IS NOT NULL
    """)
    c.execute("""
        WITH leaf AS (
            SELECT DISTINCT ON (session_id) session_id, id
            FROM messages
            ORDER BY session_id, timestamp DESC, id DESC
        )
        UPDATE chat_sessions cs
        SET active_leaf_id = leaf.id
        FROM leaf
        WHERE cs.id = leaf.session_id AND cs.active_leaf_id IS NULL
    """)

    # camera_rooms — configurable camera/room definitions (single source of truth)
    c.execute("""
        CREATE TABLE IF NOT EXISTS camera_rooms (
            code        TEXT PRIMARY KEY,
            name_forms  TEXT[] NOT NULL DEFAULT '{}',
            enabled     BOOLEAN DEFAULT TRUE,
            sort_order  INTEGER DEFAULT 0,
            created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Migration: drop unused columns if they exist from previous schema
    c.execute("""
        DO $migrate$
        BEGIN
            IF EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'camera_rooms' AND column_name = 'name_en') THEN
                ALTER TABLE camera_rooms DROP COLUMN name_en;
            END IF;
            IF EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'camera_rooms' AND column_name = 'rtsp_ip') THEN
                ALTER TABLE camera_rooms DROP COLUMN rtsp_ip;
            END IF;
            IF EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'camera_rooms' AND column_name = 'rtsp_port') THEN
                ALTER TABLE camera_rooms DROP COLUMN rtsp_port;
            END IF;
            IF EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'camera_rooms' AND column_name = 'rtsp_stream') THEN
                ALTER TABLE camera_rooms DROP COLUMN rtsp_stream;
            END IF;
        END
        $migrate$
    """)

    # v10.0: chat module was merged into multimodal (single chat model).
    # Drop any stray 'chat' row (including from restored pre-v10.0 backups) so
    # the codebase can never fall back to a chat-only configuration.
    c.execute("DELETE FROM model_configs WHERE module = 'chat'")

    # Branding settings — admin-configurable site identity (singleton row).
    # site_name_* are empty by default: an empty pair renders the built-in
    # brand name; a custom logo path is only set by an upload.
    c.execute("""
        CREATE TABLE IF NOT EXISTS branding_settings (
            id            INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
            logo_path     TEXT,
            logo_updated_at TIMESTAMP,
            site_name_ru  TEXT NOT NULL DEFAULT '',
            site_name_en  TEXT NOT NULL DEFAULT '',
            updated_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("INSERT INTO branding_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")

    # v13.5: whether an installed skill is enabled. An absent row means enabled,
    # so an upgrade switches nothing off; the flag lives here rather than in the
    # frontmatter so an editor cannot change behaviour behind the panel's back.
    c.execute("""
        CREATE TABLE IF NOT EXISTS skill_settings (
            skill_name  TEXT PRIMARY KEY,
            enabled     BOOLEAN NOT NULL DEFAULT TRUE,
            updated_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # v12.6: Tasks subsystem — persisted background task plans and their steps.
    c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id UUID PRIMARY KEY,
            user_id TEXT NOT NULL,
            task_class SMALLINT NOT NULL DEFAULT 5,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            -- status 'draft' = created via "+" before the first message; the
            -- executor never selects it (its queries cover queued/active/
            -- frozen/awaiting_user only).
            step_plan JSONB NOT NULL DEFAULT '{}'::jsonb,
            next_step_index INT NOT NULL DEFAULT 0,
            accumulated_exec_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
            lang TEXT NOT NULL DEFAULT 'ru',
            response_style TEXT NOT NULL DEFAULT 'neutral',
            -- Attached documents (Documents-panel selection at submit time);
            -- an empty array means "search all of the user's documents".
            doc_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            -- Deep-analysis toggle (🔬) state at submit time: forces a deep
            -- analysis (rlm) step over the attached documents.
            deep_analysis BOOLEAN NOT NULL DEFAULT FALSE,
            -- Attached images (v12.6 vision): each entry is {file_path,
            -- file_name} on disk under UPLOAD_FOLDER/<login>/; the planner
            -- sees only their names, the vision step reads the files.
            images JSONB NOT NULL DEFAULT '[]'::jsonb,
            -- Attached audio (v12.6 voice parity): each entry is {file_path,
            -- file_name, file_type, phase, step_id, transcript} on disk under
            -- UPLOAD_FOLDER/<login>/. The transcript is task CONTEXT (like an
            -- image description), never a Documents-panel document.
            audio JSONB NOT NULL DEFAULT '[]'::jsonb,
            -- Visual continuity sheet (v12.6):
            --  visual_bible          — the style/continuity sheet the planner
            --    keeps across attempts of THIS task ({} = none yet);
            --  visual_bible_attempted — the sheet was produced at least once
            --    (even if empty/plain, so we do not retry forever);
            --  visual_bible_stale     — the sheet no longer matches the plan
            --    (a rewrite invalidated it) and should be regenerated.
            visual_bible JSONB NOT NULL DEFAULT '{}'::jsonb,
            visual_bible_attempted BOOLEAN NOT NULL DEFAULT FALSE,
            visual_bible_stale BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            started_at TIMESTAMPTZ,
            completed_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            abort_reason TEXT
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_user_id ON tasks(user_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at)")
    # The executor asks for the next queued task once a second: equality on
    # status, then the order the selection sorts by.
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_tasks_queue ON tasks(status, task_class, created_at)"
    )
    # v12.6: existing deployments predate the doc_ids column (CREATE TABLE IF
    # NOT EXISTS never alters a live table).
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS doc_ids JSONB NOT NULL DEFAULT '[]'::jsonb")
    # Scheduled reminders and actions (v13.5). One row per item; next_run_at is absolute
    # so the tick is one indexed query, and the zone is kept because "daily at 09:00" must
    # stay 09:00 across a DST change.
    c.execute("""
        CREATE TABLE IF NOT EXISTS scheduler_items (
            id            UUID PRIMARY KEY,
            user_id       TEXT NOT NULL,
            kind          TEXT NOT NULL CHECK (kind IN ('reminder', 'action')),
            title         TEXT NOT NULL DEFAULT '',
            body          TEXT NOT NULL DEFAULT '',
            repeat        TEXT NOT NULL DEFAULT 'once',
            every_minutes INTEGER,
            weekdays      SMALLINT[],
            day_of_month  SMALLINT,
            time_of_day   TIME,
            timezone      TEXT NOT NULL DEFAULT 'UTC',
            next_run_at   TIMESTAMPTZ,
            last_run_at   TIMESTAMPTZ,
            enabled       BOOLEAN NOT NULL DEFAULT TRUE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduler_due ON scheduler_items (next_run_at)"
        " WHERE enabled AND next_run_at IS NOT NULL"
    )
    # v13.6: a weekly item repeats on a set of weekdays, so "every Tuesday and Thursday" is
    # one schedule rather than two. An installation that predates the set carries a single
    # `weekday`; it is folded into the array and then dropped, because two columns holding
    # the same fact is how a later reader ends up trusting the stale one.
    c.execute("ALTER TABLE scheduler_items ADD COLUMN IF NOT EXISTS weekdays SMALLINT[]")
    c.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'scheduler_items' AND column_name = 'weekday'
            ) THEN
                UPDATE scheduler_items SET weekdays = ARRAY[weekday]
                WHERE repeat = 'weekly' AND weekdays IS NULL AND weekday IS NOT NULL;
            END IF;
        END $$
    """)
    c.execute("ALTER TABLE scheduler_items DROP COLUMN IF EXISTS weekday")

    # v13.5: one row per firing of an action. A run is not a task — it is a short service
    # loop — so it lives in its own table and the Tasks tab cannot show it by construction.
    c.execute("""
        CREATE TABLE IF NOT EXISTS scheduler_runs (
            id            UUID PRIMARY KEY,
            item_id       UUID NOT NULL REFERENCES scheduler_items(id) ON DELETE CASCADE,
            user_id       TEXT NOT NULL,
            status        TEXT NOT NULL DEFAULT 'queued'
                          CHECK (status IN ('queued','running','completed','failed','cancelled')),
            due_at        TIMESTAMPTZ NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at    TIMESTAMPTZ,
            finished_at   TIMESTAMPTZ,
            result        TEXT,
            error         TEXT,
            rounds        INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            delivered_at  TIMESTAMPTZ
        )
    """)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduler_runs_open ON scheduler_runs (item_id)"
        " WHERE status IN ('queued','running')"
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduler_runs_due ON scheduler_runs (due_at)"
        " WHERE delivered_at IS NULL"
    )
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS deep_analysis BOOLEAN NOT NULL DEFAULT FALSE")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS images JSONB NOT NULL DEFAULT '[]'::jsonb")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS audio JSONB NOT NULL DEFAULT '[]'::jsonb")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS visual_bible JSONB NOT NULL DEFAULT '{}'::jsonb")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS visual_bible_attempted BOOLEAN NOT NULL DEFAULT FALSE")
    c.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS visual_bible_stale BOOLEAN NOT NULL DEFAULT FALSE")

    # An earlier cut of v13.5 shipped an action as a task; it is a run in its own table now, so the
    # columns that tied a task to a schedule are dropped. The release never left the
    # branch, so no installation carries rows that depend on them.
    c.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS scheduler_item_id")
    c.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS scheduler_deliver_at")
    c.execute("ALTER TABLE tasks DROP COLUMN IF EXISTS scheduler_delivered_at")
    c.execute("DROP INDEX IF EXISTS idx_tasks_scheduler")
    c.execute("""
        CREATE TABLE IF NOT EXISTS task_steps (
            id UUID PRIMARY KEY,
            task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            seq INT NOT NULL,
            parent_step_id UUID,
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            goal TEXT NOT NULL DEFAULT '',
            tool TEXT NOT NULL DEFAULT '',
            prompt TEXT NOT NULL DEFAULT '',
            result TEXT NOT NULL DEFAULT '',
            checkpoint_criteria TEXT NOT NULL DEFAULT '',
            checkpoint_result TEXT NOT NULL DEFAULT '',
            checkpoint_verdict BOOLEAN,
            attempts INT NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            exec_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ,
            interrupt_reason TEXT,
            extra JSONB NOT NULL DEFAULT '{}'::jsonb
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_task_steps_task_id ON task_steps(task_id)")
    # A step's own parameters (which chat tool and with what arguments, what to write and
    # whether to append): the plan carries them and the runner reads them back. After the
    # CREATE above, because `init_db()` also runs on an installation with no schema yet.
    c.execute("ALTER TABLE task_steps ADD COLUMN IF NOT EXISTS extra JSONB NOT NULL DEFAULT '{}'::jsonb")

    # Context migrations — only on GPU. On CPU, the seed values (8192) are kept
    # so the lightweight models don't burn RAM with oversized KV cache.
    # v11.4: bumps are VRAM-aware — capped by the same auto-fit logic as the
    # seed so existing deployments on smaller GPUs aren't pushed to large
    # windows that would force partial offload.
    if not is_cpu:
        total_vram_mb = _gpu_total_vram_mb()
        total_ram_mb = _total_ram_mb()
        for module, goal_idx in (("multimodal", 0), ("reasoning", 1)):
            c.execute("SELECT model_name, context_length FROM model_configs WHERE module = %s", (module,))
            row = c.fetchone()
            if not row or not row["model_name"]:
                continue
            cur_ctx = row["context_length"] or 0
            goal = _GPU_CTX_FALLBACK[goal_idx]
            for min_vram, *goals in _GPU_CTX_GOALS:
                if total_vram_mb >= min_vram:
                    goal = goals[goal_idx]
                    break
            target = _autofit_context(
                module,
                row["model_name"],
                goal,
                total_vram_mb,
                total_ram_mb,
                _read_gguf_meta(row["model_name"]),
            )
            if target > cur_ctx:
                c.execute(
                    "UPDATE model_configs SET context_length = %s WHERE module = %s",
                    (target, module),
                )
        # The universal row follows the same policy: an existing 16/24 GB install
        # is raised to the 131 072 default, a 12 GB one to 24 576. A user who
        # chose a smaller window by hand is never lowered.
        c.execute("SELECT model_name, context_length FROM model_configs WHERE module = 'universal'")
        uni = c.fetchone()
        if uni and uni["model_name"]:
            cur_ctx = uni["context_length"] or 0
            goal = _universal_ctx_goal(False, total_vram_mb, total_ram_mb, str(uni["model_name"]))
            target = _autofit_context(
                "universal",
                uni["model_name"],
                goal,
                total_vram_mb,
                total_ram_mb,
                _read_gguf_meta(uni["model_name"]),
            )
            if target > cur_ctx and cur_ctx == _legacy_universal_ctx(total_vram_mb):
                c.execute(
                    "UPDATE model_configs SET context_length = %s WHERE module = 'universal'",
                    (target,),
                )

    conn.commit()
    conn.close()
    logger.info("PostgreSQL database initialized")


# ── VRAM estimates helpers ──────────────────────────────────────


def get_vram_estimate(
    module: str,
    model_name: str | None = None,
) -> dict | None:
    """Get VRAM estimate for a module from model_vram_estimates table.

    If model_name is provided — exact (module, model_name) match.
    If model_name is None — most recently updated record for the module
    (legacy behavior; returns None if no rows).
    """
    with get_db() as conn:
        c = conn.cursor()
        if model_name is not None:
            c.execute(
                "SELECT * FROM model_vram_estimates WHERE module = %s AND model_name = %s",
                (module, model_name),
            )
        else:
            c.execute(
                "SELECT * FROM model_vram_estimates WHERE module = %s ORDER BY updated_at DESC LIMIT 1",
                (module,),
            )
        row = c.fetchone()
        return dict(row) if row else None


def upsert_vram_estimate(
    module: str,
    model_name: str,
    context_length: int,
    n_gpu_layers: int,
    estimated_mb: int | None = None,
    measured_mb: int | None = None,
) -> None:
    """Insert or update VRAM estimate for a (module, model_name) row.

    Measurements are scoped to the specific model_name; switching to a new model
    in the same module creates a fresh row with measured_vram_mb=NULL and
    measurement_count=0 — old measurements stay attached to the previous model.
    """
    with get_db() as conn:
        c = conn.cursor()

        existing = None
        c.execute(
            "SELECT * FROM model_vram_estimates WHERE module = %s AND model_name = %s",
            (module, model_name),
        )
        row = c.fetchone()
        if row:
            existing = dict(row)

        if existing:
            if measured_mb is not None:
                new_count = (existing.get("measurement_count") or 0) + 1
                # Weighted average: smooth measurements over time
                old_weight = min(new_count - 1, 10)  # cap at 10 for smoothing
                new_weight = 1
                total_weight = old_weight + new_weight
                avg_mb = (
                    (existing.get("measured_vram_mb") or 0) * old_weight + measured_mb * new_weight
                ) // total_weight
                c.execute(
                    """
                    UPDATE model_vram_estimates
                    SET model_name = %s, context_length = %s, n_gpu_layers = %s,
                        estimated_vram_mb = COALESCE(%s, estimated_vram_mb),
                        measured_vram_mb = %s,
                        measurement_count = %s,
                        last_measured_at = NOW(),
                        updated_at = NOW()
                    WHERE module = %s AND model_name = %s
                """,
                    (model_name, context_length, n_gpu_layers, estimated_mb, avg_mb, new_count, module, model_name),
                )
            else:
                c.execute(
                    """
                    UPDATE model_vram_estimates
                    SET model_name = %s, context_length = %s, n_gpu_layers = %s,
                        estimated_vram_mb = COALESCE(%s, estimated_vram_mb),
                        updated_at = NOW()
                    WHERE module = %s AND model_name = %s
                """,
                    (model_name, context_length, n_gpu_layers, estimated_mb, module, model_name),
                )
        else:
            c.execute(
                """
                INSERT INTO model_vram_estimates
                    (module, model_name, context_length, n_gpu_layers,
                     estimated_vram_mb, measured_vram_mb,
                     measurement_count, last_measured_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
            """,
                (
                    module,
                    model_name,
                    context_length,
                    n_gpu_layers,
                    estimated_mb,
                    measured_mb,
                    1 if measured_mb is not None else 0,
                ),
            )
        conn.commit()
