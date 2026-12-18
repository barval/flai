"""Configurable web chat and login rate limits."""

from __future__ import annotations

import pytest
from flask import Flask


@pytest.mark.unit
def test_rate_limit_helpers_use_configured_values():
    from app.routes.auth import _login_rate_limit
    from app.routes.messages import _web_send_rate_limit

    app = Flask(__name__)
    with app.app_context():
        assert _login_rate_limit() == "5 per minute;30 per hour"
        assert _web_send_rate_limit() == "30 per minute;600 per hour"
        app.config["LOGIN_RATE_LIMIT"] = "2 per minute"
        app.config["WEB_SEND_RATE_LIMIT"] = "3 per minute"
        assert _login_rate_limit() == "2 per minute"
        assert _web_send_rate_limit() == "3 per minute"


@pytest.mark.unit
def test_rate_limits_are_admin_panel_settings():
    from app.settings_registry import DESCRIPTIONS, GROUPS, movable_keys

    keys = movable_keys()
    assert "WEB_SEND_RATE_LIMIT" in keys
    assert "LOGIN_RATE_LIMIT" in keys
    api_keys = GROUPS["api"][1]
    assert "WEB_SEND_RATE_LIMIT" in api_keys
    assert "LOGIN_RATE_LIMIT" in api_keys
    assert DESCRIPTIONS["WEB_SEND_RATE_LIMIT"]
    assert DESCRIPTIONS["LOGIN_RATE_LIMIT"]


@pytest.mark.integration
def test_web_send_rate_limit_uses_config(test_app, client):
    from app import limiter

    test_app.config["RATELIMIT_ENABLED"] = True
    test_app.config["WEB_SEND_RATE_LIMIT"] = "2 per minute"
    limiter.reset()
    try:
        assert client.post("/api/send_message").status_code == 401
        assert client.post("/api/send_message").status_code == 401
        response = client.post("/api/send_message")
        assert response.status_code == 429
    finally:
        limiter.reset()
        test_app.config["RATELIMIT_ENABLED"] = False


@pytest.mark.integration
def test_login_rate_limit_uses_config(test_app, client):
    from app import limiter

    test_app.config["RATELIMIT_ENABLED"] = True
    test_app.config["LOGIN_RATE_LIMIT"] = "2 per minute"
    limiter.reset()
    try:
        data = {"login": "rate-limit-probe", "password": "wrong-password"}
        for _ in range(2):
            response = client.post("/login", data=data)
            assert response.status_code != 429
        assert client.post("/login", data=data).status_code == 429
    finally:
        limiter.reset()
        test_app.config["RATELIMIT_ENABLED"] = False
