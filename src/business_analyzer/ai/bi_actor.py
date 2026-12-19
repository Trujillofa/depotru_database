"""Server-signed BI actor identity. The API key is not the user."""

from __future__ import annotations

import hashlib
import hmac
import time


def sign_actor(actor_id: str, secret: str, expires_at: int) -> str:
    message = f"{actor_id}.{int(expires_at)}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_actor(
    actor_id: str,
    expires_at: str,
    mac: str,
    secret: str,
    *,
    now: int | None = None,
) -> str:
    """Return the actor id when the MAC matches. Never hashes the API key."""
    if not actor_id or not secret or not mac or not expires_at:
        raise ValueError("missing actor")
    if any(char in actor_id for char in ("\n", "\r", " ")):
        raise ValueError("invalid actor")
    try:
        exp = int(expires_at)
    except ValueError as exc:
        raise ValueError("invalid expiry") from exc
    current = int(time.time() if now is None else now)
    if exp < current or exp > current + 3600:
        raise ValueError("expired actor")
    expected = sign_actor(actor_id, secret, exp)
    if not hmac.compare_digest(expected, mac.strip().lower()):
        raise ValueError("invalid actor mac")
    return actor_id
