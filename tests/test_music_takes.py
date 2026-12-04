"""Scoring two takes of the same song, and the queue wiring that uses it."""

from pathlib import Path

from app.music_takes import lyric_recall, lyric_words, pick_better


def test_structure_tags_and_short_words_are_ignored():
    words = lyric_words("[verse]\nИ мы идём домой\n[chorus]\nДомой")
    assert words == ["идём", "домой"]


def test_a_full_recall_is_one():
    lyrics = "Мы идём домой"
    assert lyric_recall(lyrics, "мы идём домой") == 1.0


def test_punctuation_case_and_order_do_not_matter():
    lyrics = "Мы идём домой!"
    assert lyric_recall(lyrics, "ДОМОЙ. мы, идём") == 1.0


def test_a_partly_sung_line_scores_partly():
    # Three scored words; two of them came back.
    assert lyric_recall("Мы идём домой сегодня", "мы идём домой") == 0.6667


def test_a_hallucination_scores_zero():
    lyrics = "Мы идём домой"
    assert lyric_recall(lyrics, "Субтитры создавал DimaTorzok") == 0.0
    assert lyric_recall(lyrics, "") == 0.0


def test_no_lyrics_is_not_scored():
    assert lyric_recall("", "что угодно") == 0.0
    assert lyric_recall("[verse]\n[chorus]", "что угодно") == 0.0


def test_the_higher_score_wins_and_a_tie_keeps_the_first():
    assert pick_better(0.04, 0.50) == 1
    assert pick_better(0.50, 0.04) == 0
    assert pick_better(0.2, 0.2) == 0


def test_the_queue_renders_two_takes_only_when_it_can_score_them():
    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    task = source.split("def _process_music_gen_task(", 1)[1].split("def _process_voice_isolate_task(", 1)[0]
    assert 'setting("MUSIC_TAKES", 1)' in task
    assert "bool(lyrics.strip())" in task
    assert 'self.app.config.get("WHISPER_GPU")' in task
    assert "_music_take_recall" in task
    assert "pick_better" in task
    assert '"takes": 2' in task
