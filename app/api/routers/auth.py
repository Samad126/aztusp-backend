import logging

import requests
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ...config import Settings
from ...db import Login, UserStore
from ...schemas import Credentials, Detail, OkResponse, TokenResponse
from ...scraping.client import BadCredentials, SiteScraper, dump_cookies
from ..deps import current_scraper, get_settings, get_store
from ..errors import SITE_DOWN, UNAUTHORIZED
from ..ratelimit import FAILED_BY_IP, FAILED_BY_USERNAME, client_ip, too_many
from ..tokens import (
    REFRESH_COOKIE,
    REFRESH_HEADER_VALUE,
    clear_refresh_cookie,
    issue_access,
    set_refresh_cookie,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Auth"])


def _signed_in(response: Response, login: Login, settings: Settings) -> dict:
    """The access token body, with the refresh token set as the cookie."""
    access_token, expires_in = issue_access(settings, login.user_id, login.session_id)
    set_refresh_cookie(response, login.refresh_token, settings)
    # Token answers must never be kept by a cache on the way.
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": access_token, "token_type": "bearer", "expires_in": expires_in}


@router.post(
    "/login",
    summary="Log in with a site account",
    response_model=TokenResponse,
    responses={
        401: {"model": Detail, "description": "The site rejected the username or password."},
        429: {"model": Detail, "description": "Too many wrong passwords for this account or from this address; see `Retry-After`."},
        **SITE_DOWN,
    },
)
def login(
    credentials: Credentials,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    store: UserStore = Depends(get_store),
):
    """Sign in to the university site with the user's own account. Returns a 15-minute access token and sets a
    refresh token cookie (httpOnly, 30 days).

    The session cookies and the password are kept **encrypted**. The password lets change notifications sign in
    later without asking for it again. Logging in again adds a session for
    that device, so other devices stay signed in, and replaces the saved password.
    """
    # Wrong passwords are counted (right ones are not), so a student is not locked out by their own sign-ins.
    account, address = credentials.username.strip().lower(), client_ip(request)
    wait = max(FAILED_BY_USERNAME.wait(account), FAILED_BY_IP.wait(address))
    if wait:
        raise too_many(wait)
    scraper = SiteScraper(settings, credentials.username)
    try:
        scraper.login(credentials.password)
    except BadCredentials:
        FAILED_BY_USERNAME.hit(account)
        FAILED_BY_IP.hit(address)
        raise
    FAILED_BY_USERNAME.clear(account)
    login = store.upsert_login(credentials.username, dump_cookies(scraper.session.cookies), credentials.password)
    return _signed_in(response, login, settings)


@router.post(
    "/refresh",
    summary="Get a new access token",
    response_model=TokenResponse,
    responses={
        401: {"model": Detail, "description": "No refresh cookie, or it expired or was revoked (log in again)."},
        403: {"model": Detail, "description": f"The `X-Requested-With: {REFRESH_HEADER_VALUE}` header is missing."},
    },
)
def refresh(
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE, description="The refresh token cookie set by login. Browsers send it on their own (`credentials: 'include'`)."),
    x_requested_with: str | None = Header(default=None, description="Must be `{}`; guards against cross-site requests.".format(REFRESH_HEADER_VALUE)),
    settings: Settings = Depends(get_settings),
    store: UserStore = Depends(get_store),
):
    """Swap the refresh token cookie for a new one and return a new access token. Send it with the cookie
    (`credentials: 'include'`) and the header `X-Requested-With: aztusp`.

    Each refresh token works once: the answer sets the next one, and the device stays signed in 30 days from now.
    A refresh token that is used again later than a minute after it was replaced ends that device's session.
    """
    if x_requested_with != REFRESH_HEADER_VALUE:
        raise HTTPException(status_code=403, detail="Missing X-Requested-With header")
    login = store.rotate_refresh(refresh_token) if refresh_token else None
    if login is None:
        # The browser keeps the dead cookie otherwise, and sends it on every refresh.
        failed = JSONResponse({"detail": "Missing, invalid or expired refresh token"}, status_code=401)
        clear_refresh_cookie(failed, settings)
        failed.headers["Cache-Control"] = "no-store"
        return failed
    return _signed_in(response, login, settings)


@router.post(
    "/logout",
    summary="Log out of this device",
    response_model=OkResponse,
    responses=UNAUTHORIZED,
)
def logout(
    response: Response,
    scraper: SiteScraper = Depends(current_scraper),
    settings: Settings = Depends(get_settings),
    store: UserStore = Depends(get_store),
):
    """End this device's API session: its access token and refresh token stop working at once, and the refresh
    cookie is cleared. Other devices stay signed in.

    When this was the last signed-in device, the university dashboard and SSO are logged out too and the site session
    cookies are dropped; otherwise the site session is left alone, since the other devices share it.
    The saved password, notification settings, Telegram link and profile photo are kept, so change notifications keep running.
    The session ends even when the university site cannot be reached. A new login is needed afterwards.
    """
    if not store.has_other_sessions(scraper.user):
        try:
            scraper.log_out()
        except requests.RequestException as exc:
            log.warning("Could not log %s out of the university site: %s", scraper.user.site_username, exc)
    store.end_session(scraper.user)
    clear_refresh_cookie(response, settings)
    return {"ok": True}
