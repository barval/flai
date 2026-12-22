"""Human-friendly voice help: no internal topic ids in the spoken answer."""

from app.voice_help import capabilities_text, match_help_topic


def test_capabilities_text_is_natural_and_has_no_topic_ids():
    for lang in ("ru", "en"):
        text = capabilities_text(lang)
        assert text
        assert "web_search" not in text
        assert "Available help topics" not in text
        assert "Доступные темы справки" not in text
        assert "используйте идентификатор" not in text.lower()
        assert "use the topic id" not in text.lower()


def test_general_capabilities_question_does_not_match_a_topic():
    assert match_help_topic("Что ты умеешь?", "что ты умеешь", "ru") is None
    assert match_help_topic("What can you do?", "what can you do", "en") is None
    assert match_help_topic("Кто ты?", "кто ты", "ru") is None
    # A model query echoing the flai_help description must not select a random topic.
    assert match_help_topic("Кто ты?", "вопрос о самом FLAI", "ru") is None
    assert match_help_topic("Что ты умеешь?", "вопрос о самом FLAI", "ru") is None


def test_specific_question_matches_relevant_help_topic():
    assert match_help_topic("Почему не работает веб-поиск?", "веб-поиск", "ru") == "web_search"
    assert match_help_topic("How do I use the model hub?", "model hub", "en") == "model_hub"
