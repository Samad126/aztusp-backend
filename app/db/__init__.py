"""The database: one `UserStore`, put together from a mixin for each part (sign-in, notifications, Telegram, photos)."""

import logging
import time

import psycopg
from cryptography.fernet import Fernet
from psycopg_pool import ConnectionPool

from ..migrations import migrate
from .accounts import MAX_SESSIONS, REFRESH_DAYS, REUSE_GRACE_SECONDS, SESSION_MAX_DAYS, START_PAGES, AccountsMixin
from .models import NOTIFICATION_COLUMNS, Login, Notifications, Subscription, User
from .notifications import NotificationsMixin
from .photos import PhotosMixin
from .telegram import LINK_CODE_MINUTES, TelegramMixin

__all__ = [
    "LINK_CODE_MINUTES",
    "MAX_SESSIONS",
    "NOTIFICATION_COLUMNS",
    "REFRESH_DAYS",
    "REUSE_GRACE_SECONDS",
    "SESSION_MAX_DAYS",
    "START_PAGES",
    "Login",
    "Notifications",
    "Subscription",
    "User",
    "UserStore",
]

log = logging.getLogger(__name__)

# Connections kept for the requests of one process. The API answers on a thread pool of about 40, most of whose
# requests spend their time on the university site, not the database; Postgres allows 100 connections in all.
POOL_SIZE = 12
POOL_WAIT_SECONDS = 10


class UserStore(AccountsMixin, NotificationsMixin, TelegramMixin, PhotosMixin):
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
