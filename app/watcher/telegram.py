"""Connects students' Telegram chats to their accounts, without them typing anything.

The frontend shows a button that opens `t.me/<bot>?start=<code>`. Pressing Start sends `/start <code>` to the
bot. This watches for those messages, and the one-time code says which account the chat belongs to.
"""

import logging
import time

import requests

from ..db import UserStore
from .notify import NotifyError, send_telegram

log = logging.getLogger(__name__)

POLL_SECONDS = 25  # how long Telegram holds a request open waiting for new messages
RETRY_SECONDS = 10  # first wait after a failure; doubles each time it fails again
MAX_RETRY_SECONDS = 300
# Timeouts and dropped connections happen now and then and fix themselves. Logging an error alerts Sentry,
# so only do that once polling has failed this many times in a row.
ERROR_AFTER_FAILURES = 5
CONNECTED = "Connected. You will get a message here when a watched result changes."
NO_CODE = "Open AZTUSP and tap Connect Telegram to get a fresh link."


class TelegramUnavailable(Exception):
    """Telegram said "try again later" (429 or 5xx). `retry_after` is the wait it asked for, if it gave one."""

    def __init__(self, status_code: int, retry_after: int | None = None):
        super().__init__(f"HTTP {status_code}")
        self.retry_after = retry_after


class TelegramLinker:
    def __init__(self, token: str, store: UserStore):
        self.token = token
        self.store = store
        self.offset: int | None = None

    def run_forever(self) -> None:
        failures = 0
        while True:
            try:
                self.poll_once()
            except (requests.RequestException, TelegramUnavailable) as exc:
                failures += 1
                delay = min(RETRY_SECONDS * 2 ** (failures - 1), MAX_RETRY_SECONDS)
                if isinstance(exc, TelegramUnavailable) and exc.retry_after:
                    delay = max(delay, exc.retry_after)
                # The request URL holds the bot token, so a network error is logged by its type only.
                reason = str(exc) if isinstance(exc, TelegramUnavailable) else type(exc).__name__
                level = logging.ERROR if failures == ERROR_AFTER_FAILURES else logging.WARNING
                log.log(level, "Telegram polling failed %d times in a row (%s), retrying in %ds", failures, reason, delay)
                time.sleep(delay)
            except Exception:
                failures += 1
                log.exception("Telegram linking failed, retrying")
                time.sleep(min(RETRY_SECONDS * 2 ** (failures - 1), MAX_RETRY_SECONDS))
            else:
                if failures >= ERROR_AFTER_FAILURES:
                    log.info("Telegram polling recovered after %d failed attempts", failures)
                failures = 0

    def poll_once(self) -> None:
        params: dict = {"timeout": POLL_SECONDS}
        if self.offset is not None:
            params["offset"] = self.offset
        response = requests.get(
            f"https://api.telegram.org/bot{self.token}/getUpdates", params=params, timeout=POLL_SECONDS + 10
        )
        if response.status_code == 429 or response.status_code >= 500:
            raise TelegramUnavailable(response.status_code, _retry_after(response))
        if not response.ok:
            raise NotifyError(f"Telegram getUpdates failed: HTTP {response.status_code}")

        for update in response.json().get("result", []):
            self.offset = update["update_id"] + 1
            message = update.get("message") or {}
            text = message.get("text", "")
            if message.get("chat", {}).get("type") == "private" and text.split(maxsplit=1)[:1] == ["/start"]:
                self.handle_start(str(message["chat"]["id"]), text)

    def handle_start(self, chat_id: str, text: str) -> None:
        parts = text.split(maxsplit=1)
        user_id = self.store.redeem_link_code(parts[1].strip()) if len(parts) == 2 else None
        if user_id is None:
            reply = NO_CODE
        else:
            self.store.set_telegram_chat(user_id, chat_id)
            log.info("Linked a Telegram chat to user %s", user_id)
            reply = CONNECTED
        try:
            send_telegram(self.token, chat_id, reply)
        except NotifyError as exc:
            log.error("%s", exc)


def _retry_after(response: requests.Response) -> int | None:
    try:
        return int(response.json()["parameters"]["retry_after"])
    except (ValueError, KeyError, TypeError):
        return None
