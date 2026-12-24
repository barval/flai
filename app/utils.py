# app/utils.py
import base64
import contextlib
import html
import os
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import pytz
from flask import current_app
from flask_babel import force_locale, gettext
from PIL import Image

from app.app_types import current_flai_app

if TYPE_CHECKING:
    from docx import Document

PROMPTS_DIR = "prompts"


def N_(message: str) -> str:  # noqa: N802 — gettext lazy marker (Babel default keyword)
    """Mark a msgid for Babel extraction when ``_tr()`` receives it as a variable.

    ``pybabel extract`` only sees literals, so a message held in a module
    constant silently becomes an obsolete catalog entry and users get the
    English source text.
    """
    return message


def _gguf_scalar(val: Any) -> Any:
    """Extract Python scalar from a gguf reader field value.

    gguf returns ``ReaderField.parts[-1]`` as a numpy array.
    - 1-element numeric array → Python int/float (e.g. block_count, nextn_predict_layers)
    - Multi-element byte array → raw bytes for string decode (e.g. general.architecture)
    - Fallback: tobytes() or raw value

    Args:
        val: numpy array or scalar returned by gguf reader.

    Returns:
        Python scalar (int, float, bytes) or original value.
    """
    if hasattr(val, "tolist"):
        arr = val.tolist()
        if isinstance(arr, list) and len(arr) == 1:
            return arr[0]
        # Multi-element array: use tobytes() for string fields (architecture, size_label)
        if hasattr(val, "tobytes"):
            return val.tobytes()
        return arr
    if hasattr(val, "tobytes"):
        return val.tobytes()
    return val


# ── Shared error translations for sd.cpp module ──
SD_ERROR_TRANSLATIONS = {
    "Image generation failed": "Image generation failed. Try again later.",
    "Image generation produced empty output": "Image generation produced empty output.",
    "sd-cli produced empty output": "Image generation produced empty output.",
    "sd-wrapper returned no image data": "sd-wrapper returned no image data.",
    "sd-wrapper returned no image": "sd-wrapper returned no image.",
    # The sd-wrapper guards its own sd-cli run (services/sd_cpp/sd_wrapper.py):
    # on timeout IT reports the error, so the message must not name FLAI's
    # SD_CPP_TIMEOUT — that used to print 900 s while the wrapper had cut the
    # run at 300 s (a live defect: a generation killed at 331 s announced
    # "Image generation timeout (900s)").
    "sd-cli timeout": "Image generation timed out. Try again later.",
    "Image editing failed": "Image editing failed. Try again later.",
    "Image editing produced empty output": "Image editing produced empty output.",
    "No edit prompt provided": "No editing instructions provided.",
    "No source image provided": "No source image provided.",
    "sd-cli edit timeout": "Image editing timed out. Try again later.",
}


def translate_sd_error(error_key: str, translate_func, lang: str = "ru", **kwargs) -> str:
    """Translate sd.cpp error messages using Flask-Babel.

    Args:
        error_key: The English error message key
        translate_func: The module's self._() translation function
        lang: Language code
        **kwargs: Format arguments for the message
    """
    template = SD_ERROR_TRANSLATIONS.get(error_key)
    if template:
        return translate_func(template, lang, **kwargs)  # type: ignore[no-any-return]
    return translate_func("Image generation error. Check logs for details.", lang)  # type: ignore[no-any-return]


def extract_quantization(filename: str) -> str:
    """Extract quantization type from GGUF filename.

    Args:
        filename: Model filename like 'model-Q4_K_M.gguf'

    Returns:
        Quantization type like 'Q4_K_M' or 'Unknown'
    """
    qtypes = [
        "Q2_K",
        "Q3_K_XL",
        "Q3_K_S",
        "Q3_K_M",
        "Q3_K_L",
        "Q4_0",
        "Q4_K_S",
        "Q4_K_M",
        "Q4_K_XL",
        "Q5_0",
        "Q5_K_S",
        "Q5_K_M",
        "Q5_K_XL",
        "Q6_K",
        "Q6_K_XL",
        "Q8_0",
        "IQ2_XXS",
        "IQ2_XS",
        "IQ2_S",
        "IQ2_M",
        "IQ3_XXS",
        "IQ3_S",
        "IQ3_M",
        "IQ4_XS",
        "IQ4_NL",
        "F16",
        "F32",
        "BF16",
        "MXFP4",
        "MXFP6",
        "MXFP8",
        "A4B",
        "A2B",
    ]
    fname_upper = filename.upper()
    for qt in qtypes:
        if qt in fname_upper:
            return qt
    return "Unknown"


def estimate_parameters_from_filename(filename: str) -> str:
    """Estimate model parameters from filename.

    Args:
        filename: Model filename like 'Qwen3-4B-Instruct-Q4_K_M.gguf'

    Returns:
        Estimated parameters like '~4B', '~27B', etc.
    """
    import re

    name = filename.lower()

    # Common parameter patterns
    patterns = [
        (r"(\d+)b", lambda m: f"~{m.group(1)}B"),
        (r"(-)(\d+)b", lambda m: f"~{m.group(2)}B"),
        (r"(\d+)b-mxfp", lambda m: f"~{m.group(1)}B"),
        (r"(\d+)b-it", lambda m: f"~{m.group(1)}B"),
    ]

    for pattern, formatter in patterns:
        match = re.search(pattern, name)
        if match:
            return formatter(match)

    # Special cases
    if "gpt-oss" in name:
        return "~20B"
    if "gemma-4" in name:
        return "~26B"
    if "gemma-3" in name:
        if "12b" in name:
            return "~12B"
        if "4b" in name:
            return "~4B"
    if "bge-m3" in name:
        return "~560M"
    if "bge-" in name:
        return "~300M"

    return "N/A"


# Token estimation coefficients for different languages and model types
# Format: (model_type, language) -> characters per token
TOKEN_COEFFICIENTS = {
    ("reasoning", "ru"): 2.0,
    ("reasoning", "en"): 3.2,
    ("multimodal", "ru"): 2.5,
    ("multimodal", "en"): 3.3,
    ("embedding", "ru"): 2.0,
    ("embedding", "en"): 3.0,
}

# Token-estimation calibration.
# Each real LLM call reports usage.prompt_tokens (real tokenizer count).
# We record (chars, actual_tokens) samples per (model_type, lang) and use
# their median chars-per-token as the estimate coefficient. This converges
# the heuristic onto the real tokenizer, letting context margins trust the
# estimate instead of over-reserving.
_TOKEN_CALIBRATION: dict[tuple[str, str], list[tuple[int, int]]] = {}
_TOKEN_CALIBRATION_LOCK = threading.Lock()
_TOKEN_CALIBRATION_WINDOW = 20
_TOKEN_CALIBRATION_MIN_SAMPLES = 3
_TOKEN_CALIBRATION_MIN_RATIO = 0.1
_TOKEN_CALIBRATION_MAX_RATIO = 8.0


def record_token_calibration(model_type: str, lang: str, chars: int, tokens: int) -> None:
    """Record a (chars, actual_tokens) sample measured from a real LLM response."""
    if not chars or not tokens or chars <= 0 or tokens <= 0:
        return
    ratio = chars / tokens
    if not (_TOKEN_CALIBRATION_MIN_RATIO <= ratio <= _TOKEN_CALIBRATION_MAX_RATIO):
        return
    key = (model_type, lang)
    with _TOKEN_CALIBRATION_LOCK:
        samples = _TOKEN_CALIBRATION.setdefault(key, [])
        samples.append((chars, tokens))
        if len(samples) > _TOKEN_CALIBRATION_WINDOW:
            del samples[: len(samples) - _TOKEN_CALIBRATION_WINDOW]


def calibrate_token_chars(model_type: str, lang: str) -> float | None:
    """Return the median chars-per-token from calibration samples, or None.

    None means "not calibrated yet" — callers must fall back to the static
    coefficient table.
    """
    key = (model_type, lang)
    with _TOKEN_CALIBRATION_LOCK:
        samples = list(_TOKEN_CALIBRATION.get(key) or [])
    if len(samples) < _TOKEN_CALIBRATION_MIN_SAMPLES:
        return None
    coeffs = sorted(chars / tokens for chars, tokens in samples)
    return coeffs[len(coeffs) // 2]


def reset_token_calibration() -> None:
    """Clear all calibration samples (used in tests)."""
    with _TOKEN_CALIBRATION_LOCK:
        _TOKEN_CALIBRATION.clear()


# ── Per-request LLM token usage accumulator ────────────────────────────────
# Worker threads process one request phase at a time (router classification on
# the fast worker, generation on the slow worker). Each phase begins an account
# keyed by the original request id, every LLM call records its real usage into
# the thread-local account, and the phase finishes the account to retrieve the
# totals. A re-queued reasoning task re-seeds the account with the router totals
# carried in the task payload (``bias``) so the final message shows both phases.
_USAGE_ACCOUNTS: dict[str, dict[str, Any]] = {}
_USAGE_ACCOUNTS_LOCK = threading.Lock()
_USAGE_CURRENT = threading.local()


def begin_usage_account(account_id: str, bias: dict[str, Any] | None = None, submitted_at: float | None = None) -> None:
    """Start (or re-seed) a usage account for *account_id* on this thread.

    ``bias`` carries totals accumulated by an earlier phase of the same request
    (e.g. router-usage totals re-seeded into the re-queued reasoning task).
    ``submitted_at`` is the original request submission time (epoch float);
    the answer-saving path uses it to report the full request duration.
    """
    with _USAGE_ACCOUNTS_LOCK:
        entry = _USAGE_ACCOUNTS.get(account_id)
        if entry is None:
            entry = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "last_prompt_tokens": 0,
                "submitted_at": None,
            }
            _USAGE_ACCOUNTS[account_id] = entry
        if bias:
            entry["prompt_tokens"] += int(bias.get("prompt_tokens") or 0)
            entry["completion_tokens"] += int(bias.get("completion_tokens") or 0)
        if submitted_at is not None:
            entry["submitted_at"] = submitted_at
        elif bias and bias.get("submitted_at") is not None:
            entry["submitted_at"] = bias["submitted_at"]
        elif entry["submitted_at"] is None:
            entry["submitted_at"] = time.time()
    _USAGE_CURRENT.account_id = account_id


def record_usage_for_current(prompt_tokens: int | None, completion_tokens: int | None) -> None:
    """Accumulate real usage from one LLM response into the active account.

    ``prompt_tokens`` is a running total for billing (the header shows it).
    ``last_prompt_tokens`` keeps only the newest call's prompt size: that is
    the context the model actually read, and the context badge must show it
    instead of a sum that counts the same history again for every tool round
    and adds the router prompt (measured 2026-12-12: five plain answers all
    reported ~12.2K of a ~8K prompt).
    """
    if not prompt_tokens and not completion_tokens:
        return
    account_id = getattr(_USAGE_CURRENT, "account_id", None)
    if not account_id:
        return
    with _USAGE_ACCOUNTS_LOCK:
        entry = _USAGE_ACCOUNTS.get(account_id)
        if entry is None:
            return
        if prompt_tokens and prompt_tokens > 0:
            entry["prompt_tokens"] += int(prompt_tokens)
            entry["last_prompt_tokens"] = int(prompt_tokens)
        if completion_tokens and completion_tokens > 0:
            entry["completion_tokens"] += int(completion_tokens)


def current_usage_account_id() -> str | None:
    """Return the account id bound to this thread, or None."""
    return getattr(_USAGE_CURRENT, "account_id", None)


def peek_usage_account() -> dict[str, Any] | None:
    """Totals of the account bound to this thread, WITHOUT popping it.

    Task-subsystem sub-task handlers (camera/vision) read the real token
    totals this way before returning their result envelope: the per-request
    account stays open for the ``_process_single_task`` cleanup clause.
    """
    account_id = getattr(_USAGE_CURRENT, "account_id", None)
    if not account_id:
        return None
    with _USAGE_ACCOUNTS_LOCK:
        entry = _USAGE_ACCOUNTS.get(account_id)
        return dict(entry) if entry else None


def finish_usage_account(account_id: str | None = None) -> dict[str, Any] | None:
    """Pop a usage account and its thread-local binding, returning the totals.

    With no argument, pops the account currently bound to this thread — the
    answer-saving path uses that to consume whichever request is active. When
    *account_id* is given, pops that account (must match the bound one).
    Idempotent: a second call returns None. Use it both on the success path
    (totals feed the saved message) and in cleanup clauses (drops a leftover
    account after an early error return).
    """
    bound = getattr(_USAGE_CURRENT, "account_id", None)
    if account_id is None:
        account_id = bound
    if bound == account_id:
        _USAGE_CURRENT.account_id = None
    if account_id is None:
        return None
    with _USAGE_ACCOUNTS_LOCK:
        return _USAGE_ACCOUNTS.pop(account_id, None)


def reset_usage_accounts() -> None:
    """Clear all usage accounts and the thread-local binding (used in tests)."""
    with _USAGE_ACCOUNTS_LOCK:
        _USAGE_ACCOUNTS.clear()
    _USAGE_CURRENT.account_id = None


# Safety margin to prevent context overflow (use only 85% of calculated capacity)
SAFETY_MARGIN = 0.85

# Overhead for template text and system instructions
TEMPLATE_OVERHEAD = 800

# The prompt share assumed when sizing the thinking budget, not the fill the
# allocator targets: the real request leaves the reply reserve, the thinking cap
# and the safety margin out first, so a reasoning prompt occupies about half the
# window (53 % at 24k/64k/128k) while a tool-loop chat, which runs with thinking
# off, uses up to ~80 %.
CONTEXT_FILL_RATIO = 0.64

# Room kept for the visible answer after the thinking budget is spent.
REASONING_ANSWER_RESERVE_TOKENS = 1500


# The thinking cap stops growing past this: on a 128k window the old formula
# reserved 45 686 tokens (35 % of the window) for a phase that rarely spends a
# third of it, and the reserve is subtracted from history and evidence whether
# the model uses it or not. 16 384 is still twice the old 24k cap, and the same
# function sizes both the reserve and the server's ``--reasoning-budget``, so the
# two cannot disagree.
THINKING_BUDGET_MAX = 16384


def reasoning_budget_tokens(ctx_size: int) -> int:
    """Thinking budget that still leaves room for the answer inside ``ctx_size``.

    The prompt already takes up to 64% of the window, so a flat ``ctx * 0.4``
    budget (9830 on a 24k window) can only be spent by eating the answer: the
    server stops at the context limit with an empty ``content`` — the historical
    "Failed to get an answer from the reasoning model".
    """
    prompt_room = int(ctx_size * CONTEXT_FILL_RATIO)
    spare = ctx_size - prompt_room - REASONING_ANSWER_RESERVE_TOKENS
    return max(1024, min(THINKING_BUDGET_MAX, int(ctx_size * 0.4), spare))


def get_current_time_in_timezone(app=None, lang: str | None = None) -> str | None:
    """Returns current time in the configured timezone in a readable format.

    ``lang`` is the language of the caller's request. The session is the second
    choice and exists only for callers inside a web request: an API call has no
    session, and reading one made every answer about time Russian for an English
    account (measured 2026-11-27).
    """
    if app is None:
        app = current_app
    tz = app.config.get("TIMEZONE")
    if not tz:
        app.logger.error("Timezone not configured")
        return None
    try:
        utc_now = datetime.now(pytz.UTC)
        local_time = utc_now.astimezone(tz)
        if not lang:
            lang = "ru"
            try:
                from flask import session

                lang = session.get("language", "ru")
            except Exception:
                pass
        # Localized weekday names
        weekdays = {
            "ru": {
                0: "Понедельник",
                1: "Вторник",
                2: "Среда",
                3: "Четверг",
                4: "Пятница",
                5: "Суббота",
                6: "Воскресенье",
            },
            "en": {0: "Monday", 1: "Tuesday", 2: "Wednesday", 3: "Thursday", 4: "Friday", 5: "Saturday", 6: "Sunday"},
        }
        # Localized month names to prevent model from confusing date with time (e.g. 11.04 -> 11:04)
        months = {
            "ru": {
                1: "января",
                2: "февраля",
                3: "марта",
                4: "апреля",
                5: "мая",
                6: "июня",
                7: "июля",
                8: "августа",
                9: "сентября",
                10: "октября",
                11: "ноября",
                12: "декабря",
            },
            "en": {
                1: "January",
                2: "February",
                3: "March",
                4: "April",
                5: "May",
                6: "June",
                7: "July",
                8: "August",
                9: "September",
                10: "October",
                11: "November",
                12: "December",
            },
        }
        weekday_names = weekdays.get(lang, weekdays["ru"])
        month_names = months.get(lang, months["ru"])

        # Format: "11 April 2026, time 01:30:41 Saturday (UTC+3)"
        # Text month prevents model from confusing 11.04 with time 11:04.
        formatted_date = f"{local_time.day} {month_names[local_time.month]} {local_time.year}"
        formatted_time = local_time.strftime("%H:%M:%S")
        weekday_name = weekday_names[local_time.weekday()]

        tz_offset = local_time.strftime("%z")
        if tz_offset:
            sign = "+" if tz_offset.startswith("+") else ""
            hours = int(tz_offset[1:3])
            tz_abbr = f"(UTC{sign}{hours})"
        else:
            tz_abbr = ""
        time_word = "время" if lang == "ru" else "time"
        return f"{formatted_date}, {time_word} {formatted_time} {weekday_name} {tz_abbr}"
    except Exception as e:
        app.logger.error(f"Error getting time: {str(e)}")
        return None


def get_current_time_in_timezone_for_db(app=None) -> str:
    """Returns current time in SQLite format using configured timezone."""
    if app is None:
        app = current_app
    tz = app.config.get("TIMEZONE")
    if not tz:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        utc_now = datetime.now(pytz.UTC)
        local_time = utc_now.astimezone(tz)
        return local_time.strftime("%Y-%m-%d %H:%M:%S")
    except Exception as e:
        app.logger.error(f"Error getting time for DB: {str(e)}")
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_prompt_template(template_name: str, lang: str = "ru") -> str | None:
    """Load prompt template from language-specific subfolder."""
    template_path = os.path.join(PROMPTS_DIR, lang, template_name)
    try:
        with open(template_path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        if lang != "ru":
            return load_prompt_template(template_name, "ru")
        current_app.logger.error(f"Template not found: {template_path}")
        return None
    except Exception as e:
        current_app.logger.error(f"Error loading template {template_name}: {str(e)}")
        return None


def _load_skills_section(lang: str = "ru") -> str:
    """Load skills list from the master copy file."""
    skills_path = os.path.join(PROMPTS_DIR, lang, "skills.txt")
    try:
        with open(skills_path, encoding="utf-8") as f:
            return f.read().rstrip("\n")
    except FileNotFoundError:
        if lang != "ru":
            return _load_skills_section("ru")
        current_app.logger.error(f"Skills file not found: {skills_path}")
        return ""


def _load_skill_catalog(lang: str = "ru") -> str:
    """The installed skills as names and one-line descriptions.

    Only the catalog enters the prompt: a body can be thousands of tokens and is
    loaded as a tool result when the model activates the skill.
    """
    try:
        from app.skills import catalog

        try:
            from app.tools import get_tool_definitions

            # A skill whose every tool is absent from the live catalogue cannot run —
            # network diagnostics without its sidecar is the case this exists for.
            available = {item["function"]["name"] for item in get_tool_definitions(lang)}
        except Exception:  # noqa: BLE001 - no catalogue means no filtering, not no skills
            available = None
        lines = catalog(lang, available=available)
    except Exception:
        current_app.logger.warning("Skill catalog could not be loaded", exc_info=True)
        return ""
    if not lines:
        return ""
    # Measured: as a plain list the model read the catalog and answered with its
    # own tools anyway (a request matching the shipped web-research skill went to
    # `web_search` directly). Stated as a rule with the condition and the order —
    # activate first, then work — the same prompt activates the skill.
    # The header follows the language the prompt is being built in, not the
    # ambient request locale: a chat prompt must not mix two languages.
    with force_locale(lang):
        header = gettext(
            "Matching skills — if the request matches one of these, call `activate_skill` "
            "BEFORE using any other tool and follow the instructions it returns:"
        )
    return f"{header}\n{lines}"


def strip_nul(value: Any) -> Any:
    """Remove U+0000 from strings, recursively.

    PostgreSQL cannot store a NUL byte in ``text`` or in a JSONB string, and a
    retrieved chunk that carries one made the whole task step fail
    (measured 2026-11-29: an EPUB chunk with 86 NUL bytes raised
    ``psycopg2 ValueError: A string literal cannot contain NUL (0x00)``).
    Every value that reaches the database from retrieved text goes through this.
    """
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {key: strip_nul(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [strip_nul(item) for item in value]
    return value


def format_prompt(template_name: str, variables: dict[str, Any], lang: str = "ru") -> str | None:
    """Load template and substitute variables.

    If the template contains ``{skills_section}`` and the caller did not
    provide it, it is automatically loaded from ``prompts/{lang}/skills.txt``.
    ``{skill_catalog}`` is filled the same way from the installed skills.
    """
    template = load_prompt_template(template_name, lang)
    if not template:
        return None
    # Auto-inject skills if the template uses {skills_section}
    if "{skills_section}" in template and "skills_section" not in variables:
        variables["skills_section"] = _load_skills_section(lang)
    if "{skill_catalog}" in template and "skill_catalog" not in variables:
        variables["skill_catalog"] = _load_skill_catalog(lang)
    try:
        return template.format(**variables)
    except KeyError as e:
        current_app.logger.error(f"Missing variable in template {template_name}: {e}")
        return None
    except Exception as e:
        current_app.logger.error(f"Error formatting template {template_name}: {str(e)}")
        return None


def resize_image_if_needed(
    file_data: str, file_type: str, file_name: str, max_size: int, quality: int = 85
) -> tuple[str, str, str, bool, tuple[int, int] | None, tuple[int, int] | None]:
    """
    Resize image proportionally if the longest side exceeds max_size.
    Returns (new_file_data, new_file_type, new_file_name, resized_flag, original_dimensions, new_dimensions)
    """
    try:
        image_bytes = base64.b64decode(file_data)
        img = Image.open(BytesIO(image_bytes))
        original_width, original_height = img.size
        if original_width <= max_size and original_height <= max_size:
            return file_data, file_type, file_name, False, None, None
        ratio = max_size / max(original_width, original_height)
        new_width = int(original_width * ratio)
        new_height = int(original_height * ratio)
        img_resized = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
        if img_resized.mode in ("RGBA", "LA", "P"):
            rgb_img = Image.new("RGB", img_resized.size, (255, 255, 255))
            rgb_img.paste(img_resized, mask=img_resized.split()[-1] if img_resized.mode == "RGBA" else None)
            img_resized = rgb_img
        output = BytesIO()
        img_resized.save(output, format="JPEG", quality=quality, optimize=True)
        output_bytes = output.getvalue()
        new_file_data = base64.b64encode(output_bytes).decode("utf-8")
        new_file_type = "image/jpeg"
        base_name, _ = os.path.splitext(file_name)
        new_file_name = base_name + ".jpg"
        return (
            new_file_data,
            new_file_type,
            new_file_name,
            True,
            (original_width, original_height),
            (new_width, new_height),
        )
    except Exception as e:
        current_app.logger.error(f"Error resizing image: {str(e)}")
        return file_data, file_type, file_name, False, None, None


def get_image_dimensions(file_data: str) -> tuple[int, int] | None:
    """Return (width, height) of a base64 or data-URL image, or None on failure.

    Used to append the real aspect ratio of attached reference images to the
    SD prompt («draw something similar» keeps the reference format)."""
    try:
        raw = file_data
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        image_bytes = base64.b64decode(raw)
        img = Image.open(BytesIO(image_bytes))
        return img.size  # type: ignore[return-value]
    except Exception as e:
        with contextlib.suppress(RuntimeError):
            current_app.logger.debug(f"get_image_dimensions failed: {e}")
        return None


# Formats that llama.cpp (stb_image) can decode natively.
# Pillow supports many more (HEIC, AVIF, JPEG XL, etc.) but llama.cpp returns
# "Failed to load image or audio file" (HTTP 400) for those.
_LLAMACPP_SUPPORTED_FORMATS = {"JPEG", "PNG", "BMP", "GIF", "TIFF"}


def convert_to_supported_format_if_needed(file_data: str, file_type: str, file_name: str) -> tuple[str, str, str, bool]:
    """
    Convert image to a llama.cpp-supported format (JPEG) if the source format
    is not in stb_image's supported set (HEIC, AVIF, WEBP, etc.).

    Returns (new_file_data, new_file_type, new_file_name, converted_flag).
    If conversion fails or the format is already supported, returns the
    original data unchanged with converted_flag=False.
    """
    try:
        raw = file_data
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[1]
        image_bytes = base64.b64decode(raw)
        img = Image.open(BytesIO(image_bytes))
        if img.format in _LLAMACPP_SUPPORTED_FORMATS:
            return file_data, file_type, file_name, False
        if img.mode in ("RGBA", "LA", "P"):
            rgb = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "RGBA":
                rgb.paste(img, mask=img.split()[-1])
            else:
                rgb.paste(img)
            img = rgb  # type: ignore[assignment]
        elif img.mode != "RGB":
            img = img.convert("RGB")  # type: ignore[assignment]
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        new_data = base64.b64encode(buf.getvalue()).decode("utf-8")
        base_name, _ = os.path.splitext(file_name)
        new_name = base_name + ".jpg"
        new_type = "image/jpeg"
        with contextlib.suppress(RuntimeError):
            current_app.logger.info(
                f"Image auto-converted: {img.format} → JPEG ({file_name}, {len(image_bytes)} → {len(buf.getvalue())} bytes)"
            )
        return new_data, new_type, new_name, True
    except Exception as e:
        with contextlib.suppress(RuntimeError):
            current_app.logger.warning(f"Image auto-convert failed for {file_name}: {e}")
        return file_data, file_type, file_name, False


def save_uploaded_file(
    file_data: str, filename: str, session_id: str, upload_folder: str, user_id: str | None = None
) -> str | None:
    """Save a base64 encoded file to disk. Returns relative path.

    If user_id is provided, also updates the user's storage counter (O(1)).
    """
    if not file_data:
        return None

    # Security: validate session_id to prevent path traversal
    if not session_id or ".." in session_id or "/" in session_id or "\\" in session_id:
        current_app.logger.error(f"Invalid session_id: {session_id}")
        return None

    # Security: validate session_id is a valid UUID format
    try:
        uuid.UUID(session_id, version=4)
    except ValueError:
        current_app.logger.error(f"Invalid UUID format for session_id: {session_id}")
        return None

    try:
        file_bytes = base64.b64decode(file_data)
    except Exception as e:
        current_app.logger.error(f"Failed to decode base64 file data: {e}")
        return None

    session_folder = os.path.join(upload_folder, session_id)
    os.makedirs(session_folder, exist_ok=True)

    # Security: sanitize filename - extract only the extension, generate unique name
    ext = os.path.splitext(filename)[1] if filename else ".bin"
    if not ext:
        ext = ".bin"
    # Remove any potentially dangerous characters from extension
    max_ext_length = current_app.config.get("MAX_EXTENSION_LENGTH", 10)
    ext = ext[:max_ext_length]  # Limit extension length
    ext = "".join(c for c in ext if c.isalnum() or c == ".")
    if not ext.startswith("."):
        ext = "." + ext

    unique_name = f"{uuid.uuid4().hex}{ext}"
    file_path = os.path.join(session_folder, unique_name)

    # Security: verify the resolved path is within upload folder
    abs_upload_folder = os.path.abspath(upload_folder)
    abs_file_path = os.path.abspath(file_path)
    if not abs_file_path.startswith(abs_upload_folder + os.sep):
        current_app.logger.error(f"Path traversal attempt blocked: {file_path}")
        return None

    try:
        with open(file_path, "wb") as f:
            f.write(file_bytes)
        current_app.logger.info(f"Saved uploaded file to {file_path}")

        # Update user's storage counter (O(1)) if user_id is provided
        if user_id:
            from . import db

            file_size = len(file_bytes)
            db.update_user_storage(user_id, file_size)

        return os.path.join(session_id, unique_name)
    except Exception as e:
        current_app.logger.error(f"Failed to save file {file_path}: {e}")
        return None


def remove_uploaded_dir(session_id: str, upload_folder: str) -> int:
    """Remove a session/task upload directory and return the freed byte count.

    Task artifacts live in ``<upload_folder>/<task_id>/`` because the executor
    queues every media subtask with the task id as its session id. Deleting the
    task rows alone left those files (and their quota share) behind forever.
    The helper is strictly contained inside ``upload_folder`` and never follows
    symlinks.
    """
    if not session_id or ".." in session_id or "/" in session_id or "\\" in session_id:
        return 0
    try:
        uuid.UUID(session_id, version=4)
    except ValueError:
        return 0
    if not upload_folder:
        return 0

    base = os.path.realpath(upload_folder)
    target = os.path.realpath(os.path.join(base, session_id))
    if not target.startswith(base + os.sep) or not os.path.isdir(target):
        return 0

    freed = 0
    for root, dirs, files in os.walk(target, topdown=False):
        for name in files:
            path = os.path.join(root, name)
            try:
                size = os.path.getsize(path)
                os.remove(path)
                freed += size
            except OSError as e:
                current_app.logger.warning(f"could not remove upload file {path}: {e}")
        for name in dirs:
            with contextlib.suppress(OSError):
                os.rmdir(os.path.join(root, name))
    with contextlib.suppress(OSError):
        os.rmdir(target)
    return freed


def extract_text_from_file(file_path: str) -> str | None:
    """Extract text from a supported document and convert it to Markdown.

    Formats: pdf, doc, docx, odt, rtf, epub, md, txt and the plain-text dialects
    (log/ini/cfg/yaml/toml/xml), csv, json, html, xls/xlsx, pptx, fb2, eml.
    """
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext in (".txt", ".log", ".ini", ".cfg", ".yaml", ".yml", ".toml", ".xml"):
            # Plain text and its configuration dialects: no structure worth
            # parsing, the text itself is what retrieval needs.
            return _read_plain_text(file_path)
        elif ext in (".md", ".markdown"):
            # Markdown - already structured, convert to enhanced markdown
            return _enhance_markdown(_read_plain_text(file_path))
        elif ext == ".pdf":
            from app.docling_client import convert_document

            converted = convert_document(file_path)
            if converted:
                return converted
            try:
                result = subprocess.run(
                    ["pdftotext", "-layout", file_path, "-"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if result.returncode == 0 and result.stdout.strip():
                    return _pdf_to_markdown(result.stdout.strip())
            except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
                pass
            # Fallback: pdfplumber if pdftotext unavailable
            try:
                import pdfplumber

                text = ""
                with pdfplumber.open(file_path) as pdf:
                    for page in pdf.pages:
                        page_text = page.extract_text()
                        if page_text:
                            text += page_text + "\n"
                return _pdf_to_markdown(text.strip()) if text.strip() else None
            except ImportError:
                return None
        elif ext == ".doc":
            return _extract_doc(file_path)
        elif ext == ".docx":
            from app.docling_client import convert_document

            converted = convert_document(file_path)
            if converted:
                return converted
            from docx import Document

            doc = Document(file_path)
            return _docx_to_markdown(doc)
        elif ext == ".odt":
            return _extract_odt(file_path)
        elif ext == ".rtf":
            return _extract_rtf(file_path)
        elif ext == ".csv":
            return _extract_csv(file_path)
        elif ext == ".json":
            return _extract_json(file_path)
        elif ext == ".epub":
            return _extract_epub(file_path)
        elif ext in (".html", ".htm"):
            return _extract_html(file_path)
        elif ext == ".xlsx":
            return _extract_xlsx(file_path)
        elif ext == ".xls":
            return _extract_xls(file_path)
        elif ext == ".pptx":
            return _extract_pptx(file_path)
        elif ext == ".fb2":
            return _extract_fb2(file_path)
        elif ext == ".eml":
            return _extract_eml(file_path)
        elif ext == ".recognized_text":
            # Companion file with multimodal image description - read as plain text
            with open(file_path, encoding="utf-8") as f:
                return f.read()
        else:
            return None
    except Exception:
        return None


def _extract_doc(file_path: str) -> str | None:
    """Legacy binary Word (Word 97-2003): plain text, one paragraph per line."""
    import logging

    from app.doc_extract import DocExtractError, extract_doc_text

    logger = logging.getLogger(__name__)
    with open(file_path, "rb") as handle:
        data = handle.read()
    try:
        text = extract_doc_text(data)
    except DocExtractError as e:
        logger.info(f".doc not readable ({os.path.basename(file_path)}): {e}")
        return None
    return text or None


def _read_plain_text(file_path: str) -> str:
    """Read a text file, tolerating a non-UTF-8 source."""
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            with open(file_path, encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(file_path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _cell_text(value) -> str:
    """One spreadsheet/slide cell as a Markdown-safe string."""
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _rows_to_markdown(rows: list[list[str]], title: str) -> list[str]:
    """One Markdown table for a sheet: first row is the header, the rest are rows."""
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return []
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        f"## {title}",
        "",
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines += ["| " + " | ".join(row) + " |" for row in rows[1:]]
    return lines


def _extract_html(file_path: str) -> str | None:
    """Readable text from an HTML page: trafilatura first, tag stripping as a fallback."""
    source = _read_plain_text(file_path)
    extracted = ""
    try:
        import trafilatura

        extracted = trafilatura.extract(source, include_comments=False, include_tables=True) or ""
    except Exception:
        extracted = ""
    if not extracted.strip():
        stripped = re.sub(r"<(script|style)\b.*?</\1>", " ", source, flags=re.S | re.I)
        extracted = re.sub(r"<[^>]+>", " ", stripped)
    text = " ".join(extracted.split())
    return _pdf_to_markdown(text) if text else None


def _extract_xlsx(file_path: str) -> str | None:
    """Every worksheet as a Markdown table (openpyxl)."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        return None
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    lines = ["# Spreadsheet"]
    try:
        for sheet in workbook.worksheets:
            rows = [[_cell_text(cell) for cell in row] for row in sheet.iter_rows(values_only=True)]
            lines += _rows_to_markdown(rows, sheet.title)
    finally:
        workbook.close()
    return "\n".join(lines) if len(lines) > 1 else None


def _extract_xls(file_path: str) -> str | None:
    """Legacy binary workbook as Markdown tables (xlrd)."""
    try:
        import xlrd
    except ImportError:
        return None
    workbook = xlrd.open_workbook(file_path)
    lines = ["# Spreadsheet"]
    for sheet in workbook.sheets():
        rows = [
            [_cell_text(sheet.cell_value(row, column)) for column in range(sheet.ncols)]
            for row in range(sheet.nrows)
        ]
        lines += _rows_to_markdown(rows, sheet.name)
    return "\n".join(lines) if len(lines) > 1 else None


def _extract_pptx(file_path: str) -> str | None:
    """Slide titles, text frames and tables (python-pptx)."""
    try:
        from pptx import Presentation
    except ImportError:
        return None
    presentation = Presentation(file_path)
    lines = ["# Presentation"]
    for number, slide in enumerate(presentation.slides, 1):
        blocks: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                value = shape.text_frame.text.strip()
                if value:
                    blocks.append(value)
            if getattr(shape, "has_table", False):
                rows = [[_cell_text(cell.text) for cell in row.cells] for row in shape.table.rows]
                blocks.extend(_rows_to_markdown(rows, "Table"))
        if blocks:
            lines.append(f"## Slide {number}")
            lines.extend(blocks)
    return "\n".join(lines) if len(lines) > 1 else None


def _extract_fb2(file_path: str) -> str | None:
    """FictionBook is XML: flatten its paragraphs, keeping the reading order."""
    import xml.etree.ElementTree as ET

    root = ET.parse(file_path).getroot()
    parts: list[str] = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag not in ("p", "v", "subtitle"):
            continue
        text = " ".join("".join(element.itertext()).split())
        if text and (not parts or parts[-1] != text):
            parts.append(text)
    return "\n\n".join(parts) if parts else None


def _extract_eml(file_path: str) -> str | None:
    """Headers plus the readable body of an .eml message (stdlib email)."""
    import email
    from email import policy

    with open(file_path, "rb") as handle:
        message = email.message_from_binary_file(handle, policy=policy.default)
    lines = ["# Email", ""]
    for header in ("From", "To", "Cc", "Date", "Subject"):
        value = message.get(header)
        if value:
            lines.append(f"**{header}:** {value}")
    lines.append("")
    body = ""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain":
                body = part.get_content()
                break
        if not body:
            for part in message.walk():
                if part.get_content_type() == "text/html":
                    body = re.sub(r"<[^>]+>", " ", str(part.get_content()))
                    break
    else:
        body = str(message.get_content())
        if message.get_content_type() == "text/html":
            body = re.sub(r"<[^>]+>", " ", body)
    text = " ".join(body.split())
    if text:
        lines.append(text)
    return "\n".join(lines) if len(lines) > 3 else None


def _pdf_to_markdown(text: str) -> str:
    """Convert PDF extracted text to Markdown with structure."""
    lines = text.split("\n")
    md_lines = []

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Detect year patterns (job periods) - convert to heading
        if re.search(r"(19|20)\d{2}", line) and ("–" in line or "-" in line):
            md_lines.append(f"\n## {line}\n")
        # Detect company names (capitalized)
        elif line and line[0].isupper() and len(line) > 10:
            md_lines.append(f"### {line}")
        else:
            md_lines.append(line)

    return "\n".join(md_lines)


def _docx_to_markdown(doc: "Document") -> str:  # type: ignore[valid-type]
    """Convert DOCX paragraphs to Markdown."""
    md_parts = []
    for para in doc.paragraphs:  # type: ignore[attr-defined]
        text = para.text.strip()
        if not text:
            continue

        # Check for heading style
        if para.style.name.startswith("Heading"):
            level = para.style.name.replace("Heading ", "")
            try:
                level = int(level)
                md_parts.append(f"{'#' * min(level, 6)} {text}")
            except ValueError:
                md_parts.append(f"## {text}")
        else:
            md_parts.append(text)

    return "\n".join(md_parts)


def _extract_odt(file_path: str) -> str:
    """Extract text from ODT and convert to Markdown."""
    try:
        from odf.opendocument import load
        from odf.text import P

        doc = load(file_path)
        paragraphs = doc.getElementsByType(P)

        md_lines = []
        for para in paragraphs:
            text = "".join([str(c) for c in para.childNodes]).strip()
            if text:
                md_lines.append(text)

        return _pdf_to_markdown("\n".join(md_lines))
    except ImportError:
        current_app.logger.warning("odfpy not installed, using plain text for ODT")
        return _extract_plain_text(file_path)


def _rtf_to_text(content: bytes) -> str:
    """Reduce RTF to its visible text without a dependency.

    The previous fallback read the file as plain text, so the control words became
    the document and an RTF upload indexed as empty (measured 2026-11-27). Only the
    constructs a word processor writes are handled: destinations, paragraphs, tabs,
    \\uN escapes (the form Word uses for Cyrillic) and \\'hh code-page bytes.
    """
    text = content.decode("latin-1", errors="replace")
    # Destinations carry no visible text (font tables, styles, metadata). Only
    # the known ones are dropped: a blanket brace match deleted the whole body of
    # a document that happens to have no nested groups.
    text = re.sub(
        r"\{\\(?:\*|fonttbl|colortbl|stylesheet|info|pict|header|footer)[^{}]*\}", " ", text
    )
    text = re.sub(r"\\par[d]?\b", "\n", text)
    text = re.sub(r"\\line\b", "\n", text)
    text = re.sub(r"\\tab\b", "\t", text)

    def _unicode(match: re.Match[str]) -> str:
        code = int(match.group(1))
        if code < 0:
            code += 65536
        return chr(code)

    text = re.sub(r"\\u(-?\d+)\??", _unicode, text)
    text = re.sub(
        r"\\'([0-9a-fA-F]{2})",
        lambda match: bytes([int(match.group(1), 16)]).decode("cp1251", errors="replace"),
        text,
    )
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
    text = text.replace("{", "").replace("}", "")
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _extract_rtf(file_path: str) -> str:
    """Extract text from RTF and convert to Markdown."""
    with open(file_path, "rb") as handle:
        content = handle.read()
    try:
        import striprtf

        parser = getattr(striprtf, "parse_rtf", None) or getattr(striprtf, "rtf_to_text", None)
        text = parser(content) if parser else _rtf_to_text(content)
    except Exception:
        # The installed `striprtf` build exposes neither helper; the pure
        # fallback still reads the text. Measured 2026-12-07 (F14): the import
        # succeeded, `parse_rtf` did not exist, and the document indexed as
        # empty.
        text = _rtf_to_text(content)
    return _pdf_to_markdown(text)


def _extract_csv(file_path: str) -> str:
    """Convert CSV to Markdown table."""
    import csv

    md_lines = ["# Data\n"]

    with open(file_path, encoding="utf-8") as f:
        reader = csv.reader(f)
        headers = next(reader, [])

        if headers:
            md_lines.append("| " + " | ".join(headers) + " |")
            md_lines.append("| " + " | ".join(["---"] * len(headers)) + " |")

            for row in reader:
                md_lines.append("| " + " | ".join(row) + " |")

    return "\n".join(md_lines)


def _extract_json(file_path: str) -> str:
    """Convert JSON to Markdown with structure."""
    import json

    with open(file_path, encoding="utf-8") as f:
        data = json.load(f)

    md_lines = ["# JSON Data\n"]

    if isinstance(data, dict):
        for key, value in data.items():
            md_lines.append(f"\n## {key}\n")
            md_lines.append(_json_value_to_markdown(value))
    elif isinstance(data, list):
        md_lines.append("\n## Items\n")
        for i, item in enumerate(data):
            md_lines.append(f"\n### Item {i + 1}\n")
            md_lines.append(_json_value_to_markdown(item))

    return "\n".join(md_lines)


def _json_value_to_markdown(value, indent=0) -> str:
    """Recursively convert JSON value to Markdown."""
    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            lines.append(f"**{k}**: {_json_value_to_markdown(v, indent + 1)}")
        return "\n".join(lines)
    elif isinstance(value, list):
        return "\n".join([f"- {item}" for item in value])
    else:
        return str(value)


def _extract_epub(file_path: str) -> str | None:
    """Extract text from an EPUB container: a zip of XHTML chapters.

    Done with the standard library: ``ebooklib`` is AGPL, and the standalone
    ``epub`` module was never installed, so the old import fell back to reading
    the zip bytes as text ("raw binary" — measured 2026-12-07, F17).
    """
    import html
    import zipfile

    try:
        with zipfile.ZipFile(file_path) as archive:
            parts: list[str] = []
            for name in archive.namelist():
                if not name.lower().endswith((".xhtml", ".html", ".htm")):
                    continue
                raw = archive.read(name).decode("utf-8", errors="ignore")
                raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
                text = re.sub(r"(?s)<[^>]+>", " ", raw)
                text = " ".join(html.unescape(text).split())
                if text and (not parts or parts[-1] != text):
                    parts.append(text)
            if not parts:
                return None
            return _pdf_to_markdown("\n\n".join(parts))
    except (zipfile.BadZipFile, OSError):
        return None


def _extract_plain_text(file_path: str) -> str:
    """Fallback: extract plain text from file."""
    with open(file_path, encoding="utf-8", errors="ignore") as f:
        return f.read()


def _enhance_markdown(content: str) -> str:
    """Enhance existing Markdown with structure."""
    lines = content.split("\n")
    enhanced = []

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Detect headers
        if line.isupper() and len(line) < 100:
            enhanced.append(f"## {line}")
        # Detect year patterns
        elif re.search(r"(19|20)\d{2}", line):
            enhanced.append(f"\n### {line}\n")
        else:
            enhanced.append(line)

    return "\n".join(enhanced)


def chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    """Split text into overlapping chunks of approximately chunk_size characters."""
    chunks = []
    i = 0
    while i < len(text):
        chunk = text[i : i + chunk_size]
        if chunk:
            chunks.append(chunk)
        i += chunk_size - overlap
    return chunks


def chunk_text_recursive(
    text: str, chunk_size: int = 500, overlap: int = 50, separators: list[str] | None = None
) -> list[str]:
    """Split text using recursive splitting strategy.

    Args:
        text: Input text to split
        chunk_size: Maximum chunk size in characters
        overlap: Overlap between chunks in characters
        separators: List of separators to try in order of priority
                   (default: paragraphs, sentences, words)

    Returns:
        List of text chunks
    """
    if separators is None:
        separators = [
            "\n\n",  # Double newline = paragraph break
            "\n",  # Single newline = line break
            ". ",  # Sentence boundary
            "; ",  # Semicolon clause
            ", ",  # Comma clause
            " ",  # Word boundary (fallback)
        ]

    def split_by_separator(text: str, sep: str) -> list[str]:
        if sep == " ":
            return text.split(sep)
        parts = text.split(sep)
        # Re-add separator to all parts except last
        return [parts[i] + sep if i < len(parts) - 1 else parts[i] for i in range(len(parts)) if parts[i]]

    def recursive_split(text: str, sep_index: int) -> list[str]:
        """Recursively split text until chunks are small enough."""
        if sep_index >= len(separators):
            # Final fallback: split by words
            words = text.split()
            chunks = []
            i = 0
            while i < len(words):
                chunk = " ".join(words[i : i + chunk_size])
                if chunk:
                    chunks.append(chunk)
                i += max(1, chunk_size - overlap)
            return chunks

        parts = split_by_separator(text, separators[sep_index])

        # If splitting produced too few parts, try next separator
        if len(parts) <= 1:
            return recursive_split(text, sep_index + 1)

        # If parts are small enough, use them
        small_enough = [p for p in parts if len(p) <= chunk_size]
        if len(small_enough) == len(parts):
            return parts

        # Otherwise, recursively split large parts
        chunks = []
        for part in parts:
            if len(part) <= chunk_size:
                chunks.append(part)
            else:
                chunks.extend(recursive_split(part, sep_index + 1))

        return chunks

    # Normalize text: normalize whitespace
    text = " ".join(text.split())

    # Handle empty or very short text
    if not text or len(text) <= chunk_size:
        return [text] if text else []

    chunks = recursive_split(text, 0)

    # Final pass: merge small chunks with neighbors and apply overlap
    merged: list = []
    for _i, chunk in enumerate(chunks):
        # Skip duplicates
        if merged and merged[-1] == chunk:
            continue

        # Merge with previous if both are small
        if merged and len(merged[-1]) + len(chunk) <= chunk_size:
            merged[-1] = merged[-1] + " " + chunk
        else:
            merged.append(chunk)

    return merged


_MONTH_RE = (
    r"(?:январ[ья]|феврал[ья]|март[а]?|апрел[ья]|ма[йя]|июн[ья]|июл[ья]|август[а]?|"
    r"сентябр[ья]|октябр[ья]|ноябр[ья]|декабр[ья]|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)"
)
# An entry starts with a date RANGE ("November 2023 — Company"); the closing
# line ("November 2023 City") has no dash and belongs to the same entry.
_ENTRY_START_RE = re.compile(rf"^(?:{_MONTH_RE}\s+)?(?:19|20)\d{{2}}\s*[—–-]", re.IGNORECASE)
_YEAR_RANGE_RE = re.compile(r"^(?:19|20)\d{2}\s*[—–-]\s*(?:(?:19|20)\d{2}|настоящее)", re.IGNORECASE)


def chunk_text_structured(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    """Split text on logical entries, not on arbitrary character counts.

    A resume entry ("November 2023 — Company / City / …") stays in one chunk, so
    a question like "how many jobs in this city" can be answered by
    counting blocks instead of guessing at a fragment boundary. Markdown
    headings and extraction markers ("###") become line breaks; a block that is
    still too large (a chat log, a long article) falls back to the recursive
    splitter. ``overlap`` only applies to that fallback — structured chunks are
    self-contained by design.
    """
    text = re.sub(r"[ \t]*#{2,6}[ \t]*", "\n", text)
    text = re.sub(r"\n{2,}", "\n", text)
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if not lines:
        return []

    blocks: list[tuple[bool, list[str]]] = []
    current: list[str] = []
    current_is_entry = False
    for line in lines:
        starts_entry = bool(_ENTRY_START_RE.match(line) or _YEAR_RANGE_RE.match(line))
        if starts_entry and current:
            blocks.append((current_is_entry, current))
            current = [line]
            current_is_entry = True
        else:
            current.append(line)
    if current:
        blocks.append((current_is_entry, current))

    chunks: list[str] = []
    buffer = ""
    for is_entry, block in blocks:
        block_text = " ".join(block)
        if len(block_text) > chunk_size:
            # A block that does not fit (a chat log, a long article) is split.
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.extend(chunk_text_recursive(block_text, chunk_size, overlap))
            continue
        # Two entries never share a chunk: counting "how many jobs" must not
        # require the model to count inside a fragment.
        if buffer and (is_entry or len(buffer) + len(block_text) + 1 > chunk_size):
            chunks.append(buffer)
            buffer = block_text
        else:
            buffer = f"{buffer} {block_text}".strip()
    if buffer:
        chunks.append(buffer)
    return chunks


def estimate_tokens(
    text: str, model_type: str = "multimodal", lang: str = "ru", token_chars: float | None = None
) -> int:
    """
    Estimate tokens based on characters per token with language and model-specific coefficients.

    Args:
        text: Input text to estimate
        model_type: Type of model ('multimodal', 'reasoning', 'embedding')
        lang: Language code ('ru', 'en')
        token_chars: Override coefficient (if None, uses predefined coefficients)

    Returns:
        Estimated token count
    """
    if not text:
        return 0

    # Prefer the real measured coefficient (median chars/token) when available;
    # it converges the heuristic onto the actual tokenizer used by the model.
    # Then the per-model coefficient, and only then an explicit override: the
    # override used to win, so every caller that passed the global TOKEN_CHARS=3
    # measured a reasoning prompt at 3 chars/token while the validator measured
    # it at 2.0 — a 43 604-character answer looked like 14 739 tokens to the
    # history budget and 21 803 to the final check, and the request was refused
    # as "too long" (measured 2026-12-07).
    calibrated = calibrate_token_chars(model_type, lang)
    if calibrated is not None:
        coeff = calibrated
    else:
        coeff = TOKEN_COEFFICIENTS.get(
            (model_type, lang), token_chars if token_chars is not None else 3.0
        )

    # Apply safety margin to estimation
    estimated = len(text) / coeff + 1
    return int(estimated)


def format_chunk_entry(
    source_label: str,
    filename: str,
    text: str,
    index: int = 0,
    citation_url: str = "",
) -> str:
    """One retrieved chunk as the model sees it.

    The cosine score used to be printed here. It costs a few tokens per chunk
    and invites the model to reason about a number it cannot interpret.
    """
    header = f"[{source_label}: {filename}]"
    if index:
        reference = f"[{index}]({citation_url})" if citation_url else f"[{index}]"
        header = f"{reference} {header}"
    return f"{header}\n{text}"


def format_rag_context(chunks: list[Any], source_label: str = "Source") -> str:
    """Number retrieved chunks and give each a safe in-app preview link.

    The URL carries only ids that were already returned by the caller's scoped
    retrieval; the client intercepts it and opens the user's document preview.
    """
    parts: list[str] = []
    for index, chunk in enumerate(chunks, 1):
        if isinstance(chunk, dict):
            filename = str(chunk.get("filename") or "?")
            text = str(chunk.get("text", chunk))
            doc_id = str(chunk.get("doc_id") or "")
            chunk_index = chunk.get("chunk_index")
        else:
            filename = "?"
            text = str(chunk)
            doc_id = ""
            chunk_index = None
        url = ""
        if doc_id and chunk_index is not None:
            url = (
                f"/api/documents/{quote(doc_id, safe='')}"
                f"?chunk={quote(str(chunk_index), safe='')}"
            )
        parts.append(format_chunk_entry(source_label, filename, text, index=index, citation_url=url))
    return "\n\n".join(parts)


def build_context_prompt(history: list[dict[str, str]], lang: str = "ru") -> str:
    """Format conversation history into a string.

    Timestamps are intentionally omitted: they add ~5 tokens of junk per
    message while the current time is already provided in the system prompt.
    """
    if not history:
        return ""
    lines = []
    for msg in history:
        role = "User" if msg["role"] == "user" else "Assistant"
        lines.append(f"{role}: {msg['content']}")
    return "\n".join(lines)


def validate_prompt_size(
    prompt: str, model_config: dict[str, Any], model_type: str = "multimodal", lang: str = "ru"
) -> tuple[bool, int, int]:
    """
    Validate that prompt fits within model's context window with safety margin.

    Returns:
        (is_valid, estimated_tokens, max_tokens)
    """
    if not model_config:
        return True, 0, 0

    max_context = model_config.get("context_length", 32768)
    estimated = estimate_tokens(prompt, model_type, lang)

    # Use 95% of context as hard limit
    hard_limit = int(max_context * 0.95)

    is_valid = estimated <= hard_limit
    return is_valid, estimated, max_context


def validate_session_ownership(session_id: str, user_id: str) -> bool:
    """
    Validate that a session belongs to the given user.

    Args:
        session_id: UUID of the session
        user_id: User login to validate against

    Returns:
        True if session exists and belongs to user, False otherwise
    """
    import uuid

    from .database import get_db

    # Validate UUID format first
    try:
        uuid.UUID(session_id, version=4)
    except (ValueError, AttributeError):
        return False

    # Check ownership
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT user_id FROM chat_sessions WHERE id = %s", (session_id,))
            row = c.fetchone()
            return row is not None and row["user_id"] == user_id
    except Exception:
        return False


def cancel_session_requests(session_id: str) -> int:
    """Cancel the queued/in-flight requests of one chat session (best effort).

    Called before the session rows are removed (web chat delete and public API
    session delete): a request left running keeps the GPU and the queue slot, and
    its answer lands in a chat that no longer exists.
    """
    if not session_id:
        return 0
    try:
        return int(current_flai_app().request_queue.cancel_session_tasks(session_id))
    except Exception as e:  # noqa: BLE001 — the delete itself must go on
        current_app.logger.warning(f"session cancel failed ({session_id}): {e}")
        return 0


def check_upload_quota(user_id: str, additional_bytes: int) -> str | None:
    """Check if user has exceeded upload storage quota. O(1) lookup.

    Args:
        user_id: User login
        additional_bytes: Size of the new upload in bytes

    Returns:
        Error message if quota exceeded, None if OK
    """
    from . import db

    # A per-user override (set from the admin Users tab) wins over the global
    # default for every upload path — documents, chat attachments, task media.
    max_bytes = db.get_user_storage_limit(user_id)
    if not max_bytes:
        max_bytes = int(current_app.config.get("MAX_UPLOAD_STORAGE_MB", 500)) * 1024 * 1024
    max_mb = max(1, max_bytes // (1024 * 1024))

    # O(1): read from SQLite counter instead of walking directory tree
    total_used = db.get_user_storage_usage(user_id)

    if total_used + additional_bytes > max_bytes:
        used_mb = total_used / (1024 * 1024)
        return gettext(  # type: ignore[no-any-return]
            "Storage quota exceeded: {used_mb:.0f}MB / {max_mb}MB used. Delete some files to free space."
        ).format(used_mb=used_mb, max_mb=max_mb)
    return None


def check_document_quota(user_id: str, excluded_doc_id: str | None = None, lang: str | None = None) -> str | None:
    """Check if user has exceeded document quota.

    Args:
        user_id: User login
        excluded_doc_id: Optional document id left out of both the count and the
            size sum. Callers that REPLACE a document (the crawl task
            re-crawling a saved domain) pass its id, so replacing it is not
            mistaken for uploading one more document.
        lang: Optional user language. Web callers inherit it from the request;
            queue workers (the crawl task) have no request context, so they pass
            the task language — without it gettext() raises and the broad
            exception handler below would silently disable the quota.

    Returns:
        Error message if quota exceeded, None if OK
    """
    from .database import get_db

    def _text(msgid: str, **params: Any) -> str:
        if lang:
            with force_locale(lang):
                return str(gettext(msgid).format(**params))
        return str(gettext(msgid).format(**params))

    max_docs = current_app.config.get("MAX_DOCUMENTS_PER_USER", 500)
    max_mb = current_app.config.get("MAX_DOCUMENTS_STORAGE_MB", 500)

    try:
        with get_db() as conn:
            c = conn.cursor()
            # Storage is charged on what the upload added: a document that
            # reused an already-stored blob costs its owner nothing, because
            # nobody can know in advance that the file exists (the first upload
            # paid for the bytes). Legacy rows with no blob are charged in full.
            quota_sum = (
                "COALESCE(SUM(CASE WHEN blob_sha256 IS NULL THEN file_size ELSE COALESCE(stored_bytes, 0) END), 0)"
            )
            if excluded_doc_id:
                c.execute(
                    f"SELECT COUNT(*), {quota_sum} FROM documents WHERE user_id = %s AND id <> %s",
                    (user_id, excluded_doc_id),
                )
            else:
                c.execute(
                    f"SELECT COUNT(*), {quota_sum} FROM documents WHERE user_id = %s",
                    (user_id,),
                )
            row = c.fetchone()
            count, total_bytes = row["count"], row["coalesce"]

            if count >= max_docs:
                return _text(
                    "Document quota exceeded: {count} / {max_docs} documents. Delete some to upload more.",
                    count=count,
                    max_docs=max_docs,
                )
            if total_bytes + 1 > max_mb * 1024 * 1024:
                return _text(
                    "Document storage quota exceeded: {used_mb:.0f}MB / {max_mb}MB used.",
                    used_mb=total_bytes / (1024 * 1024),
                    max_mb=max_mb,
                )
    except Exception:
        pass  # Don't block upload on DB errors

    return None


# ============================================================
# GGUF Models Cache in Database
# ============================================================

_gguf_models_cache = None


def init_gguf_cache_db():
    """Create gguf_models_cache table if not exists."""
    import logging

    logger = logging.getLogger(__name__)

    try:
        from .database import get_db

        with get_db() as conn:
            c = conn.cursor()
            c.execute("""
                CREATE TABLE IF NOT EXISTS gguf_models_cache (
                    model_name VARCHAR(255) PRIMARY KEY,
                    context_length INTEGER,
                    embedding_length INTEGER,
                    architecture VARCHAR(100),
                    block_count INTEGER,
                    expert_count INTEGER DEFAULT 0,
                    file_size_mb BIGINT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()

            for col in [
                "expert_count INTEGER DEFAULT 0",
                "head_count INTEGER",
                "head_count_kv INTEGER",
                "key_length INTEGER",
                "value_length INTEGER",
                "parameter_count BIGINT",
                "supports_mtp BOOLEAN DEFAULT NULL",
                # v12.7: the model's own name, used to tell a reranker from a
                # plain encoder (both are "bert"-architecture).
                "general_name VARCHAR(255)",
                # v13.9: hybrid attention keeps a KV cache on every Nth block only
                "full_attention_interval INTEGER",
            ]:
                try:
                    c.execute(f"ALTER TABLE gguf_models_cache ADD COLUMN IF NOT EXISTS {col}")
                    conn.commit()
                except Exception:
                    pass
        logger.info("Initialized gguf_models_cache table in database")
    except Exception as e:
        logger.warning(f"Could not create gguf_models_cache table: {e}")


def get_gguf_models_from_cache() -> dict[str, Any]:
    """Get GGUF models metadata from database cache.

    Returns:
        Dict mapping model_name -> metadata dict
    """
    import re

    from .database import get_db

    result = {}
    _numpy_re = re.compile(r"^\[\s*\d+(?:\s+\d+)*\s*\]$")
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                "SELECT model_name, context_length, embedding_length, architecture, general_name, block_count, expert_count, file_size_mb, head_count, head_count_kv, key_length, value_length, parameter_count, supports_mtp, full_attention_interval FROM gguf_models_cache"
            )
            for row in c.fetchall():
                arch = row["architecture"]
                if arch and _numpy_re.match(arch):
                    # Fix bad architecture stored as numpy array string e.g. "[113 119 101 110 51]"
                    try:
                        decoded = bytes(int(x) for x in arch.strip("[]").split()).decode("utf-8", errors="replace")
                        arch = decoded
                    except Exception:
                        pass
                result[row["model_name"]] = {
                    "context_length": row["context_length"],
                    "embedding_length": row["embedding_length"],
                    "architecture": arch,
                    "name": row["general_name"],
                    "block_count": row["block_count"],
                    "expert_count": row["expert_count"],
                    "file_size_mb": row["file_size_mb"],
                    "head_count": row["head_count"],
                    "head_count_kv": row["head_count_kv"],
                    "key_length": row["key_length"],
                    "value_length": row["value_length"],
                    "parameter_count": row["parameter_count"],
                    "supports_mtp": row["supports_mtp"],
                    "full_attention_interval": row["full_attention_interval"],
                }
    except Exception:
        pass
    return result


def save_gguf_model_to_cache(model_name: str, metadata: dict[str, Any]):
    """Save or update GGUF model metadata in database cache.

    Args:
        model_name: Name of the model (without .gguf extension)
        metadata: Dict with context_length, embedding_length, architecture, block_count, file_size_mb
    """
    from .database import get_db

    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute(
                """
                INSERT INTO gguf_models_cache (model_name, context_length, embedding_length, architecture, general_name, block_count, expert_count, file_size_mb, head_count, head_count_kv, key_length, value_length, parameter_count, supports_mtp, full_attention_interval, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (model_name) DO UPDATE SET
                    context_length = EXCLUDED.context_length,
                    embedding_length = EXCLUDED.embedding_length,
                    architecture = EXCLUDED.architecture,
                    general_name = EXCLUDED.general_name,
                    block_count = EXCLUDED.block_count,
                    expert_count = EXCLUDED.expert_count,
                    file_size_mb = EXCLUDED.file_size_mb,
                    head_count = EXCLUDED.head_count,
                    head_count_kv = EXCLUDED.head_count_kv,
                    key_length = EXCLUDED.key_length,
                    value_length = EXCLUDED.value_length,
                    parameter_count = EXCLUDED.parameter_count,
                    supports_mtp = EXCLUDED.supports_mtp,
                    full_attention_interval = EXCLUDED.full_attention_interval,
                    updated_at = CURRENT_TIMESTAMP
            """,
                (
                    model_name,
                    metadata.get("context_length"),
                    metadata.get("embedding_length"),
                    metadata.get("architecture"),
                    metadata.get("name"),
                    metadata.get("block_count"),
                    metadata.get("expert_count", 0),
                    metadata.get("file_size_mb"),
                    metadata.get("head_count"),
                    metadata.get("head_count_kv"),
                    metadata.get("key_length"),
                    metadata.get("value_length"),
                    metadata.get("parameter_count"),
                    metadata.get("supports_mtp", False),
                    metadata.get("full_attention_interval"),
                ),
            )
            conn.commit()
    except Exception:
        pass


def sync_gguf_models_cache(models_dir: str = "/models") -> dict[str, Any]:
    """Sync GGUF models metadata: compare files with DB, load missing from files.

    Args:
        models_dir: Directory containing GGUF model files

    Returns:
        Dict mapping model_name -> metadata dict (from cache or freshly scanned)
    """
    import glob
    import logging
    import re

    logger = logging.getLogger(__name__)

    # Ensure DB table exists with all required columns
    init_gguf_cache_db()

    # Get list of current .gguf files
    gguf_patterns = [
        os.path.join(models_dir, "*.gguf"),
        os.path.join(models_dir, "*", "*.gguf"),
    ]
    current_files = set()
    for pattern in gguf_patterns:
        for f in glob.glob(pattern, recursive=True):
            name = os.path.basename(f)
            if name.endswith(".gguf"):
                current_files.add(name[:-5])  # Remove .gguf

    # Get cached metadata
    cached = get_gguf_models_from_cache()

    # Detect and fix bad architecture values (numpy array string like "[113 119 101 110 51]")
    # caused by str() on numpy bytes array in a previous buggy version
    _numpy_re = re.compile(r"^\[\s*\d+(?:\s+\d+)*\s*\]$")
    for model_name in list(cached.keys()):
        arch = cached[model_name].get("architecture", "")
        if arch and _numpy_re.match(str(arch)):
            logger.warning(f"Detected bad architecture in cache for {model_name}: {arch!r}, will re-scan")
            del cached[model_name]

    # Patch models without supports_mtp (column was added after initial cache).
    # Instead of deleting from cache and re-scanning (GGUFReader is slow on large files),
    # just set supports_mtp=False. Correct values will be detected on next Refresh Models.
    for model_name in cached:
        if cached[model_name].get("supports_mtp") is None:
            logger.info(f"Model {model_name} missing supports_mtp, setting False (will re-scan on Refresh)")
            cached[model_name]["supports_mtp"] = False

    # Find models that need scanning (not in cache or missing from filesystem)
    missing_from_cache = current_files - set(cached.keys())
    models_to_scan = list(missing_from_cache)

    if models_to_scan:
        # Scan missing models from files
        for model_name in models_to_scan:
            # Find file path
            for pattern in gguf_patterns:
                for f in glob.glob(pattern, recursive=True):
                    if os.path.basename(f) == model_name + ".gguf":
                        # Scan from file. Initialize scanned BEFORE the try:
                        # GGUFReader may fail on files with unknown quant types
                        # (e.g. PrismML ternary dtype 42) - the model must still
                        # land in the cache with size-only metadata.
                        scanned: dict[str, Any] = {
                            "context_length": None,
                            "embedding_length": None,
                            "architecture": None,
                            "name": None,
                            "block_count": None,
                            "expert_count": None,
                            "head_count": None,
                            "head_count_kv": None,
                            "key_length": None,
                            "value_length": None,
                            "parameter_count": None,
                            "supports_mtp": False,
                            "full_attention_interval": None,
                            "file_size_mb": os.path.getsize(f) / (1024 * 1024),
                        }
                        try:
                            from gguf import GGUFReader
                            from gguf.constants import GGML_QUANT_SIZES, GGMLQuantizationType

                            # Forward-compat: add unknown quant types so GGUFReader
                            # can at least parse KV metadata (architecture, context_length)
                            # even if it doesn't know the exact tensor data layout.
                            # The scanner only reads fields[], not tensor data.
                            for _dt in range(42, 64):
                                if _dt not in GGMLQuantizationType._value2member_map_:
                                    _m = int.__new__(GGMLQuantizationType, _dt)
                                    _m._name_ = f"UNKNOWN_{_dt}"
                                    _m._value_ = _dt
                                    GGMLQuantizationType._member_map_[_dt] = _m  # type: ignore[index]
                                    GGMLQuantizationType._value2member_map_[_dt] = _m
                                    GGML_QUANT_SIZES[_m] = (1, 1)

                            # _build_tensors() loads actual tensor data (requires correct
                            # block_size/type_size). We only need KV metadata from fields[],
                            # which is populated before _build_tensors runs. Patching it to
                            # a no-op avoids reshape failures on unknown quant types.
                            orig_build_tensors = GGUFReader._build_tensors
                            GGUFReader._build_tensors = lambda self, *a, **kw: None  # type: ignore[method-assign]
                            try:
                                reader = GGUFReader(f)
                            finally:
                                GGUFReader._build_tensors = orig_build_tensors  # type: ignore[method-assign]
                            fields = reader.fields
                            arch_prefix = None
                            for key in fields:
                                if key.endswith(".context_length") and scanned["context_length"] is None:
                                    val = _gguf_scalar(fields[key].parts[-1])
                                    if val is not None:
                                        scanned["context_length"] = int(val)  # type: ignore[assignment]
                                if key.endswith(".embedding_length") and scanned["embedding_length"] is None:
                                    val = _gguf_scalar(fields[key].parts[-1])
                                    if val is not None:
                                        scanned["embedding_length"] = int(val)  # type: ignore[assignment]
                                if key.endswith(".expert_count") and scanned["expert_count"] is None:
                                    val = _gguf_scalar(fields[key].parts[-1])
                                    if val is not None:
                                        scanned["expert_count"] = int(val)  # type: ignore[assignment]
                                if key.endswith(".block_count") and scanned["block_count"] is None:
                                    val = _gguf_scalar(fields[key].parts[-1])
                                    if val is not None:
                                        scanned["block_count"] = int(val)  # type: ignore[assignment]
                                if "general.parameter_count" in fields and scanned["parameter_count"] is None:
                                    val = _gguf_scalar(fields["general.parameter_count"].parts[-1])
                                    if val is not None:
                                        scanned["parameter_count"] = int(float(val))  # type: ignore[assignment]
                                if "general.name" in fields and not scanned["name"]:
                                    raw = _gguf_scalar(fields["general.name"].parts[-1])
                                    if isinstance(raw, (bytes, bytearray)):
                                        scanned["name"] = raw.decode("utf-8", errors="replace")
                                    else:
                                        scanned["name"] = str(raw)
                                if "general.architecture" in fields and not scanned["architecture"]:
                                    raw = _gguf_scalar(fields["general.architecture"].parts[-1])
                                    if isinstance(raw, (bytes, bytearray)):
                                        decoded = raw.decode("utf-8", errors="replace")
                                    else:
                                        decoded = str(raw)
                                    scanned["architecture"] = decoded  # type: ignore[assignment]
                                    arch_prefix = decoded
                                # KV cache related fields: head_count, head_count_kv, key_length, value_length
                                if arch_prefix:
                                    for suffix, field_name in [
                                        (".attention.head_count", "head_count"),
                                        (".attention.head_count_kv", "head_count_kv"),
                                        (".attention.key_length", "key_length"),
                                        (".attention.value_length", "value_length"),
                                        (".full_attention_interval", "full_attention_interval"),
                                    ]:
                                        lookup = f"{arch_prefix}{suffix}"
                                        if lookup in fields and scanned[field_name] is None:
                                            val = _gguf_scalar(fields[lookup].parts[-1])
                                            if val is not None:
                                                scanned[field_name] = int(val)  # type: ignore[assignment]
                                    # MTP: {arch}.nextn_predict_layers > 0 means model supports MTP
                                    mtp_key = f"{arch_prefix}.nextn_predict_layers"
                                    if mtp_key in fields:
                                        val = _gguf_scalar(fields[mtp_key].parts[-1])
                                        if val is not None and int(val) > 0:
                                            scanned["supports_mtp"] = True
                        except Exception as e:
                            logger.warning(f"GGUF metadata scan failed for {model_name}: {e}. Caching size-only entry.")
                        # Cache whatever we got (size-only if the reader failed)
                        # so the admin panel lists the file with unknown tier
                        # instead of "metadata not found".
                        save_gguf_model_to_cache(model_name, scanned)
                        cached[model_name] = scanned
                        break

    return cached


def _invalidate_universal_candidates() -> None:
    """The universal-model list depends on the files on disk, not only on the
    GGUF cache: a downloaded or deleted projector changes it."""
    try:
        from app.universal_mode import invalidate_available_cache

        invalidate_available_cache()
    except Exception:
        pass


def remove_gguf_cache_entries(model_names) -> None:
    """Drop deleted model files from the gguf_models_cache, both in-memory and
    in the database table. Known no-ops are tolerated (files already gone)."""
    names = [str(n) for n in model_names if str(n)]
    if not names:
        return
    global _gguf_models_cache
    if _gguf_models_cache:
        seen_deleted = False
        for n in names:
            if _gguf_models_cache.pop(n, None) is not None:
                seen_deleted = True
        if seen_deleted and not _gguf_models_cache:
            _gguf_models_cache = None
    try:
        from .database import get_db

        placeholders = ", ".join(["%s"] * len(names))
        with get_db() as conn:
            c = conn.cursor()
            c.execute(f"DELETE FROM gguf_models_cache WHERE model_name IN ({placeholders})", names)
            conn.commit()
    except Exception:
        pass
    _invalidate_universal_candidates()


def get_gguf_models_cached(models_dir: str = "/models") -> dict[str, Any]:
    """Get cached GGUF models metadata (from DB or scanned at startup).

    Args:
        models_dir: Directory containing GGUF model files

    Returns:
        Dict mapping model_name -> metadata dict
    """
    global _gguf_models_cache

    if _gguf_models_cache is not None:
        # Defensive: check if any cached entry has bad architecture and re-sync if so
        import re

        _numpy_re = re.compile(r"^\[\s*\d+(?:\s+\d+)*\s*\]$")
        for meta in _gguf_models_cache.values():
            arch = meta.get("architecture", "")
            if arch and _numpy_re.match(arch):
                _gguf_models_cache = None
                break
        if _gguf_models_cache is not None:
            return _gguf_models_cache

    # Initialize DB table if not exists
    init_gguf_cache_db()

    # Sync with DB cache
    _gguf_models_cache = sync_gguf_models_cache(models_dir)

    return _gguf_models_cache


# Cache of resolved mmproj sizes per model_name (avoids repeated filesystem walks)
_mmproj_size_cache: dict[str, int] = {}


def get_mmproj_size_mb(model_name: str) -> int:
    """Return the file size of the mmproj (vision encoder) for a multimodal model.

    The mmproj file sits next to the main GGUF model and is loaded fully into
    VRAM by llama-server (no partial offload is configured), so VRAM estimates
    for the multimodal module must account for it.

    Reuses the existing path resolution from LlamaSwapConfigGenerator
    (get_model_path + get_mmproj_path) as the single source of truth instead of
    duplicating the filesystem search logic.

    Args:
        model_name: Model name from model_configs (may or may not have .gguf).

    Returns:
        Size of the mmproj file in MiB, or 0 if no mmproj is present.
    """
    if not model_name:
        return 0
    key = model_name.replace(".gguf", "")
    if key in _mmproj_size_cache:
        return _mmproj_size_cache[key]

    size_mb = 0
    try:
        from app.llama_swap_config import LlamaSwapConfigGenerator

        gen = LlamaSwapConfigGenerator()
        model_path = gen.get_model_path("multimodal", model_name)
        if model_path:
            mmproj_path = gen.get_mmproj_path("multimodal", model_path, key)
            if mmproj_path and os.path.exists(mmproj_path):
                size_mb = int(os.path.getsize(mmproj_path) / (1024 * 1024))
    except Exception:
        size_mb = 0

    _mmproj_size_cache[key] = size_mb
    return size_mb


# ── i18n markers for pybabel extract (used by translate_sd_error) ──
def _sd_error_translation_markers() -> None:
    """Placeholder — never called. Marks SD error strings for pybabel extraction."""
    gettext("Image generation failed. Try again later.")
    gettext("Image generation produced empty output.")
    gettext("Image generation error. Check logs for details.")
    gettext("Image editing failed. Try again later.")
    gettext("Image editing produced empty output.")
    gettext("No editing instructions provided.")
    gettext("No source image provided.")
    gettext("Image generation timed out. Try again later.")
    gettext("Image editing timed out. Try again later.")


def _table_row_as_text(match):
    """Read a markdown table row as a list: "a | b" becomes "a, b"."""
    cells = [cell.strip() for cell in match.group(1).split("|")]
    return ", ".join(cell for cell in cells if cell)


def clean_markdown_for_tts(text: str) -> str:
    """Strip markdown formatting from text before TTS synthesis.

    Removes common markdown constructs (bold, italic, code, links, images,
    headings, quotes, lists, tables, footnotes, URLs) leaving only the text
    content for natural speech synthesis.

    Args:
        text: Input text that may contain markdown formatting.

    Returns:
        Clean text with markdown removed, suitable for TTS. It can be empty when
        the input carried nothing but code or images; the caller must not send
        that to the synthesizer.
    """
    if not text:
        return text

    # 0. HTML entities — decode first, so the rules below see real characters.
    #    &nbsp; becomes a non-breaking space, which a synthesizer reads as a
    #    word boundary only in some voices; a plain space is what we mean.
    text = html.unescape(text).replace("\xa0", " ")
    # 1. Fenced code blocks — remove entirely. An unterminated fence is a chunk a
    #    sentence boundary cut in half; the rest of it is code either way.
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"~~~[\s\S]*?~~~", "", text)
    text = re.sub(r"(?:```|~~~)[\s\S]*$", "", text)
    # 2. Indented code blocks. A list item at that indent is content, not code.
    text = re.sub(r"^(?: {4,}|\t)(?![-*+] |\d+[.)] )\S.*$", "", text, flags=re.MULTILINE)
    # 3. Inline code — keep the content, whatever number of backticks delimits it
    #    (``a ` b`` holds a backtick inside, so the delimiter count must match).
    text = re.sub(r"(`+)(.+?)\1", r"\2", text)
    # 4. Tables — drop the alignment row, read the data rows as a list.
    text = re.sub(r"^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[ \t]*\|(.+)\|[ \t]*$", _table_row_as_text, text, flags=re.MULTILINE)
    # 5. Task lists — the checkbox is markup, so the marker goes with it.
    text = re.sub(r"^\s*[-*+]\s+\[[ xX]\]\s+", "", text, flags=re.MULTILINE)
    # 6. Footnote references — keep the label.
    text = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", text)
    # 7. Images — remove entirely
    text = re.sub(r"!\[.*?\]\(.*?\)", "", text)
    # 8. Links — keep only display text
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    # 9. Auto-links <url> — remove
    text = re.sub(r"<https?://[^>]+>", "", text)
    # 9b. Bare URLs — a URL read aloud is noise, not content.
    text = re.sub(r"https?://\S+", "", text)
    # 10. Bold-italic ***...*** — before ** and *
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    # 11. Bold **...**
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    # 12. Italic *...*
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    # 12b. Strip orphaned ** adjacent to letters
    #     (survives after sentence-split fragments such as "**AB. / CD**")
    text = re.sub(r"(?<=[a-zA-Zа-яА-ЯёЁ])\*\*|\*\*(?=[a-zA-Zа-яА-ЯёЁ])", "", text)
    # 13. Underline-bold __...__ (word-boundary guarded)
    text = re.sub(r"\b__(.+?)__\b", r"\1", text)
    # 14. Underline-italic _..._ (word-boundary guarded)
    text = re.sub(r"\b_(.+?)_\b", r"\1", text)
    # 15. Strikethrough ~~...~~
    text = re.sub(r"~~(.+?)~~", r"\1", text)
    # 16. HTML tags
    text = re.sub(r"</?[^>]+>", "", text)
    # 17. Headings
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # 18. Blockquotes
    text = re.sub(r"^>\s+", "", text, flags=re.MULTILINE)
    # 19. Unordered lists (-, *, +)
    text = re.sub(r"^[\s]*[-*+]\s+", "", text, flags=re.MULTILINE)
    # 20. Ordered lists (1., 1), etc.)
    text = re.sub(r"^[\s]*\d+[.)]\s+", "", text, flags=re.MULTILINE)
    # 21. Thematic breaks (---, ***, ___)
    text = re.sub(r"^[\s]*[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    # 22. Collapse multiple newlines
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 23. Collapse multiple spaces/tabs
    text = re.sub(r"[ \t]+", " ", text)
    # 24. Trim leading/trailing whitespace
    text = text.strip()

    return text
