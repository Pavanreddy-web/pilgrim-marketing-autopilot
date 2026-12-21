import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from app.core.config import Settings, get_settings

ADMIN_COOKIE = "pilgrim_admin_session"
SESSION_MAX_AGE_SECONDS = 12 * 60 * 60
_SESSION_PREFIX = b"pilgrim-admin-session-v1:"


def create_session_token(email: str, secret: str, expires_at: int) -> str:
    payload = json.dumps(
        {"email": email, "exp": expires_at}, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    encoded_payload = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = hmac.new(
        secret.encode("utf-8"), _SESSION_PREFIX + encoded_payload, hashlib.sha256
    ).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=")
    return f"{encoded_payload.decode('ascii')}.{encoded_signature.decode('ascii')}"


def _decode_session_token(token: str, secret: str) -> dict[str, Any] | None:
    if len(token) > 2048:
        return None
    try:
        encoded_payload, encoded_signature = token.split(".", maxsplit=1)
        payload_bytes = encoded_payload.encode("ascii")
        signature = base64.b64decode(
            encoded_signature + "=" * (-len(encoded_signature) % 4),
            altchars=b"-_",
            validate=True,
        )
        expected = hmac.new(
            secret.encode("utf-8"), _SESSION_PREFIX + payload_bytes, hashlib.sha256
        ).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload = base64.b64decode(
            encoded_payload + "=" * (-len(encoded_payload) % 4),
            altchars=b"-_",
            validate=True,
        )
        claims = json.loads(payload)
        if (
            not isinstance(claims, dict)
            or not isinstance(claims.get("email"), str)
            or not isinstance(claims.get("exp"), int)
            or claims["exp"] <= int(time.time())
        ):
            return None
        return claims
    except (ValueError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
        return None


def require_admin(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> str:
    secret = settings.session_secret.get_secret_value()
    if len(secret) < 32 or not settings.admin_email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    token = request.cookies.get(ADMIN_COOKIE, "")
    claims = _decode_session_token(token, secret) if token else None
    if claims is None or not hmac.compare_digest(
        claims["email"].encode("utf-8"), settings.admin_email.strip().encode("utf-8")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Cookie"},
        )
    return claims["email"]


def session_cookie_is_secure(settings: Settings) -> bool:
    return settings.app_env.casefold() not in {"development", "test"}
