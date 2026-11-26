"""Password-protected folder shares: short-lived HMAC access tokens.

Token binds share id + token + password hash + expiry, so改密码/撤销后旧 access 立即失效。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from app.config import settings

ACCESS_TTL = 7200


def _binding(share) -> list:
    return [
        share.id,
        share.token,
        share.password_hash,
        share.expires_at.isoformat() if share.expires_at else None,
    ]


def sign_access(share, ttl: int = ACCESS_TTL) -> str:
    exp = int(time.time()) + ttl
    payload = _binding(share) + [exp]
    raw = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(',', ':')).encode()).decode().rstrip('=')
    sig = hmac.new(settings.SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return raw + '.' + sig


def verify_access(share, access: str | None) -> bool:
    if not access or '.' not in access:
        return False
    raw, sig = access.rsplit('.', 1)
    if len(sig) != 64 or not sig.isascii():
        return False
    expected = hmac.new(settings.SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return False
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
    except (ValueError, TypeError):
        return False
    if not isinstance(payload, list) or len(payload) != 5:
        return False
    try:
        return payload[:4] == _binding(share) and int(payload[4]) > int(time.time())
    except (TypeError, ValueError):
        return False
