"""What the store hands out: plain records, never database rows."""

from dataclasses import dataclass, field
from datetime import datetime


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
