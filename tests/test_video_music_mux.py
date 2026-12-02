"""A clip with a soundtrack: two separate prompts, one muxed file.

The visual prompt and the music prompt are produced by two independent calls on
purpose. One JSON carrying both halves bled in measurement: the visual half gained
"music playing" (the video model draws artefacts for sound it cannot hear) and the
music half described the scene (ACE-Step then narrates the clip instead of scoring
it). The template split is what keeps them apart, so these tests pin it.

The soundtrack is requested in words only ("with music", "with a soundtrack"); a
plain clip request stays silent.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / "app" / "queue.py"
MULTIMODAL = ROOT / "modules" / "multimodal.py"
PROMPTS = ROOT / "prompts"


def test_the_video_templates_no_longer_carry_music_fields():
    """A visual prompt that mentions sound makes the video model draw artefacts."""
    for language in ("en", "ru"):
        for name in ("create_video.template", "create_video_from_image.template"):
            text = (PROMPTS / language / name).read_text(encoding="utf-8")
            assert '"music"' not in text, (language, name)
            assert '"music_prompt"' not in text, (language, name)
            assert "music_prompt" not in text, (language, name)


def test_the_video_templates_forbid_sound_in_the_prompt():
    en = (PROMPTS / "en" / "create_video.template").read_text(encoding="utf-8")
    ru = (PROMPTS / "ru" / "create_video.template").read_text(encoding="utf-8")

    assert "Never mention music" in en
    assert "Никогда не упоминай музыку" in ru


def test_the_music_template_has_its_own_contract():
    for language in ("en", "ru"):
        text = (PROMPTS / language / "create_video_music.template").read_text(encoding="utf-8")
        assert '"music"' in text
        assert '"music_prompt"' in text
        # The scene description belongs to the other prompt.
        for visual in ("num_frames", "frame_rate", "negative_prompt", "width"):
            assert visual not in text, (language, visual)
        assert "instrumental" in text or "инструментальн" in text


def test_the_decision_is_a_second_independent_call():
    source = MULTIMODAL.read_text(encoding="utf-8")

    assert "def generate_video_music(" in source
    assert '"create_video_music.template"' in source
    assert "video_query" in source
    # It must not accept the visual prompt as an input.
    body = source.split("def generate_video_music(", 1)[1].split("\n    def ", 1)[0]
    assert "prompt_data" not in body


def test_the_decision_happens_while_the_model_is_loaded():
    """After generate_video_params and before the unload that frees the card."""
    source = QUEUE.read_text(encoding="utf-8")
    start = source.index("music_request: dict[str, Any]")
    params = source.index("generate_video_params(", 0)
    unload = source.index("self._unload_llamacpp_models()", start)

    assert params < start < unload
    assert "generate_video_music(video_prompt" in source


def test_the_mux_command_keeps_the_video_and_levels_the_sound():
    source = QUEUE.read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert '"ffmpeg"' in body
    assert '"-c:v", "copy"' in body
    assert '"0:v:0"' in body
    assert '"1:a:0"' in body
    assert '"-shortest"' in body
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in body


def test_the_track_is_at_least_ten_seconds_and_covers_the_clip():
    """The sidecar refuses anything shorter; the mux cuts the rest with -shortest."""
    source = QUEUE.read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "max(10, int(clip_seconds) + 1)" in body


def test_a_failed_soundtrack_still_returns_the_clip():
    queue_source = QUEUE.read_text(encoding="utf-8")
    body = queue_source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert 'return None, "music"' in body
    assert 'return None, "mux"' in body
    # The caller keeps the existing file_path and adds a localized note.
    assert "The music could not be generated; the clip has no sound." in queue_source


def test_the_release_after_the_mux_never_restarts_the_sidecar_unnecessarily():
    source = QUEUE.read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "rm.release_music_vram()" in body
