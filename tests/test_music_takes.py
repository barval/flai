"""Scoring two takes of the same song, and the queue wiring that uses it."""

from pathlib import Path

from app.music_takes import (
    MUSIC_RECALL_WARN,
    build_lrc,
    lyric_recall,
    lyric_sections,
    lyric_words,
    pick_better,
    section_recall,
)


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


def test_a_section_that_was_not_sung_scores_zero():
    lyrics = "Первая строка текста\nВторая строка\n\nПрипев поётся громко"

    rows = section_recall(lyrics, "первая строка вторая")

    assert rows[0][1] == 0.75
    assert rows[1][1] == 0.0


def test_sections_are_labelled_by_their_first_three_words():
    sections = lyric_sections("Первая строка текста\nВторая строка\n\nПрипев поётся громко")

    assert [label for label, _words in sections] == ["Первая строка текста", "Припев поётся громко"]



def test_lrc_spreads_the_lines_across_the_duration():
    lrc = build_lrc("Первая строка\n[chorus]\nВторая строка", 20)

    assert lrc == "[00:00.00]Первая строка\n[00:10.00]Вторая строка\n"


def test_lrc_is_empty_without_lyrics_or_duration():
    assert build_lrc("", 30) == ""
    assert build_lrc("одна строка", 0) == ""

def test_the_warning_threshold_sits_between_a_weak_and_a_good_take():
    # Measured 2026-12-04: the same configuration scored 0.04 and 0.50 weak, a
    # good take 0.78-0.83.
    assert MUSIC_RECALL_WARN == 0.6


def test_the_queue_renders_two_takes_only_when_it_can_score_them():
    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    task = source.split("def _process_music_gen_task(", 1)[1].split("def _process_voice_isolate_task(", 1)[0]
    assert 'setting("MUSIC_TAKES", 1)' in task
    assert "bool(lyrics.strip())" in task
    assert 'self.app.config.get("WHISPER_GPU")' in task
    assert "_music_take_coverage" in task
    assert "pick_better" in task
    assert '"takes": 2' in task


def test_the_music_task_writes_timed_lyrics_next_to_the_song():
    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    task = source.split("def _process_music_gen_task(", 1)[1].split("\n    def ", 1)[0]

    assert "build_lrc" in task
    assert '"lrc"' in task
    assert "write_document_file" in task
