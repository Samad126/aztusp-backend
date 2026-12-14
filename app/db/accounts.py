"""Sign-in, sessions, preferences and the saved password."""

import hashlib
import logging
import secrets

from cryptography.fernet import InvalidToken

from .models import Login, User

log = logging.getLogger(__name__)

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
START_PAGES = ("home", "courses", "schedule", "grades", "attendance", "notices")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccountsMixin:
    """Sign-in: users, the devices they are signed in on (sessions and refresh tokens), their site session cookies, preferences and saved password."""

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

    def _decrypt_password(self, user_id: int, encrypted: bytes | None) -> str | None:
        if encrypted is None:
            return None
        try:
            return self.fernet.decrypt(encrypted).decode()
        except InvalidToken:
            log.warning("Saved password of user %s could not be decrypted", user_id)
            return None
