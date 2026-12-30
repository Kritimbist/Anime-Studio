from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
import time
from typing import Mapping

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

logger = logging.getLogger("studio.fal_webhook")

FAL_JWKS_URL = "https://rest.fal.ai/.well-known/jwks.json"
DEFAULT_JWKS_TTL_SEC = 86_400       # 24 hours per fal.ai docs
REFRESH_COOLDOWN_SEC = 60           # prevents thundering herd on key rotation
DEFAULT_TIMESTAMP_LEEWAY_SEC = 300  # +/- 5 minutes


def _decode_base64url(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


class FalJwksCache:
    """Thread-safe 24-hour cache of Ed25519 public keys fetched from fal.ai JWKS."""

    def __init__(
        self,
        jwks_url: str = FAL_JWKS_URL,
        ttl_sec: int = DEFAULT_JWKS_TTL_SEC,
        refresh_cooldown_sec: int = REFRESH_COOLDOWN_SEC,
        timeout_sec: float = 10.0,
    ) -> None:
        self.jwks_url = jwks_url
        self.ttl_sec = ttl_sec
        self.refresh_cooldown_sec = refresh_cooldown_sec
        self.timeout_sec = timeout_sec
        self._lock = threading.Lock()
        self._keys: list[Ed25519PublicKey] = []
        self._fetched_at: float = 0.0

    def get_keys(self, *, force_refresh: bool = False) -> list[Ed25519PublicKey]:
        now = time.monotonic()
        with self._lock:
            cache_fresh = bool(self._keys) and (now - self._fetched_at) < self.ttl_sec
            if cache_fresh and not force_refresh:
                return list(self._keys)
            if force_refresh and (now - self._fetched_at) < self.refresh_cooldown_sec and self._keys:
                return list(self._keys)

            resp = httpx.get(self.jwks_url, timeout=self.timeout_sec)
            resp.raise_for_status()
            raw_keys = resp.json().get("keys") or []

            parsed: list[Ed25519PublicKey] = []
            for jwk in raw_keys:
                x_val = jwk.get("x")
                if not isinstance(x_val, str):
                    continue
                try:
                    pub_bytes = _decode_base64url(x_val)
                    if len(pub_bytes) == 32:
                        parsed.append(Ed25519PublicKey.from_public_bytes(pub_bytes))
                except Exception as exc:
                    logger.warning("Skipping malformed JWKS entry: %s", exc)

            if not parsed:
                raise RuntimeError(f"No valid Ed25519 public keys returned by {self.jwks_url}")

            self._keys = parsed
            self._fetched_at = now
            return list(self._keys)


def verify_fal_webhook_headers(
    headers: Mapping[str, str],
    raw_body: bytes,
    jwks_cache: FalJwksCache,
    *,
    expected_user_id: str | None = None,
    leeway_sec: int = DEFAULT_TIMESTAMP_LEEWAY_SEC,
    now_epoch: int | None = None,
) -> tuple[bool, str]:
    """
    Verifies a fal.ai webhook delivery using raw (unparsed) body bytes.
    Returns (is_valid, reason).
    """
    lower = {k.lower(): v for k, v in headers.items()}
    request_id = lower.get("x-fal-webhook-request-id")
    user_id = lower.get("x-fal-webhook-user-id")
    timestamp_str = lower.get("x-fal-webhook-timestamp")
    signature_hex = lower.get("x-fal-webhook-signature")

    if not all((request_id, user_id, timestamp_str, signature_hex)):
        return False, "Missing one or more required X-Fal-Webhook-* headers."

    assert request_id and user_id and timestamp_str and signature_hex

    if expected_user_id and not hmac.compare_digest(user_id, expected_user_id):
        return False, "Webhook user ID does not match configured FAL_USER_ID."

    try:
        ts_int = int(timestamp_str)
    except ValueError:
        return False, "Invalid X-Fal-Webhook-Timestamp format."

    current = int(time.time()) if now_epoch is None else now_epoch
    if abs(current - ts_int) > leeway_sec:
        return False, f"Webhook timestamp outside +/-{leeway_sec}s leeway."

    if len(signature_hex) != 128:
        return False, "Invalid Ed25519 signature length."
    try:
        signature_bytes = bytes.fromhex(signature_hex)
    except ValueError:
        return False, "Invalid hex encoding in X-Fal-Webhook-Signature."

    body_sha256_hex = hashlib.sha256(raw_body).hexdigest()
    message = "\n".join([request_id, user_id, timestamp_str, body_sha256_hex]).encode("utf-8")

    # Try cached keys first; force one refresh on failure in case fal rotated keys
    for force in (False, True):
        try:
            keys = jwks_cache.get_keys(force_refresh=force)
        except Exception as exc:
            logger.error("Failed to fetch fal.ai JWKS: %s", exc)
            return False, "Unable to fetch JWKS."

        for pub_key in keys:
            try:
                pub_key.verify(signature_bytes, message)
                return True, "ok"
            except InvalidSignature:
                continue

    return False, "Ed25519 signature did not match any active fal.ai JWKS key."

