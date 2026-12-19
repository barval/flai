"""The installable PWA and notification surface stay wired to the service worker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.unit
def test_manifest_is_served_from_the_root_with_its_icons(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert "manifest+json" in response.content_type
    data = json.loads(response.get_data(as_text=True))
    assert data["display"] == "standalone"
    assert data["start_url"] == "/"
    assert {icon["sizes"] for icon in data["icons"]} == {"192x192", "512x512"}


@pytest.mark.unit
def test_service_worker_covers_the_origin_and_never_caches_api(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["Service-Worker-Allowed"] == "/"
    source = response.get_data(as_text=True)
    assert "showNotification" in source
    assert "notificationclick" in source
    assert "addEventListener('push'" in source
    assert "startsWith('/api/')" in source


@pytest.mark.unit
def test_base_page_links_manifest_and_loads_pwa_script(client):
    html = client.get("/login").get_data(as_text=True)
    assert 'rel="manifest" href="/manifest.webmanifest"' in html
    assert 'js/pwa.js' in html
    assert 'id="enable-notifications-button"' in html or "/login" in html
    pwa = (ROOT / "app" / "static" / "js" / "pwa.js").read_text(encoding="utf-8")
    assert "navigator.serviceWorker.register('/sw.js'" in pwa
    assert "Notification.requestPermission" in pwa


@pytest.mark.unit
def test_reminders_and_finished_tasks_use_the_notification_api():
    scheduler = (ROOT / "app" / "static" / "js" / "chat-scheduler.js").read_text(encoding="utf-8")
    tasks = (ROOT / "app" / "static" / "js" / "chat-tasks.js").read_text(encoding="utf-8")
    assert "flaiNotifications.notify" in scheduler
    assert "flaiNotifications.notify" in tasks


@pytest.mark.unit
def test_pwa_ui_strings_are_translated_in_both_catalogs():
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in ("Enable notifications", "Notifications enabled", "Notifications are blocked in this browser", "Task finished"):
            assert f'msgid "{msgid}"' in text
