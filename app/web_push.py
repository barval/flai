"""Optional standard Web Push delivery (RFC 8030/8291/8292).

A browser subscription is stored per account; sending encrypts a small JSON
notification with ``aes128gcm`` and signs the VAPID JWT with ES256. The
installation needs no third-party account and no bundled relay: the browser's
own push service receives the message, which is why delivery works while FLAI
is closed and requires outbound internet on the server. Everything is best
effort and opt-in per account; when it fails, local notifications and the
scheduler webhook still work.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import struct
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

logger = logging.getLogger(__name__)

TIMEOUT_S = 5.0
DEFAULT_VAPID_FILE = "data/web_push_vapid.json"
VAPID_SUBJECT = "mailto:admin@localhost"
VAPID_TTL_S = 12 * 3600
MAX_PAYLOAD_BYTES = 3000
RECORD_SIZE = 4096
KEY_CACHE: dict[str, ec.EllipticCurvePrivateKey] = {}
_key_cache_lock = threading.Lock()


class PushError(ValueError):
    """Invalid subscription data or an unusable VAPID key."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = str(text or "").strip()
    if not padded:
        raise PushError("empty base64url value")
    padded += "=" * (-len(padded) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise PushError("invalid base64url value") from exc


def _vapid_path(path: str | None = None) -> str:
    if path:
        return path
    try:
        from flask import current_app

        configured = current_app.config.get("WEB_PUSH_VAPID_FILE")
        if configured:
            return str(configured)
    except Exception:  # noqa: BLE001 - outside an app context use the default
        pass
    return DEFAULT_VAPID_FILE


def _write_vapid_file(path: str, private_key: ec.EllipticCurvePrivateKey) -> None:
    numbers = private_key.private_numbers()
    raw_private = numbers.private_value.to_bytes(32, "big")
    public_bytes = private_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = f"{path}.tmp-{os.getpid()}-{threading.get_ident()}"
    payload = json.dumps({"private_key": _b64url_encode(raw_private), "public_key": _b64url_encode(public_bytes)})
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(payload)
    with contextlib.suppress(OSError):
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def _load_private_key(path: str) -> ec.EllipticCurvePrivateKey:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    raw = _b64url_decode(str(data.get("private_key") or ""))
    if len(raw) != 32:
        raise PushError("invalid VAPID private key length")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def vapid_private_key(path: str | None = None) -> ec.EllipticCurvePrivateKey:
    """Load the installation's VAPID key, generating it once on first use."""
    resolved = _vapid_path(path)
    with _key_cache_lock:
        cached = KEY_CACHE.get(resolved)
        if cached is not None:
            return cached
        if os.path.isfile(resolved):
            key = _load_private_key(resolved)
        else:
            key = ec.generate_private_key(ec.SECP256R1())
            _write_vapid_file(resolved, key)
        KEY_CACHE[resolved] = key
        return key


def vapid_public_key_b64(path: str | None = None) -> str:
    public_bytes = vapid_private_key(path).public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint
    )
    return _b64url_encode(public_bytes)


def reset_key_cache() -> None:
    with _key_cache_lock:
        KEY_CACHE.clear()


def build_vapid_jwt(endpoint: str, private_key: ec.EllipticCurvePrivateKey, now: int | None = None) -> str:
    """ES256 JWT for the push endpoint origin (RFC 8292)."""
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc:
        raise PushError("push endpoint must be an https URL")
    header = _b64url_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url_encode(
        json.dumps(
            {
                "aud": f"{parsed.scheme}://{parsed.netloc}",
                "exp": int(now if now is not None else time.time()) + VAPID_TTL_S,
                "sub": VAPID_SUBJECT,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{claims}".encode("ascii")
    der_signature = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_signature)
    raw_signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header}.{claims}.{_b64url_encode(raw_signature)}"


def _hkdf(secret: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt_payload(payload: bytes, p256dh: str, auth: str) -> bytes:
    """RFC 8291/8188 aes128gcm single-record encryption."""
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise PushError("push payload is too large")
    ua_public_bytes = _b64url_decode(p256dh)
    if len(ua_public_bytes) != 65 or ua_public_bytes[0] != 4:
        raise PushError("invalid p256dh public key")
    auth_secret = _b64url_decode(auth)
    if len(auth_secret) != 16:
        raise PushError("invalid auth secret")
    ua_public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_bytes)
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    as_public = ephemeral.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    ecdh_secret = ephemeral.exchange(ec.ECDH(), ua_public_key)
    key_info = b"WebPush: info\x00" + ua_public_bytes + as_public
    ikm = _hkdf(ecdh_secret, auth_secret, key_info, 32)
    salt = os.urandom(16)
    cek = _hkdf(ikm, salt, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(ikm, salt, b"Content-Encoding: nonce\x00", 12)
    header = salt + struct.pack(">I", RECORD_SIZE) + bytes([len(as_public)]) + as_public
    plaintext = payload + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext, header)
    return header + ciphertext


def validate_subscription(payload: Any) -> tuple[str, str, str]:
    """Return ``(endpoint, p256dh, auth)`` or raise :class:`PushError`."""
    if not isinstance(payload, dict):
        raise PushError("subscription must be an object")
    endpoint = str(payload.get("endpoint") or "").strip()
    if len(endpoint) > 4096:
        raise PushError("endpoint is too long")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc:
        raise PushError("push endpoint must be an https URL")
    keys = payload.get("keys") if isinstance(payload.get("keys"), dict) else payload
    p256dh = str((keys or {}).get("p256dh") or "").strip()
    auth = str((keys or {}).get("auth") or "").strip()
    public_bytes = _b64url_decode(p256dh)
    if len(public_bytes) != 65 or public_bytes[0] != 4:
        raise PushError("invalid p256dh public key")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public_bytes)
    except ValueError as exc:
        raise PushError("invalid p256dh public key") from exc
    if len(_b64url_decode(auth)) != 16:
        raise PushError("invalid auth secret")
    return endpoint, p256dh, auth


def build_notification_payload(title: str, body: str, url: str = "/chat", tag: str = "") -> bytes:
    title_text = str(title or "FLAI")
    body_text = str(body or "")
    while len(json.dumps({"title": title_text, "body": body_text}, ensure_ascii=False).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        if body_text:
            body_text = body_text[: max(0, len(body_text) - 100)]
        else:
            title_text = title_text[: max(1, len(title_text) - 100)]
    return json.dumps(
        {"title": title_text, "body": body_text, "url": url or "/chat", "tag": tag or "flai-notification"},
        ensure_ascii=False,
    ).encode("utf-8")


def send_push(
    subscription: dict[str, Any],
    payload: bytes,
    *,
    private_key: ec.EllipticCurvePrivateKey | None = None,
    public_key_b64: str | None = None,
    timeout: float = TIMEOUT_S,
) -> int:
    """POST one encrypted notification; returns the HTTP status, 0 on network error."""
    endpoint = str(subscription.get("endpoint") or "")
    key = private_key or vapid_private_key()
    public_b64 = public_key_b64 or _b64url_encode(
        key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    body = encrypt_payload(payload, str(subscription.get("p256dh") or ""), str(subscription.get("auth") or ""))
    headers = {
        "Authorization": f"vapid t={build_vapid_jwt(endpoint, key)}, k={public_b64}",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "3600",
        "Urgency": "normal",
        "User-Agent": "FLAI-webpush/1",
    }
    try:
        response = requests.post(endpoint, data=body, headers=headers, timeout=timeout)
        return int(response.status_code)
    except Exception as exc:  # noqa: BLE001 - a push failure is never fatal
        logger.warning("web push delivery failed: %s", exc)
        return 0


def send_to_user(
    app: Any,
    login: str,
    title: str,
    body: str,
    url: str = "/chat",
    tag: str = "",
) -> int:
    """Deliver one notification to every subscription of *login*; returns delivered count."""
    if not login:
        return 0
    from app import db

    delivered = 0
    with app.app_context():
        subscriptions = db.list_push_subscriptions(login)
        if not subscriptions:
            return 0
        payload = build_notification_payload(title, body, url=url, tag=tag)
        key = vapid_private_key()
        public_b64 = _b64url_encode(
            key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        )
        for row in subscriptions:
            status = send_push(row, payload, private_key=key, public_key_b64=public_b64)
            if 200 <= status < 300:
                delivered += 1
            elif status in (404, 410):
                db.delete_push_subscription_by_endpoint(str(row.get("endpoint") or ""))
            elif status:
                logger.warning("web push answered %s for %s", status, login)
    return delivered


def notify(
    app: Any,
    login: str,
    title: str,
    body: str,
    url: str = "/chat",
    tag: str = "",
) -> None:
    """Fire delivery in a daemon thread so notifications never delay a task or tick."""
    if not login:
        return
    if getattr(app, "testing", False) or (getattr(app, "config", None) or {}).get("TESTING"):
        return

    def _run() -> None:
        try:
            send_to_user(app, login, title, body, url=url, tag=tag)
        except Exception as exc:  # noqa: BLE001 - last guard before the thread dies
            logger.warning("web push thread failed: %s", exc)

    threading.Thread(target=_run, daemon=True, name="web-push").start()
