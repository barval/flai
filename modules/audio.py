# modules/audio.py
import base64
import logging
import os
import re
import shutil
import subprocess
import tempfile

import requests

from app import sidecar_idle
from app.mixins import TranslationMixin

# Whisper invents a credit line when it hears music or silence. The Russian
# patterns below are the ones met most often (a thank-you and a channel plug
# are the usual shapes); the English set is the same idea. A credit is dropped
# as a whole line, and as a tail on the last line when the model put it right
# after the lyrics.
_CREDIT = (
    r"субтитры\s+(?:сделал|сделаны|сделано|делал|создал|создавал|создавали|создают|подготовил|подогнал|перев[её]л|переведены|отредактировал|отредактированы)\b.*"
    r"|редактор\s+субтитров\b.*"
    r"|продолжение\s+следует.*"
    r"|спасибо\s+за\s+(?:просмотр|внимание).*"
    r"|подписывайтесь\s+на\s+канал.*"
    r"|ставьте\s+лайки.*"
    r"|(?:subtitles?|subtitled)\s+by\b.*"
    r"|transcri(?:bed|ption)\s+by\b.*"
    r"|thanks?\s+(?:you\s+)?for\s+watching.*"
    r"|(?:www\.)?amara\.org.*"
    r"|\[?\s*(?:музыка|music|аплодисменты|applause|смех|laughter)\s*\]?"
)
_CREDIT_LINE = re.compile(r"^\s*(?:" + _CREDIT + r")\s*$", re.IGNORECASE)
_CREDIT_TAIL = re.compile(r"\s+(?:" + _CREDIT + r")\s*$", re.IGNORECASE)


def strip_whisper_hallucinations(text: str) -> str:
    """Drop the credit lines Whisper invents over music or silence."""
    if not text:
        return text
    kept = [line for line in text.splitlines() if line.strip() and not _CREDIT_LINE.match(line.strip())]
    cleaned = "\n".join(kept).strip()
    cleaned = _CREDIT_TAIL.sub("", cleaned).strip()
    if cleaned and not re.search(r"\w", cleaned):
        return ""
    return cleaned


class AudioTooLongError(ValueError):
    """The audio exceeds MAX_AUDIO_DURATION_SECONDS; Whisper was not called."""

    def __init__(self, duration: float, limit: int):
        self.duration = float(duration)
        self.limit = int(limit)
        super().__init__(f"audio is {duration:.1f}s long; the limit is {limit}s")


def whisper_service_url(gpu: bool) -> str:
    """ASR endpoint for the selected profile.

    The CPU and the GPU Whisper containers carry different names (two services
    cannot share one container name, and compose profiles are additive), so the
    endpoint follows the profile flag unless the deployment overrides
    ``WHISPER_API_URL`` explicitly.
    """
    host = "flai-whisper-gpu" if gpu else "flai-whisper"
    return f"http://{host}:9000/asr"


class AudioModule(TranslationMixin):
    """Module for audio transcription via Whisper API"""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.whisper_api_url = None
        self.available = False
        self.timeout = 600
        self.max_duration = 1800
        self.supported_audio_mimetypes = [
            "audio/webm",
            "audio/wav",
            "audio/mp3",
            "audio/mpeg",
            "audio/ogg",
            "audio/x-m4a",
            "audio/x-wav",
            "audio/aac",
        ]
        self.supported_video_mimetypes = [
            "video/mp4",
            "video/x-msvideo",
            "video/quicktime",
            "video/x-matroska",
            "video/webm",
            "video/ogg",
            "video/mpeg",
            "video/3gpp",
            "video/x-ms-wmv",
        ]
        self.supported_extensions = [
            ".webm",
            ".wav",
            ".mp3",
            ".ogg",
            ".m4a",
            ".aac",
            ".mp4",
            ".avi",
            ".mov",
            ".mkv",
            ".flv",
            ".wmv",
            ".m4v",
            ".3gp",
            ".mpg",
            ".mpeg",
        ]

        if app:
            self.init_app(app)

    def init_app(self, app):
        """Initialize module with Flask app"""
        self.app = app
        self.whisper_api_url = app.config.get("WHISPER_API_URL") or whisper_service_url(
            bool(app.config.get("WHISPER_GPU"))
        )
        self.timeout = app.config.get("WHISPER_API_TIMEOUT", 600)
        self.max_duration = int(app.config.get("MAX_AUDIO_DURATION_SECONDS", 1800) or 0)

        self.logger.info(f"Initializing AudioModule with Whisper URL: {self.whisper_api_url}")

        # Initial availability check with retries (Whisper may start slower than web app)
        from modules.base import wait_for_service

        if sidecar_idle.is_sidecar_idled("whisper", app=app):
            self.available = True
            self.logger.info("Whisper API is idle-stopped; it will start on the first transcription")
        else:
            self.available = wait_for_service(
                self.check_availability,
                self.logger,
                "Whisper API",
                retries=app.config.get("SERVICE_RETRY_ATTEMPTS", 5),
                delay=app.config.get("SERVICE_RETRY_DELAY", 2),
            )

        if self.available:
            self.logger.info(
                f"AudioModule initialized and available (Whisper API: {self.whisper_api_url}), timeout: {self.timeout}s"
            )
        else:
            self.logger.warning(
                f"AudioModule initialized, but Whisper API unavailable ({self.whisper_api_url}). Will retry on each request. "
                f"If you switched the compose profile, set WHISPER_GPU to match — the other endpoint is "
                f"{whisper_service_url(not bool(app.config.get('WHISPER_GPU')))}."
            )

    def _is_idle_stopped(self) -> bool:
        return sidecar_idle.is_sidecar_idled("whisper", app=getattr(self, "app", None))

    def check_availability(self):
        """Check Whisper API availability"""
        if not self.whisper_api_url:
            self.logger.error("WHISPER_API_URL not configured")
            return False

        try:
            # Whisper ASR Webservice: try multiple endpoints
            base_url = self.whisper_api_url.replace("/asr", "").rstrip("/")

            # Try health endpoint first (faster)
            health_url = f"{base_url}/health"
            try:
                response = requests.get(health_url, timeout=3, allow_redirects=True)
                if response.status_code == 200:
                    self.logger.info(f"Whisper API health check passed: {health_url}")
                    sidecar_idle.clear_idle_marker("whisper", app=getattr(self, "app", None))
                    self.available = True
                    return True
            except Exception:
                pass  # Health endpoint may not exist

            # Try root endpoint - may return 307 redirect which is OK
            response = requests.get(base_url, timeout=5, allow_redirects=True)
            # 200, 307, 404, 405 all indicate service is running
            if response.status_code in [200, 307, 404, 405]:
                self.logger.info(f"Whisper API is reachable at {base_url} (status: {response.status_code})")
                sidecar_idle.clear_idle_marker("whisper", app=getattr(self, "app", None))
                self.available = True
                return True
            # Check if we got redirected successfully
            elif response.history and response.history[-1].status_code == 307:
                self.logger.info(f"Whisper API redirected (service is running): {base_url}")
                sidecar_idle.clear_idle_marker("whisper", app=getattr(self, "app", None))
                self.available = True
                return True
            else:
                if self._is_idle_stopped():
                    self.available = True
                    return True
                self.logger.warning(f"Whisper API returned unexpected status: {response.status_code}")
                self.available = False
                return False

        except requests.exceptions.ConnectionError:
            self.logger.error(f"Cannot connect to Whisper API at {self.whisper_api_url} - service may not be running")
        except requests.exceptions.Timeout:
            self.logger.error(f"Timeout connecting to Whisper API at {self.whisper_api_url}")
        except Exception as e:
            self.logger.error(f"Error checking Whisper API at {self.whisper_api_url}: {str(e)}")

        if self._is_idle_stopped():
            self.available = True
            return True
        self.available = False
        return False

    def _normalize_container(self, audio_bytes: bytes, filename: str) -> tuple[bytes, str]:
        """Rewrite an MP4-family container as mp3 before the ASR call.

        Measured 2026-11-27: the Whisper service answers 200 with an empty segment
        list for AAC inside mp4/m4a (the same audio as ADTS transcribes fine), and
        m4a is what a phone's voice recorder produces. ffmpeg is only used when the
        image carries it: without the binary the bytes are sent as they arrived.
        """
        extension = os.path.splitext(filename)[1].lower()
        if extension not in {".m4a", ".mp4", ".mov", ".mkv", ".3gp"}:
            return audio_bytes, filename
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return audio_bytes, filename
        with tempfile.TemporaryDirectory(prefix="flai-asr-") as temp_dir:
            source = os.path.join(temp_dir, "source" + extension)
            target = os.path.join(temp_dir, "audio.mp3")
            with open(source, "wb") as handle:
                handle.write(audio_bytes)
            result = subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-i", source, "-vn", "-ar", "16000", "-ac", "1", target],
                capture_output=True,
                timeout=120,
            )
            if result.returncode != 0 or not os.path.exists(target):
                self.logger.warning(f"ASR container conversion failed: {result.stderr[-200:]!r}")
                return audio_bytes, filename
            with open(target, "rb") as handle:
                return handle.read(), "audio.mp3"

    def _check_duration(self, audio_data, filename: str) -> None:
        """Raise AudioTooLongError before the Whisper container is woken."""
        limit = int(getattr(self, "max_duration", 1800) or 0)
        if limit <= 0:
            return
        try:
            raw = bytes(audio_data) if isinstance(audio_data, (bytes, bytearray)) else base64.b64decode(audio_data)
        except Exception:  # noqa: BLE001 - malformed input is reported by the ASR call
            return
        if not raw:
            return
        from app.media_probe import media_duration_seconds

        duration = media_duration_seconds(raw, filename)
        if duration is not None and duration > limit:
            self.logger.warning(
                f"Audio too long for transcription: {duration:.1f}s > {limit}s ({filename})"
            )
            raise AudioTooLongError(duration, limit)

    def transcribe(
        self, audio_data, audio_format="audio/webm", filename="audio.webm", lang="ru", timeout_s: int | None = None
    ):
        """Wake an idle-stopped Whisper container, then transcribe one file."""
        self._check_duration(audio_data, filename)
        with sidecar_idle.sidecar_activity("whisper"):
            if not sidecar_idle.ensure_sidecar_running("whisper"):
                self.logger.error("Whisper sidecar did not start")
                return None
            return self._transcribe_impl(audio_data, audio_format, filename, lang, timeout_s)

    def _transcribe_impl(
        self, audio_data, audio_format="audio/webm", filename="audio.webm", lang="ru", timeout_s: int | None = None
    ):
        """
        Transcribe audio via Whisper API
        audio_data: base64-encoded audio data
        audio_format: MIME type
        filename: original filename
        lang: language code (e.g., 'ru', 'en')
        Returns text or None on error
        """
        # Always re-check availability on each request (service may have restarted)
        self.logger.info(
            f"Checking Whisper API availability before transcription... (current available={self.available})"
        )
        was_available = self.available
        self.check_availability()
        if was_available != self.available:
            self.logger.info(f"Whisper API availability changed: {was_available} -> {self.available}")

        if not self.available:
            self.logger.error("Whisper API unavailable after re-check")
            return None

        try:
            audio_bytes = base64.b64decode(audio_data)
            audio_bytes, filename = self._normalize_container(audio_bytes, filename)
            if filename.lower().endswith(".mp3") and not str(audio_format).endswith("mpeg"):
                # The container was rewritten as mp3; sending the original
                # audio/mp4 type made the ASR answer 200 with no segments
                # (measured 2026-12-13: a 19 MB mp4 cartoon transcribed empty).
                audio_format = "audio/mpeg"
            files = {"audio_file": (filename, audio_bytes, audio_format)}
            params = {
                "output": "json",
                "language": lang,  # Pass language to Whisper API
            }

            self.logger.info(
                f"Sending file for transcription, size {len(audio_bytes)} bytes, "
                f"filename: {filename}, format: {audio_format}, language: {lang}, timeout: {self.timeout}s"
            )

            response = requests.post(
                self.whisper_api_url, files=files, params=params, timeout=timeout_s or self.timeout
            )

            self.logger.info(f"Whisper API response: status {response.status_code}")

            if response.status_code == 200:
                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type or response.text.strip().startswith("{"):
                    try:
                        result = response.json()
                        text = result.get("text", "")
                        if text:
                            text = strip_whisper_hallucinations(text.strip())
                        if text:
                            self.logger.info(f"Transcription successful (JSON): {text[:50]}...")
                            return text
                        else:
                            self.logger.error("Whisper API returned empty text in JSON")
                            return None
                    except Exception as e:
                        self.logger.error(f"JSON parsing error: {str(e)}")
                        text = strip_whisper_hallucinations(response.text.strip())
                        if text:
                            self.logger.info(f"Transcription successful (plain text after JSON error): {text[:50]}...")
                            return text
                        else:
                            return None
                else:
                    text = strip_whisper_hallucinations(response.text.strip())
                    if text:
                        self.logger.info(f"Transcription successful (plain text): {text[:50]}...")
                        return text
                    else:
                        self.logger.error("Whisper API returned empty response")
                        return None
            else:
                self.logger.error(f"Whisper API error: status {response.status_code}, response: {response.text[:200]}")
                return None

        except requests.exceptions.Timeout:
            self.logger.error(f"Timeout ({self.timeout}s) during audio transcription")
            return None
        except requests.exceptions.ConnectionError:
            self.logger.error("Connection error to Whisper API")
            return None
        except Exception as e:
            self.logger.error(f"Error during transcription: {str(e)}")
            return None

    def is_audio_file(self, file_type, file_name):
        """Check if file is suitable for transcription."""
        if file_type:
            if file_type in self.supported_audio_mimetypes:
                return True
            if file_type in self.supported_video_mimetypes:
                return True
        if file_name:
            ext = os.path.splitext(file_name)[1].lower()
            if ext in self.supported_extensions:
                return True
        return False
