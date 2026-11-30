# tests/test_sd_cpp_module.py
"""Tests for SdCppModule (stable-diffusion.cpp)."""

import base64
from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.unit
class TestSdCppModuleInit:
    """Test SdCppModule initialization."""

    @pytest.fixture
    def mock_app(self):
        app = MagicMock()
        app.config = {
            "SD_CPP_URL": "http://test-sd:7860",
            "SD_CPP_MODEL": "test-model.gguf",
            "SD_CPP_TIMEOUT": 180,
            "SERVICE_RETRY_ATTEMPTS": 1,
            "SERVICE_RETRY_DELAY": 0,
        }
        app.logger = MagicMock()
        return app

    def test_init_with_available_api(self, mock_app):
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            assert module.available is True

    def test_init_with_unavailable_api(self, mock_app):
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.side_effect = Exception("Connection error")
            module = SdCppModule(mock_app)
            assert module.available is False

    def test_init_missing_url(self):
        from modules.sd_cpp import SdCppModule

        app = MagicMock()
        app.config = {"SD_CPP_URL": None, "SD_CPP_TIMEOUT": 180, "SERVICE_RETRY_ATTEMPTS": 1, "SERVICE_RETRY_DELAY": 0}
        app.logger = MagicMock()
        module = SdCppModule(app)
        assert module.available is False


@pytest.mark.unit
class TestSdCppModuleGenerate:
    """Test image generation via sd.cpp."""

    @pytest.fixture
    def mock_app(self):
        app = MagicMock()
        app.config = {
            "SD_CPP_URL": "http://test-sd:7860",
            "SD_CPP_MODEL": "test-model.gguf",
            "SD_CPP_TIMEOUT": 180,
            "SERVICE_RETRY_ATTEMPTS": 1,
            "SERVICE_RETRY_DELAY": 0,
        }
        app.logger = MagicMock()
        return app

    @pytest.fixture
    def mock_multimodal(self):
        multimodal = MagicMock()
        multimodal.available = True
        multimodal.generate_image_params.return_value = (
            {
                "prompt": "test prompt",
                "negative_prompt": "",
                "steps": 30,
                "width": 512,
                "height": 512,
                "cfg_scale": 7.0,
            },
            None,
        )
        return multimodal

    def test_generate_image_success(self, mock_app, mock_multimodal):
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            module.set_multimodal_module(mock_multimodal)

            mock_b64 = base64.b64encode(b"test image data").decode("utf-8")
            with patch("modules.sd_cpp.requests.post") as mock_post:
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"data": [{"b64_json": mock_b64}]})

                result = module._call_wrapper(
                    {
                        "prompt": "test prompt",
                        "negative_prompt": "",
                        "steps": 30,
                        "width": 512,
                        "height": 512,
                        "cfg_scale": 7.0,
                    }
                )

                assert result["success"] is True
                assert "image_data" in result
                assert "file_name" in result

    def test_wrapper_timeout_error_does_not_print_our_own_limit(self, mock_app, mock_multimodal):
        """The sd-wrapper guards its OWN sd-cli run and reports "sd-cli timeout".

        The message must not name FLAI's ``SD_CPP_TIMEOUT``: the live defect
        announced "Image generation timeout (900s)" for a generation the wrapper
        had cut at 300 s (nothing was wrong with the request itself).
        """
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            module.set_multimodal_module(mock_multimodal)

            with patch("modules.sd_cpp.requests.post") as mock_post:
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"error": "sd-cli timeout"})
                result = module._call_wrapper(
                    {"prompt": "test", "negative_prompt": "", "steps": 30, "width": 512, "height": 512}
                )

        assert result["success"] is False
        assert result["error"] == "Image generation timed out. Try again later."
        assert str(mock_app.config["SD_CPP_TIMEOUT"]) not in result["error"], "the wrapper's limit fired, not ours"

    def test_generate_image_api_error(self, mock_app, mock_multimodal):
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            module.set_multimodal_module(mock_multimodal)

            with patch("modules.sd_cpp.requests.post") as mock_post:
                mock_post.return_value = MagicMock(status_code=500)
                result = module._call_wrapper(
                    {"prompt": "test", "negative_prompt": "", "steps": 30, "width": 512, "height": 512}
                )
                assert result["success"] is False
                assert "error" in result

    def test_generate_image_empty_response(self, mock_app, mock_multimodal):
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            module.set_multimodal_module(mock_multimodal)

            with patch("modules.sd_cpp.requests.post") as mock_post:
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"data": []})
                result = module._call_wrapper(
                    {"prompt": "test", "negative_prompt": "", "steps": 30, "width": 512, "height": 512}
                )
                assert result["success"] is False
                assert "error" in result

    @staticmethod
    def _cpu_resource_manager():
        fake_rm = MagicMock()
        fake_rm.hardware.cuda_detected = False
        fake_rm.hardware.total_vram_mb = 0
        fake_rm.hardware.available_vram_mb = 10**9
        fake_rm.unload_llamacpp_model = MagicMock()
        fake_rm.mark_sd_busy = MagicMock()
        fake_rm.mark_sd_idle = MagicMock()
        return fake_rm

    def test_generate_image_cpu_halves_resolution(self, mock_app):
        """On CPU the requested 1024×1024 must be halved to 512×512 before the
        payload is sent, so the run fits in the request timeout."""
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            mock_b64 = base64.b64encode(b"img").decode("utf-8")
            fake_rm = self._cpu_resource_manager()
            with (
                patch("app.resource_manager.get_resource_manager", return_value=fake_rm),
                patch("modules.sd_cpp.requests.post") as mock_post,
            ):
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"data": [{"b64_json": mock_b64}]})
                result = module._call_wrapper({"prompt": "test", "steps": 10, "width": 1024, "height": 1024})
                payload = mock_post.call_args.kwargs["json"]
                assert payload["width"] == 512
                assert payload["height"] == 512
                assert result["cpu_degrade"]["degraded"] is True
                assert result["cpu_degrade"]["original_size"] == (1024, 1024)
                assert result["cpu_degrade"]["new_size"] == (512, 512)

    def test_a_cpu_host_does_not_wait_for_vram(self, mock_app):
        """A host without an accelerator has no VRAM to free: the 20 s wait loop
        used to log «0 MB free» forty times before every CPU image
        (measured on lenovo-book, 2026-11-30)."""
        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            mock_b64 = base64.b64encode(b"img").decode("utf-8")
            fake_rm = self._cpu_resource_manager()
            fake_rm.hardware.platform = "cpu"
            fake_rm.hardware.accelerator = "none"
            fake_rm.hardware.available_vram_mb = 0
            with (
                patch("app.resource_manager.get_resource_manager", return_value=fake_rm),
                patch("modules.sd_cpp.requests.post") as mock_post,
                patch("modules.sd_cpp.time.sleep") as mock_sleep,
            ):
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"data": [{"b64_json": mock_b64}]})
                result = module._call_wrapper({"prompt": "test", "steps": 10, "width": 512, "height": 512})

        assert result["success"] is True
        mock_sleep.assert_not_called()

    def test_edit_image_cpu_halves_resolution(self, mock_app):
        """Editing on CPU must halve both the source image and the target size
        (64×64 → 32×32)."""
        from io import BytesIO

        from PIL import Image

        from modules.sd_cpp import SdCppModule

        with patch("modules.sd_cpp.requests.get") as mock_get:
            mock_get.return_value = MagicMock(status_code=200)
            module = SdCppModule(mock_app)
            buf = BytesIO()
            Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
            fake_rm = self._cpu_resource_manager()
            with (
                patch("app.resource_manager.get_resource_manager", return_value=fake_rm),
                patch("modules.sd_cpp.requests.post") as mock_post,
            ):
                mock_post.return_value = MagicMock(status_code=200, json=lambda: {"data": [{"b64_json": b64}]})
                result = module.edit_image({"edit_prompt": "make it red"}, b64)
                payload = mock_post.call_args.kwargs["json"]
                assert payload["width"] == 32
                assert payload["height"] == 32
                assert result["cpu_degrade"]["degraded"] is True
                assert result["cpu_degrade"]["original_size"] == (64, 64)
                assert result["cpu_degrade"]["new_size"] == (32, 32)


@pytest.mark.unit
def test_wrapper_generation_guard_leaves_room_and_fires_before_the_client_timeout():
    """services/sd_cpp/sd_wrapper.py guards its own sd-cli run.

    Two properties matter: a healthy ~180 s GPU generation must not be cut by a
    hard 300 s wall (a live defect killed a 301 s run as "sd-cli timeout" while
    the host was loaded), and the guard must stay BELOW FLAI's SD_CPP_TIMEOUT
    (900 s) so the wrapper reports the failure itself instead of the client
    giving up first.
    """
    import pathlib
    import re

    src = pathlib.Path("services/sd_cpp/sd_wrapper.py").read_text(encoding="utf-8")
    match = re.search(
        r"timeout=_cli_timeout\((\d+)\) if _check_cuda\(\) else _cli_timeout\((\d+)\)",
        src,
    )
    assert match, "the CUDA generation guard must read its default from _cli_timeout (env-overridable)"
    cuda_default = int(match.group(1))
    assert cuda_default == 600
    assert cuda_default < 900, "the wrapper's guard must fire before FLAI's SD_CPP_TIMEOUT"


@pytest.mark.unit
def test_match_tone_pulls_a_lightened_edit_back_to_the_source():
    """Flux.2 Klein lightens/flattens edits; the luminance match restores the
    source exposure and contrast (full strength here for an exact check)."""
    from PIL import Image, ImageStat

    from modules.sd_cpp import _match_tone

    src = Image.new("RGB", (256, 1))
    src.putdata([(x, x, x) for x in range(256)])
    edited = Image.new("RGB", (256, 1))
    edited.putdata([(min(255, x + 40),) * 3 for x in range(256)])

    corrected = _match_tone(src, edited, strength=1.0)
    src_y = ImageStat.Stat(src.convert("YCbCr"))
    out_y = ImageStat.Stat(corrected.convert("YCbCr"))
    assert abs(out_y.mean[0] - src_y.mean[0]) <= 2
    assert abs(out_y.stddev[0] - src_y.stddev[0]) <= 2


@pytest.mark.unit
def test_chat_tone_change_detection():
    """A requested brightness/colour change must win over tone matching."""
    from app.queue import _EDIT_TONE_CHANGE_RE

    assert not _EDIT_TONE_CHANGE_RE.search("добавь шляпу")
    assert not _EDIT_TONE_CHANGE_RE.search("remove the cup")
    assert _EDIT_TONE_CHANGE_RE.search("сделай ярче")
    assert _EDIT_TONE_CHANGE_RE.search("make it brighter")
    assert _EDIT_TONE_CHANGE_RE.search("black and white")


@pytest.mark.unit
def test_image_generation_takes_a_vulkan_device():
    """AMD and Intel hosts were pinned to the CPU path by a CUDA-only check."""
    from unittest.mock import Mock

    from modules.sd_cpp import SdCppModule as SDModule

    module = SDModule.__new__(SDModule)
    module.logger = Mock()
    module.model_type = "sdxl"

    rm = Mock()
    rm.hardware.accelerator = "vulkan"
    rm.hardware.available_vram_mb = 12000
    rm._poll_vram = Mock()

    assert module._resolve_use_gpu(rm) is True

    rm.hardware.accelerator = "none"
    assert module._resolve_use_gpu(rm) is False


@pytest.mark.unit
def test_the_wrapper_treats_a_vulkan_build_as_a_gpu_build():
    """Source-level, like the other assertions about the wrapper in this file."""
    import pathlib

    src = pathlib.Path("services/sd_cpp/sd_wrapper.py").read_text(encoding="utf-8")
    assert "def _gpu_backend()" in src
    assert "--list-devices" in src, "a Vulkan build must confirm the device instead of assuming it"
    # The CUDA-only switches stay CUDA-only: `--rng cuda` on a Vulkan device is a
    # runtime failure, not a preference.
    assert 'cuda = _gpu_backend() == "cuda"' in src
