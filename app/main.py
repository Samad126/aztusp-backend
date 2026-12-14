import os
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.deps import get_store, get_timetable_source
from .api.errors import register_error_handlers
from .api.routers import auth, courses, me, notifications, preferences, system, telegram
from .observability import setup as setup_logging

setup_logging("api")

API_PREFIX = "/api/v1"

DESCRIPTION = """
Lets each student sign in with **their own** university account, read their data
(profile, scores, timetable, notices, courses and lecture plans) as JSON, change their
site password, and set a profile photo. Students can also get a Telegram or email message when a watched result changes.

## How to use

1. `POST /auth/login` with your site username and password. The response contains an **access_token** (a signed JWT), which lasts 15 minutes, and sets a refresh token cookie that lasts 30 days.
2. Click **Authorize** (top right) and paste the access token, or send `Authorization: Bearer <access_token>`. When it expires (`401` with `WWW-Authenticate: Bearer error="invalid_token"`), `POST /auth/refresh` with the cookie and the header `X-Requested-With: aztusp` returns a new one.
3. Call any endpoint under *My data* and *Courses*. Data is read from the university site on every request, so calls can take a few seconds.
4. For result messages: `POST /me/telegram/link` and open the link in Telegram, then `PUT /me/notifications` with the fields to watch. Your login password is saved and used for the checks, and an email is optional once Telegram is connected. See *Notifications*.
5. To change the site password: `POST /me/password` with `password`, `confirm_password` and optionally `current_password` (else the saved one is used). `changed` is `true` when the site then signs in with the new password; otherwise `messages` has the site's answer. After a change, the saved password is updated too, so notifications keep working.
6. To set a profile photo: `PUT /me/photo` with the image file as the request body (JPEG, PNG or WebP, 10 MB at most). `GET /me/photo` returns it and `DELETE /me/photo` removes it. The photo is kept in this service, not on the university site.
7. To sign out: `POST /auth/logout`. It ends this device's login, so its access and refresh tokens stop working; other devices stay signed in. When it was the last device it also signs out of the university site. Your saved data is kept, so change notifications keep running.

## Privacy

* Your site password is kept **encrypted** from the login onward, so change notifications can sign in every 30 minutes and check your scores. A password change or a new login replaces it. Logging out and turning notifications off keep it.
* Your email, watched fields, last results and Telegram chat are kept only while notifications are on. Turning them off deletes the email and results (the Telegram link stays until you disconnect it). Logging out does not change them.
* Only the resulting site session cookies are kept, **encrypted** in the database. Logging out of the last device also signs out of the university dashboard and SSO, and drops those cookies.
* Your profile photo is kept until you replace or delete it. Logging out keeps it.
* Access tokens are signed JWTs that last 15 minutes and are checked against the device's session on every request, so logging out ends them at once. The refresh token lives only in an httpOnly cookie and is stored as a SHA-256 hash, so it cannot be recovered. Each refresh replaces it, and the device stays signed in 30 days after its last refresh; a replaced refresh token used again ends that device's session. Each login adds a session for that device (up to 10 devices); signing in on another device does not sign this one out. With `stay_signed_in` on (`PUT /me/preferences`, off by default) the site session is reopened with the saved password when it runs out.
* If the site session expires, data endpoints answer `401` and you need to log in again.
"""

TAGS = [
    {"name": "Auth", "description": "Sign in with a site account, refresh the access token and sign out."},
    {"name": "My data", "description": "Your pages on the university site as JSON, scraped live on each request, and your profile photo."},
    {"name": "Courses", "description": "Courses linked from the dashboard and their lecture plans."},
    {
        "name": "Notifications",
        "description": "Get a message by email, on Telegram, or both when a watched result changes. Connect Telegram with a link, then turn notifications on.",
    },
    {"name": "System", "description": "Service status and metadata."},
]

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Connect and create tables now, so a bad config or unreachable database stops startup
    # with a clear error instead of failing every request later. The timetable config is checked the same way.
    get_store()
    get_timetable_source()
    yield

app = FastAPI(
    lifespan=lifespan,
    title="AZTUSP Backend",
    summary="Per-user scraping API for the university student portal.",
    description=DESCRIPTION,
    version="8.0.2",
    license_info={"name": "MIT", "identifier": "MIT"},
    openapi_tags=TAGS,
)
register_error_handlers(app)

# The web frontend lives on another origin. Auth is a bearer header, not cookies, so no credentials are needed.
# Local development goes through the Vite proxy (same origin), so no localhost origin is allowed by default.
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "https://aztu.alakbaroff.com").split(",")
    if origin.strip()
]
if "*" in CORS_ORIGINS:
    # A wildcard together with credentials would let any site read signed-in responses.
    raise RuntimeError("CORS_ORIGINS must list origins explicitly; '*' is not allowed")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    # sentry-trace and baggage link a frontend error to the backend error of the same request.
    # X-Requested-With is required by POST /auth/refresh. Credentials let the browser send the refresh token cookie.
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "sentry-trace", "baggage"],
    allow_credentials=True,
    # WWW-Authenticate tells the frontend that a 401 is an expired access token (refresh) and not a site session.
    expose_headers=["Content-Disposition", "WWW-Authenticate"],
)

# Health stays unversioned: Docker, CI and the reverse proxy probe it.
app.include_router(system.router)

# Current, documented API.
v1 = APIRouter(prefix=API_PREFIX)
for router in (auth.router, me.router, preferences.router, notifications.router, telegram.router, courses.router):
    v1.include_router(router)
app.include_router(v1)
