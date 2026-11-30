# modules/sd_cpp.py
"""
Module for image generation via stable-diffusion.cpp.

Uses sd-wrapper HTTP API (sd_wrapper.py running in sd container)
which calls sd-cli internally. The sd-server's OpenAI endpoint
doesn't properly use loaded models.
"""

import base64
import logging
import time
from datetime import datetime
from typing import Any

import requests

from app.mixins import TranslationMixin
from modules.base import wait_for_service


def _tone_scale(source_std: float, edited_std: float) -> float:
    """Per-channel contrast ratio, bounded so a flat area cannot explode."""
    if edited_std <= 1e-6:
        return 1.0
    return max(0.5, min(2.0, source_std / edited_std))


def _tone_lut(scale: float, offset: float) -> list[int]:
    return [max(0, min(255, int(round(scale * value + offset)))) for value in range(256)]


def _match_tone(source, edited, strength: float = 1.0):
    """Gently restore an edited image's exposure/contrast to its source.

    Flux.2 Klein drifts globally lighter and flatter (live measurement: mean
    RGB 151/119/122 → 187/159/151, contrast 47/46/56 → 42/45/43). A repair or
    polish edit must keep the source's lighting, so the luminance channel is
    pulled back to the source (``strength`` 1.0 = full correction). Only a
    significant drift is corrected; colours are untouched.
    """
    from PIL import Image, ImageStat

    edited = edited.convert("RGB")
    source = source.convert("RGB")
    if edited.size != source.size:
        edited = edited.resize(source.size, Image.Resampling.LANCZOS)
    src_y = source.convert("YCbCr")
    out_y = edited.convert("YCbCr")
    src_stat = ImageStat.Stat(src_y)
    out_stat = ImageStat.Stat(out_y)
    src_mean, src_std = src_stat.mean[0], src_stat.stddev[0]
    out_mean, out_std = out_stat.mean[0], out_stat.stddev[0]
    drift = out_mean - src_mean
    contrast_ratio = out_std / src_std if src_std > 1e-6 else 1.0
    if abs(drift) < 6 and contrast_ratio >= 0.9:
        return edited
    target_mean = out_mean + (src_mean - out_mean) * max(0.0, min(1.0, strength))
    target_std = out_std + (src_std - out_std) * max(0.0, min(1.0, strength))
    scale = _tone_scale(target_std, out_std)
    offset = target_mean - out_mean * scale
    y, cb, cr = out_y.split()
    return Image.merge("YCbCr", (y.point(_tone_lut(scale, offset)), cb, cr)).convert("RGB")


class SdCppModule(TranslationMixin):
    """Module for image generation via stable-diffusion.cpp sd-wrapper."""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.wrapper_url = None
        self.available = False
        self.timeout = 300
        self.multimodal_module = None

        if app:
            self.init_app(app)

    def init_app(self, app):
        """Initialize module with Flask app"""
        self.app = app
        # sd-wrapper runs on port 7861 in sd container
        self.wrapper_url = app.config.get("SD_WRAPPER_URL", "http://flai-sd:7861")
        self.timeout = app.config.get("SD_CPP_TIMEOUT", 300)
        self.model_type = app.config.get("SD_MODEL_TYPE", "z_image_turbo")

        self.default_width = app.config.get("SD_CPP_DEFAULT_WIDTH", 1024)
        self.default_height = app.config.get("SD_CPP_DEFAULT_HEIGHT", 1024)
        self.default_cfg_scale = app.config.get("SD_CPP_DEFAULT_CFG_SCALE", 1.0)
        self.default_steps = app.config.get("SD_CPP_DEFAULT_STEPS", 10)

        self.logger.info(
            f"SdCppModule initialized with wrapper URL: {self.wrapper_url}, "
            f"model_type: {self.model_type}, timeout: {self.timeout}s"
        )

        # Initial availability check with reduced retries (don't block startup)
        self.available = wait_for_service(
            self.check_availability,
            self.logger,
            "sd-wrapper",
            retries=1,
            delay=1,
        )

        if self.available:
            self.logger.info(f"SdCppModule initialized and available. Timeout: {self.timeout}s")
        else:
            self.logger.warning(
                f"SdCppModule initialized, but sd-wrapper unavailable ({self.wrapper_url}). Will retry on each request."
            )

    def set_multimodal_module(self, multimodal_module):
        """Set reference to multimodal module (for prompt generation)."""
        self.multimodal_module = multimodal_module

    def check_availability(self):
        """Check sd-wrapper availability."""
        if not self.wrapper_url:
            self.logger.error("SD_WRAPPER_URL not configured")
            return False

        try:
            response = requests.get(f"{self.wrapper_url.rstrip('/')}/health", timeout=5)
            if response.status_code == 200:
                self.available = True
                return True
            else:
                self.logger.warning(f"sd-wrapper returned status {response.status_code}")
                self.available = False
                return False
        except Exception as e:
            self.logger.error(f"Error connecting to sd-wrapper: {str(e)}")
            self.available = False
            return False

    @staticmethod
    def _estimate_sd_vram_mb(model_type: str) -> int:
        """Rough VRAM estimate for SD model in MB."""
        estimates = {
            "z_image_turbo": 6000,
            "flux-2-klein-4b": 8000,
        }
        return estimates.get(model_type, 8000)

    @staticmethod
    def _estimate_total_sd_vram(model_type: str, width: int, height: int, offload_level: int) -> int:
        """Estimate total VRAM needed: model weights + VAE decode buffer.

        Model weights are measured from sd-cli output at each offload level.
        VAE decode buffer scales linearly with output pixel area.
        """
        # Weights measured from sd-cli logs (stable-diffusion.cpp:1682)
        model_sizes = {
            "z_image_turbo": {"diffusion": 6273, "vae": 160, "text_encoder": 3555},
            "flux-2-klein-4b": {"diffusion": 4200, "vae": 321, "text_encoder": 3555},
        }
        sizes = model_sizes.get(model_type, {"diffusion": 6000, "vae": 160, "text_encoder": 3555})

        # VAE decode buffer: 6657 MB at 1024x1024 (measured on RTX 5060 Ti)
        base_vae_buffer = 6657
        pixel_ratio = (width * height) / (1024 * 1024)
        vae_buffer = int(base_vae_buffer * pixel_ratio)

        if offload_level == 0:
            model_vram = sizes["diffusion"] + sizes["vae"] + sizes["text_encoder"]
        elif offload_level == 1:
            model_vram = sizes["diffusion"] + sizes["vae"]
        else:
            model_vram = 0

        return model_vram + vae_buffer

    def _choose_start_offload_level(self, rm, width: int, height: int) -> int:
        """Choose the lowest offload_level that fits in available VRAM."""
        available = rm.hardware.available_vram_mb
        for level in (0, 1, 2, 3):
            needed = self._estimate_total_sd_vram(self.model_type, width, height, level)
            if available >= needed:
                self.logger.info(
                    f"VRAM budget: {available}MB free, level {level} needs {needed}MB — starting at offload_level={level}"
                )
                return level
        self.logger.warning(
            f"VRAM budget: {available}MB free, even level 3 needs "
            f"{self._estimate_total_sd_vram(self.model_type, width, height, 3)}MB"
        )
        return 3

    def _resolve_use_gpu(self, rm) -> bool:
        """Determine use_gpu flag with VRAM check. Falls back to CPU if VRAM insufficient.

        ``accelerator`` rather than ``cuda_detected``: image generation runs on a
        Vulkan device too, and reading the CUDA-only flag is what kept every AMD
        and Intel host on the CPU path regardless of the wrapper's build.
        """
        if rm.hardware.accelerator not in ("cuda", "vulkan"):
            return False
        rm._poll_vram()
        available = rm.hardware.available_vram_mb
        needed = self._estimate_sd_vram_mb(self.model_type) + 500  # 500MB margin
        if available > 0 and available < needed:
            self.logger.warning(f"VRAM too low for SD ({available}MB available, ~{needed}MB needed) — forcing CPU")
            return False
        self.logger.info(f"SD on {rm.hardware.accelerator} ({available}MB available, ~{needed}MB needed)")
        return True

    def _call_wrapper(self, prompt_data, lang="ru", task_id=None, user_id=None, session_id=None):
        """Call sd-wrapper HTTP API to generate image.
        Before starting, unloads llama.cpp model from VRAM to avoid OOM.
        """
        # Signal Resource Manager that sd-cli is using GPU
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()

        # Unload llama.cpp model to free ALL VRAM for sd-cli
        llamacpp_url = self.app.config.get("LLAMACPP_URL", "http://flai-llamacpp:8033")
        rm.unload_llamacpp_model(llamacpp_url)

        # Unload ltxvideo pipeline to free its ~6.5 GB VRAM
        try:
            import requests as req

            ltx_url = self.app.config.get("LTX_VIDEO_WRAPPER_URL", "http://flai-ltxvideo:7872")
            resp = req.post(f"{ltx_url.rstrip('/')}/v1/unload", timeout=10)
            if resp.status_code == 200:
                self.logger.info("ltxvideo pipeline unloaded — VRAM freed")
            else:
                self.logger.warning(f"ltxvideo unload returned {resp.status_code}")
        except Exception as e:
            self.logger.warning(f"Failed to unload ltxvideo pipeline: {e}")

        # Verify VRAM is actually free after unloads; wait if needed. A host
        # without an accelerator has no VRAM to wait for: available_vram_mb stays
        # 0, so this loop ran its full 20 s and logged «0 MB free» forty times
        # before every CPU image (measured on lenovo-book, 2026-11-30).
        if rm.hardware.accelerator in ("cuda", "vulkan"):
            needed = self._estimate_sd_vram_mb(self.model_type) + 2000
            deadline = time.time() + 20
            while time.time() < deadline:
                rm._poll_vram()
                if rm.hardware.available_vram_mb >= needed:
                    break
                self.logger.info(
                    f"VRAM: {rm.hardware.available_vram_mb} MB free, need {needed} MB — waiting for unload..."
                )
                time.sleep(0.5)

        # Check VRAM availability after LLM unload
        use_gpu = self._resolve_use_gpu(rm)

        # Cap resolution for low VRAM tiers (8 GB) to prevent OOM
        width = prompt_data.get("width", self.default_width)
        height = prompt_data.get("height", self.default_height)
        total_vram = rm.hardware.total_vram_mb
        if total_vram > 0 and total_vram < 10000:
            max_dim = 1024
            if width > max_dim or height > max_dim:
                ratio = max_dim / max(width, height)
                old_w, old_h = width, height
                width, height = int(width * ratio), int(height * ratio)
                self.logger.info(f"VRAM tier 8GB: capped resolution from {old_w}×{old_h} to {width}×{height}")

        # CPU mode: sd-cli on CPU falls behind the request timeout (the user sees
        # "Image generation timeout" mid-run), so halve BOTH sides — a quarter
        # of the pixels reduces step time roughly 4× and the run finishes.
        cpu_degrade = {"degraded": False, "original_size": None, "new_size": None}
        if not use_gpu:
            old_w, old_h = width, height
            width, height = max(8, width // 2), max(8, height // 2)
            cpu_degrade = {"degraded": True, "original_size": (old_w, old_h), "new_size": (width, height)}
            self.logger.info(f"Generation on CPU: degraded size from {old_w}×{old_h} to {width}×{height}")

        # Smart offload level: skip levels that won't fit in VRAM
        start_level = self._choose_start_offload_level(rm, width, height) if use_gpu else 3

        rm.mark_sd_busy()

        try:
            self.logger.info(
                f"Sending request to sd-wrapper ({self.model_type}), "
                f"cfg_scale={prompt_data.get('cfg_scale', 'auto')}, "
                f"steps={prompt_data.get('steps', 'auto')}, "
                f"offload_level={start_level}, "
                f"timeout: {self.timeout}s"
            )
            self.logger.info(f"sd.cpp prompt: '{prompt_data.get('prompt', '')[:100]}...'")

            # Parameters from template — each model type has its own defaults
            preview_url = f"{self.app.config.get('PREFERRED_URL', 'http://flai-web:5000')}/api/queue/internal/sd_step"
            payload = {
                "prompt": prompt_data.get("prompt", ""),
                "steps": prompt_data.get("steps", self.default_steps),
                "width": width,
                "height": height,
                "cfg_scale": prompt_data.get("cfg_scale", self.default_cfg_scale),
                "flow_shift": prompt_data.get("flow_shift", 2.0),
                "use_gpu": use_gpu,
                "start_offload_level": start_level,
                "user_id": user_id,
                "session_id": session_id,
                "task_id": task_id,
                "preview_url": preview_url,
            }
            # Optional sampler (required for qwen_image)
            if prompt_data.get("sampling_method"):
                payload["sampling_method"] = prompt_data["sampling_method"]

            response = requests.post(
                f"{self.wrapper_url.rstrip('/')}/v1/images/generations", json=payload, timeout=self.timeout
            )

            if response.status_code == 200:
                result = response.json()
                # Check for error in response
                if "error" in result:
                    err_msg = result["error"]
                    self.logger.error(f"sd-wrapper error: {err_msg}")
                    from app.utils import translate_sd_error

                    user_error = translate_sd_error(err_msg, self._, lang, timeout=self.timeout)
                    return {"success": False, "error": user_error}

                images = result.get("data", [])
                if images and len(images) > 0:
                    image_data = images[0].get("b64_json", "")
                    if not image_data:
                        return {"success": False, "error": self._("sd-wrapper returned no image data", lang)}

                    file_size_bytes = int((len(image_data) * 3) / 4)
                    filename = f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.png"

                    return {
                        "success": True,
                        "image_data": image_data,
                        "file_name": filename,
                        "file_size": file_size_bytes,
                        "file_type": "image/png",
                        "mm_time": None,
                        "gen_time": None,
                        "mm_model": None,
                        "gen_model": "Z_image_turbo",
                        "cpu_degrade": cpu_degrade,
                    }
                else:
                    return {"success": False, "error": self._("sd-wrapper returned no image", lang)}
            else:
                self.logger.error(f"sd-wrapper error: {response.status_code} - {response.text[:500]}")
                return {"success": False, "error": self._("HTTP error {status}", lang, status=response.status_code)}

        except requests.exceptions.Timeout:
            self.logger.error(f"Timeout ({self.timeout}s) during image generation")
            template = self._("Image generation timeout ({timeout}s)", lang)
            return {"success": False, "error": template.format(timeout=self.timeout)}
        except requests.exceptions.ConnectionError:
            return {"success": False, "error": self._("Could not connect to sd-wrapper", lang)}
        except Exception as e:
            self.logger.error(f"Error calling sd-wrapper: {str(e)}")
            return {"success": False, "error": f"{self._('Error', lang)}: {str(e)}"}
        finally:
            rm.mark_sd_idle()

    def edit_image(
        self,
        edit_prompt_data: dict[str, Any],
        image_base64: str,
        lang: str = "ru",
        task_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Edit an existing image using Flux.2 Klein 4B model.
        Before starting, unloads llama.cpp model from VRAM to avoid OOM.
        Resizes large images to max 1024px to fit 16GB VRAM.
        Returns dict with 'resized', 'original_size', 'new_size' if resize occurred.
        """
        from io import BytesIO

        from PIL import Image

        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()

        # Unload llama.cpp model to free ALL VRAM for sd-cli
        llamacpp_url = self.app.config.get("LLAMACPP_URL", "http://flai-llamacpp:8033")
        rm.unload_llamacpp_model(llamacpp_url)

        # Unload ltxvideo pipeline to free its ~6.5 GB VRAM
        try:
            import requests as req

            ltx_url = self.app.config.get("LTX_VIDEO_WRAPPER_URL", "http://flai-ltxvideo:7872")
            resp = req.post(f"{ltx_url.rstrip('/')}/v1/unload", timeout=10)
            if resp.status_code == 200:
                self.logger.info("ltxvideo pipeline unloaded — VRAM freed")
            else:
                self.logger.warning(f"ltxvideo unload returned {resp.status_code}")
        except Exception as e:
            self.logger.warning(f"Failed to unload ltxvideo pipeline: {e}")

        # Check VRAM availability after LLM unload
        use_gpu = self._resolve_use_gpu(rm)

        # Resize large images to avoid OOM — larger cap for 16GB+, tighter for 8GB
        total_vram = rm.hardware.total_vram_mb
        max_edit_size = 768 if (total_vram > 0 and total_vram < 10000) else 1024
        resized_info = {"resized": False, "original_size": None, "new_size": None}
        try:
            img_bytes = base64.b64decode(image_base64)
            img = Image.open(BytesIO(img_bytes))
            w, h = img.size
            if w > max_edit_size or h > max_edit_size:
                ratio = max_edit_size / max(w, h)
                new_w, new_h = int(w * ratio), int(h * ratio)
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)  # type: ignore[assignment]
                if img.mode in ("RGBA", "LA", "P"):
                    rgb_img = Image.new("RGB", img.size, (255, 255, 255))
                    rgb_img.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
                    img = rgb_img  # type: ignore[assignment]
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=90)
                image_base64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                resized_info = {"resized": True, "original_size": (w, h), "new_size": (new_w, new_h)}  # type: ignore[dict-item]
                self.logger.info(f"Edit: resized image from {w}x{h} to {new_w}x{new_h}")
        except Exception as e:
            self.logger.warning(f"Edit: failed to resize image: {e}")

        # CPU mode: halve both sides of the source image AND the target size,
        # so the run finishes inside the request timeout (see generation above).
        cpu_degrade: dict[str, Any] = {"degraded": False, "original_size": None, "new_size": None}
        if not use_gpu:
            try:
                img_bytes = base64.b64decode(image_base64)
                img = Image.open(BytesIO(img_bytes))
                w, h = img.size
                new_w, new_h = max(8, w // 2), max(8, h // 2)
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)  # type: ignore[assignment]
                if img.mode in ("RGBA", "LA", "P"):
                    rgb_img = Image.new("RGB", img.size, (255, 255, 255))
                    rgb_img.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
                    img = rgb_img  # type: ignore[assignment]
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=90)
                image_base64 = base64.b64encode(buf.getvalue()).decode("utf-8")
                cpu_degrade = {"degraded": True, "original_size": (w, h), "new_size": (new_w, new_h)}
                self.logger.info(f"Edit on CPU: degraded image from {w}×{h} to {new_w}×{new_h}")
            except Exception as e:
                self.logger.warning(f"Edit: CPU degrade failed: {e}")

        # Smart offload level for edit
        if use_gpu:
            out_w = min(edit_prompt_data.get("width", self.default_width), max_edit_size)
            out_h = min(edit_prompt_data.get("height", self.default_height), max_edit_size)
            start_level = self._choose_start_offload_level(rm, out_w, out_h)
        else:
            if cpu_degrade["degraded"]:
                out_w, out_h = cpu_degrade["new_size"]
            else:
                out_w = max(8, int(edit_prompt_data.get("width", self.default_width)) // 2)
                out_h = max(8, int(edit_prompt_data.get("height", self.default_height)) // 2)
            start_level = 3

        self.logger.info(f"Sending edit request to sd-wrapper, offload_level={start_level}, timeout: {self.timeout}s")
        self.logger.info(f"sd.cpp edit prompt: '{edit_prompt_data.get('edit_prompt', '')[:100]}...'")

        # Exactly the source sent to the model (after resize/JPEG), used to
        # restore exposure/contrast after the model's global tone drift.
        source_img = None
        try:
            source_img = Image.open(BytesIO(base64.b64decode(image_base64))).convert("RGB")
        except Exception as e:
            self.logger.warning(f"Edit: tone-match source decode failed: {e}")

        payload = {
            "edit_prompt": edit_prompt_data.get("edit_prompt", ""),
            "image_data": image_base64,
            "strength": edit_prompt_data.get("strength", 0.7),
            "width": out_w,
            "height": out_h,
            "use_gpu": use_gpu,
            "start_offload_level": start_level,
            "preview_url": f"{self.app.config.get('PREFERRED_URL', 'http://flai-web:5000')}/api/queue/internal/sd_step",
            "task_id": task_id,
            "user_id": user_id,
            "session_id": session_id,
        }
        if edit_prompt_data.get("mask"):
            payload["mask"] = edit_prompt_data["mask"]
        if edit_prompt_data.get("preserve"):
            payload["preserve"] = edit_prompt_data["preserve"]

        try:
            rm.mark_sd_busy()
            response = requests.post(
                f"{self.wrapper_url.rstrip('/')}/v1/images/edits", json=payload, timeout=self.timeout
            )

            if response.status_code == 200:
                result = response.json()
                if "error" in result:
                    err_msg = result["error"]
                    self.logger.error(f"sd-wrapper edit error: {err_msg}")
                    from app.utils import translate_sd_error

                    user_error = translate_sd_error(err_msg, self._, lang, timeout=self.timeout)
                    return {"success": False, "error": user_error}

                images = result.get("data", [])
                if images and len(images) > 0:
                    image_data = images[0].get("b64_json", "")
                    if not image_data:
                        return {"success": False, "error": self._("Edit result has no image data.", lang)}

                    file_size_bytes = int((len(image_data) * 3) / 4)
                    filename = f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}_edit.png"

                    if edit_prompt_data.get("tone_match") and source_img is not None:
                        try:
                            edited_img = Image.open(BytesIO(base64.b64decode(image_data))).convert("RGB")
                            corrected = _match_tone(source_img, edited_img)
                            buf = BytesIO()
                            corrected.save(buf, format="PNG")
                            image_data = base64.b64encode(buf.getvalue()).decode("utf-8")
                            file_size_bytes = len(buf.getvalue())
                        except Exception as e:
                            self.logger.warning(f"Edit: tone matching skipped: {e}")

                    return {
                        "success": True,
                        "image_data": image_data,
                        "file_name": filename,
                        "file_size": file_size_bytes,
                        "file_type": "image/png",
                        "mm_time": None,
                        "gen_time": None,
                        "mm_model": None,
                        "gen_model": "flux-2-klein-4b",
                        "resized": resized_info["resized"],
                        "original_size": resized_info["original_size"],
                        "new_size": resized_info["new_size"],
                        "cpu_degrade": cpu_degrade,
                    }
                else:
                    return {"success": False, "error": self._("Edit returned no image.", lang)}
            else:
                self.logger.error(f"sd-wrapper edit error: {response.status_code} - {response.text[:500]}")
                return {"success": False, "error": self._("HTTP error {status}", lang, status=response.status_code)}

        except requests.exceptions.Timeout:
            self.logger.error(f"Edit timeout ({self.timeout}s)")
            return {
                "success": False,
                "error": self._("Editing timeout ({timeout}s)", lang).format(timeout=self.timeout),
            }
        except requests.exceptions.ConnectionError:
            return {"success": False, "error": self._("Could not connect to editor.", lang)}
        except Exception as e:
            self.logger.error(f"Edit error: {str(e)}")
            return {"success": False, "error": f"{self._('Error', lang)}: {str(e)}"}
        finally:
            rm.mark_sd_idle()
