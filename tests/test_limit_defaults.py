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
)


@pytest.mark.unit
def test_config_defaults_are_raised(monkeypatch):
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
    ):
        assert line in text


@pytest.mark.unit
def test_docs_describe_the_raised_limits():
    documents = (ROOT / "docs" / "DOCUMENTS.md").read_text(encoding="utf-8")
    assert "| Documents per user | 1000 |" in documents
    assert "| Documents storage per user | 1024 MB |" in documents
    faq = (ROOT / "docs" / "FAQ.md").read_text(encoding="utf-8")
    assert "image 15 MB, audio 15 MB (voice 15 MB)" in faq
    assert "120 requests per minute and 5000 per hour" in faq
    api = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    assert "120 per minute;5000 per hour" in api
