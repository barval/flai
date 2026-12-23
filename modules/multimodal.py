# modules/multimodal.py
import base64
import json
import logging
import os
import re
from collections.abc import Generator
from io import BytesIO
from typing import Any

from PIL import Image

from app.db import get_session_text_history
from app.llamacpp_client import LlamaCppClient
from app.mixins import TranslationMixin
from app.utils import build_context_prompt, estimate_tokens, format_prompt
from modules.base import get_style_instruction, response_language_name

_JSON_OBJECT_RE = re.compile(r"\{\{\{[\s\S]*?\}\}\}|\{[\s\S]*\}")


class ModelResponseError(Exception):
    """Model response could not be parsed; carries a user-facing message."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


class MultimodalModule(TranslationMixin):
    """Module for multimodal model (image processing)."""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.llamacpp = LlamaCppClient(app)
        self.available = self.llamacpp.available
        self.image_settings = {}
        self.token_chars = 3
        self.context_history_percent = 75
        if app:
            self.init_app(app)

    def init_app(self, app):
        """Initialize module with Flask app."""
        self.app = app
        self.llamacpp.init_app(app)
        self.available = self.llamacpp.available

        self.image_settings = {
            "max_width": app.config.get("MAX_IMAGE_WIDTH", 3840),
            "max_height": app.config.get("MAX_IMAGE_HEIGHT", 2160),
            "max_size_mb": app.config.get("MAX_IMAGE_SIZE_MB", 5),
            "max_size_bytes": app.config.get("MAX_IMAGE_SIZE_MB", 5) * 1024 * 1024,
            "supported_mimetypes": {
                "image/jpeg",
                "image/jpg",
                "image/jpe",
                "image/png",
                "image/bmp",
                "image/x-ms-bmp",
                "image/webp",
                "image/tiff",
                "image/tif",
                "image/gif",
                # These pass the mimetype check but are rejected by the
                # llama.cpp format check below (stb_image cannot decode them).
                "image/heic",
                "image/heif",
                "image/avif",
            },
            "supported_extensions": {
                ".jpg",
                ".jpeg",
                ".jpe",
                ".png",
                ".bmp",
                ".webp",
                ".tif",
                ".tiff",
                ".heic",
                ".heif",
                ".avif",
            },
        }

        self.token_chars = app.config.get("TOKEN_CHARS", 3)
        self.context_history_percent = app.config.get("CONTEXT_HISTORY_PERCENT", 75)

        if self.available:
            self.logger.info("MultimodalModule initialized and available.")
        else:
            self.logger.warning("MultimodalModule initialized, but multimodal model unavailable")

    def _get_model_config(self) -> dict[str, Any] | None:
        """Retrieve multimodal model configuration."""
        from app.model_config import get_model_config

        return get_model_config("multimodal")  # type: ignore[no-any-return]

    # Formats that llama.cpp (stb_image) can decode natively.
    # Mirrors the set in app/utils.py:convert_to_supported_format_if_needed.
    LLAMACPP_SUPPORTED_FORMATS = {"JPEG", "PNG", "BMP", "GIF", "TIFF"}

    def validate_image(
        self, file_data: str, file_type: str, file_name: str, file_size: int, lang: str = "ru"
    ) -> tuple[bool, str | None]:
        """Validate image against requirements."""
        if file_size > self.image_settings["max_size_bytes"]:
            template = self._("Maximum file size {max_size} MB", lang)
            return False, template.format(max_size=self.image_settings["max_size_mb"])

        if file_type not in self.image_settings["supported_mimetypes"]:
            ext = os.path.splitext(file_name)[1].lower()
            if ext not in self.image_settings["supported_extensions"]:
                return False, self._("Unsupported file type", lang)

        try:
            image_bytes = base64.b64decode(file_data)
            img = Image.open(BytesIO(image_bytes))
            width, height = img.size

            if width > self.image_settings["max_width"] or height > self.image_settings["max_height"]:
                template = self._("Maximum resolution {max_width}x{max_height}", lang)
                return False, template.format(
                    max_width=self.image_settings["max_width"], max_height=self.image_settings["max_height"]
                )

            # Reject formats that llama.cpp (stb_image) cannot decode natively
            # (HEIC, AVIF, WEBP, etc.). The caller can either convert the image
            # or upload a JPEG/PNG instead. Only check when the format is known.
            if img.format and img.format not in self.LLAMACPP_SUPPORTED_FORMATS:
                return False, self._(
                    "Image format {format} is not supported by multimodal model. Convert to JPEG or PNG.",
                    lang,
                    format=img.format,
                )

            return True, None
        except Exception as e:
            self.logger.error(f"Error validating image: {str(e)}")
            return False, self._("Could not process image file", lang)

    # --- Context handling ---
    def _estimate_tokens(self, text: str, lang: str = "ru") -> int:
        # The model type used to be omitted and the configured chars/token was
        # passed in its place, so the per-model coefficient never applied.
        return estimate_tokens(text, "multimodal", lang)

    def _build_context_prompt(self, history: list[dict[str, str]], lang: str = "ru") -> str:
        return build_context_prompt(history, lang)

    def _get_context_for_model(self, session_id: str, current_query: str, lang: str = "ru") -> str:
        """Retrieve text-only history for multimodal model."""
        if not session_id:
            return ""

        model_config = self._get_model_config()
        if not model_config:
            return ""
        max_context_tokens = model_config.get("context_length", 32768)
        available_tokens = int(max_context_tokens * (self.context_history_percent / 100.0))

        overhead = 500
        query_tokens = self._estimate_tokens(current_query, lang)
        remaining_for_history = available_tokens - query_tokens - overhead
        if remaining_for_history <= 0:
            return ""

        history_msgs = get_session_text_history(
            session_id, remaining_for_history, model_type="multimodal", lang=lang
        )
        return self._build_context_prompt(history_msgs, lang)

    def _prepare_image_prompt(
        self,
        user_text: str,
        current_time_str: str,
        lang: str,
        session_id: str | None,
        response_style: str,
        mode: str = "chat",
    ) -> str | None:
        """Build the prompt text for image processing. Returns None on error.

        ``mode="camera"`` answers a question about a surveillance snapshot and is
        deliberately not the image-chat classifier: that template asks the model
        to choose between describing and editing, so a vague question ("how are
        things in the office") came back as ``[-IMAGE-EDIT-] <question>`` and the
        camera path saved the marker as the answer. The camera never edits or
        generates anything.
        """
        response_language = response_language_name(lang)
        style_instruction = get_style_instruction(lang, response_style)

        if mode == "camera":
            prompt = format_prompt(
                "camera_question.template",
                {
                    "current_time_str": current_time_str,
                    "user_query": user_text,
                    "response_language": response_language,
                    "response_style": style_instruction,
                },
                lang=lang,
            )
            if not prompt:
                self.logger.error("Failed to load the camera question template")
            return prompt

        if mode == "view":
            prompt = format_prompt(
                "view_image.template",
                {
                    "current_time_str": current_time_str,
                    "user_query": user_text,
                    "response_language": response_language,
                    "response_style": style_instruction,
                },
                lang=lang,
            )
            if not prompt:
                self.logger.error("Failed to load the view image template")
            return prompt

        context_str = self._get_context_for_model(session_id, user_text, lang)  # type: ignore[arg-type]

        if user_text.strip():
            prompt = format_prompt(
                "image_text.template",
                {
                    "current_time_str": current_time_str,
                    "user_query": user_text,
                    "response_language": response_language,
                    "conversation_history": context_str,
                    "response_style": style_instruction,
                },
                lang=lang,
            )
        else:
            prompt = format_prompt(
                "image.template",
                {
                    "current_time_str": current_time_str,
                    "response_language": response_language,
                    "conversation_history": context_str,
                    "response_style": style_instruction,
                },
                lang=lang,
            )

        if not prompt:
            self.logger.error("Failed to load image prompt template")
        return prompt

    def process_image_with_text(
        self,
        image_data: str,
        user_text: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
        mode: str = "chat",
    ) -> tuple[str | None, str | None]:
        """Process image with text, including conversation history.

        ``mode="camera"`` answers about a snapshot instead of classifying an
        image-chat request; ``mode="view"`` answers a follow-up question about
        an image already present in the conversation; see
        ``_prepare_image_prompt``.
        """
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        prompt = self._prepare_image_prompt(
            user_text, current_time_str, lang, session_id, response_style, mode=mode
        )
        if not prompt:
            return None, self._("Error loading prompt template", lang)

        if not image_data or not image_data.strip():
            # No image to attach (multi-image fallback final step): answer from
            # the collected text descriptions only. A data-URL built from an
            # empty payload would make llama-server reject the request with
            # HTTP 400 "Failed to load image or audio file".
            messages = [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
            response = self._call_multimodal(messages, lang)
        else:
            converted_data, _ = self._ensure_llamacpp_compatible(image_data)
            response = self.llamacpp.chat_with_image(
                text=prompt, image_base64=converted_data, model_type="multimodal", lang=lang
            )
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100] if response else 'None'}")
            return None, self._("GPU memory unavailable. Please try again.", lang)
        return response, None

    def process_images_with_text(
        self,
        images: list[str],
        user_text: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
    ) -> tuple[str | None, str | None]:
        """Process SEVERAL images with text in one multimodal call (compare,
        group questions). The caller is responsible for the fallback path when
        this fails — here we only report the error back."""
        if not images:
            return None, self._("Error loading prompt template", lang)
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        prompt = self._prepare_image_prompt(user_text, current_time_str, lang, session_id, response_style)
        if not prompt:
            return None, self._("Error loading prompt template", lang)

        converted = [self._ensure_llamacpp_compatible(data)[0] for data in images]
        response = self.llamacpp.chat_with_images(text=prompt, images=converted, model_type="multimodal", lang=lang)
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100] if response else 'None'}")
            return None, self._("GPU memory unavailable. Please try again.", lang)
        return response, None

    def describe_images_for_context(
        self, images: list[str], lang: str = "ru"
    ) -> list[tuple[str, str | None, str | None]]:
        """Describe each image one by one for the multi-image fallback path.

        Returns a list of (image_data, description, error) tuples in input
        order; errors are collected instead of aborting the batch."""
        results: list[tuple[str, str | None, str | None]] = []
        for data in images:
            description, error = self.describe_image_for_rlm(data, lang)
            results.append((data, description, error))
        return results

    def describe_image_for_rlm(
        self, image_data: str, lang: str = "ru", template: str = "rlm_image.template"
    ) -> tuple[str | None, str | None]:
        """Produce a maximally detailed text description of an image for the RLM
        deep-analysis pipeline. The description is treated as a corpus document.

        ``template`` lets the task verifier request the structured content
        description (``task_describe_image.template``) instead of the RLM one
        while keeping this single multimodal call path.
        """
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        prompt = format_prompt(
            template,
            {"response_language": response_language_name(lang)},
            lang=lang,
        )
        if not prompt:
            return None, self._("Error loading prompt template", lang)

        converted_data, _ = self._ensure_llamacpp_compatible(image_data)
        response = self.llamacpp.chat_with_image(
            text=prompt, image_base64=converted_data, model_type="multimodal", lang=lang
        )
        if self._is_vram_error(response):
            self.logger.warning(
                f"Multimodal returned VRAM error while describing RLM image: {response[:100] if response else 'None'}"
            )
            return None, self._("GPU memory unavailable. Try again in a moment.", lang)
        if not response or not response.strip():
            return None, self._("Multimodal model returned an empty description", lang)
        return response.strip(), None

    def process_image_with_text_stream(
        self,
        image_data: str,
        user_text: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
        mode: str = "chat",
    ) -> Generator[str]:
        """Stream multimodal response for image+text, token by token.

        ``mode="camera"`` streams an answer about a snapshot; see
        ``_prepare_image_prompt``.
        """
        if not self.check_availability():
            yield "⚠️ " + self._("Multimodal model unavailable", lang)
            return

        prompt = self._prepare_image_prompt(
            user_text, current_time_str, lang, session_id, response_style, mode=mode
        )
        if not prompt:
            yield "⚠️ " + self._("Error loading prompt template", lang)
            return

        converted_data, _ = self._ensure_llamacpp_compatible(image_data)
        yield from self.llamacpp.chat_with_image_stream(
            text=prompt, image_base64=converted_data, model_type="multimodal", lang=lang
        )

    def process_images_with_text_stream(
        self,
        images: list[str],
        user_text: str,
        current_time_str: str,
        lang: str = "ru",
        session_id: str | None = None,
        response_style: str = "neutral",
    ) -> Generator[str]:
        """Stream multimodal response for SEVERAL images + text, token by token."""
        if not self.check_availability():
            yield "⚠️ " + self._("Multimodal model unavailable", lang)
            return

        prompt = self._prepare_image_prompt(user_text, current_time_str, lang, session_id, response_style)
        if not prompt:
            yield "⚠️ " + self._("Error loading prompt template", lang)
            return

        converted = [self._ensure_llamacpp_compatible(data)[0] for data in images]
        yield from self.llamacpp.chat_with_images_stream(
            text=prompt, images=converted, model_type="multimodal", lang=lang
        )

    def _ensure_llamacpp_compatible(self, image_data: str) -> tuple[str, bool]:
        """Convert image to JPEG if its format is not supported by llama.cpp (stb_image).

        Returns (image_data, was_converted). Falls back to original data on any error.
        """
        from app.utils import convert_to_supported_format_if_needed

        try:
            converted_data, _new_type, _new_name, was_converted = convert_to_supported_format_if_needed(
                image_data, "image/jpeg", "uploaded.jpg"
            )
            if was_converted:
                self.logger.info("Image auto-converted to JPEG for llama.cpp compatibility")
            return converted_data, was_converted
        except Exception as e:
            self.logger.warning(f"_ensure_llamacpp_compatible failed: {e}")
            return image_data, False

    def generate_image_params(
        self, user_query: str, lang: str = "ru", response_style: str = "neutral"
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Generate parameters for image creation.
        Chooses the prompt template based on SD_MODEL_TYPE config.
        """
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        # Select template based on SD_MODEL_TYPE
        sd_model_type = self.app.config.get("SD_MODEL_TYPE", "z_image_turbo")
        template_name = f"create_image_{sd_model_type}.template"

        create_prompt = format_prompt(
            template_name,
            {
                "image_query": user_query,
                "response_style": "",
            },
            lang=lang,
        )

        if not create_prompt:
            return None, self._("Error loading prompt template", lang)

        messages = [
            {
                "role": "system",
                "content": "You are an image generation parameter generator. Always respond with valid JSON only, no explanations.",
            },
            {"role": "user", "content": create_prompt},
        ]

        response = self._call_multimodal(messages, lang=lang, temperature=0)

        self.logger.info(f"Multimodal model response for parameter generation: {response[:500]}")

        # Check for VRAM error before parsing JSON
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100]}")
            return None, self._("GPU memory unavailable. Please try again.", lang)

        try:
            prompt_data = self._parse_model_json(response, lang, "prompt_data")
        except ModelResponseError as e:
            return None, e.user_message

        # Ensure prompt exists
        if "prompt" not in prompt_data or not prompt_data["prompt"].strip():
            prompt_data["prompt"] = user_query
            self.logger.warning(f"No prompt in response, using original query: {user_query}")
        if "negative_prompt" not in prompt_data:
            prompt_data["negative_prompt"] = ""

        return prompt_data, None

    def _video_backend(self) -> str:
        """Active video backend name (``ltx`` or ``wan``)."""
        from modules.video import BACKEND_LTX, VIDEO_BACKENDS

        backend = str(self.app.config.get("VIDEO_BACKEND", BACKEND_LTX)).strip().lower()
        return backend if backend in VIDEO_BACKENDS else BACKEND_LTX

    def _video_defaults(self) -> dict[str, Any]:
        """Default clip parameters for the active backend."""
        from modules.video import LTX_DEFAULT_PARAMS, WAN_DEFAULT_PARAMS

        return dict(WAN_DEFAULT_PARAMS if self._video_backend() == "wan" else LTX_DEFAULT_PARAMS)

    def _video_template_vars(self, lang: str) -> dict[str, Any]:
        """Backend-specific values for the video prompt templates.

        Wan 2.2 5B works on 4n+1 frames and steps in 32-pixel multiples, and it
        was trained for 5-second clips — the model must ask for 121 frames at
        832×480, not LTX's 240 at 768×512.
        """
        defaults = self._video_defaults()
        if self._video_backend() == "wan":
            resolutions = {"square": "640×640", "landscape": "832×480", "portrait": "480×832"}
            model_name = "Wan 2.2 TI2V 5B"
            frames_rule = self._(
                "121 (≈5 seconds at 24 fps), 81 (≈3 seconds), 49 (≈2 seconds)", lang
            )
        else:
            resolutions = {"square": "512×512", "landscape": "768×512", "portrait": "512×768"}
            model_name = "LTX-Video 2B"
            frames_rule = self._("240 (≈10 seconds at 24 fps), 120 (≈5 seconds)", lang)
        return {
            "video_model": model_name,
            "video_res_square": resolutions["square"],
            "video_res_landscape": resolutions["landscape"],
            "video_res_portrait": resolutions["portrait"],
            "video_default_res": f"{defaults['width']}×{defaults['height']}",
            "video_frames_rule": frames_rule,
            "video_fps": str(defaults["frame_rate"]),
            "video_default_width": str(defaults["width"]),
            "video_default_height": str(defaults["height"]),
            "video_default_frames": str(defaults["num_frames"]),
        }

    def generate_video_params(
        self, user_query: str, lang: str = "ru", response_style: str = "neutral"
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Generate parameters for video creation via LTX-Video."""
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        create_prompt = format_prompt(
            "create_video.template",
            {
                "video_query": user_query,
                "response_style": "",
                **self._video_template_vars(lang),
            },
            lang=lang,
        )

        if not create_prompt:
            return None, self._("Error loading prompt template", lang)

        messages = [
            {
                "role": "system",
                "content": "You are a video generation parameter generator. Always respond with valid JSON only, no explanations.",
            },
            {"role": "user", "content": create_prompt},
        ]

        response = self._call_multimodal(messages, lang=lang, temperature=0)
        self.logger.info(f"Multimodal model video param response: {response[:500]}")

        # Check for VRAM error before parsing JSON
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100]}")
            return None, self._("GPU memory unavailable. Please try again.", lang)

        try:
            prompt_data = self._parse_model_json(response, lang, "video prompt_data")
        except ModelResponseError as e:
            return None, e.user_message

        # Warn if generated params are oversized for current VRAM.
        # Heuristic: total pixels × frames vs available VRAM.
        # 240 frames at 768×512 (92 weight) on 6 GB+ free = OK (default).
        # Triggers only for extreme requests (e.g. 1000+ frames at 4K).
        try:
            from app.resource_manager import get_resource_manager

            free = get_resource_manager().hardware.available_vram_mb
        except Exception:
            free = 0
        if isinstance(free, int) and free > 0:
            w = int(prompt_data.get("width", 768))
            h = int(prompt_data.get("height", 512))
            nf = int(prompt_data.get("num_frames", 240))
            weight = (w * h * nf) / 1_000_000
            if weight > free * 10:
                self.logger.warning(
                    f"Video params oversized: {w}×{h}×{nf}f ({weight:.1f}M px·frames) "
                    f"for {free}MB free VRAM. May trigger OOM. Consider reducing num_frames."
                )

        self._apply_video_param_defaults(prompt_data, user_query)

        return prompt_data, None

    def generate_video_music(self, user_query: str, lang: str = "ru") -> dict[str, Any]:
        """Decide whether the request asks for a soundtrack and describe it.

        A separate call with its own template on purpose: the visual prompt never
        reaches this model and the music prompt never reaches the video model.
        One JSON answer carrying both fields was measured to bleed — the visual
        half gained "music playing" and the music half described the scene, which
        makes ACE-Step narrate the clip instead of scoring it.

        Music is optional: any failure answers ``music: false`` so a clip is never
        lost to the soundtrack.
        """
        empty = {"music": False, "music_prompt": ""}
        if not self.check_availability():
            return empty

        prompt = format_prompt("create_video_music.template", {"video_query": user_query}, lang=lang)
        if not prompt:
            self.logger.warning("create_video_music.template is missing — no soundtrack")
            return empty

        messages = [
            {
                "role": "system",
                "content": "You decide on a soundtrack. Always respond with valid JSON only, no explanations.",
            },
            {"role": "user", "content": prompt},
        ]
        response = self._call_multimodal(messages, lang=lang, temperature=0)
        if self._is_vram_error(response):
            self.logger.warning("Video music decision failed: VRAM error")
            return empty
        try:
            data = self._parse_model_json(response, lang, "video music_prompt")
        except ModelResponseError as exc:
            self.logger.warning(f"Video music decision unparsable: {exc.user_message}")
            return empty
        if not isinstance(data, dict) or not data.get("music"):
            return empty
        music_prompt = str(data.get("music_prompt") or "").strip()
        if not music_prompt:
            return empty
        return {"music": True, "music_prompt": music_prompt}

    def generate_video_params_from_image(
        self, user_query: str, image_base64: str, lang: str = "ru", response_style: str = "neutral"
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Generate parameters for video creation from image + text."""
        if not self.check_availability():
            return None, self._("Multimodal model unavailable", lang)

        create_prompt = format_prompt(
            "create_video_from_image.template",
            {
                "video_query": user_query,
                "response_style": "",
                **self._video_template_vars(lang),
            },
            lang=lang,
        )

        if not create_prompt:
            return None, self._("Error loading prompt template", lang)

        response = self.llamacpp.chat_with_image(
            text=create_prompt, image_base64=image_base64, model_type="multimodal", lang=lang
        )
        self.logger.info(f"Multimodal model video-from-image param response: {response[:500]}")

        # Check for VRAM error before parsing JSON
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100]}")
            return None, self._("GPU memory unavailable. Please try again.", lang)

        try:
            prompt_data = self._parse_model_json(response, lang, "video-from-image prompt_data")
        except ModelResponseError as e:
            return None, e.user_message

        self._apply_video_param_defaults(prompt_data, user_query)

        # Override width/height to match source image aspect ratio
        try:
            img = Image.open(BytesIO(base64.b64decode(image_base64)))
            w, h = img.size
            aspect = w / h
            if self._video_backend() == "wan":
                landscape, portrait, square = (832, 480), (480, 832), (640, 640)
            else:
                landscape, portrait, square = (768, 512), (512, 768), (512, 512)
            if aspect > 1.2:
                prompt_data["width"], prompt_data["height"] = landscape
            elif aspect < 0.8:
                prompt_data["width"], prompt_data["height"] = portrait
            else:
                prompt_data["width"], prompt_data["height"] = square
            self.logger.info(
                f"Video aspect ratio adjusted to match source image: "
                f"{w}x{h} (ratio={aspect:.2f}) → {prompt_data['width']}x{prompt_data['height']}"
            )
        except Exception as e:
            self.logger.warning(f"Failed to detect image aspect ratio: {e}")

        return prompt_data, None

    def _parse_model_json(self, response: str, lang: str, log_label: str) -> dict[str, Any]:
        """Extract the first JSON object from a model response.

        Tries triple-brace blocks first, then plain JSON. Raises
        ModelResponseError with a user-facing message on failure.
        """
        json_match = _JSON_OBJECT_RE.search(response)
        if not json_match:
            raise ModelResponseError(self._("Could not find JSON in model response", lang))
        try:
            data: dict[str, Any] = json.loads(json_match.group())
        except Exception as e:
            self.logger.error(f"JSON parsing error: {str(e)}")
            raise ModelResponseError(self._("JSON parsing error: {error}", lang, error=str(e))) from e
        self.logger.info(f"Parsed {log_label}: {data}")
        return data

    def _apply_video_param_defaults(self, prompt_data: dict[str, Any], user_query: str) -> None:
        """Fill missing video generation parameters with backend defaults."""
        if "prompt" not in prompt_data or not str(prompt_data.get("prompt", "")).strip():
            prompt_data["prompt"] = user_query
        for key, value in self._video_defaults().items():
            prompt_data.setdefault(key, value)

    def _call_multimodal(
        self, messages: list[dict[str, Any]], lang: str = "ru", temperature: float | None = None
    ) -> str:
        """Call multimodal model via llama.cpp client (delegates to LlamaCppClient).

        Parameter generation passes ``temperature=0``: that call INVENTS the
        size (``width``/``height``) and the step count, so at the model's
        configured temperature (0.7) the same request flipped between
        1024×1024 and 1536×1024 from run to run — and the whole task (both
        images and both videos) inherited whichever value came out.
        """
        # LlamaCppClient handles validation and configuration internally
        return self.llamacpp.chat(  # type: ignore[no-any-return]
            messages, model_type="multimodal", lang=lang, temperature=temperature
        )

    def _is_vram_error(self, response: str | None) -> bool:
        """Check if the model response is a VRAM error message instead of JSON."""
        if not response:
            return False
        indicators = ("GPU memory", "Память GPU", "недоступна", "недостаточно памяти")
        return any(ind in response for ind in indicators)

    def generate_edit_params(
        self, user_query: str, image_base64: str, lang: str = "ru", response_style: str = "neutral"
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Generate editing parameters for an existing image.
        Uses multimodal model to analyze the image + edit request.
        """
        # Re-check availability with logging
        avail = self.check_availability()
        self.logger.info(
            f"generate_edit_params: check_availability={avail}, llamacpp.available={self.llamacpp.available}"
        )
        if not avail:
            self.logger.warning("Multimodal model unavailable for edit request")
            return None, self._("Multimodal model unavailable", lang)

        edit_prompt = format_prompt(
            "create_image_edit.template",
            {
                "edit_query": user_query,
                "response_style": "",
            },
            lang=lang,
        )

        if not edit_prompt:
            return None, self._("Error loading prompt template", lang)

        response = self.llamacpp.chat_with_image(
            text=edit_prompt, image_base64=image_base64, model_type="multimodal", lang=lang
        )

        self.logger.info(f"Multimodal model edit response: {response[:500]}")

        # Check for VRAM error before parsing JSON
        if self._is_vram_error(response):
            self.logger.warning(f"Multimodal returned VRAM error: {response[:100]}")
            return None, self._("GPU memory unavailable. Please try again.", lang)

        try:
            edit_data = self._parse_model_json(response, lang, "edit params (raw)")
        except ModelResponseError as e:
            return None, e.user_message

        result = {
            "edit_prompt": edit_data.get("edit_prompt", user_query),
            "strength": float(edit_data.get("strength", 0.7)),
            "mask": edit_data.get("mask", ""),
            "preserve": edit_data.get("preserve", ""),
        }
        self.logger.info(f"Parsed edit params: {result}")
        return result, None

    def check_availability(self) -> bool:
        """Check module availability."""
        return self.llamacpp.check_availability()  # type: ignore[no-any-return]
