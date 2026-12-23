# modules/base.py
import contextlib
import logging
import time
from collections.abc import Callable, Generator
from typing import Any

from app.db import (
    get_session_summary,
    get_session_text_history,
)
from app.llamacpp_client import LlamaCppClient
from app.mixins import TranslationMixin
from app.utils import (
    SAFETY_MARGIN,
    TEMPLATE_OVERHEAD,
    build_context_prompt,
    estimate_tokens,
    format_prompt,
    validate_prompt_size,
)

# Sessions currently being summarized — serializes regeneration so that
STYLE_INSTRUCTIONS = {
    "ru": {
        "neutral": (
            "Отвечай нейтральным ясным языком. Не проявляй лишних эмоций и не старайся быть формальным — "
            "просто давай точный и полезный ответ по существу."
        ),
        "academic": (
            "Отвечай в формальном академическом стиле. Используй точную терминологию, "
            "строгие формулировки и логически структурированные аргументы. "
            "Ссылайся на факты и источники, когда уместно. "
            "НЕ используй разговорные выражения, сленг, эмодзи и обращения на 'ты'."
        ),
        "professional": (
            "Отвечай в профессиональном деловом стиле. Будь чётким, конкретным и по делу. "
            "Используй ясные формулировки и структурированные списки при необходимости. "
            "НЕ используй эмодзи, шутки, разговорные выражения и лишние эмоции."
        ),
        "friendly": (
            "Отвечай в тёплом дружеском стиле. Обращайся на 'ты', будь приветлив и располагай к общению. "
            "Используй естественный разговорный тон, показывай эмпатию и заботу. "
            "Эмодзи уместны, если усиливают эмоцию. "
            "НЕ отвечай сухо, формально или как в инструкции — это должно ощущаться как живой разговор."
        ),
        "funny": (
            "Отвечай с юмором и остроумием. Будь игрив, используй шутки, метафоры и неожиданные сравнения. "
            "Эмодзи приветствуются, если усиливают эффект. "
            "Всегда давай полезную информацию по существу вопроса — юмор не заменяет содержание. "
            "НЕ отвечай серьёзно или сухо — шутка или ирония должны быть заметны."
        ),
    },
    "en": {
        "neutral": (
            "Answer in clear, neutral language. No extra emotions, no formality — just a precise, useful answer."
        ),
        "academic": (
            "Answer in a formal academic style. Use precise terminology, "
            "rigorous wording, and logically structured arguments. "
            "Reference facts and sources where appropriate. "
            "Do NOT use colloquial expressions, slang, emojis, or informal tone."
        ),
        "professional": (
            "Answer in a professional business-like style. Be clear, specific, and to the point. "
            "Use straightforward wording and structured lists when helpful. "
            "Do NOT use emojis, jokes, colloquial expressions, or unnecessary emotions."
        ),
        "friendly": (
            "Answer in a warm, friendly style. Be welcoming, approachable, and conversational. "
            "Show empathy and care for the user. Use a natural tone as if talking to a friend. "
            "Emojis are welcome when they convey genuine emotion. "
            "Do NOT sound dry, formal, or robotic — this should feel like a real human conversation."
        ),
        "funny": (
            "Answer with humor, wit, and playfulness. Use jokes, metaphors, and unexpected comparisons. "
            "Emojis are welcome when they enhance the effect. "
            "Always provide useful, on-topic information — humor should not replace substance. "
            "Do NOT answer seriously or dryly — the joke or irony should be noticeable."
        ),
    },
}


def get_style_instruction(lang: str, response_style: str) -> str:
    """Look up the style instruction for a language/style pair (neutral fallback)."""
    styles = STYLE_INSTRUCTIONS.get(lang, STYLE_INSTRUCTIONS["ru"])
    return styles.get(response_style, styles["neutral"])


def response_language_name(lang: str) -> str:
    """Language name used in prompts, written in that language.

    A Russian template that said "Response language: Russian" nudged a weak
    model towards an English answer; the native name removes that ambiguity.
    """
    return "русский" if lang == "ru" else "English"


def wait_for_service(
    check_fn: Callable[[], bool],
    logger: logging.Logger,
    service_name: str,
    retries: int,
    delay: float,
) -> bool:
    """Retry ``check_fn`` until it succeeds or retries are exhausted.

    Used during module init for services that may start slower than the
    web app. Returns True on the first successful check, False otherwise.
    """
    for attempt in range(1, retries + 1):
        if check_fn():
            return True
        if attempt < retries:
            logger.warning(f"{service_name} not ready (attempt {attempt}/{retries}), retrying in {delay}s...")
            time.sleep(delay)
    logger.warning(f"{service_name} not available after {retries} attempts")
    return False


# The routing rule for network questions. It is injected ONLY when the net_* tools
# are in the catalogue: with the sidecar off they must not be named, or a network
# question becomes an answerless chat instead of an ordinary web search.
_NETWORK_RULES = {
    "ru": (
        "ВАЖНО: Состояние сети → НЕ 6. Владелец домена (WHOIS), что резолвится, отвечает ли узел, "
        "маршрут, открытые порты, заголовки и сертификат URL, скорость до iperf3 — это обычный чат: "
        "ответят инструменты net_*. Поисковик по такому запросу отдаёт статьи о том, как проверять, "
        "и ни одного владельца."
    ),
    "en": (
        "IMPORTANT: The state of a network → NOT 6. The owner of a domain (WHOIS), what a name resolves "
        "to, whether a host answers, the route, open ports, a URL's headers and certificate, throughput "
        "to iperf3 — that is ordinary chat: the net_* tools answer it. A search engine returns articles "
        "about how to check and no owner at all."
    ),
}

_KERNEL_NETWORK_RULES = {
    "ru": (
        "- Вопрос о сети — и просьба её ИЗМЕРИТЬ или ПРОВЕРИТЬ — это none: используй подходящий инструмент "
        "net_* (см. # TOOLS).\n"
        "  «Измерь скорость до …», «запусти iperf3 …», «проверь пинг …», «отвечает ли узел …», "
        "«какие порты открыты …», «кто владелец домена …» — это none плюс инструмент "
        "(net_speed, net_ping, net_whois, net_ports, net_dns).\n"
        "  Поисковик ничего не измеряет: он отдаёт статьи о том, как проверять, поэтому search здесь "
        "всегда ошибка."
    ),
    "en": (
        "- A question about a network — and a request to MEASURE or CHECK one — is none: use the net_* tool "
        "that answers it (see # TOOLS).\n"
        "  'Measure the speed to ...', 'run iperf3 ...', 'check the ping ...', 'is the host up ...', "
        "'which ports are open ...', 'who owns <domain>' are none plus the matching tool "
        "(net_speed, net_ping, net_whois, net_ports, net_dns).\n"
        "  A search engine measures nothing: it returns articles about how to check, so search is always "
        "wrong here."
    ),
}


def network_rule(lang: str = "ru", for_kernel: bool = False) -> str:
    """The rule for this language, or an empty string when the tools do not exist."""
    try:
        from app import netdiag

        if not netdiag.available():
            return ""
    except Exception:  # noqa: BLE001 - no sidecar, no rule
        return ""
    rules = _KERNEL_NETWORK_RULES if for_kernel else _NETWORK_RULES
    return rules.get(lang, rules["en"])


def _live_tool_names() -> set[str] | None:
    """The tools this installation offers right now, or None when unreadable."""
    try:
        from app.tools import get_tool_definitions

        return {item["function"]["name"] for item in get_tool_definitions("en")}
    except Exception:  # noqa: BLE001 - no catalogue means no filtering, not no skills
        return None


def _kernel_skills() -> set[str]:
    """The names the kernel may return: enabled, and their tools exist.

    The same availability filter the chat prompt applies. Without it the kernel
    could name ``net-diagnostics`` while its sidecar is off: the route would then
    leave the subsystem that can answer and enter the chat loop carrying
    instructions for tools that are not on offer.
    """
    try:
        from app.skills import active_skills

        skills = active_skills()
    except Exception:  # noqa: BLE001 - a broken skills folder must not fail routing
        return set()
    available = _live_tool_names()
    if available is not None:
        skills = [
            skill
            for skill in skills
            if not skill.allowed_tools or any(name in available for name in skill.allowed_tools)
        ]
    return {skill.name for skill in skills}


def _kernel_skill_catalog(names: set[str]) -> str:
    """The skill lines the kernel chooses from (name and description, no body).

    Built from the names this module already validated, so a skill cannot be
    selectable in one function and absent from the other.
    """
    if not names:
        return ""
    try:
        from app.skills import active_skills, render_catalog

        chosen = [skill for skill in active_skills() if skill.name in names]
    except Exception:  # noqa: BLE001 - an unreadable catalogue leaves the names as they are
        return ""
    return render_catalog(chosen, "en")


def _kernel_rooms(cam: Any) -> str:
    """A compact room list for the kernel prompt: ``code (name form), ...``.

    The marker prompt injects a whole section per room; the kernel only needs the
    vocabulary, and it belongs after the cacheable head so an empty list costs
    one line.
    """
    if cam is None or not getattr(cam, "available", False):
        return ""
    try:
        rooms = cam.get_all_rooms_with_forms() or []
    except Exception:  # noqa: BLE001 - a camera problem must not fail routing
        return ""
    parts = []
    for code, forms in rooms:
        primary = forms[0] if forms else code
        parts.append(f"{code} ({primary})")
    return ", ".join(parts)



def _normalize_notice(text: str) -> str:
    """Comparable form of a user-facing notice: without the warning sign or extra spaces.

    The model copies a notice almost verbatim, usually dropping the leading
    "⚠️ "; the digest compares normalized texts so such a copy is recognised.
    """
    cleaned = " ".join(str(text or "").split())
    for prefix in ("⚠️", "⚠"):
        if cleaned.startswith(prefix):
            return cleaned[len(prefix):].strip()
    return cleaned


# Sources whose facts may be injected into a prompt. ``auto_import`` is the raw
# history import; a fact with no provenance at all predates the meta store and
# cannot be told apart from that import.
TRUSTED_FACT_SOURCES = frozenset({"llm_extract", "user_request", "profile_consolidation"})


def prompt_too_long_msgid(context_tokens: int, max_tokens: int) -> str:
    """Which sentence to show when a prompt does not fit.

    "Please simplify your request" was shown for a 114-character question whose
    session history held a 43 604-character HTML answer (measured 2026-12-07):
    the thing that did not fit was the history, not the request. Blame the
    history when it is the bulk of the prompt; otherwise keep a generic
    sentence that is at least honest.
    """
    if max_tokens and context_tokens >= int(max_tokens * 0.5):
        return "Session history is too long — start a new chat"
    return "Request too long, please shorten the request"


class BaseModule(TranslationMixin):
    """Base module for chat and reasoning model interactions."""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.llamacpp = LlamaCppClient(app)
        self.available = self.llamacpp.available
        self.token_chars = 3
        self.context_history_percent = 75
        self.safety_margin = SAFETY_MARGIN
        self.max_messages_limit = 30  # Maximum messages to load from history
        self.summary_min_messages = 6
        self.summary_max_fetch = 120
        # Router recent-context digest (kept deliberately small for latency)
        self.ROUTER_CONTEXT_MESSAGES = 6
        self.ROUTER_CONTEXT_MSG_CHARS = 240
        self.ROUTER_SLM_FACTS = 2
        # How many document names the router sees; a constant on purpose —
        # the hint is a classification cue, not a tunable budget.
        self.ROUTER_DOC_NAMES = 5
        # Request kernel (see app/kernel.py). Off by default: the marker router
        # stays the reference until the kernel is measured against it.
        self.KERNEL_ENABLED = False
        self.KERNEL_CONSTRAINED = True
        self.KERNEL_STRICT_SCHEMA = False
        if app:
            self.init_app(app)

    def init_app(self, app):
        """Initialize module with Flask app."""
        self.app = app
        self.llamacpp.init_app(app)
        self.available = self.llamacpp.available
        self.token_chars = app.config.get("TOKEN_CHARS", 3)
        # 0 means "automatic": the history gets what the session holds and what the
        # window has left (app/context_budget.py); a positive value caps it.
        self.context_history_percent = app.config.get("CONTEXT_HISTORY_PERCENT", 0)
        self.safety_margin = app.config.get("CONTEXT_SAFETY_MARGIN", SAFETY_MARGIN)
        self.max_messages_limit = app.config.get("MAX_HISTORY_MESSAGES", 30)
        self.summary_min_messages = app.config.get("SESSION_SUMMARY_MIN_MESSAGES", 6)
        self.summary_max_fetch = app.config.get("SESSION_SUMMARY_MAX_FETCH", 120)
        self.ROUTER_CONTEXT_MESSAGES = app.config.get("ROUTER_CONTEXT_MESSAGES", 6)
        self.ROUTER_CONTEXT_MSG_CHARS = app.config.get("ROUTER_CONTEXT_MSG_CHARS", 240)
        self.ROUTER_SLM_FACTS = app.config.get("ROUTER_SLM_FACTS", 2)
        self.KERNEL_ENABLED = bool(app.config.get("KERNEL_ENABLED", False))
        self.KERNEL_CONSTRAINED = bool(app.config.get("KERNEL_CONSTRAINED", True))
        self.KERNEL_STRICT_SCHEMA = bool(app.config.get("KERNEL_STRICT_SCHEMA", False))
        if self.available:
            self.logger.info("BaseModule initialized and available.")
        else:
            self.logger.warning("BaseModule initialized, but llama-server is unavailable")

    def _get_model_config(self, model_type: str = "multimodal") -> dict[str, Any] | None:
        """Retrieve model configuration from database."""
        from app.model_config import get_model_config

        return get_model_config(model_type)  # type: ignore[no-any-return]

    def call_llamacpp(
        self,
        messages: list[dict[str, Any]],
        model_type: str = "multimodal",
        lang: str = "ru",
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str | dict[str, Any]:
        """Call llama-server with configuration."""
        return self.llamacpp.call(  # type: ignore[no-any-return]
            messages,
            model_type,
            False,
            lang,
            tools=tools,
            temperature=temperature,
            response_format=response_format,
        )

    # --- Context handling methods ---
    def get_search_context_limit(self) -> int:
        """Compute max chars for search context based on reasoning model's context window.

        Uses ~30% of the effective context budget (after margins) to leave room
        for template, history, and SLM facts. Assumes ~3.5 chars/token for Russian.
        Falls back to 10 000 if config is unavailable.
        """
        config = self._get_model_config("reasoning")
        if not config:
            return 10000
        from app.rag_budget import retrieval_budget

        # One allocator for every consumer of the window: the search may use the
        # whole evidence share when there is no session yet, and the character
        # count comes from the measured cost of a fragment rather than "3.5".
        budget = retrieval_budget(self.app if getattr(self, "app", None) else None, "ru")
        chars_per_token = max(1.0, (self.app.config.get("RAG_CHUNK_SIZE", 500)) / max(1, budget.tokens_per_fragment))
        return int(budget.tokens * self.safety_margin * chars_per_token)

    def _estimate_tokens(self, text: str, model_type: str = "multimodal", lang: str = "ru") -> int:
        """Token estimation with language and model-specific coefficients."""
        return estimate_tokens(text, model_type, lang, self.token_chars)

    def _build_context_prompt(self, history: list[dict[str, str]], lang: str = "ru") -> str:
        """Format conversation history into a string."""
        return build_context_prompt(history, lang)

    def _fixed_prompt_tokens(self, model_type: str, lang: str, fallback: int) -> int:
        """Measure the instructions that ride with every request.

        The budget used to reserve ``TEMPLATE_OVERHEAD_TOKENS`` (800) while the
        reasoning prompt already carried a ~1 700-token system turn plus the
        skills list. Measured 2026-12-07, that assumption was the difference
        between a valid 23 347-token prompt and the 24 046-token one that was
        refused before the model was called.
        """
        measured = 0
        try:
            instance = {
                "current_time_str": "2026-01-01 00:00 (UTC)",
                "response_language": response_language_name(lang),
                "response_style": get_style_instruction(lang, "neutral"),
            }
            if model_type == "reasoning":
                system = format_prompt("reasoning.template", instance, lang=lang)
                user = format_prompt(
                    "reasoning_user.template",
                    {"conversation_history": "", "reasoning_query": "", "graph_section": ""},
                    lang=lang,
                )
                measured = self._estimate_tokens(f"{system or ''}\n\n{user or ''}", model_type, lang)
            else:
                system = format_prompt(
                    "chat.template",
                    {**instance, "style_instruction": instance["response_style"], "context_str": ""},
                    lang=lang,
                )
                measured = self._estimate_tokens(system or "", model_type, lang)
        except Exception as exc:  # noqa: BLE001 - the configured floor is the fallback
            self.logger.debug(f"Fixed prompt measurement failed ({exc}); using {fallback} tokens")
        return max(int(fallback or 0), int(measured or 0))

    def _format_summary_section(self, summary: str | None, lang: str = "ru") -> str:
        """Build the injectable prompt section for a stored session summary."""
        if not summary:
            return ""
        label = "Кратко о предыдущем разговоре:" if lang == "ru" else "Brief summary of the previous conversation:"
        return f"\n{label}\n{summary}"

    def _summarize_session_history(
        self, messages: list[dict[str, Any]], lang: str = "ru", previous_summary: str | None = None
    ) -> str | None:
        """Summarize a batch of old session messages using the multimodal model.

        Returns the new summary text, or None on failure (caller should then
        fall back to the previous summary, if any).
        """
        summary: str | None = None
        try:
            config = self._get_model_config("multimodal")
            if not config or not config.get("model_name"):
                return None
            lines = []
            for m in messages:
                role = "User" if m.get("role") == "user" else "Assistant"
                text = m.get("content", "")
                if isinstance(text, str):
                    from app.db import _extract_text_content

                    text = _extract_text_content(text)
                lines.append(f"{role}: {text}")
            if not lines:
                return None
            params = {
                "session_messages": "\n".join(lines),
                "previous_summary": previous_summary or "",
            }
            prompt = format_prompt("summarize.template", params, lang=lang)
            if not prompt:
                return None
            response = self.llamacpp.chat(
                [{"role": "user", "content": prompt}],
                model_type="multimodal",
                lang=lang,
                validate=True,
                tools=None,
                temperature=0.3,
            )
            if isinstance(response, dict):
                response = response.get("content", "")
            if isinstance(response, str) and response.strip():
                from app.queue import RedisRequestQueue

                if RedisRequestQueue._is_llm_error_string(response):
                    return None
                summary = response.strip()
                max_len = (
                    self.app.config.get("SESSION_SUMMARY_MAX_CHARS", 1500)
                    if hasattr(self, "app") and self.app
                    else 1500
                )
                if len(summary) > max_len:
                    summary = summary[:max_len]
        except Exception as e:
            self.logger.warning(f"Session summarization failed: {e}")
        return summary

    def _get_session_summary_section(self, session_id: str, oldest_kept_id: int | None, lang: str = "ru") -> str:
        """Return the stored rolling summary and schedule a refresh if it is behind.

        The summary used to be regenerated *inside* the request: a reasoning
        answer that overflowed its history had to load the multimodal model,
        summarise, and only then load the reasoning model — a second model swap
        on the critical path. The request now only reads what is stored and
        queues the refresh as idle work; the cost is one turn with a slightly
        stale summary, the gain is a swap per long conversation.
        """
        existing = get_session_summary(session_id)
        prev_summary = existing.get("summary") if existing else None
        prev_upto = existing.get("summary_upto_id") if existing and existing.get("summary_upto_id") else 0

        if oldest_kept_id is None or prev_upto >= oldest_kept_id:
            return self._format_summary_section(prev_summary, lang)

        queue = getattr(self.app, "request_queue", None)
        schedule = getattr(queue, "add_session_summary_task", None)
        if callable(schedule):
            schedule(session_id, int(oldest_kept_id), lang)
        return self._format_summary_section(prev_summary, lang)

    @staticmethod
    def _user_section(lang: str, user_name: str) -> str:
        """The one line that tells the assistant who it is talking to.

        Empty for API callers: a service account (a voice column, an
        integration) speaks for itself and must not introduce itself by the
        account's name.
        """
        if not user_name:
            return ""
        return f"\nИмя пользователя: {user_name}." if lang == "ru" else f"\nThe user's name is {user_name}."

    @staticmethod
    def select_recalled_facts(
        raw_facts: list[dict[str, Any]],
        limit: int = 7,
        min_score: float = 0.5,
        adaptive: bool = False,
        adaptive_floor: float = 0.40,
        adaptive_ratio: float = 0.75,
        adaptive_contrast: float = 0.05,
        adaptive_max_facts: int = 3,
    ) -> list[dict[str, Any]]:
        """Facts worth injecting: the always-useful profile plus scored recalls.

        With ``adaptive=True`` the cutoff is relative to this query: the best
        candidate must clear an absolute floor and stand out from the query's
        background score, then facts within ``ratio`` of the best are kept.
        Static mode keeps the historical fixed ``min_score`` threshold.
        A ``kind=profile`` fact is always worth its place.
        """
        profile: list[dict[str, Any]] = []
        candidates: list[tuple[float, dict[str, Any]]] = []
        for fact in raw_facts or []:
            meta = fact.get("metadata") or {}
            kind = fact.get("kind") or meta.get("kind")
            if kind == "profile":
                profile.append(fact)
                continue
            # Only facts the system knows how to place are injected. Imported
            # history is the user's raw messages — questions and task text, not
            # facts about them — and keyword recall scores it high (measured 0.68
            # for "draw a cat" against a line about water blocks), so a fact with
            # no provenance or an untrusted one is dropped by source instead of
            # by score.
            source = fact.get("source") or meta.get("source")
            if source not in TRUSTED_FACT_SOURCES:
                continue
            # History is kept so a fact that stopped holding is not lost, but it
            # is not evidence about the present: injecting it beside the current
            # block asserts both "lives in Moscow" and "lives in Tbilisi".
            if kind == "profile_history":
                continue
            try:
                score = float(fact.get("score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            candidates.append((score, fact))
        if adaptive and candidates:
            from app.memory_store import adaptive_cutoff

            cutoff = adaptive_cutoff(
                [score for score, _ in candidates],
                floor=adaptive_floor,
                ratio=adaptive_ratio,
                contrast=adaptive_contrast,
            )
            if cutoff is None:
                scored = []
            else:
                ordered = sorted(candidates, key=lambda item: item[0], reverse=True)
                room = max(0, min(limit - len(profile[:3]), adaptive_max_facts))
                scored = [fact for score, fact in ordered if score >= cutoff][:room]
        else:
            scored = [fact for score, fact in candidates if score >= min_score]
        return (profile[:3] + scored)[:limit]

    def _active_facts_block(self, user_id: str | None, lang: str = "ru", query: str = "") -> str:
        """The typed facts that hold right now, as a short block.

        These supersede each other by rule, so this is the one place in the
        context where "lives in Moscow" and "lives in Tbilisi" cannot appear
        together. A failure here must never break the answer: the block is
        context, not a requirement.
        """
        if not user_id:
            return ""
        try:
            from app.database import get_db
            from app.memory_triples import active_triples, history_triples, period_years

            with get_db() as conn:
                rows = active_triples(conn, user_id, limit=10)
                years = period_years(query)
                past = history_triples(conn, user_id, years[0], limit=5) if years else []
        except Exception:
            return ""
        if not rows and not past:
            return ""
        lines = [f"- {row['sentence']}" for row in rows]
        # A question that names a year is answered from the interval the fact
        # held, not from what happens to be true today.
        known = {(row["predicate"], row["value"]) for row in rows}
        for row in past:
            if (row["predicate"], row["value"]) in known:
                continue
            label = f"в {years[0]}" if lang == "ru" else f"in {years[0]}"
            lines.append(f"- {label}: {row['sentence']}")
        header = (
            "Что известно о пользователе (действующие факты):"
            if lang == "ru"
            else "What is known about the user (facts that hold now):"
        )
        return "\n" + "\n".join([header] + lines)

    def _get_context_for_model(
        self,
        session_id: str,
        model_type: str,
        current_query: str,
        lang: str = "ru",
        user_id: str | None = None,
        skip_slm: bool = False,
        rag_context: str = "",
        rag_source: str = "",
        user_name: str = "",
        reserve_tokens: int = 0,
    ) -> str:
        """Retrieve conversation history + SLM long-term memory with safety margin.

        Budget allocation order: query → template overhead → RAG context → SLM facts → history (last).
        History is trimmed to fit whatever remains after all other components are measured.
        """
        if not session_id:
            return ""

        model_config = self._get_model_config(model_type)
        if not model_config:
            return ""

        max_context_tokens = model_config.get("context_length", 32768)
        slm_recall_limit = self.app.config.get("SLM_RECALL_LIMIT", 3) if hasattr(self, "app") and self.app else 3

        # The reply reserve and the fixed prompt are subtracted from the window;
        # what remains is what history and evidence may share. A percentage of the
        # window (the old 75 % x 85 %) gave the same room to a three-message
        # session as to a fifty-message one and shrank on small hosts for no
        # reason. ``CONTEXT_HISTORY_PERCENT`` > 0 still caps it for operators.
        from app.context_budget import cap_share, context_budget

        template_overhead = (
            self.app.config.get("TEMPLATE_OVERHEAD_TOKENS", TEMPLATE_OVERHEAD)
            if hasattr(self, "app") and self.app
            else TEMPLATE_OVERHEAD
        )
        # Measure the template instead of trusting the 800-token estimate: the
        # reasoning system turn and the skills list are part of every request.
        template_overhead = self._fixed_prompt_tokens(model_type, lang, int(template_overhead))
        query_tokens = self._estimate_tokens(current_query, model_type, lang)
        from app.utils import reasoning_budget_tokens

        thinking_tokens = reasoning_budget_tokens(max_context_tokens) if model_type == "reasoning" else 0
        budget = context_budget(
            max_context_tokens, template_overhead + query_tokens, thinking_tokens=thinking_tokens
        )
        available_tokens = cap_share(budget.available, budget.available, self.context_history_percent)
        # The estimator can be a few percent off; the margin stays as a guard
        # against that, not as an allocation policy.
        available_tokens = int(available_tokens * self.safety_margin)
        # Evidence outside the retrieved context — today the graph relations
        # block — is paid for out of the same window.
        available_tokens = max(0, available_tokens - max(0, int(reserve_tokens)))

        # Step 1: Measure search context tokens (RAG docs / web search / history)
        search_tokens = 0
        if rag_context:
            search_tokens = self._estimate_tokens(rag_context, model_type, lang)

        # Step 2: Fetch SLM facts first to measure their real size
        all_facts: list[dict[str, Any]] = []
        if not skip_slm:
            slm = self.app.modules.get("slm") if hasattr(self, "app") and self.app else None
            if slm:
                # Single recall with doubled limit, then local filter by type
                raw_facts = slm.recall(
                    current_query,
                    limit=max(slm_recall_limit * 2, 6),
                    profile=user_id,
                )

                from app.memory_store import adaptive_recall_settings

                all_facts = self.select_recalled_facts(
                    raw_facts,
                    limit=slm_recall_limit,
                    min_score=float(self.app.config.get("SLM_MIN_RECALL_SCORE", 0.5)),
                    **adaptive_recall_settings(self.app.config),
                )

        # Step 3: Build the memory string and measure its real token cost.
        # Typed facts go first: they are the ones that cannot contradict each
        # other, and a recalled free-text note may still be stale.
        slm_facts_str = self._active_facts_block(user_id, lang, current_query) if not skip_slm else ""
        if all_facts:
            header = (
                "Дополнительная информация из долговременной памяти:"
                if lang == "ru"
                else "Additional context from long-term memory:"
            )
            lines = [header]
            for f in all_facts[:slm_recall_limit]:
                lines.append(f"- {f.get('content', f.get('text', ''))}")
            slm_facts_str += "\n" + "\n".join(lines)
        slm_tokens = self._estimate_tokens(slm_facts_str, model_type, lang) if slm_facts_str else 0

        # Who the assistant is talking to. The web UI knows the account's own
        # name; API callers pass nothing, because a service account speaks for
        # itself and must not introduce itself by the account's name.
        user_section = self._user_section(lang, user_name)

        # Step 4: Build search section (needed before budget check for fallback)
        search_section = ""
        if rag_context:
            if rag_source == "web_search":
                heading = (
                    "Результаты поиска в интернете — используй эти данные как основной источник. "
                    "Если данных недостаточно, можешь дополнить ответ своими знаниями, но не выдумывай факты."
                    if lang == "ru"
                    else "Web search results — use this data as your primary source. "
                    "If the data is insufficient, you may supplement with your own knowledge, but do not fabricate facts."
                )
            elif rag_source == "history":
                heading = (
                    "Найденная информация из вашей переписки:"
                    if lang == "ru"
                    else "Found information from your conversation history:"
                )
            else:
                heading = "Найденная информация из документов:" if lang == "ru" else "Found information from documents:"
            search_section = "\n" + heading + "\n" + rag_context

        # Step 5: Calculate history budget — subtract what is already granted
        remaining_for_history = available_tokens - search_tokens - slm_tokens

        if remaining_for_history <= 0:
            self.logger.warning(
                f"No tokens available for history. Query: {query_tokens}, Search: {search_tokens}, "
                f"SLM: {slm_tokens}, Available: {available_tokens} — returning search+SLM without history"
            )
            summary_section = self._get_session_summary_section(session_id, None, lang)
            context = user_section + search_section + summary_section + slm_facts_str
            return context.lstrip()

        # Step 6: Load history with SQL-level limit based on remaining budget.
        # When the budget trims old messages, a rolling summary of the trimmed
        # prefix is injected so the conversation thread is not lost.
        history_result = get_session_text_history(
            session_id,
            remaining_for_history,
            max_messages=self.summary_max_fetch,
            return_meta=True,
            model_type=model_type,
            lang=lang,
        )
        history_msgs, hist_meta = history_result
        history_str = self._build_context_prompt(history_msgs, lang) if history_msgs else ""

        summary_section = ""
        if (hist_meta.get("dropped_count") or 0) >= self.summary_min_messages:
            summary_section = self._get_session_summary_section(session_id, hist_meta.get("oldest_kept_id"), lang)

        # Facts come last on purpose: the recalled set changes with every query,
        # and anything after it in the system prompt would lose its llama.cpp
        # prefix cache each turn (the transcript alone is ~5k tokens).
        context = user_section + search_section + summary_section + history_str + slm_facts_str
        history_tokens = self._estimate_tokens(history_str, model_type, lang)
        context_tokens = self._estimate_tokens(context, model_type, lang)

        self.logger.info(
            f"Context loaded: {len(history_msgs)} history msgs ({history_tokens} tokens), "
            f"{len(all_facts)} SLM facts ({slm_tokens} tokens), "
            + (
                f"{'Web search' if rag_source == 'web_search' else 'History search' if rag_source == 'history' else 'RAG'} ({search_tokens} tokens), "
                if search_tokens
                else ""
            )
            + (
                f"Summary ({self._estimate_tokens(summary_section, model_type, lang)} tokens), "
                if summary_section
                else ""
            )
            + f"TOTAL: {context_tokens} tokens ({context_tokens / max_context_tokens * 100:.1f}% of {max_context_tokens})"
        )

        return context

    def _validate_final_prompt(
        self,
        prompt: str,
        model_type: str = "multimodal",
        lang: str = "ru",
        context_tokens: int = 0,
    ) -> str | None:
        """
        Validate final prompt before sending to llama-server.
        Returns None if valid, error message string if invalid.
        """
        model_config = self._get_model_config(model_type)
        is_valid, estimated, max_tokens = validate_prompt_size(prompt, model_config, model_type, lang)  # type: ignore[arg-type]

        if not is_valid:
            error_msg = f"Prompt too large: {estimated} tokens (max: {int(max_tokens * 0.95)})"
            self.logger.error(error_msg)
            return self._(prompt_too_long_msgid(context_tokens, max_tokens), lang)

        self.logger.info(
            f"Prompt validation passed: {estimated}/{max_tokens} tokens ({estimated / max_tokens * 100:.1f}%)"
        )
        return None

    def _save_to_slm(self, text: str, metadata: dict[str, Any] | None = None, user_id: str | None = None) -> None:
        """Save a fact to SuperLocalMemory if available."""
        slm = self.app.modules.get("slm") if hasattr(self, "app") and self.app else None
        if slm and slm.available:
            slm.remember(text, metadata=metadata, profile=user_id)

    def _build_camera_prompt_section(self, lang: str = "ru") -> str:
        """Build the camera classification section for the router prompt.

        Reads room definitions from the CamModule (loaded from DB)
        and generates category 5 with all configured rooms and their
        name forms — no hardcoded room names.
        """
        cam = self.app.modules.get("cam") if hasattr(self, "app") and self.app else None  # type: ignore[attr-defined]
        if not cam or not cam.available:
            return ""

        rooms_with_forms = cam.get_all_rooms_with_forms()
        if not rooms_with_forms:
            return ""

        if lang == "ru":
            lines = [
                "## 4. ЗАПРОС НА ПРОСМОТР КАМЕРЫ (ПРИОРИТЕТ — Даже если есть «?»)",
                "Если запрос содержит:",
                "  (а) упоминание любой комнаты из списка ниже, И",
                "  (б) любой вариант просьбы показать/посмотреть/узнать о комнате",
                "      (что, как, как дела, покажи, выведи, посмотри, проверь, есть ли кто, что происходит, и т.д.)",
                "Тогда это запрос к камере, а НЕ обычный вопрос.",
                "Действие: выведи ТОЛЬКО [-CAMERA-] и код комнаты.",
                "",
                "ВАЖНО: камера — ТОЛЬКО просьба увидеть состояние комнаты СЕЙЧАС.",
                "Вопросы о ПРОШЛОМ («мы смотрели снимки», «показывал раньше», «вчерашние кадры») —",
                "это ПОИСК В ИСТОРИИ [-HISTORY-], а НЕ камера.",
                "",
                "Комнаты (из БД):",
            ]
            for code, forms in rooms_with_forms:
                forms_str = " / ".join(forms)
                lines.append(f'  - "{forms_str}" → [-CAMERA-] {code}')
            lines.append("")
            lines.append('  Если названы ВСЕ комнаты или конкретная не названа ("проверь все комнаты",')
            lines.append('  "где кошки", "посмотри везде") → [-CAMERA-] * (звёздочка вместо кода).')
            lines.append("")
            lines.append("Примеры:")
            lines.append('  - "Проверь все комнаты - где кошки?" → [-CAMERA-] *')
            lines.append('  - "Покажи кабинет" → [-CAMERA-] kab')
            lines.append('  - "Что в гостиной" → [-CAMERA-] gos')
            lines.append('  - "как дела в гостиной?" → [-CAMERA-] gos')
            lines.append('  - "как в тамбуре?" → [-CAMERA-] tam')
            lines.append('  - "Есть ли кто в тамбуре" → [-CAMERA-] tam')
            lines.append('  - "Что происходит в кабинете?" → [-CAMERA-] kab')
            lines.append('  - "Покажи гараж" → Покажи гараж')
        else:
            lines = [
                "## 4. CAMERA VIEW REQUEST (PRIORITY — even with '?')",
                "If the query contains:",
                "  (a) mention of any room from the list below, AND",
                "  (b) any variant of asking to show/view/check the room",
                "      (what, how, how's it, show, display, look, check, is anyone there, what's happening, etc.)",
                "Then this is a camera request, NOT a regular question.",
                "Action: output ONLY [-CAMERA-] and the room code.",
                "",
                "IMPORTANT: a camera request is ONLY about seeing the room NOW.",
                "Questions about the PAST (\u201cdid we view snapshots?\u201d, \u201cwhat you sent earlier\u201d,",
                "\u201cyesterday's footage\u201d) are HISTORY SEARCH [-HISTORY-], NOT camera.",
                "",
                "Rooms (from DB):",
            ]
            for code, forms in rooms_with_forms:
                forms_str = " / ".join(forms)
                lines.append(f'  - "{forms_str}" → [-CAMERA-] {code}')
            lines.append("")
            lines.append('  When EVERY room is meant or no room is named ("check every room",')
            lines.append('  "where are the cats", "look everywhere") → [-CAMERA-] * (an asterisk instead of a code).')
            lines.append("")
            lines.append("Examples:")
            lines.append('  - "Check every room - where are the cats?" → [-CAMERA-] *')
            lines.append('  - "Show the study" → [-CAMERA-] kab')
            lines.append('  - "What\'s in the living room" → [-CAMERA-] gos')
            lines.append('  - "how\'s the living room?" → [-CAMERA-] gos')
            lines.append('  - "how\'s the vestibule?" → [-CAMERA-] tam')
            lines.append('  - "Is anyone in the vestibule" → [-CAMERA-] tam')
            lines.append('  - "What\'s happening in the study?" → [-CAMERA-] kab')
            lines.append('  - "Show the garage" → Show the garage')

        return "\n".join(lines)

    def build_router_context(
        self,
        session_id: str,
        user_id: str | None,
        current_query: str,
        lang: str = "ru",
        exclude_message_id: int | None = None,
        marker_hints: bool = True,
        attached_docs: list[str] | None = None,
    ) -> str:
        """Build a compact recent-conversation digest for the router.

        Lets the classifier tell retrospective questions ("did we view camera
        snapshots?") from live ones ("show the room now") by seeing the recent
        exchanges instead of relying on hardcoded query rules. The digest is
        deliberately tiny (last N short messages, a documents line and a few
        SLM facts) so the router call stays fast.

        ``marker_hints`` names the marker (``[-RAG-]``) in the documents line,
        which the marker router matches on. The request kernel never sees a
        marker and its prompt does not define one, so it gets the same rule
        without the dialect.

        ``attached_docs`` are the documents the user attached or ticked for THIS
        message. The library line lists the newest files, which is why a question
        about an older CV ("how old is ...?") was routed to a web search while
        the answer sat in the selected document — measured 2026-11-09.
        """
        if session_id:
            try:
                from app.db import _extract_text_content, get_session_recent_history

                messages = get_session_recent_history(
                    session_id, limit=self.ROUTER_CONTEXT_MESSAGES, exclude_message_id=exclude_message_id
                )
            except Exception as e:
                self.logger.warning(f"Router context history load failed: {e}")
                messages = []
        else:
            messages = []
        notices = {
            _normalize_notice(msg.get("content", ""))
            for msg in messages
            if str(msg.get("model_type") or "") == "system"
        }
        lines = []
        for msg in messages:
            # A system notice (a failed search, an expired task) is not an answer.
            # Measured live: with such a line as the last assistant turn the
            # request kernel answered intent=none for the repeated question
            # ("already answered"), and the chat model copied the notice into
            # its answer; without it the same question routes to search at 0.90.
            if str(msg.get("model_type") or "") == "system":
                continue
            try:
                text = _extract_text_content(msg.get("content", ""))
            except Exception:
                text = str(msg.get("content", ""))
            text = text.strip()[: self.ROUTER_CONTEXT_MSG_CHARS]
            if not text:
                continue
            # An assistant turn that merely repeats a notice carries no answer:
            # the model produced exactly that after reading the notice.
            if _normalize_notice(text) in notices:
                continue
            role = "User" if msg.get("role") == "user" else "Assistant"
            lines.append(f"{role}: {text}")
        if user_id:
            try:
                from app.db import get_user_document_names

                total, names = get_user_document_names(user_id, limit=self.ROUTER_DOC_NAMES)
            except Exception as e:
                self.logger.warning(f"Router context documents load failed: {e}")
                total, names = 0, []
            if total:
                listed = ", ".join(names)
                if lang == "en":
                    lines.append(
                        f"User's document library: {total} files (newest: {listed}). "
                        "A request to find, list or extract facts from these files "
                        f"is document search{' [-RAG-]' if marker_hints else ''}, not chat history."
                    )
                else:
                    lines.append(
                        f"Документы пользователя: {total} файлов (последние: {listed}). "
                        "Просьба найти, перечислить или вывести сведения из этих файлов — "
                        f"поиск в документах{' [-RAG-]' if marker_hints else ''}, а не история переписки."
                    )
        if attached_docs:
            listed = ", ".join(str(name) for name in attached_docs[:5])
            if lang == "en":
                lines.append(
                    f"Documents attached to this message: {listed}. A question whose answer "
                    "may be in them is document search"
                    f"{' [-RAG-]' if marker_hints else ''}, even when the message does not "
                    "mention documents."
                )
            else:
                lines.append(
                    f"К сообщению приложены документы: {listed}. Вопрос, ответ на который "
                    "может быть в них, — поиск в документах"
                    f"{' [-RAG-]' if marker_hints else ''}, даже если документы не упомянуты."
                )
        if self.ROUTER_SLM_FACTS > 0:
            slm = self.app.modules.get("slm") if hasattr(self, "app") and self.app else None  # type: ignore[attr-defined]
            if slm:
                try:
                    facts = slm.recall(current_query, limit=self.ROUTER_SLM_FACTS, profile=user_id)
                    if facts:
                        header = "From long-term memory:" if lang == "en" else "Из долговременной памяти:"
                        lines.append(header)
                        for fact in facts[: self.ROUTER_SLM_FACTS]:
                            text = str(fact.get("content", fact.get("text", ""))).strip()[
                                : self.ROUTER_CONTEXT_MSG_CHARS
                            ]
                            if text:
                                lines.append(f"- {text}")
                except Exception as e:
                    self.logger.warning(f"Router context SLM recall failed: {e}")
        if session_id:
            try:
                from app.session_images import format_router_images_hint, list_session_images

                images_hint = format_router_images_hint(list_session_images(session_id, user_id), lang)
                if images_hint:
                    lines.append(images_hint)
            except Exception as e:
                self.logger.warning(f"Router context image list failed: {e}")
        return "\n".join(lines)

    # --- Existing methods with context added ---
    def _build_router_prompt(
        self,
        message_text: str,
        current_time_str: str,
        lang: str = "ru",
        response_style: str = "neutral",
        recent_context: str = "",
    ) -> str:
        """Build the router text-classification prompt (pure string, no IO).

        ``recent_context`` is a tiny digest of the current session built by
        :meth:`build_router_context`; it lets the classifier tell
        retrospective questions ("did we view camera snapshots?") from live
        ones without hardcoded query rules.
        """
        response_language = response_language_name(lang)
        style_instruction = get_style_instruction(lang, response_style)
        camera_section = self._build_camera_prompt_section(lang)

        prompt = format_prompt(
            "base_text.template",
            {
                "current_time_str": current_time_str,
                "user_query": message_text,
                "response_language": response_language,
                "response_style": style_instruction,
                "camera_section": camera_section,
                "router_context": recent_context or "",
                "network_rule": network_rule(lang),
            },
            lang=lang,
        )
        return prompt or ""

    def process_message(
        self,
        message_text: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
        user_id: str | None = None,
        recent_context: str = "",
    ) -> dict[str, Any]:
        """Process text message through router model — no history, no SLM.
        Router only classifies the query; conversation context is handled
        by the downstream chat/reasoning model.
        """
        if self.KERNEL_ENABLED:
            try:
                route = self._route_with_kernel(message_text, current_time_str, lang, recent_context)
            except Exception as exc:  # noqa: BLE001 - the fallback below is the contract
                self.logger.warning(f"Request kernel failed ({exc}), using the marker router", exc_info=True)
                route = None
            if route is not None:
                return route

        prompt = self._build_router_prompt(message_text, current_time_str, lang, response_style, recent_context)

        if not prompt:
            self.logger.error("Error loading prompt template")
            return {"error": self._("Error loading prompt template", lang)}

        # Validate final prompt before sending
        error = self._validate_final_prompt(prompt, "multimodal", lang)
        if error:
            return {"error": error}

        router_messages = [
            {
                "role": "system",
                "content": "STRICT CLASSIFICATION RULES — You are a query classifier. Output ONLY the result. No explanations, no extra text. SIMPLE queries (greetings, who-are-you, time/date, skills) → answer WITHOUT any marker. NEVER use [-REASONING-] for time or date questions. IMAGE generation → use [-IMAGE-] ONLY when the user asks to receive an image FILE; requests to write code that draws/displays things → [-REASONING-], not [-IMAGE-]. VIDEO generation → use [-VIDEO-] ONLY when the user asks to receive a VIDEO FILE; requests to write code that shows/animates things → [-REASONING-], not [-VIDEO-]. CAMERA/snapshot of a room NOW → use [-CAMERA-]. QUESTIONS ABOUT THE PAST (what was viewed/discussed/sent earlier, including camera snapshots and other media) → use [-HISTORY-], not the action category. DOCUMENT search → use [-RAG-]. A follow-up question about an image already in this conversation (sent earlier by the user, a camera snapshot or a generated image) → ordinary chat with NO marker (the view_image tool reads it), NOT [-HISTORY-], NOT [-CAMERA-], NOT [-RAG-], NOT [-IMAGE-], even in past tense and even when the question asks for a count or fact visible in the image or when documents contain similar words. WEB search (news, prices, latest info) → use [-SEARCH-]. Conversions at a current rate/price (currency, crypto, units) → use [-SEARCH-], even when they involve arithmetic — never [-REASONING-]. HISTORY search (what was discussed/written earlier in our chats: 'when did we talk about...', 'what did I say about...') → use [-HISTORY-]. COMPLEX tasks (code, writing, reasoning) → use [-REASONING-]. COMPLEX tasks that also need fresh internet data → use [-REASONING-WEB-]. REMEMBER requests → use [-REMEMBER-]. DEEP SITE STUDY (user asks to thoroughly study a site/its docs: 'study this site', 'go through docs.example.com and collect everything about X') → use [-CRAWL-]. A single URL to open ('what is on this page?') is NOT [-CRAWL-] and NOT [-SEARCH-] — answer without a marker (the read_page tool opens it). EXAMPLE: 'What is this project https://github.com/user/repo ?' → NO marker (open the page with read_page, do not web-search it). Never output reasoning markers for simple queries.",
            },
            {"role": "user", "content": prompt},
        ]

        self.logger.info(f"Sending request to router: {message_text[:100]}...")
        router_response = self.call_llamacpp(router_messages, model_type="multimodal", lang=lang, temperature=0.1)
        self.logger.info(f"Router response: {router_response}")

        # Retry once if router produced a garbled response (rare model inference glitch)
        if isinstance(router_response, str) and router_response.strip().startswith('{"error"'):
            self.logger.warning(f"Router returned error, retrying once: {router_response[:100]}")
            router_response = self.call_llamacpp(router_messages, model_type="multimodal", lang=lang, temperature=0.1)
            self.logger.info(f"Router retry response: {router_response}")

        if router_response is None:
            self.logger.error("Router response is None")
            return {"error": self._("Model returned empty response", lang)}

        result = self._parse_router_response(router_response, message_text, current_time_str, lang)  # type: ignore[arg-type]
        return result

    def _route_with_kernel(
        self,
        message_text: str,
        current_time_str: str,
        lang: str = "ru",
        recent_context: str = "",
    ) -> dict[str, Any] | None:
        """Ask the request kernel and return the router's dict shape.

        ``None`` means "no usable decision" and sends the caller back to the
        marker router: the flag can be switched on for one instance without
        making a malformed reply change behaviour.

        One model call, no retry on bad JSON. A retry would double the latency of
        the hottest call in the system to rescue a case the fallback already
        handles.
        """
        from app.kernel import (
            build_kernel_catalog,
            build_kernel_prompt,
            decision_to_route,
            kernel_response_format,
            parse_kernel_decision,
        )
        from app.tools import get_tool_definitions

        cam = self.app.modules.get("cam") if hasattr(self, "app") and self.app else None  # type: ignore[attr-defined]
        skill_names = _kernel_skills()
        prompt = build_kernel_prompt(
            message_text,
            build_kernel_catalog(get_tool_definitions()),
            current_time_str,
            recent_context,
            _kernel_rooms(cam),
            skills=_kernel_skill_catalog(skill_names),
            network_rule=network_rule(lang, for_kernel=True),
        )
        if not prompt:
            self.logger.error("Request kernel: prompt template is missing")
            return None

        error = self._validate_final_prompt(prompt, "multimodal", lang)
        if error:
            self.logger.warning(f"Request kernel: prompt rejected ({error}), using the marker router")
            return None

        reply = self.call_llamacpp(
            [{"role": "user", "content": prompt}],
            model_type="multimodal",
            lang=lang,
            temperature=0,
            response_format=kernel_response_format(self.KERNEL_CONSTRAINED, self.KERNEL_STRICT_SCHEMA),
        )
        decision = parse_kernel_decision(reply if isinstance(reply, str) else None, skill_names)
        if decision is None:
            self.logger.info("Request kernel: no usable decision, using the marker router")
            return None

        route = decision_to_route(decision, message_text, cam)
        tool_count = "no-opinion" if decision.tools is None else len(decision.tools)
        if decision.skills:
            if route.get("skills"):
                self.logger.info(f"Request kernel: skills={list(decision.skills)} -> chat loop")
            else:
                self.logger.info(
                    f"Request kernel: skills={list(decision.skills)} dropped for intent={decision.intent}"
                )
        prompt_tokens = estimate_tokens(prompt, "multimodal", lang)
        self.logger.info(
            f"Request kernel: intent={decision.intent} confidence={decision.confidence:.2f} "
            f"tools={tool_count} prompt_tokens={prompt_tokens} query={decision.query[:80]!r}"
        )
        return route

    def _parse_router_response(
        self, response: str, original_query: str, current_time_str: str, lang: str = "ru"
    ) -> dict[str, Any]:
        """Parse router response."""
        if response is None:
            self.logger.error("Router response is None in _parse_router_response")
            return {
                "action": "none",
                "query": "",
                "needs_reasoning": False,
                "tools": None,
                "memory": None,
                "error": self._("Model returned empty response", lang),
            }

        response = response.strip()
        markers = {
            "[-IMAGE-]": "image",
            "[-CAMERA-]": "camera",
            "[-REASONING-WEB-]": "reasoning_web",
            "[-CRAWL-]": "crawl",
            "[-NET-]": "net",
            "[-SCHEDULE-]": "schedule",
            "[-WRITE-]": "write",
            "[-REASONING-]": "reasoning",
            "[-RAG-]": "rag",
            "[-SEARCH-]": "search",
            "[-VIDEO-]": "video",
            "[-REMEMBER-]": "remember",
            "[-HISTORY-]": "history",
            "[-MUSIC-]": "music",
            "[-VOICE-]": "voice",
            "[-HELP-]": "help",
        }

        for marker, action in markers.items():
            if marker in response:
                parts = response.split(marker, 1)
                if action in ("net", "schedule", "write", "music", "voice", "help"):
                    # Both are ordinary chat with tools. The whole request has to survive:
                    # the chat model chooses the tool from the user's words, and "prits.ru"
                    # alone says nothing about measuring anything, nor "at nine" about what
                    # to remind. Help questions load the flai-help skill and narrow the
                    # tool selection to the read-only flai_check tool.
                    result: dict[str, Any] = {
                        "action": "none",
                        "query": original_query,
                        "needs_reasoning": False,
                        "tools": None,
                        "memory": None,
                    }
                    if action == "help":
                        result["skills"] = ("flai-help",)
                        result["tools"] = ("flai_check",)
                    return result
                if action in ("image", "video"):
                    # Image/video: text after marker is unreliable (copied from history).
                    # Use the original user query instead.
                    processed = original_query
                elif action == "camera":
                    # Camera: text after marker is the room code ("gos", "kab", etc.)
                    # or the query itself for room name extraction. Use it directly.
                    processed = parts[1].strip() if len(parts) > 1 else ""
                    processed = processed.split("\n")[0].strip()
                    if not processed and original_query:
                        processed = original_query
                    # Fallback: if LLM returned full query instead of room code,
                    # try to extract room code via cam module
                    cam = self.app.modules.get("cam") if hasattr(self, "app") and self.app else None  # type: ignore[attr-defined]
                    if cam and hasattr(cam, "room_names") and processed not in cam.room_names:
                        extracted = cam.get_room_code(processed)
                        if extracted:
                            processed = extracted
                else:
                    processed = parts[1].strip() if len(parts) > 1 else ""
                    processed = processed.split("\n")[0].strip()
                    if original_query and (not processed or len(processed) > len(original_query) * 1.5):
                        processed = original_query
                return {
                    "action": action,
                    "query": processed,
                    "needs_reasoning": action in ("reasoning", "reasoning_web"),
                    "tools": None,
                    "memory": None,
                }

        return {"action": "none", "query": original_query, "needs_reasoning": False, "tools": None, "memory": None}

    def build_reasoning_messages(
        self,
        query: str,
        current_time_str: str,
        lang: str,
        response_style: str,
        context_str: str,
        graph_section: str = "",
    ) -> list[dict[str, str]] | None:
        """System instructions + one user message: context first, question last.

        The prompt used to be a single ``user`` message with the question above
        the transcript, so the model read the question first and the answer it
        had to ground was buried mid-prompt. Roles and order now match how the
        chat template is meant to be used: rules and role in the system message,
        evidence first and the question at the end of the user turn.
        """
        system_content = format_prompt(
            "reasoning.template",
            {
                "current_time_str": current_time_str,
                "response_language": response_language_name(lang),
                "response_style": get_style_instruction(lang, response_style),
            },
            lang=lang,
        )
        user_content = format_prompt(
            "reasoning_user.template",
            {
                "conversation_history": (context_str or "").strip(),
                "reasoning_query": query,
                # Relations found in the knowledge graph, rendered by
                # app.graph_rag.format_graph_section; empty when none survived.
                "graph_section": (graph_section or "").strip(),
            },
            lang=lang,
        )
        if not system_content or not user_content:
            return None
        return [
            {"role": "system", "content": system_content.strip()},
            {"role": "user", "content": user_content.strip()},
        ]

    def process_reasoning(
        self,
        query: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
        user_id: str | None = None,
        rag_context: str = "",
        rag_source: str = "",
        user_name: str = "",
        graph_section: str = "",
    ) -> str:
        """Process complex query via reasoning model."""
        context_str = self._get_context_for_model(
            session_id or "",
            "reasoning",
            query,
            lang,
            user_id=user_id,
            rag_context=rag_context,
            rag_source=rag_source,
            user_name=user_name,
        )
        messages = self.build_reasoning_messages(
            query, current_time_str, lang, response_style, context_str, graph_section
        )
        if not messages:
            return "⚠️ " + self._("Error loading prompt template", lang)

        # Validate the whole prompt (system + user) before sending
        reasoning_prompt = "\n\n".join(message["content"] for message in messages)
        context_tokens = self._estimate_tokens(context_str, "reasoning", lang)
        error = self._validate_final_prompt(reasoning_prompt, "reasoning", lang, context_tokens=context_tokens)
        if error:
            return "⚠️ " + error

        self.logger.info(f"Sending request to reasoning model: {query[:100]}...")
        response = self.call_llamacpp(messages, model_type="reasoning", lang=lang)
        self.logger.info(f"Reasoning model response: {str(response)[:100]}...")
        return str(response)

    # ── Streaming methods ──────────────────────────────────────────────

    def generate_reasoning_response_stream(
        self,
        query: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
        user_id: str | None = None,
        rag_context: str = "",
        rag_source: str = "",
        ensure_vram: bool = True,
        status_callback: Callable[[str], None] | None = None,
        user_name: str = "",
        graph_section: str = "",
        on_prompt_ready: Callable[[int], None] | None = None,
    ) -> Generator[str]:
        """Build prompt and stream reasoning model response.

        ensure_vram=False reuses an already-loaded reasoning model (used by the
        empty-output retry in queue.py to avoid an unload/reload between attempts).
        """
        context_str = self._get_context_for_model(
            session_id or "",
            "reasoning",
            query,
            lang,
            user_id=user_id,
            rag_context=rag_context,
            rag_source=rag_source,
            user_name=user_name,
            reserve_tokens=self._estimate_tokens(graph_section, "reasoning", lang) if graph_section else 0,
        )
        messages = self.build_reasoning_messages(
            query, current_time_str, lang, response_style, context_str, graph_section
        )
        if not messages:
            yield "⚠️ " + self._("Error loading prompt template", lang)
            return
        prompt = "\n\n".join(message["content"] for message in messages)

        context_tokens = self._estimate_tokens(context_str, "reasoning", lang)
        error = self._validate_final_prompt(prompt, "reasoning", lang, context_tokens=context_tokens)
        if error:
            yield "⚠️ " + error
            return

        # The exact prompt is known before the call; the real token count only
        # arrives in the final usage chunk. Hand the estimate to the caller so
        # the context badge changes when the answer starts, not after it ends.
        if on_prompt_ready is not None:
            with contextlib.suppress(Exception):
                on_prompt_ready(self._estimate_tokens(prompt, "reasoning", lang))

        self.logger.info(f"Streaming reasoning response for query: {query[:100]}...")
        yield from self.llamacpp.chat_stream(
            messages,
            model_type="reasoning",
            lang=lang,
            ensure_vram=ensure_vram,
            status_callback=status_callback,
        )
