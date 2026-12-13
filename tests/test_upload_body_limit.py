# tests/test_upload_body_limit.py
"""The body limit must cover the parts it is made of, and 413 must be readable.

A 50 MB document and a 50 MB clip in one message are legal parts that sum past
the old 75 MB body, and Flask's HTML 413 page reached the chat as "invalid
server response" (measured 2026-12-14).
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_the_body_limit_covers_a_document_and_a_clip():
    config = _read("app/config.py")
    assert 'os.getenv("MAX_CONTENT_LENGTH_MB", "256")' in config
    assert 'os.getenv("MAX_DOCUMENT_SIZE_MB", 50)' in config
    document_mb = 50
    clip_mb = 50
    assert document_mb + clip_mb <= 256, "the two heaviest parts must fit in one body"


def test_the_environment_example_matches_the_default():
    assert "MAX_CONTENT_LENGTH_MB=256" in _read(".env.example")


def test_a_too_large_body_answers_in_the_shape_the_caller_reads():
    app = _read("app/__init__.py")
    block = app.split("@app.errorhandler(413)", 1)[1].split("@app.route", 1)[0]
    assert "MAX_CONTENT_LENGTH_MB" in block
    # /v1 keeps the OpenAI envelope, the web chat gets a JSON error string.
    assert 'request.path.startswith("/v1")' in block
    assert "api_error(413" in block
    assert '"error": f"⚠️ {message}"' in block


def test_both_catalogs_carry_the_message():
    msgid = 'msgid "The request is larger than {max} MB; attach smaller files."'
    assert msgid in _read("translations/en/LC_MESSAGES/messages.po")
    assert msgid in _read("translations/ru/LC_MESSAGES/messages.po")
