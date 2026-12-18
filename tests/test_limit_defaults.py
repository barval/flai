"""Raised upload, storage and API rate-limit defaults."""

from __future__ import annotations

from pathlib import Path

import pytest
from flask import Flask

from app.config import load_config

ROOT = Path(__file__).resolve().parents[1]

KEYS = (
    "MAX_IMAGE_SIZE_MB",
    "MAX_AUDIO_SIZE_MB",
    "MAX_VOICE_SIZE_MB",
    "MAX_DOCUMENTS_PER_USER",
    "MAX_DOCUMENTS_STORAGE_MB",
    "MAX_UPLOAD_STORAGE_MB",
    "API_RATE_LIMIT",
    "WEB_SEND_RATE_LIMIT",
    "LOGIN_RATE_LIMIT",
    "MAX_IMAGE_SIZE",
    "MAX_IMAGE_SIZE_MULTI",
    "VIDEO_UPLOAD_MAX_WIDTH",
    "WHISPER_API_TIMEOUT",
    "MAX_AUDIO_DURATION_SECONDS",
)


@pytest.mark.unit
def test_config_defaults_are_raised(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-testing-only")
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    app = Flask(__name__)
    load_config(app)
    assert app.config["MAX_IMAGE_SIZE_MB"] == 15
    assert app.config["MAX_AUDIO_SIZE_MB"] == 15
    assert app.config["MAX_VOICE_SIZE_MB"] == 15
    assert app.config["MAX_DOCUMENTS_PER_USER"] == 1000
    assert app.config["MAX_DOCUMENTS_STORAGE_MB"] == 1024
    assert app.config["MAX_UPLOAD_STORAGE_MB"] == 1024
    assert app.config["API_RATE_LIMIT"] == "120 per minute;5000 per hour"
    assert app.config["WEB_SEND_RATE_LIMIT"] == "30 per minute;600 per hour"
    assert app.config["LOGIN_RATE_LIMIT"] == "5 per minute;30 per hour"
    assert app.config["MAX_IMAGE_SIZE"] == 2048
    assert app.config["MAX_IMAGE_SIZE_MULTI"] == 1024
    assert app.config["VIDEO_UPLOAD_MAX_WIDTH"] == 768
    assert app.config["WHISPER_API_TIMEOUT"] == 600
    assert app.config["MAX_AUDIO_DURATION_SECONDS"] == 1800


@pytest.mark.unit
def test_env_example_documents_the_raised_defaults():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for line in (
        "MAX_IMAGE_SIZE_MB=15",
        "MAX_AUDIO_SIZE_MB=15",
        "MAX_VOICE_SIZE_MB=15",
        "MAX_DOCUMENTS_PER_USER=1000",
        "MAX_DOCUMENTS_STORAGE_MB=1024",
        "MAX_UPLOAD_STORAGE_MB=1024",
        "API_RATE_LIMIT=120 per minute;5000 per hour",
        "WEB_SEND_RATE_LIMIT=30 per minute;600 per hour",
        "LOGIN_RATE_LIMIT=5 per minute;30 per hour",
        "MAX_IMAGE_SIZE=2048",
        "MAX_IMAGE_SIZE_MULTI=1024",
        "# VIDEO_UPLOAD_MAX_WIDTH=768",
        "WHISPER_API_TIMEOUT=600",
        "MAX_AUDIO_DURATION_SECONDS=1800",
    ):
        assert line in text


@pytest.mark.unit
def test_docs_describe_the_raised_limits():
    documents = (ROOT / "docs" / "DOCUMENTS.md").read_text(encoding="utf-8")
    assert "| Documents per user | 1000 |" in documents
    assert "| Documents storage per user | 1024 MB |" in documents
    faq = (ROOT / "docs" / "FAQ.md").read_text(encoding="utf-8")
    assert "image 15 MB" in faq
    assert "2048 px" in faq and "30 minutes" in faq
    assert "120 requests per minute and 5000 per hour" in faq
    assert "30 messages per minute and 600 per hour" in faq
    config = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert "WEB_SEND_RATE_LIMIT=30 per minute;600 per hour" in config
    assert "LOGIN_RATE_LIMIT=5 per minute;30 per hour" in config
    assert "MAX_IMAGE_SIZE=2048" in config
    assert "MAX_AUDIO_DURATION_SECONDS=1800" in config
    assert "WHISPER_API_TIMEOUT=600" in config
    assert "VIDEO_UPLOAD_MAX_WIDTH=768" in config
    voice = (ROOT / "docs" / "VOICE.md").read_text(encoding="utf-8")
    assert "MAX_AUDIO_DURATION_SECONDS" in voice and "WHISPER_API_TIMEOUT" in voice
    api = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    assert "120 per minute;5000 per hour" in api
    assert "audio_too_long" in api
