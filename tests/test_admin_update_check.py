"""Admin update check: explicit, cached, read-only, no background polling."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from app import update_check

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clear_update_cache():
    update_check._cache["at"] = 0.0
    update_check._cache["data"] = None
    yield
    update_check._cache["at"] = 0.0
    update_check._cache["data"] = None


@pytest.mark.unit
def test_update_check_compares_versions_and_caches(monkeypatch):
    monkeypatch.setattr(update_check, "_fetch_latest_release", lambda: ("14.3.0", "https://example.test/release"))
    result = update_check.check_for_update("14.2")
    assert result["latest"] == "14.3.0"
    assert result["update_available"] is True
    assert result["url"] == "https://example.test/release"
    # A second call in the TTL uses the cached answer and does not fetch again.
    monkeypatch.setattr(update_check, "_fetch_latest_release", lambda: (_ for _ in ()).throw(AssertionError("refetch")))
    assert update_check.check_for_update("14.2")["latest"] == "14.3.0"


@pytest.mark.unit
def test_update_check_reports_failure_without_raising(test_app, monkeypatch):
    monkeypatch.setattr(update_check, "_fetch_latest_release", lambda: (_ for _ in ()).throw(RuntimeError("offline")))
    with test_app.app_context():
        result = update_check.check_for_update("14.2")
    assert result["error"] == "unavailable"
    assert result["update_available"] is False


@pytest.mark.unit
def test_update_endpoint_requires_admin_and_returns_banner_data(client, test_app):
    response = client.get("/admin/api/update-check")
    assert response.status_code == 403
    with client.session_transaction() as browser_session:
        browser_session["is_admin"] = True
        browser_session["login"] = "admin"
    with patch("app.update_check.check_for_update", return_value={
        "current": "14.2", "latest": "14.3", "update_available": True,
        "url": "https://example.test/release", "error": None,
    }):
        response = client.get("/admin/api/update-check")
    assert response.status_code == 200
    assert response.get_json()["update_available"] is True


@pytest.mark.unit
def test_admin_ui_has_an_explicit_update_button_and_banner():
    html = (ROOT / "app" / "templates" / "admin.html").read_text(encoding="utf-8")
    script = (ROOT / "app" / "static" / "js" / "admin-update.js").read_text(encoding="utf-8")
    assert 'id="check-updates-button"' in html
    assert 'id="update-banner"' in html
    assert "/admin/api/update-check" in script
    assert "setInterval" not in script


@pytest.mark.unit
def test_update_banner_strings_are_translated_in_both_catalogs():
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in ("Check for updates", "Update available: v{version}", "You are running the latest version (v{version})", "Could not check for updates", "Open release page"):
            assert f'msgid "{msgid}"' in text
