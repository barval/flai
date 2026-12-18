"""PostgreSQL-backed long-term memory (replaces the SuperLocalMemory sidecar).

The store keeps free-text facts about a user (notes, the always-injected profile
block and its closed history) in ``memory_entries``. Typed facts live in
``memory_facts`` (see app/memory_triples.py); this table is what used to be the
SLM SQLite store.

Retrieval is hybrid: lexical token matching over the user's active entries,
cosine similarity over embeddings produced by the lightweight CPU sidecar
(``app/memory_embed.py``), and recency. When the embedding sidecar is absent the
store still works lexically — memory never depends on a separate container being
up for basic recall.
"""

from __future__ import annotations

import difflib
import json
import logging
import math
import re
import statistics
import time
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_PROFILE = "default"

_STOPWORDS_RU = frozenset(
    {
        "я", "в", "во", "не", "что", "он", "на", "с", "со", "как", "а", "то", "все",
        "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по",
        "только", "её", "мне", "было", "вот", "от", "меня", "ещё", "нет", "о", "из",
        "ему", "теперь", "когда", "даже", "ли", "если", "уже", "или", "ни", "быть",
        "был", "него", "до", "вас", "там", "потом", "себя", "ничего", "ей", "может",
        "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их", "чем",
        "была", "сам", "чтоб", "без", "чего", "раз", "тоже", "себе", "под", "будет",
        "тогда", "кто", "этот", "того", "потому", "этого", "какой", "совсем", "ним",
        "здесь", "этом", "один", "почти", "мой", "моя", "моё", "мои", "тем", "чтобы",
        "нее", "сейчас", "были", "куда", "зачем", "всех", "можно", "при", "наконец",
        "два", "об", "другой", "хоть", "после", "над", "больше", "тот", "через", "эти",
        "нас", "про", "всего", "них", "какая", "много", "три", "эту", "впрочем", "хорошо",
        "свою", "этой", "перед", "это", "как-то", "такой", "такая", "такое", "такие",
    }
)

_STOPWORDS_EN = frozenset(
    {
        "i", "me", "my", "mine", "myself", "we", "our", "ours", "you", "your", "yours",
        "he", "him", "his", "she", "her", "hers", "it", "its", "they", "them", "their",
        "what", "which", "who", "whom", "this", "that", "these", "those", "am", "is",
        "are", "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
        "did", "a", "an", "the", "and", "but", "if", "or", "because", "as", "of", "at",
        "by", "for", "with", "about", "into", "through", "during", "before", "after",
        "to", "from", "up", "down", "in", "out", "on", "off", "over", "under", "again",
        "then", "once", "here", "there", "when", "where", "why", "how", "all", "both",
        "each", "few", "more", "most", "other", "some", "such", "no", "nor", "not",
        "only", "own", "same", "so", "than", "too", "very", "can", "will", "just",
        "should", "now", "it's", "im", "i'm", "don't", "dont",
    }
)

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]{2,}", re.I)

_TEMPORAL_WINDOWS = [
    (re.compile(r"\b(вчера|yesterday)\b", re.I), 2, 1),
    (re.compile(r"\b(позавчера|day before yesterday)\b", re.I), 3, 2),
    (re.compile(r"\b(на днях)\b", re.I), 5, 0),
    (re.compile(r"\b(недавно|в последнее время|recently|lately)\b", re.I), 30, 0),
    (re.compile(r"\b(на прошлой неделе|last week)\b", re.I), 14, 7),
    (re.compile(r"\b(на этой неделе|this week)\b", re.I), 7, 0),
]


def _tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens >= 2 chars, excluding stopwords."""
    stops = _STOPWORDS_RU | _STOPWORDS_EN
    return [m.group().lower() for m in _TOKEN_RE.finditer(text or "") if m.group().lower() not in stops]


def _keyword_score(query_tokens: list[str], content: str) -> float:
    """Fraction of query tokens found in content (0.0–1.0)."""
    if not query_tokens:
        return 0.0
    content_lower = (content or "").lower()
    matched = sum(1 for t in query_tokens if t in content_lower)
    return matched / len(query_tokens)


def _as_epoch(created_at: float | int | str | datetime | None) -> float | None:
    if not created_at:
        return None
    if isinstance(created_at, datetime):
        value = created_at
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.timestamp()
    if isinstance(created_at, str):
        try:
            return datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    if isinstance(created_at, (int, float)):
        return float(created_at) if created_at > 0 else None
    return None


def _recency_boost(created_at: float | int | str | datetime | None) -> float:
    """Newer facts get a slight score bonus (1.0–1.3)."""
    ts = _as_epoch(created_at)
    if ts is None:
        return 1.0
    age_days = max(1.0, (time.time() - ts) / 86400.0) if ts <= time.time() else 1.0
    return 1.0 + 0.3 * (1.0 / (1.0 + age_days / 7.0))


def _time_window_from_query(query: str) -> tuple[int, int] | None:
    """Return (start_epoch, end_epoch) if a temporal cue is detected, else None."""
    now = int(time.time())
    for pat, back_start, back_end in _TEMPORAL_WINDOWS:
        if pat.search(query or ""):
            return (now - back_start * 86400, now - back_end * 86400)
    if re.search(r"\b(сегодня|today)\b", query or "", re.I):
        today_start = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        return (today_start, now)
    return None


def _cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    try:
        dot = sum(float(x) * float(y) for x, y in zip(a, b, strict=False))
        na = math.sqrt(sum(float(x) * float(x) for x in a))
        nb = math.sqrt(sum(float(y) * float(y) for y in b))
    except (TypeError, ValueError):
        return 0.0
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _json_load(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default
    return default


def normalize_profile(profile: str | None) -> str:
    return str(profile or _DEFAULT_PROFILE).strip() or _DEFAULT_PROFILE


def _row_to_fact(row: dict[str, Any], score: float | None = None) -> dict[str, Any]:
    metadata = _json_load(row.get("metadata"), {})
    if not isinstance(metadata, dict):
        metadata = {}
    created = row.get("created_at")
    if isinstance(created, datetime):
        created = created.isoformat()
    fact: dict[str, Any] = {
        "fact_id": str(row.get("id") or row.get("fact_id") or ""),
        "id": str(row.get("id") or row.get("fact_id") or ""),
        "content": row.get("text") or "",
        "text": row.get("text") or "",
        "kind": row.get("kind") or metadata.get("kind") or "note",
        "source": row.get("source") or metadata.get("source") or "manual",
        "confidence": row.get("confidence") if row.get("confidence") is not None else metadata.get("confidence", 0.7),
        "metadata": metadata,
        "session_id": row.get("session_id"),
        "created_at": created,
        "embedding": _json_load(row.get("embedding"), None),
        "embedding_model": row.get("embedding_model") or "",
        "archived_at": row.get("archived_at"),
    }
    if score is not None:
        fact["score"] = round(float(score), 4)
    return fact


class MemoryRepository:
    """SQL access to ``memory_entries`` (one row per free-text memory fact)."""

    def list_entries(self, profile: str, limit: int = 500) -> list[dict[str, Any]]:
        from app.database import get_db

        with get_db() as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, user_id, text, kind, source, confidence, session_id, metadata, "
                "embedding, embedding_model, created_at, archived_at "
                "FROM memory_entries WHERE user_id = %s AND archived_at IS NULL "
                "ORDER BY created_at DESC LIMIT %s",
                (normalize_profile(profile), int(limit)),
            )
            rows = cursor.fetchall()
        return [_row_to_fact(dict(row)) for row in (rows or [])]

    def add_entry(
        self,
        profile: str,
        text: str,
        *,
        kind: str,
        source: str,
        confidence: float,
        session_id: str | None,
        metadata: dict[str, Any],
        embedding: list[float] | None,
        embedding_model: str,
    ) -> dict[str, Any] | None:
        from app.database import get_db

        with get_db() as conn, conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO memory_entries "
                "(user_id, text, kind, source, confidence, session_id, metadata, embedding, embedding_model) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) "
                "RETURNING id, created_at",
                (
                    normalize_profile(profile),
                    text,
                    kind,
                    source,
                    confidence,
                    session_id,
                    json.dumps(metadata, ensure_ascii=False),
                    json.dumps(embedding) if embedding is not None else None,
                    embedding_model,
                ),
            )
            row = cursor.fetchone()
        if not row:
            return None
        return {"id": str(row["id"]), "fact_id": str(row["id"]), "created_at": row["created_at"]}

    def archive_entry(self, fact_id: str, profile: str, reason: str | None, merged_into: str | None) -> bool:
        from app.database import get_db

        try:
            with get_db() as conn, conn.cursor() as cursor:
                cursor.execute(
                    "UPDATE memory_entries SET archived_at = CURRENT_TIMESTAMP, archive_reason = %s, "
                    "merged_into = %s WHERE id = %s AND user_id = %s",
                    (reason, merged_into, fact_id, normalize_profile(profile)),
                )
                return bool(cursor.rowcount)
        except Exception as e:
            logger.warning(f"memory archive failed: {e}")
            return False

    def delete_profile(self, profile: str) -> bool:
        from app.database import get_db

        try:
            with get_db() as conn, conn.cursor() as cursor:
                cursor.execute("DELETE FROM memory_entries WHERE user_id = %s", (normalize_profile(profile),))
            return True
        except Exception as e:
            logger.warning(f"memory profile delete failed: {e}")
            return False

    def count_active_by_user(self) -> dict[str, int]:
        from app.database import get_db

        try:
            with get_db() as conn, conn.cursor() as cursor:
                cursor.execute(
                    "SELECT user_id, COUNT(*) AS count FROM memory_entries "
                    "WHERE archived_at IS NULL GROUP BY user_id"
                )
                return {row["user_id"]: int(row["count"]) for row in cursor.fetchall() or []}
        except Exception as e:
            logger.warning(f"memory count failed: {e}")
            return {}

    def source_ids(self, profile: str, source: str) -> list[str]:
        from app.database import get_db

        try:
            with get_db() as conn, conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM memory_entries WHERE user_id = %s AND source = %s "
                    "AND archived_at IS NULL ORDER BY created_at DESC",
                    (normalize_profile(profile), source),
                )
                return [str(row["id"]) for row in cursor.fetchall() or []]
        except Exception as e:
            logger.warning(f"memory source ids failed: {e}")
            return []


def hybrid_rank(
    query: str,
    entries: list[dict[str, Any]],
    query_embedding: list[float] | None = None,
    limit: int = 7,
    min_candidate_score: float = 0.3,
) -> list[dict[str, Any]]:
    """Rank active entries for a query: profile block first, then scored matches.

    Pure function (no database, no model) so recall scoring is unit-testable.
    Profile facts lead regardless of query wording; other facts need a lexical
    or semantic score above the floor, so an unrelated query costs no tokens.
    """
    if not entries:
        return []
    query_tokens = _tokenize(query)
    window = _time_window_from_query(query)
    profile_block: list[dict[str, Any]] = []
    scored: list[tuple[float, dict[str, Any]]] = []
    for entry in entries:
        fact = entry if "fact_id" in entry and "kind" in entry else _row_to_fact(entry)
        if fact.get("kind") == "profile":
            profile_block.append({**fact, "score": 1.0})
            continue
        if fact.get("kind") == "profile_history":
            continue
        text = str(fact.get("content") or fact.get("text") or "")
        created_epoch = _as_epoch(fact.get("created_at"))
        if window and created_epoch is not None and not (window[0] - 5 <= created_epoch <= window[1] + 5):
            continue
        kw = _keyword_score(query_tokens, text)
        semantic = _cosine(query_embedding, fact.get("embedding"))
        boost = _recency_boost(fact.get("created_at"))
        combined = min(1.0, max(kw * boost, semantic * boost if semantic else 0.0))
        if combined >= min_candidate_score:
            scored.append((combined, {**fact, "score": round(combined, 4)}))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    ranked = [fact for _, fact in scored[:limit]]
    profiles = sorted(profile_block, key=lambda f: str(f.get("created_at") or ""), reverse=True)[:3]
    return profiles + ranked


def lexical_similarity(a: str, b: str) -> float:
    """Fallback similarity when the embedding sidecar is unavailable."""
    left = " ".join(str(a or "").lower().split())
    right = " ".join(str(b or "").lower().split())
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()

def _config_flag(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def adaptive_recall_settings(config: Any) -> dict[str, Any]:
    """Read the adaptive-recall parameters from an app config mapping."""
    get = getattr(config, "get", lambda *_: None)
    return {
        "adaptive": _config_flag(get("SLM_ADAPTIVE_RECALL", False)),
        "adaptive_floor": float(get("SLM_ADAPTIVE_FLOOR", 0.40) or 0.40),
        "adaptive_ratio": float(get("SLM_ADAPTIVE_RATIO", 0.75) or 0.75),
        "adaptive_contrast": float(get("SLM_ADAPTIVE_CONTRAST", 0.05) or 0.0),
        "adaptive_max_facts": int(get("SLM_ADAPTIVE_MAX_FACTS", 3) or 3),
    }


def adaptive_cutoff(scores: list[float], floor: float, ratio: float, contrast: float) -> float | None:
    """Cutoff for non-profile facts, relative to this query's best/background scores.

    ``floor`` protects against unrelated queries, while ``ratio`` and
    ``contrast`` adapt to the score distribution of this particular query.
    Returns None when even the best candidate is not worth injecting.
    """
    if not scores:
        return None
    ordered = sorted((max(0.0, float(score)) for score in scores), reverse=True)
    best = ordered[0]
    if best < floor:
        return None
    background = statistics.median(ordered[1:]) if len(ordered) > 1 else 0.0
    if contrast > 0 and best - background < contrast:
        return None
    return max(floor, best * ratio)
