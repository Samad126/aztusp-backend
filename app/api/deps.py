from functools import lru_cache

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ..config import Settings
from ..db import User, UserStore
from ..scraping.client import SiteScraper
from ..timetable.config import TimetableSource
from .tokens import decode_access

bearer = HTTPBearer(
    auto_error=False,
    description="`access_token` returned by `POST /auth/login` or `POST /auth/refresh` (lasts 15 minutes). "
    "Paste it without the `Bearer ` prefix.",
)
# Marks the 401s that a refresh fixes, so a client can tell them from a site session that ran out (log in again).
INVALID_TOKEN = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache
def get_store() -> UserStore:
    settings = get_settings()
    return UserStore(settings.database_url, settings.secret_key)


@lru_cache
def get_timetable_source() -> TimetableSource | None:
    return TimetableSource.from_env()


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    settings: Settings = Depends(get_settings),
    store: UserStore = Depends(get_store),
) -> User:
    claims = decode_access(settings, credentials.credentials) if credentials else None
    # The session is looked up as well as the signature checked, so a logged-out device is refused at once.
    user = store.get_by_session(*claims) if claims else None
    if user is None:
        raise HTTPException(status_code=401, detail="Missing, invalid or expired access token", headers=INVALID_TOKEN)
    return user


def current_scraper(
    user: User = Depends(current_user),
    settings: Settings = Depends(get_settings),
    store: UserStore = Depends(get_store),
) -> SiteScraper:
    scraper = SiteScraper(
        settings,
        user.site_username,
        user.cookies,
        on_save=lambda cookies: store.save_cookies(user.id, cookies),
        # Only students who stay signed in get a new site session made for them; everyone else logs in again.
        saved_password=(lambda: store.saved_password(user.id)) if user.stay_signed_in else None,
        stored_cookies=(lambda: store.get_cookies(user.id)) if user.stay_signed_in else None,
    )
    scraper.user = user
    return scraper
