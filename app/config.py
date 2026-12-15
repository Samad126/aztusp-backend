import os
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from dotenv import load_dotenv

load_dotenv()


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    secret_key: str
    database_url: str
    base_domain: str
    login_url: str
    dashboard_url: str
    timeout: float
    telegram_bot_username: str | None = None
    # Signs the API access tokens (JWT). Unset, a key of its own is derived from secret_key (see jwt_key).
    jwt_secret: str | None = field(default=None, repr=False)
    # The refresh token cookie is Secure (sent over HTTPS only). Turn off only for a local backend on plain HTTP.
    cookie_secure: bool = True

    @property
    def jwt_key(self) -> bytes:
        return _jwt_key(self.jwt_secret or "", self.secret_key)

    @classmethod
    def from_env(cls) -> "Settings":
        def required(key: str) -> str:
            value = os.getenv(key, "").strip()
            if not value:
                raise ConfigError(f"Missing required environment variable: {key}")
            return value

        try:
            timeout = float(os.getenv("REQUEST_TIMEOUT", "45"))
        except ValueError:
            raise ConfigError("REQUEST_TIMEOUT must be a number of seconds") from None
        if timeout <= 0:
            raise ConfigError("REQUEST_TIMEOUT must be greater than 0")

        settings = cls(
            secret_key=required("APP_SECRET_KEY"),
            database_url=required("DATABASE_URL"),
            base_domain=required("BASE_DOMAIN").lower().lstrip("."),
            login_url=required("LOGIN_URL"),
            dashboard_url=required("DASHBOARD_URL"),
            timeout=timeout,
            telegram_bot_username=os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@") or None,
            jwt_secret=os.getenv("JWT_SECRET", "").strip() or None,
            cookie_secure=os.getenv("REFRESH_COOKIE_SECURE", "true").strip().lower() not in ("0", "false", "no", "off"),
        )
        if settings.jwt_secret and len(settings.jwt_secret) < 32:
            raise ConfigError("JWT_SECRET must be at least 32 characters")

        for url in (settings.login_url, settings.dashboard_url):
            # Passwords and session cookies travel to these URLs.
            if urlparse(url).scheme != "https":
                raise ConfigError(f"{url} must use https")
            host = urlparse(url).hostname or ""
            if host != settings.base_domain and not host.endswith("." + settings.base_domain):
                raise ConfigError(f"{url} is not on BASE_DOMAIN ({settings.base_domain})")

        return settings


@lru_cache
def _jwt_key(jwt_secret: str, secret_key: str) -> bytes:
    """The JWT signing key: JWT_SECRET when set, otherwise derived from APP_SECRET_KEY with HKDF, so the token
    signatures never use the key that encrypts the stored cookies and passwords."""
    if jwt_secret:
        return jwt_secret.encode()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"aztusp-jwt-access").derive(secret_key.encode())
