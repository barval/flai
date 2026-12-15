"""Text static assets and HTML pages are gzipped when the client accepts it."""

import gzip

import pytest


@pytest.mark.unit
def test_static_text_is_gzipped_for_accepting_clients(client):
    response = client.get("/static/js/events.js", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in response.headers.get("Vary", "")
    body = gzip.decompress(response.data).decode("utf-8")
    assert "SSE_RECONCILE_INTERVAL_MS" in body
    assert int(response.headers["Content-Length"]) < 60000


@pytest.mark.unit
def test_static_text_is_not_gzipped_without_accept_encoding(client):
    response = client.get("/static/js/events.js")

    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") is None
    assert b"SSE_RECONCILE_INTERVAL_MS" in response.data


@pytest.mark.unit
def test_html_page_is_gzipped_for_accepting_clients(client):
    response = client.get("/login", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") == "gzip"
    assert b"<html" in gzip.decompress(response.data).lower()
