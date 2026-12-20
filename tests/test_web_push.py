"""Optional Web Push: subscription validation, VAPID, RFC 8291 encryption and wiring."""

from __future__ import annotations

import base64
import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from flask import Flask

from app import web_push

ROOT = Path(__file__).resolve().parents[1]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _browser_keys():
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_bytes = private_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    auth_secret = os.urandom(16)
    return private_key, public_bytes, auth_secret


def _decrypt(body: bytes, private_key: ec.EllipticCurvePrivateKey, public_bytes: bytes, auth_secret: bytes) -> bytes:
    salt = body[:16]
    id_len = body[20]
    header_end = 21 + id_len
    header = body[:header_end]
    as_public_bytes = body[21:header_end]
    ciphertext = body[header_end:]
    as_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public_bytes)
    ecdh = private_key.exchange(ec.ECDH(), as_public)
    key_info = b"WebPush: info\x00" + public_bytes + as_public_bytes
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info).derive(ecdh)
    cek = HKDF(
        algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00"
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00"
    ).derive(ikm)
    plaintext = AESGCM(cek).decrypt(nonce, ciphertext, header)
    assert plaintext.endswith(b"\x02")
    return plaintext[:-1]


@pytest.mark.unit
def test_vapid_key_is_generated_once_with_private_permissions(tmp_path):
    path = tmp_path / "keys" / "vapid.json"
    web_push.reset_key_cache()
    first = web_push.vapid_public_key_b64(str(path))
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(_b64d(first)) == 65
    second = web_push.vapid_public_key_b64(str(path))
    assert second == first
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["private_key"] and data["public_key"]
    web_push.reset_key_cache()


@pytest.mark.unit
def test_vapid_jwt_is_es256_and_verifiable(tmp_path):
    path = tmp_path / "vapid.json"
    web_push.reset_key_cache()
    key = web_push.vapid_private_key(str(path))
    token = web_push.build_vapid_jwt("https://push.example.test/send/abc", key, now=1_700_000_000)
    header_b64, claims_b64, signature_b64 = token.split(".")
    header = json.loads(_b64d(header_b64))
    claims = json.loads(_b64d(claims_b64))
    assert header == {"typ": "JWT", "alg": "ES256"}
    assert claims["aud"] == "https://push.example.test"
    assert claims["exp"] == 1_700_000_000 + web_push.VAPID_TTL_S
    assert claims["sub"].startswith("mailto:")
    raw_sig = _b64d(signature_b64)
    assert len(raw_sig) == 64
    r, s = int.from_bytes(raw_sig[:32], "big"), int.from_bytes(raw_sig[32:], "big")
    public_key = key.public_key()
    public_key.verify(
        encode_dss_signature(r, s),
        f"{header_b64}.{claims_b64}".encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )
    web_push.reset_key_cache()


@pytest.mark.unit
def test_encrypt_payload_decrypts_with_the_browser_private_key():
    private_key, public_bytes, auth_secret = _browser_keys()
    payload = json.dumps({"title": "Reminder", "body": "Test"}).encode("utf-8")
    body = web_push.encrypt_payload(payload, _b64(public_bytes), _b64(auth_secret))
    assert body[20] == 65
    assert _decrypt(body, private_key, public_bytes, auth_secret) == payload


@pytest.mark.unit
def test_validate_subscription_accepts_browser_shape_and_rejects_bad_values():
    _, public_bytes, auth_secret = _browser_keys()
    endpoint, p256dh, auth = web_push.validate_subscription(
        {"endpoint": "https://push.example.test/x", "keys": {"p256dh": _b64(public_bytes), "auth": _b64(auth_secret)}}
    )
    assert endpoint.startswith("https://") and len(_b64d(p256dh)) == 65 and len(_b64d(auth)) == 16
    bad = [
        {"endpoint": "http://push.example.test/x", "keys": {"p256dh": _b64(public_bytes), "auth": _b64(auth_secret)}},
        {"endpoint": "https://push.example.test/x", "keys": {"p256dh": "abc", "auth": _b64(auth_secret)}},
        {"endpoint": "https://push.example.test/x", "keys": {"p256dh": _b64(public_bytes), "auth": "abc"}},
        "not-an-object",
    ]
    for payload in bad:
        with pytest.raises(web_push.PushError):
            web_push.validate_subscription(payload)


@pytest.mark.unit
def test_send_to_user_encrypts_posts_and_drops_gone_endpoints(tmp_path):
    private_key, public_bytes, auth_secret = _browser_keys()
    app = Flask("push-test")
    app.config["WEB_PUSH_VAPID_FILE"] = str(tmp_path / "vapid.json")
    subscription = {
        "id": "s1",
        "user_id": "alice",
        "endpoint": "https://push.example.test/send/1",
        "p256dh": _b64(public_bytes),
        "auth": _b64(auth_secret),
    }
    responses = [type("R", (), {"status_code": 201})(), type("R", (), {"status_code": 410})()]
    captured = []

    def fake_post(url, data=None, headers=None, timeout=None):
        captured.append((url, data, headers))
        return responses.pop(0)

    with (
        patch.object(web_push, "vapid_private_key", return_value=private_key),
        patch("app.web_push.requests.post", side_effect=fake_post),
        patch("app.db.list_push_subscriptions", return_value=[subscription, dict(subscription, endpoint="https://push.example.test/send/2")]),
        patch("app.db.delete_push_subscription_by_endpoint") as drop,
    ):
        delivered = web_push.send_to_user(app, "alice", "Reminder", "Time to check the oven")

    assert delivered == 1
    assert drop.call_args[0][0] == "https://push.example.test/send/2"
    assert len(captured) == 2
    url, body, headers = captured[0]
    assert url == subscription["endpoint"]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Authorization"].startswith("vapid t=")
    plaintext = _decrypt(body, private_key, public_bytes, auth_secret)
    assert json.loads(plaintext)["body"] == "Time to check the oven"


@pytest.mark.unit
def test_push_routes_require_login_validate_and_store_owner_scoped(client, tmp_path):
    with client.session_transaction() as browser_session:
        browser_session["login"] = "alice"
        browser_session["user_id"] = "alice"
    _, public_bytes, auth_secret = _browser_keys()
    payload = {
        "endpoint": "https://push.example.test/send/1",
        "keys": {"p256dh": _b64(public_bytes), "auth": _b64(auth_secret)},
    }
    with (
        patch("app.web_push.vapid_public_key_b64", return_value="pubkey"),
        patch("app.db.save_push_subscription") as save,
        patch("app.db.delete_push_subscription", return_value=True) as delete,
    ):
        key_response = client.get("/api-keys/push/key")
        assert key_response.status_code == 200
        assert key_response.get_json()["public_key"] == "pubkey"
        sub_response = client.post("/api-keys/push/subscribe", json=payload)
        assert sub_response.status_code == 200
        save.assert_called_once()
        assert save.call_args[0][0] == "alice"
        bad_response = client.post("/api-keys/push/subscribe", json={"endpoint": "http://bad"})
        assert bad_response.status_code == 400
        unsub_response = client.post("/api-keys/push/unsubscribe", json={"endpoint": payload["endpoint"]})
        assert unsub_response.status_code == 200
        delete.assert_called_once_with("alice", payload["endpoint"])

    with client.session_transaction() as browser_session:
        browser_session.clear()
    assert client.get("/api-keys/push/key").status_code == 401
    assert client.post("/api-keys/push/subscribe", json=payload).status_code == 401
    assert client.post("/api-keys/push/unsubscribe", json={"endpoint": "x"}).status_code == 401


@pytest.mark.unit
def test_web_push_surfaces_and_triggers_are_wired():
    pwa = (ROOT / "app" / "static" / "js" / "pwa.js").read_text(encoding="utf-8")
    assert "pushManager.subscribe" in pwa
    assert "/api-keys/push/key" in pwa and "/api-keys/push/subscribe" in pwa
    assert "/api-keys/push/unsubscribe" in pwa
    sw = (ROOT / "app" / "static" / "sw.js").read_text(encoding="utf-8")
    assert "visibilityState === 'visible'" in sw and "clients.matchAll" in sw
    base = (ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    for needle in ('id="enable-push-button"', 'id="push-section"', "Background notifications"):
        assert needle in base
    scheduler = (ROOT / "app" / "scheduler.py").read_text(encoding="utf-8")
    assert "web_push.notify(" in scheduler
    events = (ROOT / "app" / "tasks" / "events.py").read_text(encoding="utf-8")
    assert "_notify_task_finished" in events and "web_push.notify(" in events
    schema = (ROOT / "app" / "database.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS push_subscriptions" in schema
    for rel in (".env.example", "app/config.py"):
        assert "WEB_PUSH_VAPID_FILE" in (ROOT / rel).read_text(encoding="utf-8")
    for rel in ("requirements.txt", "pyproject.toml"):
        assert "cryptography>=51.0.1" in (ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.unit
def test_web_push_ui_strings_exist_in_both_catalogs():
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in (
            "Background notifications",
            "Enable background notifications",
            "Disable background notifications",
            "Background notifications are enabled",
            "Background notifications are off",
            "Background notifications are not supported in this browser",
            "Could not enable background notifications",
            "Web Push is not available",
        ):
            assert f'msgid "{msgid}"' in text
