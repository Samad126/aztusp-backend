# AZTUSP Backend

[![CI](https://github.com/Samad126/aztusp-backend/actions/workflows/ci.yml/badge.svg)](https://github.com/Samad126/aztusp-backend/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A FastAPI service that lets each student sign in with **their own** university
account and read their data (profile, scores, timetable, notices, courses and
lecture plans) as clean JSON.

It logs in to the university portal on the user's behalf, scrapes the dashboard
pages, and returns structured data with English field names.

## How it works

1. `POST /api/v1/auth/login` with the site username and password. The service signs in
   to the portal and returns an **access token** (a signed JWT, 15 minutes) for that device, and sets a **refresh token**
   in an httpOnly cookie (30 days).
2. Every other request sends the access token as `Authorization: Bearer <access_token>`. When it expires the API answers
   `401` with `WWW-Authenticate: Bearer error="invalid_token"`; `POST /api/v1/auth/refresh` (with the cookie and the header
   `X-Requested-With: aztusp`) returns a new access token and swaps the refresh token.
3. The service loads that user's saved portal session, scrapes the requested page, and returns JSON.
4. Students can also turn on change notifications, so they get a message when a watched result, attendance, individual work or course score changes. See [Grade watcher](#grade-watcher).
5. `POST /api/v1/auth/logout` signs out of the university site too and ends the API session. Saved data is kept, so change notifications keep running.

### Privacy and security

- The site **password is stored**, **encrypted** (Fernet), from the login onward. Change notifications sign in with it, so students don't type it again. Logging in again replaces it. Logging out and turning notifications off keep it.
- The portal's **session cookies** are stored, **encrypted** (Fernet) in PostgreSQL.
- The **profile photo** is stored in this service's database, not on the university site. It is kept until the student replaces or deletes it. Logging out keeps it.
- Logging out also signs out of the university dashboard and SSO, and drops the session cookies. If the university site can't be reached, the API session still ends.
- Access tokens are HS256 JWTs (key `JWT_SECRET`, or derived from `APP_SECRET_KEY`) that last 15 minutes. Each request also checks that the token's device session still exists, so logging out ends it at once.
- Refresh tokens live only in an httpOnly, Secure, SameSite=Strict cookie scoped to `/api/v1/auth`, so page scripts cannot read them, and are stored as **SHA-256 hashes**, one per signed-in device (up to 10). Logging in on another device does not sign out the first. Each refresh replaces the token and keeps the device signed in 30 days from then, but a session ends 90 days after its login whatever its use, so a stolen token cannot be renewed for ever. A replaced token used again more than a minute later is treated as stolen and ends that device's session.
- "Stay signed in" (`PUT /me/preferences`) only reopens the portal session with the saved password when it runs out; it does not change how long a device stays signed in.
- When the portal session expires the API answers `401` and the user logs in again.

## API

Interactive documentation is served at `/docs` (Swagger UI) and `/redoc`; the
raw OpenAPI document is at `/openapi.json`.

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/v1/auth/login` | – | Sign in with a site account, returns an access token and sets the refresh cookie |
| `POST` | `/api/v1/auth/refresh` | cookie | New access token; swaps the refresh cookie (needs `X-Requested-With: aztusp`) |
| `POST` | `/api/v1/auth/logout` | ✔ | Log out of the university dashboard and SSO, then end the API session (access and refresh tokens, site session cookies) |
| `GET` | `/health` | – | Health check (unversioned) |
| `GET` | `/api/v1/me/profile` | ✔ | Student profile |
| `GET` | `/api/v1/me/scores` | ✔ | Scores and semester results |
| `GET` | `/api/v1/me/attendance` | ✔ | The attendance journal of every current course in one call (each entry is `course` plus `attendance`, or `error` when that course's page could not be read). The dashboard is fetched once, so it costs two portal requests per course, not three. Slow: cache it |
| `GET` | `/api/v1/me/grades` | ✔ | Current semester grades per course (every assessment the teacher posted, their sum, individual work, final). Slow, since it reads every course; cache it |
| `GET` | `/api/v1/me/schedule` | ✔ | Lecture timetable, read from the schedule channel's PDFs: one row per session in `sections`. Empty when none is found. See [Timetable](#timetable) |
| `GET` | `/api/v1/me/notices` | ✔ | Notices |
| `GET` | `/api/v1/me/notices/{notice_id}` | ✔ | One notice: subject, author, date, views, attachments and text |
| `GET` | `/api/v1/me/notices/{notice_id}/files/{file_no}` | ✔ | Download a notice attachment (Qoşma fayl) |
| `PUT` | `/api/v1/me/photo` | ✔ | Upload or replace the profile photo (JPEG, PNG or WebP as the raw request body, 10 MB at most) |
| `GET` | `/api/v1/me/photo` | ✔ | The profile photo |
| `DELETE` | `/api/v1/me/photo` | ✔ | Delete the profile photo |
| `GET` | `/api/v1/me/preferences` | ✔ | Preferences kept on the server: `start_page` (`home`, `courses`, `schedule`, `grades`, `attendance`, `notices`) and `stay_signed_in` |
| `PUT` | `/api/v1/me/preferences` | ✔ | Replace the preferences |
| `GET` | `/api/v1/me/notifications` | ✔ | Change notifications: channels and what is watched (grades, absent, present), status of the last check |
| `PUT` | `/api/v1/me/notifications` | ✔ | Turn notifications on or update them, with the password saved at login |
| `DELETE` | `/api/v1/me/notifications` | ✔ | Turn notifications off and delete the saved results |
| `GET` | `/api/v1/me/telegram` | ✔ | Whether a Telegram chat is connected |
| `POST` | `/api/v1/me/telegram/link` | ✔ | Link that connects Telegram when opened and started (works once, 15 minutes) |
| `DELETE` | `/api/v1/me/telegram` | ✔ | Disconnect Telegram |
| `GET` | `/api/v1/courses` | ✔ | Courses linked from the dashboard |
| `GET` | `/api/v1/courses/{lec_open_idx}/plan` | ✔ | Lecture plan of one course |
| `GET` | `/api/v1/courses/{lec_open_idx}/notices` | ✔ | Course notices (Bildiriş) |
| `GET` | `/api/v1/courses/{lec_open_idx}/board` | ✔ | Course forum (Forum) |
| `GET` | `/api/v1/courses/{lec_open_idx}/materials` | ✔ | Course materials (Didaktik materiallar) |
| `GET` | `/api/v1/courses/{lec_open_idx}/tasks` | ✔ | Course assessments and assignments (Qiymətləndirmə) |
| `GET` | `/api/v1/courses/{lec_open_idx}/scores` | ✔ | Current points per component and the total |
| `GET` | `/api/v1/courses/{lec_open_idx}/attendance` | ✔ | Attendance journal: per-class marks, score and percentage |
| `GET` | `/api/v1/courses/{lec_open_idx}/materials/archive` | ✔ | The files of the course's materials (or of those named with `?id=`) as one zip |
| `GET` | `/api/v1/courses/materials/{material_id}` | ✔ | One course material (Didaktik materiallar): subject, date, views, files and text |
| `GET` | `/api/v1/courses/materials/{material_id}/files/{file_no}` | ✔ | Download a material's file (Qoşma) |
| `GET` | `/api/v1/courses/{lec_open_idx}/tasks/{task_id}` | ✔ | One course task (the `Movzu` modal): period, type, text, links, files, `can_submit` |
| `GET` | `/api/v1/courses/{lec_open_idx}/tasks/{task_id}/files/{file_no}` | ✔ | Download a task's file (Qoşma) |
| `GET` | `/api/v1/courses/{lec_open_idx}/tasks/{task_id}/submission/files/{file_no}` | ✔ | Download a file you handed in (`submission_files` of the task) |
| `DELETE` | `/api/v1/courses/{lec_open_idx}/tasks/{task_id}/submission/files/{file_no}` | ✔ | Delete a file you handed in (the other one is kept) |
| `POST` | `/api/v1/courses/{lec_open_idx}/tasks/{task_id}/submission` | ✔ | Hand in work (`İşin verilmə`): multipart `file1`, optional `file2`, up to 20 MB each. New files take the free slot, so a file already handed in is kept; `409` when both slots are used or the deadline has passed. Sends real work to the teacher |

The list tabs (`notices`, `board`, `materials`, `tasks`) return `items`: rows keyed in English (`subject`, `author`, `date`, `views`, ...), plus `id` when the row opens a detail view and `link` for its first link. An empty `items` means nothing was posted. `scores` holds only the points before the final exam (the final score comes from `GET /api/v1/me/scores`). Its `Məşğələ(40)` column adds up the graded seminar tasks of the `tasks` tab: usually two quizzes (10 each) and a midterm (20), but teachers add and split them freely, so `assessments` lists each one by its own title. The portal's `Davamiyyət` column is left out because attendance gives no points. It returns the table as shown (`table`, every other cell kept), the same split into `components` (name, max, score) and the `total`. `attendance` returns `info`, the mark `legend`, `header` values, the class `sessions` (dates) and every `students` row with one mark per class.

`GET /api/v1/courses/materials/{material_id}` takes the `id` of a materials row and returns the material as the site shows it when the row is opened: `subject`, `author` (when the site shows one), `date`, `views`, `attachments` and `body`. Each attachment has a `download` path for its file, sent with the same `Authorization` header. `body` is the plain text, with line breaks kept; bold and list formatting are dropped. Opening a material counts as a view on the university site, as it does there. An unknown id is `404`.

`GET /api/v1/courses/{lec_open_idx}/materials/archive` streams a zip of every file of the course's materials; repeat `id` to take only some (at most 200). A material with several files gets its own folder. Files that could not be read and materials without files are listed in `_not included.txt` inside the zip, since the response has already started by then.

Every data endpoint scrapes the university site live, so a call takes as long as the portal needs to respond. If the portal session has expired the endpoint answers `401` and you log in again.

`PUT /api/v1/me/photo` takes the image file as the request body, not as a form. The format is read from the file's first bytes, so the `Content-Type` header does not have to be right. Uploading again replaces the photo. `GET /api/v1/me/photo` returns it with its image type, so the frontend can send the `Authorization` header and show it as a blob URL. The photo is stored on this service only; the university site is not changed.

`POST /api/v1/auth/logout` clicks the dashboard's logout link first, then ends the SSO sign-in through the SSO's logout API. Then it ends the API session: the token stops working and the site session cookies are dropped. The saved password, notification settings, Telegram link and profile photo are kept, so change notifications keep running. If the university site can't be reached, the session still ends and the failure is logged. The answer is `{"ok": true}` either way.

`/health` is unversioned (probed by Docker, CI and nginx); everything else lives under `/api/v1`.

Errors are returned as `{"detail": "..."}`:

| Status | Meaning |
|---|---|
| `401` | Missing, invalid or expired access token (with `WWW-Authenticate: Bearer error="invalid_token"`: refresh it), expired or revoked refresh token, expired site session, or the site rejected the saved password (`PUT /me/notifications`, then log in again) |
| `404` | Unknown target, course or notice, no profile photo (`GET /me/photo`), or notifications are off (`GET /me/notifications`) |
| `409` | Disconnecting Telegram while notifications are on without an email |
| `413` | The profile photo is larger than 10 MB (`PUT /me/photo`) |
| `415` | The uploaded file is not a JPEG, PNG or WebP image (`PUT /me/photo`) |
| `422` | Invalid notification settings, no email and no Telegram connected, no saved password (log in again) |
| `429` | Too many requests. Five wrong passwords for one account, or thirty from one address, lock sign-in for 15 minutes; `GET /me/grades`, `GET /me/attendance` and `GET /me/schedule` allow 12 calls a minute per student. `Retry-After` says how many seconds to wait |
| `502` | The university site could not be reached or failed (`code`: `portal_unreachable` or `portal_error`), or did not confirm handed-in work (`submission_unconfirmed`): read the task again before retrying |
| `504` | The university site did not answer in time (`code`: `portal_timeout`) |
| `503` | Telegram is not set up on the server (`TELEGRAM_BOT_USERNAME` is missing), or the timetable channel could not be read (`code`: `timetable_unavailable`) |

For invalid input (`422`), `detail` is a list with one entry per field instead of a string. Each entry has `loc` (the field, for example `["body", "password"]`), `msg` and `type`. The submitted values are not repeated, so a password is never sent back.

### Example

```bash
# 1. log in and keep the access token (15 minutes); the refresh cookie goes to cookies.jar
TOKEN=$(curl -s -c cookies.jar -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username": "M0000000000", "password": "your-site-password"}' | jq -r .access_token)
# later, when it has expired (the cookie is Secure, so over plain HTTP run the API with REFRESH_COOKIE_SECURE=false)
TOKEN=$(curl -s -b cookies.jar -c cookies.jar -X POST -H 'X-Requested-With: aztusp' \
  http://localhost:8000/api/v1/auth/refresh | jq -r .access_token)

# 2. use it
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/me/scores
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/courses

# 3. connect Telegram: open the returned url in Telegram and press Start
curl -s -X POST -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/me/telegram/link

# 4. turn change notifications on (email is optional once Telegram is connected)
curl -s -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://localhost:8000/api/v1/me/notifications \
  -d '{"email": "student@example.com", "grades": true, "absent": true, "present": false}'
```

In Swagger UI, call `POST /api/v1/auth/login`, click **Authorize**, and paste the `access_token`.

## Configuration

Copy [.env.example](.env.example) to `.env`.

| Variable | Required | Description |
|---|---|---|
| `APP_SECRET_KEY` | ✔ | Fernet key that encrypts stored cookies and passwords. Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep it stable: changing it makes stored sessions unreadable and users must log in again. |
| `BASE_DOMAIN` | ✔ | Parent domain shared by the login and dashboard hosts |
| `LOGIN_URL` | ✔ | The SSO sign-in host, `https://newsso.aztu.edu.az/`. Its `/api/auth` endpoints sign the user in, so only the host matters |
| `DASHBOARD_URL` | ✔ | Dashboard home page (must be on `BASE_DOMAIN`) |
| `DATABASE_URL` | ✔ locally | PostgreSQL URL. Overridden by Docker Compose, which points it at the `db` service |
| `POSTGRES_PASSWORD` | Docker | Password for the Compose Postgres container (default `aztusp`). Use letters and digits only, e.g. `openssl rand -hex 24`. Set it **before** the first start: Postgres only reads it when the data volume is created |
| `REQUEST_TIMEOUT` | – | Seconds per request to the portal (default `45`) |
| `JWT_SECRET` | – | Key (32+ characters) that signs the access tokens. Unset, one is derived from `APP_SECRET_KEY`. |
| `REFRESH_COOKIE_SECURE` | – | `false` sends the refresh cookie over plain HTTP too, for a local backend only (default `true`) |
| `TELEGRAM_BOT_USERNAME` | For Telegram | The bot's username without `@`. The API uses it to build the connect link. The other watcher settings are in [Grade watcher](#grade-watcher) |

### Timetable

`GET /me/schedule` reads the student's timetable from a Telegram channel that posts timetable PDFs. It takes the student's
group codes from their course names (`Math [M1]` gives `M1`), reads the newest PDFs for those groups, and returns them in
`sections`: one row per session (`day`, `time`, `week`, `course`, `type`, `room`, `teacher`). `day` is `monday` to `friday`,
`type` is `lecture` or `lab`, and `week` is `upper` (üst həftə), `lower` (alt həftə) or `both`. The web app lays these rows
out as a list or a grid itself, so one request serves both views.

Both weeks are in one block per group, so a student sees one table. The course, teacher and
room keep the export's text, except that its `?` is read as `ə` (or `Ə` at the start of a name). The export has lost ş, ç, ı
and ğ, so those stay as plain letters, for example `masin`. `url` points at the channel post. The PDFs need one page per
group, laid out like the aSc export: the group code above a grid with the times across the top and the weekdays down the
side. When no timetable is found, `sections` is empty and `url` is empty.

| Variable | Description |
|---|---|
| `SCHEDULE_CHANNEL` | Public username of the channel, without `@`, or the `-100...` id of a private channel (from its link, `#-1004368645921` gives `-1004368645921`). The account must be a member of a private channel. Leave all four variables unset and the timetable is always empty |
| `SCHEDULE_TELEGRAM_API_ID`, `SCHEDULE_TELEGRAM_API_HASH` | From [my.telegram.org](https://my.telegram.org), under *API development tools* |
| `SCHEDULE_TELEGRAM_SESSION` | Login string for a Telegram account that can read the channel. Create it with `python -m app.timetable.login` |

A bot cannot list a channel's older posts, so the timetable signs in as a user account. Keep the session string as secret as
a password, and use it only on the server: Telegram can revoke a session that is used from two networks at once. If the
session stops working, the endpoint answers `503` and logs the error.

## Running

### Docker Compose

```bash
cp .env.example .env      # fill it in
docker compose up --build
```

The API is on `http://127.0.0.1:8000` (change with `API_PORT`). The stack is
`api` + `db` (PostgreSQL 16, data in the `pgdata` volume). Locally, `docker-compose.override.yml`
also publishes Postgres on `127.0.0.1:5432`; it is skipped when you run with `-f docker-compose.yml`.

### Without Docker

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
docker compose up -d db                 # PostgreSQL
uvicorn app.main:app --reload
```

### Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Database tests (the API and notification storage) run only when `TEST_DATABASE_URL` points at a PostgreSQL
database. Without it they are skipped. CI sets it.

## Project layout

```
app/
  main.py            app factory: metadata, error handlers, router mounting under /api/v1
  config.py          environment configuration
  db/                PostgreSQL store: one UserStore built from accounts (sessions, cookies, passwords), notifications,
                     telegram and photos; models.py holds the records it returns; migrations.py the numbered schema steps
                     (run once each, under a lock, at start-up)
  photos.py          profile photo size limit and format check (read from the file's first bytes)
  schemas/           request/response models by area (common, auth, notifications, me, courses); import them from app.schemas
  api/
    deps.py          settings, user store and per-request authenticated scraper
    errors.py        exception -> HTTP status handlers, shared error responses
    routers/         auth, me (profile/scores/...), notifications, telegram, courses, system (health)
    files.py         streams a university file through the API as a download
  scraping/
    client.py        portal sign-in through the SSO API, logout, session handling, redirects
    cookies.py       shares session cookies across portal subdomains
    parsing.py       HTML table/pair parsing and field-name translation
    targets.py       what to scrape (CSS selectors) and the field-name translations
    courses.py       course list, tabs, scores, attendance and lecture plan: the requests and the public functions
    course_parsing.py the pure HTML reading those use (tables, score grids, attendance journal, plan)
    notices.py       notice detail and attachment download
    materials.py     course material detail (text and files) and file download
    archive.py       the files of many materials as one zip, streamed
    tasks.py         course task detail (text, links, files), file download and handing in work
    certs/             sso_intermediate.pem: the certificate the SSO host doesn't send, trusted for that host only; remove once it's fixed
  timetable/         timetable from the channel's PDFs
    service.py       the student's timetable, or an empty one when no channel is set or nothing is found
    channel.py       searches the channel's newest PDFs for the student's groups (Telethon)
    pdf.py           reads one group's lessons from a timetable PDF (one page per group), as list rows and as a grid
    config.py        channel and Telegram session settings
    login.py         one-time sign in that prints the session string
  watcher/           grade and attendance watcher (python -m app.watcher)
    __main__.py      the loop, --once and the test flags
    checker.py       one check per student: sign in, read scores and attendance marks, compare, notify
    notify.py        email (SMTP) and Telegram messages
    telegram.py      connects chats from /start <code> messages
    results.py       picks the watched fields and finds changes
    attendance.py    reads the student's marks in each attendance journal and finds the marks that became absent or present
    tabs.py          individual work and course score tabs: reads them and finds what changed
    config.py        shared watcher settings
tests/               pytest suite
deploy/nginx/   nginx config for the API domain
.github/workflows/ci.yml   tests, then deploy to the server
```

## Deployment

[ci.yml](.github/workflows/ci.yml) runs the tests and a Docker build on every push and
pull request. On a push to `main` it then deploys over SSH: it resets the server checkout
to `origin/main`, runs `docker compose up -d --build api watcher`, and polls `/health` until the
API container is healthy.

GitHub Actions secrets (Settings → Secrets and variables → Actions):

| Secret | Value |
|---|---|
| `SSH_HOST` | Server hostname or IP |
| `SSH_USER` | SSH user |
| `SSH_PASSWORD` | That user's password |

On the server, the checkout needs a `.env` next to `docker-compose.yml`. The API binds to
`127.0.0.1:3003`; put nginx in front of it using [deploy/nginx/aztuapi.alakbaroff.com.conf](deploy/nginx/aztuapi.alakbaroff.com.conf).
The nginx config is not installed by the workflow; copy it to `/etc/nginx/conf.d/` and reload nginx by hand.

After a reboot or power cut, `api`, `watcher` and `db` all start again by themselves (`restart: unless-stopped`), as long
as Docker starts at boot. Check that once with `sudo systemctl enable docker`, and look at `docker compose ps` after a reboot.

## Grade watcher

`python -m app.watcher` checks every student who turned change notifications on, every `WATCH_INTERVAL_MINUTES`
(default 30), except from 00:00 until 09:00 Baku time, when nothing is posted and a message would wake the student. Runs
stay on a fixed grid (09:00, 09:30, ... 23:30), so a slow run does not push the next ones back. For each student it signs in with their saved password, reads what they
watch, and sends an email and/or a Telegram message when something changes. The first check only records the current state, so nothing old is announced.

What a student can watch (`PUT /api/v1/me/notifications`):

| Field | Watches | Message names |
|---|---|---|
| `grades` | Results: the final score and grade (scores page) and the points before the final exam (Cari müvəffəqiyyət tab) | The course and each new score |
| `attendance` | Attendance journal (Davamiyyət): each class meeting of the student, when it is marked absent or present | The course and each meeting that changed |

At least one of the two must be on. Both are `false` by default. Settings saved before `grades` existed read back as `grades: true`
when any of their grade watches was on.

**Attendance marks:** the watcher reports a meeting whose mark becomes absent (`q/b`) or present (`i/e`), including one that was
blank or not entered before. A mark that stays the same is not sent, and neither is a meeting going back to blank. Messages look like
`Session 3, 22.09: absent` or `Session 4, 06.10: present`.

**Seminars and individual work are not announced.** A teacher adding or editing a seminar or individual work on the
Qiymətləndirmə tab is not a result, so the watcher doesn't announce it. The `assessments` setting is still accepted, but has no effect.

**Course scores** name the assessment that was graded by the teacher's own title, and the total out of 50 (assessments = 40,
individual work = 10; attendance gives no points). An assessment's maximum is added only when it is certain, since the portal gives none. The score watch reads the tasks tab only for those points:

```
Course scores updated
Math
Midterm: 17/20
Total: 27/50
```

For every course tab, a course seen for the first time is recorded without announcing what it already holds. A course
whose page cannot be read this time keeps its last results, so a failing page is not reported as things disappearing or
appearing. Turning a watch off forgets its saved results, so turning it on again starts from a new baseline.

**Message format:** short, with no links. A bold title, then each course with its new values. Only the new value is shown,
not the old one. The value is highlighted in a bold code box (Telegram HTML `<b><code>…</code></b>`, which Telegram
turns into `bold` + `code` message entities). Email sends the same text as HTML, with a plain-text copy.

```
Result updated · Calculus          (email subject)

Result updated
Calculus (2026 Tədris ili payiz Semestr)
Final score: 87
Grade: B
```

**Students never send a chat id.** Telegram is connected from the frontend:

1. `POST /api/v1/me/telegram/link` returns a `url` like `https://t.me/<bot>?start=<code>`. Show it as a button.
2. The student opens it and presses **Start** in Telegram. The watcher receives `/start <code>`, connects that
   chat to the account, and the bot confirms.
3. `GET /api/v1/me/telegram` returns `{"linked": true}` once it worked.

The code works once and expires after 15 minutes. Then the student turns notifications on with
`PUT /api/v1/me/notifications`, sending `grades`, `absent` and/or `present` and, optionally, an email. The password saved at login is
used, so the student doesn't type it again. An email, a connected Telegram, or both are accepted. If the site rejects
the saved password (for example after a change made on the site), the student logs in again, which saves the new one.
The response includes:

- `status`: `ok` (the last check worked), `wrong_password` (the site rejected the saved password; checks stop for
  that student until they log in again, so the watcher doesn't keep retrying and risk locking
  the account), or `error` (the last check failed, usually because the site was down).
- `last_checked_at`: when the last check ran.
- `telegram_linked`: whether a Telegram chat is connected.

The frontend should show `wrong_password` and `error` to the student.

**What is stored:** the site password, encrypted with `APP_SECRET_KEY`, plus the email, the watch choices, the last seen
results, the last seen contents of the course tabs and the Telegram chat id. Turning notifications off keeps the password and the Telegram link. Disconnecting Telegram
(`DELETE /api/v1/me/telegram`) needs an email set first, so messages don't silently stop. Logging out keeps
all of it. The watcher signs in on every check rather than reusing the session, because a portal session lasts
too short a time.

Shared settings (in `.env`, used for every student):

| Variable | Description |
|---|---|
| `WATCH_INTERVAL_MINUTES` | Minutes between checks (default `30`) |
| `WATCH_QUIET_START`, `WATCH_QUIET_END`, `WATCH_TIMEZONE` | No checks from the start hour until the end hour (0-23) in that time zone. Defaults `0`, `9`, `Asia/Baku`. Equal hours turn it off |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` | The mail account that sends emails. Port 587 uses STARTTLS, 465 uses SSL |
| `TELEGRAM_BOT_TOKEN` | Token of the bot. The watcher uses it to answer link messages and send messages |
| `TELEGRAM_BOT_USERNAME` | The bot's username without `@`. The API uses it to build the link |
| `FRONTEND_URL` | The AZTUSP site address (default `https://aztu.alakbaroff.com`); messages no longer contain links |

Set at least one channel. A channel is enabled once any of its variables is set, and a partly filled channel is a
startup error.

**Brevo (mail):** verify the sender address in Brevo first (Senders). Then, on the "SMTP & API" page, copy the SMTP
login and generate an SMTP key (not an API key). Use `SMTP_HOST=smtp-relay.brevo.com`, `SMTP_PORT=587`,
`SMTP_USERNAME` = the login shown there, `SMTP_PASSWORD` = the SMTP key, and `MAIL_FROM` = the verified sender.

**Telegram:** create a bot with @BotFather (`/newbot`). Put its token in `TELEGRAM_BOT_TOKEN` and its username in
`TELEGRAM_BOT_USERNAME`. Only one process can read the bot's messages at a time, so don't run the watcher on the
server and locally together.

```bash
python -m app.watcher --test-email you@example.com   # test the mail account
python -m app.watcher --test-telegram 123456789      # test the bot with one chat id (operator only)
python -m app.watcher --once                         # check every student once
docker compose up -d --build watcher                 # run the loop on the server
```

The deploy workflow rebuilds `api` and `watcher` on every push to `main`. The watcher's health is not checked,
so look at `docker compose logs watcher` after a deploy.

## Error reporting

Both services log through `app/observability.py`:

- **Log files:** `LOG_DIR/api.log` and `LOG_DIR/watcher.log` (default `logs/`; 5 MB × 5 rotated files each). With
  Docker Compose they are in the `logs` volume, so they survive restarts and crashes:
  `docker compose exec watcher tail -n 200 /srv/logs/watcher.log`. A crash that stops the process is logged at `CRITICAL`
  with its stack trace before the process exits.
- **Sentry** (optional): set `SENTRY_DSN` (and `SENTRY_ENVIRONMENT`) and every `log.error` / `log.exception` and every
  unhandled error is sent with its stack trace. This covers failed checks, failed email/Telegram sends, portal (502) and
  database (503) failures, and 500s. Request bodies, `Authorization` headers and the bot token are removed before sending.
  Expected client errors (401, 404, 409, 422) are not reported.

## Disclaimer

This project is not affiliated with or endorsed by the university. It only accesses a
user's own data, using credentials that user provides. Use it responsibly and in line
with the portal's terms.

## License

[MIT](LICENSE)
