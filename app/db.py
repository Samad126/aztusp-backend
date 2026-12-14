import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .migrations import migrate

log = logging.getLogger(__name__)

LINK_CODE_MINUTES = 15
# A device stays signed in this long after its last refresh. Each refresh swaps the refresh token for a new one and starts
# the 30 days again, so a student who uses the app keeps signed in; one who does not logs in again.
REFRESH_DAYS = 30
# Each refresh moves the expiry on, so a stolen refresh token could be renewed for ever. A device session ends this many
# days after its login, however it is used, and the student signs in again.
SESSION_MAX_DAYS = 90
# A refresh token that was already swapped still works this long, for two tabs refreshing at once or an answer lost on
# the way. Used later than that, it can only be a copy (stolen), so the whole device session is ended.
REUSE_GRACE_SECONDS = 60
# A student can be signed in on several devices at once, each with its own session. The oldest ones go beyond this.
MAX_SESSIONS = 10
# Connections kept for the requests of one process. The API answers on a thread pool of about 40, most of whose
# requests spend their time on the university site, not the database; Postgres allows 100 connections in all.
POOL_SIZE = 12
POOL_WAIT_SECONDS = 10
START_PAGES = ("home", "courses", "schedule", "grades", "attendance", "notices")



@dataclass(frozen=True)
class User:
    id: int
    site_username: str
    cookies: str | None  # decrypted JSON, None if absent or unreadable
    stay_signed_in: bool = False  # the site session is re-opened with the saved password when it runs out
    session_id: int | None = None  # the signed-in device this user object was found by


@dataclass(frozen=True)
class Login:
    """A signed-in device: its session, and the refresh token for it (shown once, only its hash is stored)."""

    user_id: int
    session_id: int
    refresh_token: str = field(repr=False)


@dataclass(frozen=True)
class Notifications:
    email: str | None
    fields: list[str]  # result fields to watch
    status: str = "ok"  # how the last check went: ok, wrong_password or error
    last_checked_at: datetime | None = None
    telegram_linked: bool = False
    absent: bool = False  # whether sessions that become marked absent in the attendance journal are sent
    present: bool = False  # whether sessions that become marked present are sent
    assessments: bool = False  # whether new or changed individual work (Qiymətləndirmə tab) is watched
    course_scores: bool = False  # whether the course scores (Cari müvəffəqiyyət tab) are watched

    @property
    def attendance(self) -> bool:
        """Whether the attendance journals are read at all: either mark is wanted."""
        return self.absent or self.present


# The order of the columns get_notifications selects, matched to the fields of Notifications by name.
NOTIFICATION_COLUMNS = ("email", "fields", "status", "last_checked_at", "telegram_linked", "absent", "present", "assessments", "course_scores")


@dataclass(frozen=True)
class Subscription:
    user_id: int
    site_username: str
    password: str = field(repr=False)
    notifications: Notifications
    telegram_chat_id: str | None = field(default=None, repr=False)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class UserStore:
    """Users, their signed-in devices (sessions, with the refresh token stored hashed and an expiry), their site session cookies and site password (both stored encrypted),
    the change notifications of students who turned them on, their Telegram chats, and their profile photos."""

    def __init__(self, database_url: str, secret_key: str, pool_size: int = POOL_SIZE):
        self.database_url = database_url
        self.fernet = Fernet(secret_key.encode())
        self._create_schema()
        # Opened after the schema exists, so start-up still waits for a database that is not ready yet (above).
        self._pool = ConnectionPool(
            database_url,
            min_size=1,
            max_size=pool_size,
            # A request waits this long for a free connection, then fails instead of piling up.
            timeout=POOL_WAIT_SECONDS,
            # A connection the database closed meanwhile (a restart) is replaced before it is handed out.
            check=ConnectionPool.check_connection,
            open=True,
        )

    def close(self) -> None:
        """Close the pooled connections (at shutdown, and in tests, which make a store each)."""
        self._pool.close()

    def _create_schema(self, attempts: int = 15, delay: float = 2.0) -> None:
        """Bring the tables up to date (numbered migrations), waiting for the database to accept connections."""
        for attempt in range(1, attempts + 1):
            try:
                migrate(self.database_url)
                return
            except psycopg.OperationalError as exc:
                if attempt == attempts:
                    raise
                log.warning("Database not ready (%s), retry %s/%s", str(exc).strip(), attempt, attempts)
                time.sleep(delay)

    def _connect(self):
        # `with` takes a connection from the pool, commits (or rolls back) and gives it back.
        return self._pool.connection()

    def upsert_login(self, site_username: str, cookies: str, password: str) -> Login:
        """Create or update the user after a successful site login; returns a new session for this device.

        Other devices stay signed in: each login adds a session, which lasts REFRESH_DAYS. The password is kept
        encrypted, so change notifications can sign in later without asking for it again.
        """
        token = secrets.token_urlsafe(32)
        encrypted_cookies = self.fernet.encrypt(cookies.encode())
        encrypted_password = self.fernet.encrypt(password.encode())
        with self._connect() as db:
            (user_id,) = db.execute(
                "INSERT INTO users (site_username, cookies_enc, password_enc) VALUES (%s, %s, %s) "
                "ON CONFLICT(site_username) DO UPDATE SET cookies_enc = excluded.cookies_enc, "
                "password_enc = excluded.password_enc RETURNING id",
                (site_username, encrypted_cookies, encrypted_password),
            ).fetchone()
            (session_id,) = db.execute(
                "INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (%s, %s, now() + make_interval(days => %s)) "
                "RETURNING id",
                (user_id, _hash(token), REFRESH_DAYS),
            ).fetchone()
            # Expired sessions, and the oldest ones beyond the limit, are dropped here so the table does not grow.
            db.execute("DELETE FROM sessions WHERE user_id = %s AND expires_at <= now()", (user_id,))
            db.execute(
                "DELETE FROM sessions WHERE user_id = %s AND id NOT IN "
                "(SELECT id FROM sessions WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s)",
                (user_id, user_id, MAX_SESSIONS),
            )
            # The login proves this password works, so a wrong-password status from an older one is cleared.
            db.execute(
                "UPDATE notification_settings SET status = 'ok', last_checked_at = NULL, updated_at = now() WHERE user_id = %s",
                (user_id,),
            )
        return Login(user_id, session_id, token)

    def rotate_refresh(self, token: str) -> Login | None:
        """Swap a refresh token for a new one; the device stays signed in REFRESH_DAYS from now.

        None when the token is unknown or expired. A token that was already swapped is accepted again within
        REUSE_GRACE_SECONDS; after that it can only be a stolen copy, so the device session is ended for both holders.
        """
        old = _hash(token)
        new = secrets.token_urlsafe(32)
        with self._connect() as db:
            row = db.execute(
                "SELECT id, user_id, token_hash = %s, rotated_at > now() - make_interval(secs => %s) FROM sessions "
                "WHERE (token_hash = %s OR prev_token_hash = %s) AND expires_at > now() "
                "AND created_at > now() - make_interval(days => %s) FOR UPDATE",
                (old, REUSE_GRACE_SECONDS, old, old, SESSION_MAX_DAYS),
            ).fetchone()
            if row is None:
                return None
            session_id, user_id, current, recent = row
            if not current and not recent:
                db.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
                log.warning("A replaced refresh token of user %s was used again; session %s ended", user_id, session_id)
                return None
            db.execute(
                "UPDATE sessions SET prev_token_hash = token_hash, token_hash = %s, rotated_at = now(), "
                "expires_at = now() + make_interval(days => %s) WHERE id = %s",
                (_hash(new), REFRESH_DAYS, session_id),
            )
        return Login(user_id, session_id, new)

    def get_by_session(self, user_id: int, session_id: int) -> User | None:
        """The user of a signed-in device, or None once the device logged out, was signed out or its session expired."""
        with self._connect() as db:
            row = db.execute(
                "SELECT u.id, u.site_username, u.cookies_enc, u.stay_signed_in, s.id FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.id = %s AND s.user_id = %s AND s.expires_at > now() "
                "AND s.created_at > now() - make_interval(days => %s)",
                (session_id, user_id, SESSION_MAX_DAYS),
            ).fetchone()
        return self._user(row) if row else None

    def _user(self, row: tuple) -> User:
        """A user from (id, site_username, cookies_enc, stay_signed_in, session id), with the cookies decrypted."""
        cookies = None
        if row[2]:
            try:
                cookies = self.fernet.decrypt(row[2]).decode()
            except InvalidToken:
                log.warning("Stored cookies for user %s could not be decrypted", row[0])
        return User(id=row[0], site_username=row[1], cookies=cookies, stay_signed_in=row[3], session_id=row[4])

    def save_cookies(self, user_id: int, cookies: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE users SET cookies_enc = %s WHERE id = %s", (self.fernet.encrypt(cookies.encode()), user_id))

    def has_other_sessions(self, user: User) -> bool:
        """Whether the student is still signed in on another device."""
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM sessions WHERE user_id = %s AND id <> %s AND expires_at > now() LIMIT 1",
                (user.id, user.session_id),
            ).fetchone()
        return row is not None

    def end_session(self, user: User) -> None:
        """Log out of this device: its access and refresh tokens stop working. When it was the last device, the site session cookies are
        dropped too. Everything else stays, so change notifications, the saved password, the Telegram link and the profile
        photo keep working, and the other devices stay signed in."""
        with self._connect() as db:
            db.execute("DELETE FROM sessions WHERE id = %s", (user.session_id,))
            db.execute(
                "UPDATE users SET cookies_enc = NULL WHERE id = %s "
                "AND NOT EXISTS (SELECT 1 FROM sessions WHERE user_id = %s AND expires_at > now())",
                (user.id, user.id),
            )

    def get_preferences(self, user_id: int) -> tuple[str, bool]:
        """(start page, stay signed in) of a student."""
        with self._connect() as db:
            row = db.execute("SELECT start_page, stay_signed_in FROM users WHERE id = %s", (user_id,)).fetchone()
        start_page, stay = row
        # A page that was removed from the app falls back to home instead of sending the student nowhere.
        return (start_page if start_page in START_PAGES else "home", stay)

    def set_preferences(self, user_id: int, start_page: str, stay_signed_in: bool) -> None:
        """Save the preferences. Signed-in devices are not touched: every device stays signed in REFRESH_DAYS after its
        last refresh, whatever the switch says."""
        with self._connect() as db:
            db.execute(
                "UPDATE users SET start_page = %s, stay_signed_in = %s WHERE id = %s", (start_page, stay_signed_in, user_id)
            )

    def save_password(self, user_id: int, password: str) -> None:
        """Replace the saved password after a site password change. Clears a wrong-password status, so the watcher signs
        in again."""
        encrypted = self.fernet.encrypt(password.encode())
        with self._connect() as db:
            db.execute("UPDATE users SET password_enc = %s WHERE id = %s", (encrypted, user_id))
            db.execute(
                "UPDATE notification_settings SET status = 'ok', last_checked_at = NULL, updated_at = now() WHERE user_id = %s",
                (user_id,),
            )

    def saved_password(self, user_id: int) -> str | None:
        """The password saved at login (or by the last change), or None if there is none."""
        with self._connect() as db:
            row = db.execute("SELECT password_enc FROM users WHERE id = %s", (user_id,)).fetchone()
        return self._decrypt_password(user_id, row[0]) if row else None

    def set_notifications(self, user_id: int, settings: Notifications) -> None:
        """Turn notifications on or replace them. Saving them again clears a wrong-password status.

        A kind of watch that is turned off loses its saved results, so turning it on again starts from a new baseline.
        """
        with self._connect() as db:
            db.execute(
                "INSERT INTO notification_settings (user_id, email, fields, attendance, absent, present, assessments, course_scores) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET email = excluded.email, fields = excluded.fields, "
                "attendance = excluded.attendance, absent = excluded.absent, present = excluded.present, "
                "assessments = excluded.assessments, course_scores = excluded.course_scores, "
                "status = 'ok', last_checked_at = NULL, updated_at = now()",
                (
                    user_id,
                    settings.email,
                    settings.fields,
                    settings.absent or settings.present,
                    settings.absent,
                    settings.present,
                    settings.assessments,
                    settings.course_scores,
                ),
            )
            if not settings.fields:
                db.execute("DELETE FROM grade_snapshots WHERE user_id = %s", (user_id,))
            # The names of the course tab watches are the ones the watcher uses (see COURSE_WATCHES in checker.py).
            enabled = [
                name
                for name, on in (
                    ("attendance", settings.absent or settings.present),
                    ("work", settings.assessments),
                    ("scores", settings.course_scores),
                )
                if on
            ]
            db.execute("DELETE FROM course_snapshots WHERE user_id = %s AND NOT (watch = ANY(%s))", (user_id, enabled))

    def _decrypt_password(self, user_id: int, encrypted: bytes | None) -> str | None:
        if encrypted is None:
            return None
        try:
            return self.fernet.decrypt(encrypted).decode()
        except InvalidToken:
            log.warning("Saved password of user %s could not be decrypted", user_id)
            return None

    def get_notifications(self, user_id: int) -> Notifications | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT n.email, n.fields, n.status, n.last_checked_at, t.user_id IS NOT NULL, n.absent, n.present, n.assessments, "
                "n.course_scores FROM notification_settings n LEFT JOIN telegram_chats t ON t.user_id = n.user_id WHERE n.user_id = %s",
                (user_id,),
            ).fetchone()
        return Notifications(**dict(zip(NOTIFICATION_COLUMNS, row))) if row else None

    def record_check(self, user_id: int, status: str) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE notification_settings SET status = %s, last_checked_at = now() WHERE user_id = %s",
                (status, user_id),
            )

    def delete_notifications(self, user_id: int) -> None:
        """Turn notifications off: removes the email and the saved results. The saved password and the Telegram link stay."""
        with self._connect() as db:
            db.execute("DELETE FROM notification_settings WHERE user_id = %s", (user_id,))
            db.execute("DELETE FROM grade_snapshots WHERE user_id = %s", (user_id,))
            db.execute("DELETE FROM course_snapshots WHERE user_id = %s", (user_id,))

    def subscribers(self) -> list[Subscription]:
        """Every student with notifications on, with the password the watcher signs in with and their Telegram chat."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT u.id, u.site_username, u.password_enc, n.email, n.fields, n.status, n.last_checked_at, t.chat_id, "
                "n.absent, n.present, n.assessments, n.course_scores "
                "FROM notification_settings n JOIN users u ON u.id = n.user_id "
                "LEFT JOIN telegram_chats t ON t.user_id = u.id ORDER BY u.id"
            ).fetchall()
        subscriptions = []
        for user_id, site_username, password_enc, email, fields, status, checked_at, chat_id, *watches in rows:
            password = self._decrypt_password(user_id, password_enc)
            if password is None:
                log.warning("User %s has no usable saved password, skipping", user_id)
                continue
            absent, present, assessments, course_scores = watches
            notifications = Notifications(
                email,
                fields,
                status,
                checked_at,
                telegram_linked=chat_id is not None,
                absent=absent,
                present=present,
                assessments=assessments,
                course_scores=course_scores,
            )
            subscriptions.append(Subscription(user_id, site_username, password, notifications, chat_id))
        return subscriptions

    def load_snapshot(self, user_id: int) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT data FROM grade_snapshots WHERE user_id = %s", (user_id,)).fetchone()
        return row[0] if row else None

    def save_snapshot(self, user_id: int, data: dict) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO grade_snapshots (user_id, data) VALUES (%s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET data = excluded.data, updated_at = now()",
                (user_id, Jsonb(data)),
            )

    def load_course_snapshot(self, user_id: int, watch: str) -> dict | None:
        """The last seen course tab contents of one watch (attendance, work or scores), or None before the first check."""
        with self._connect() as db:
            row = db.execute(
                "SELECT data FROM course_snapshots WHERE user_id = %s AND watch = %s", (user_id, watch)
            ).fetchone()
        return row[0] if row else None

    def save_course_snapshot(self, user_id: int, watch: str, data: dict) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO course_snapshots (user_id, watch, data) VALUES (%s, %s, %s) "
                "ON CONFLICT (user_id, watch) DO UPDATE SET data = excluded.data, updated_at = now()",
                (user_id, watch, Jsonb(data)),
            )

    def create_link_code(self, user_id: int) -> tuple[str, datetime]:
        """A new one-time code for connecting a Telegram chat to this account. It replaces any earlier code."""
        code = secrets.token_urlsafe(16)
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=LINK_CODE_MINUTES)
        with self._connect() as db:
            db.execute("DELETE FROM telegram_link_codes WHERE user_id = %s", (user_id,))
            db.execute(
                "INSERT INTO telegram_link_codes (code, user_id, expires_at) VALUES (%s, %s, %s)",
                (code, user_id, expires_at),
            )
        return code, expires_at

    def redeem_link_code(self, code: str) -> int | None:
        """Uses a code once. Returns the account it belongs to, or None if the code is unknown or expired."""
        with self._connect() as db:
            row = db.execute(
                "DELETE FROM telegram_link_codes WHERE code = %s AND expires_at > now() RETURNING user_id", (code,)
            ).fetchone()
        return row[0] if row else None

    def set_telegram_chat(self, user_id: int, chat_id: str) -> None:
        """Connect a Telegram chat to an account. If another account had that chat, it moves here."""
        with self._connect() as db:
            # Two accounts linking the same chat at once would both delete nothing and then both insert, and one would
            # hit the unique constraint (a 500). The lock lasts until this transaction ends.
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (chat_id,))
            db.execute("DELETE FROM telegram_chats WHERE chat_id = %s", (chat_id,))
            db.execute(
                "INSERT INTO telegram_chats (user_id, chat_id) VALUES (%s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET chat_id = excluded.chat_id, linked_at = now()",
                (user_id, chat_id),
            )

    def get_telegram_chat(self, user_id: int) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT chat_id FROM telegram_chats WHERE user_id = %s", (user_id,)).fetchone()
        return row[0] if row else None

    def delete_telegram_chat(self, user_id: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM telegram_chats WHERE user_id = %s", (user_id,))

    def save_photo(self, user_id: int, content_type: str, data: bytes) -> None:
        """Set the profile photo, replacing any earlier one."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO profile_photos (user_id, content_type, data) VALUES (%s, %s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET content_type = excluded.content_type, data = excluded.data, updated_at = now()",
                (user_id, content_type, data),
            )

    def get_photo(self, user_id: int) -> tuple[str, bytes] | None:
        """The profile photo as (content type, bytes), or None if there is none."""
        with self._connect() as db:
            row = db.execute("SELECT content_type, data FROM profile_photos WHERE user_id = %s", (user_id,)).fetchone()
        return (row[0], bytes(row[1])) if row else None

    def delete_photo(self, user_id: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM profile_photos WHERE user_id = %s", (user_id,))
