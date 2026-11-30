"""API access tokens (short-lived JWTs) and the refresh token cookie.

The access token is sent as `Authorization: Bearer <jwt>` and lasts ACCESS_MINUTES. It names the signed-in device
(`sid`), and every request checks that the device's session still exists, so logging out ends it at once.
The refresh token is an opaque random value kept only in an httpOnly cookie (page scripts cannot read it) and stored
hashed in the `sessions` table; `POST /auth/refresh` swaps it for a new one and a new access token.
"""

import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Response

from ..config import Settings
from ..db import REFRESH_DAYS

ACCESS_MINUTES = 15
ALGORITHM = "HS256"
ISSUER = "aztusp"
AUDIENCE = "aztusp-api"
TOKEN_TYPE = "access"
# Small clock differences between servers must not reject a fresh token.
LEEWAY_SECONDS = 30

REFRESH_COOKIE = "aztusp_refresh"
# The cookie is only sent to the auth endpoints, never with ordinary data requests.
REFRESH_COOKIE_PATH = "/api/v1/auth"
# POST /auth/refresh requires this header. A custom header makes browsers send a CORS preflight first, which other
# origins (other alakbaroff.com subdomains included, which SameSite does not stop) fail.
REFRESH_HEADER = "X-Requested-With"
REFRESH_HEADER_VALUE = "aztusp"


def issue_access(settings: Settings, user_id: int, session_id: int) -> tuple[str, int]:
    """A signed access token for this device, and its lifetime in seconds."""
    now = datetime.now(timezone.utc)
    lifetime = timedelta(minutes=ACCESS_MINUTES)
    claims = {
        "sub": str(user_id),
        "sid": str(session_id),
        "iat": now,
        "exp": now + lifetime,
        "jti": secrets.token_urlsafe(12),
        "iss": ISSUER,
        "aud": AUDIENCE,
        "typ": TOKEN_TYPE,
    }
    return jwt.encode(claims, settings.jwt_key, algorithm=ALGORITHM), int(lifetime.total_seconds())


def decode_access(settings: Settings, token: str) -> tuple[int, int] | None:
    """(user id, session id) of a valid access token, or None when it is malformed, forged, expired or not ours."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_key,
            # Pinned: a token claiming `none` or another algorithm is refused instead of trusted.
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "sid", "iss", "aud"]},
        )
        if claims.get("typ") != TOKEN_TYPE:
            return None
        return int(claims["sub"]), int(claims["sid"])
    except (jwt.PyJWTError, ValueError, TypeError):
        return None


def set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        token,
        max_age=REFRESH_DAYS * 24 * 60 * 60,
        path=REFRESH_COOKIE_PATH,
        secure=settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )


def clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, secure=settings.cookie_secure, httponly=True, samesite="strict"
    )
