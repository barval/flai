"""The SLM recall is warmed before the first question.

Measured 2026-12-13: the first recall after a restart exceeded the 15 s request
timeout, so that answer ran without long-term memory.
"""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

pytestmark = pytest.mark.unit


def test_warmup_calls_recall_with_a_long_timeout():
    from modules.slm import SlmModule

    module = SlmModule.__new__(SlmModule)
    module.url = "http://slm:8766"
    module.available = True
    module.logger = Mock()
    response = Mock(status_code=200)
    with patch("modules.slm.requests.post", return_value=response) as post:
        assert module.warmup() is True
    kwargs = post.call_args.kwargs
    assert kwargs["timeout"] >= 60
    assert post.call_args.args[0].endswith("/recall")
