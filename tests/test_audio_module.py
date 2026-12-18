# tests/test_audio_module.py
"""Tests for Audio module (Whisper transcription)."""

from unittest.mock import MagicMock, Mock, patch

import pytest


@pytest.mark.unit
class TestAudioModule:
    """Test cases for AudioModule class."""

    @pytest.fixture
    def mock_app(self):
        """Create mock Flask app."""
        app = Mock()
        app.config = {"WHISPER_API_URL": "http://test-whisper:9000/asr", "WHISPER_API_TIMEOUT": 120}
        app.logger = Mock()
        return app

    def test_init_with_available_api(self, mock_app):
        """Test module initialization when API is available."""
        from modules.audio import AudioModule

        with patch("modules.audio.requests.get") as mock_get:
            mock_get.return_value.status_code = 200

            module = AudioModule(mock_app)

            assert module.available is True
            assert module.whisper_api_url == "http://test-whisper:9000/asr"
            assert module.timeout == 120

    def test_init_with_unavailable_api(self, mock_app):
        """Test module initialization when API is unavailable."""
        from modules.audio import AudioModule

        with patch("modules.audio.requests.get") as mock_get:
            mock_get.side_effect = Exception("Connection error")

            module = AudioModule(mock_app)

            assert module.available is False

    def test_transcribe_returns_none_when_unavailable(self, mock_app):
        """Test that transcribe returns None when API is unavailable."""
        from modules.audio import AudioModule

        with patch("modules.audio.requests.get") as mock_get:
            mock_get.side_effect = Exception("Connection error")

            module = AudioModule(mock_app)

            # Should return None when unavailable
            result = module.transcribe("test_audio_data")
            assert result is None

    def test_is_audio_file_by_mime_type(self, mock_app):
        """Test is_audio_file checks MIME type correctly."""
        from modules.audio import AudioModule

        module = AudioModule(mock_app)

        # Test audio MIME types
        assert module.is_audio_file("audio/webm", "test.webm") is True
        assert module.is_audio_file("audio/wav", "test.wav") is True
        assert module.is_audio_file("audio/mp3", "test.mp3") is True
        assert module.is_audio_file("audio/mpeg", "test.mpeg") is True

        # Test video MIME types (also supported)
        assert module.is_audio_file("video/mp4", "test.mp4") is True
        assert module.is_audio_file("video/webm", "test.webm") is True

        # Test unsupported types
        assert module.is_audio_file("image/jpeg", "test.jpg") is False
        assert module.is_audio_file("text/plain", "test.txt") is False

    def test_is_audio_file_by_extension(self, mock_app):
        """Test is_audio_file checks file extension correctly."""
        from modules.audio import AudioModule

        module = AudioModule(mock_app)

        # Test supported extensions
        assert module.is_audio_file(None, "test.webm") is True
        assert module.is_audio_file(None, "test.wav") is True
        assert module.is_audio_file(None, "test.mp3") is True
        assert module.is_audio_file(None, "test.ogg") is True
        assert module.is_audio_file(None, "test.m4a") is True
        assert module.is_audio_file(None, "test.aac") is True

        # Test video extensions
        assert module.is_audio_file(None, "test.mp4") is True
        assert module.is_audio_file(None, "test.avi") is True
        assert module.is_audio_file(None, "test.mkv") is True

        # Test unsupported extensions
        assert module.is_audio_file(None, "test.jpg") is False
        assert module.is_audio_file(None, "test.txt") is False

    def test_check_availability_with_health_endpoint(self, mock_app):
        """Test check_availability tries health endpoint first."""
        from modules.audio import AudioModule

        module = AudioModule(mock_app)

        with patch("modules.audio.requests.get") as mock_get:
            # Health endpoint succeeds
            mock_get.return_value.status_code = 200

            result = module.check_availability()

            assert result is True
            assert module.available is True
            # Should have tried health endpoint
            mock_get.assert_called()

    def test_check_availability_with_root_endpoint(self, mock_app):
        """Test check_availability falls back to root endpoint."""
        from modules.audio import AudioModule

        module = AudioModule(mock_app)

        with patch("modules.audio.requests.get") as mock_get:
            # Health endpoint fails, root endpoint succeeds
            mock_get.side_effect = [
                Exception("Health failed"),  # Health endpoint
                MagicMock(status_code=200),  # Root endpoint
            ]

            result = module.check_availability()

            assert result is True
            assert module.available is True


@pytest.mark.unit
class TestWhisperHallucinations:
    """Whisper invents a credit line over music or silence; it must not reach the chat."""

    def test_the_russian_credit_is_removed_from_the_tail(self):
        from modules.audio import strip_whisper_hallucinations

        text = "В тишине моей комнаты навсегда Субтитры сделал DimaTorzok"

        assert strip_whisper_hallucinations(text) == "В тишине моей комнаты навсегда"

    def test_a_credit_line_is_dropped_between_real_lines(self):
        from modules.audio import strip_whisper_hallucinations

        text = "Первая строка\nСубтитры сделал DimaTorzok\nВторая строка"

        assert strip_whisper_hallucinations(text) == "Первая строка\nВторая строка"

    @pytest.mark.parametrize(
        "text",
        [
            "Субтитры сделал DimaTorzok",
            # Measured 2026-12-02 over a generated song: the verb was missing
            # from the list, so the credit line became the "transcript".
            "Субтитры подогнал «Симон»",
            "Продолжение следует...",
            "Спасибо за просмотр!",
            "Thanks for watching",
        ],
    )
    def test_a_transcript_of_only_a_credit_becomes_empty(self, text):
        from modules.audio import strip_whisper_hallucinations

        assert strip_whisper_hallucinations(text) == ""

    def test_a_real_sentence_about_subtitles_survives(self):
        from modules.audio import strip_whisper_hallucinations

        text = "Мы говорили про субтитры в кино и это осталось"

        assert strip_whisper_hallucinations(text) == text

    def test_the_imperfective_credit_form_is_removed(self):
        """Measured 2026-12-13: a Russian credit line naming a subtitle author passed the filter."""
        from modules.audio import strip_whisper_hallucinations

        assert strip_whisper_hallucinations("Субтитры создавал DimaTorzok") == ""


def test_a_converted_container_is_sent_as_mpeg():
    """Measured 2026-12-13: an mp4 rewritten as audio.mp3 went with audio/mp4 and the ASR returned empty."""
    import base64
    from unittest.mock import Mock, patch

    from modules.audio import AudioModule

    module = AudioModule.__new__(AudioModule)
    module.whisper_api_url = "http://asr/asr"
    module.available = True
    module.timeout = 120
    module.logger = Mock()
    module.check_availability = Mock()
    response = Mock(status_code=200, headers={"content-type": "application/json"}, text="{}")
    response.json.return_value = {"text": "проверка"}
    with (
        patch.object(module, "_normalize_container", return_value=(b"mp3-bytes", "audio.mp3")),
        patch("modules.audio.requests.post", return_value=response) as post,
    ):
        module.transcribe(base64.b64encode(b"mp4-bytes").decode(), "audio/mp4", "cartoon.mp4", "ru")
    files = post.call_args.kwargs["files"]
    assert files["audio_file"][2] == "audio/mpeg"
    # The film transcript keeps the explicit per-call budget.
    assert post.call_args.kwargs["timeout"] == 120


def test_default_whisper_timeout_and_duration_ceiling():
    from unittest.mock import Mock, patch

    from modules.audio import AudioModule

    app = Mock()
    app.config = {"WHISPER_API_URL": "http://test-whisper:9000/asr"}
    app.logger = Mock()
    with patch("modules.audio.requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        module = AudioModule(app)
    assert module.timeout == 600
    assert module.max_duration == 1800


def test_audio_over_the_duration_ceiling_is_refused_before_whisper():
    import base64

    from modules.audio import AudioModule, AudioTooLongError

    module = AudioModule.__new__(AudioModule)
    module.max_duration = 1800
    module.logger = Mock()
    with (
        patch("app.media_probe.media_duration_seconds", return_value=1801.0),
        patch("modules.audio.sidecar_idle.sidecar_activity") as sidecar_activity,
        pytest.raises(AudioTooLongError) as exc,
    ):
        module.transcribe(base64.b64encode(b"long-audio").decode(), "audio/mpeg", "long.mp3", "ru")
    assert exc.value.duration == 1801.0
    assert exc.value.limit == 1800
    sidecar_activity.assert_not_called()


def test_audio_ceiling_zero_disables_the_check():
    import base64

    from modules.audio import AudioModule

    module = AudioModule.__new__(AudioModule)
    module.max_duration = 0
    module.logger = Mock()
    with patch("app.media_probe.media_duration_seconds") as duration:
        assert module._check_duration(base64.b64encode(b"audio").decode(), "a.mp3") is None
    duration.assert_not_called()
