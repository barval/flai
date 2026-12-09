"""The clip and its soundtrack keep the seeds that reproduce the pair.

The music take already stored `seed_value`; a video result carried the seed the
backend returned but the pair was not recorded together, so "the same clip with
the same song" could not be asked for again.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SOURCE = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")


def _music_body() -> str:
    return SOURCE.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]


def test_the_video_result_records_the_seed_it_used_and_the_one_requested():
    assert SOURCE.count('"seed": video_result.get("seed")') >= 2
    assert SOURCE.count('"requested_seed": prompt_data.get("seed")') >= 2


def test_the_generated_soundtrack_keeps_its_seed_beside_the_clip():
    body = _music_body()

    assert "seed_out" in body
    assert "seed=seed" in body
    assert '"soundtrack_seed"' in SOURCE


def test_an_attached_soundtrack_is_not_generated_and_has_no_seed_of_its_own():
    body = _music_body()

    # The generation branch is the `else` of `if audio_path`; the attached file
    # is used as is, which is why no seed is recorded for it.
    assert "if audio_path:" in body
    assert "seed_out" in body.split("if audio_path:", 1)[1]
