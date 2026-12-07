"""Settings for video with an attached soundtrack.

Three keys are read by the mux paths and by the admin panel: the still-image
duration cap, the ffmpeg timeout and the soundtrack upload limit. A key that is
read but missing from the registry does not reach the panel, and `app.config`
would fall back to a value the operator cannot see.
"""

from pathlib import Path

import pytest

from app.settings_registry import GROUPS

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
MUX_KEYS = ("MEDIA_STILL_MAX_SECONDS", "MEDIA_MUX_TIMEOUT_S", "MAX_SOUNDTRACK_SIZE_MB")


def test_the_media_group_lists_the_mux_keys():
    keys = GROUPS["media"][1]

    for key in MUX_KEYS:
        assert key in keys, key


def test_config_carries_the_defaults():
    text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")

    assert 'os.getenv("MEDIA_STILL_MAX_SECONDS", 300)' in text
    assert 'os.getenv("MEDIA_MUX_TIMEOUT_S", 300)' in text
    assert 'os.getenv("MAX_SOUNDTRACK_SIZE_MB", 25)' in text


def test_env_example_documents_the_keys():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")

    for key in MUX_KEYS:
        assert key in text, key
