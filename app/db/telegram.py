"""Telegram link codes and chats."""

import logging
import secrets
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

LINK_CODE_MINUTES = 15


class TelegramMixin:
    """Telegram: the one-time link codes and the chat connected to an account."""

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
