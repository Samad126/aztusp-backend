"""Change notifications and the results saved for them."""

import logging

from psycopg.types.json import Jsonb

from .models import NOTIFICATION_COLUMNS, Notifications, Subscription, User

log = logging.getLogger(__name__)


class NotificationsMixin:
    """Change notifications: the settings, the saved results the watcher compares against, and who to check."""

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
