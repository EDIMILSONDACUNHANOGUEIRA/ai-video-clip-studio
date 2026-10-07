"""Short-lived HMAC tokens for local signed upload/download URLs.

The token travels as one URL path segment, so it only uses ``[A-Za-z0-9_-]``:
a base64url JSON payload followed by a fixed-length base64url HMAC-SHA256.
It authorizes exactly one storage key, one purpose and a size limit until it expires.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

SIGNATURE_LENGTH = 43  # base64url of 32 bytes, without padding
PURPOSES = frozenset({"upload", "download"})


class InvalidToken(ValueError):
    pass


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class UrlSigner:
    def __init__(self, secret: str, *, clock=time.time):
        if len(secret) < 16:
            raise ValueError("Signing secret is too short")
        # Domain separation: never reuse the raw session secret as this HMAC key.
        self._key = hashlib.sha256(b"studio-storage-url-v1\0" + secret.encode("utf-8")).digest()
        self._clock = clock

    def _signature(self, payload: str) -> str:
        return _encode(hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).digest())

    def sign(self, purpose: str, claims: dict, ttl_seconds: int) -> tuple[str, int]:
        if purpose not in PURPOSES or not 1 <= ttl_seconds <= 3600:
            raise ValueError("Invalid signing request")
        expires = int(self._clock()) + ttl_seconds
        body = json.dumps({**claims, "p": purpose, "x": expires}, separators=(",", ":"), sort_keys=True)
        payload = _encode(body.encode("utf-8"))
        return payload + self._signature(payload), expires

    def verify(self, token: str, purpose: str) -> dict:
        if not isinstance(token, str) or not 50 <= len(token) <= 2048:
            raise InvalidToken("malformed")
        payload, signature = token[:-SIGNATURE_LENGTH], token[-SIGNATURE_LENGTH:]
        if not hmac.compare_digest(signature, self._signature(payload)):
            raise InvalidToken("signature")
        try:
            claims = json.loads(_decode(payload))
        except (ValueError, UnicodeDecodeError):
            raise InvalidToken("payload") from None
        if not isinstance(claims, dict) or claims.get("p") != purpose:
            raise InvalidToken("purpose")
        if not isinstance(claims.get("x"), int) or claims["x"] < int(self._clock()):
            raise InvalidToken("expired")
        return claims
