from __future__ import annotations

import hashlib
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from studio_engine.fal_webhook import FalJwksCache, verify_fal_webhook_headers


class _StaticJwksCache(FalJwksCache):
    def __init__(self, initial_keys, rotated_keys=None) -> None:
        super().__init__()
        self._initial = list(initial_keys)
        self._rotated = list(rotated_keys) if rotated_keys is not None else list(initial_keys)
        self.refresh_calls = 0

    def get_keys(self, *, force_refresh: bool = False):
        if force_refresh:
            self.refresh_calls += 1
            return list(self._rotated)
        return list(self._initial)


def _sign_webhook(
    priv_key: Ed25519PrivateKey,
    *,
    request_id: str,
    user_id: str,
    timestamp: int,
    raw_body: bytes,
) -> dict[str, str]:
    body_sha = hashlib.sha256(raw_body).hexdigest()
    msg = "\n".join([request_id, user_id, str(timestamp), body_sha]).encode("utf-8")
    sig_hex = priv_key.sign(msg).hex()
    return {
        "X-Fal-Webhook-Request-Id": request_id,
        "X-Fal-Webhook-User-Id": user_id,
        "X-Fal-Webhook-Timestamp": str(timestamp),
        "X-Fal-Webhook-Signature": sig_hex,
    }


@pytest.mark.unit
def test_fal_webhook_valid_signature() -> None:
    priv = Ed25519PrivateKey.generate()
    cache = _StaticJwksCache([priv.public_key()])
    now = int(time.time())
    raw = b'{"request_id":"req_123","status":"OK","payload":{"video":{"url":"https://x/y.mp4"}}}'
    headers = _sign_webhook(priv, request_id="req_123", user_id="usr_abc", timestamp=now, raw_body=raw)

    ok, reason = verify_fal_webhook_headers(
        headers, raw, cache, expected_user_id="usr_abc", now_epoch=now
    )
    assert ok is True
    assert reason == "ok"


@pytest.mark.unit
def test_fal_webhook_rejects_tampered_body_stale_ts_wrong_user_and_missing_headers() -> None:
    priv = Ed25519PrivateKey.generate()
    cache = _StaticJwksCache([priv.public_key()])
    now = 1_750_000_000
    raw = b'{"request_id":"req_1","status":"OK"}'
    headers = _sign_webhook(priv, request_id="req_1", user_id="usr_1", timestamp=now, raw_body=raw)

    # Tampered raw body
    ok, _ = verify_fal_webhook_headers(headers, b'{"request_id":"req_1","status":"ERROR"}', cache, now_epoch=now)
    assert ok is False

    # Stale timestamp (>300s)
    ok, reason = verify_fal_webhook_headers(headers, raw, cache, now_epoch=now + 301)
    assert ok is False and "leeway" in reason

    # Wrong expected_user_id
    ok, reason = verify_fal_webhook_headers(headers, raw, cache, expected_user_id="usr_other", now_epoch=now)
    assert ok is False and "user ID" in reason

    # Missing header
    partial = {k: v for k, v in headers.items() if k != "X-Fal-Webhook-Signature"}
    ok, reason = verify_fal_webhook_headers(partial, raw, cache, now_epoch=now)
    assert ok is False and "Missing" in reason


@pytest.mark.unit
def test_fal_webhook_refreshes_jwks_on_key_rotation() -> None:
    old_priv = Ed25519PrivateKey.generate()
    new_priv = Ed25519PrivateKey.generate()
    cache = _StaticJwksCache([old_priv.public_key()], rotated_keys=[new_priv.public_key()])
    now = 1_750_000_000
    raw = b'{"request_id":"req_rot","status":"OK"}'
    headers = _sign_webhook(new_priv, request_id="req_rot", user_id="usr_1", timestamp=now, raw_body=raw)

    ok, reason = verify_fal_webhook_headers(headers, raw, cache, now_epoch=now)
    assert ok is True
    assert reason == "ok"
    assert cache.refresh_calls == 1

