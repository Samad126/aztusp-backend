"""Run the watcher: `python -m app.watcher`.

Every WATCH_INTERVAL_MINUTES (and not from 00:00 until 09:00 Baku time) it signs in as each student who turned change notifications on, reads their
scores, attendance, individual work and course scores, and sends an email and/or Telegram message when
something a student watches changes. Students turn notifications on through the API, and connect Telegram with a link (see
/api/v1/me/telegram/link). While it runs, it also answers the bot's /start messages so those links connect.

  --once                 check every student once and exit (does not listen for Telegram links)
  --test-email ADDRESS   send a test message to ADDRESS and exit
  --test-telegram CHAT   send a test message to the Telegram chat CHAT and exit
"""

import argparse
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from ..config import Settings
from ..db import UserStore
from ..observability import setup as setup_logging
from .checker import Watcher
from .config import WatcherSettings
from .notify import notify, plain_message
from .schedule import first_run, next_run
from .telegram import TelegramLinker


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Notify students by email and Telegram when a watched result changes.")
    parser.add_argument("--once", action="store_true", help="check every student once and exit")
    parser.add_argument("--test-email", metavar="ADDRESS", help="send a test message to this address and exit")
    parser.add_argument("--test-telegram", metavar="CHAT_ID", help="send a test message to this Telegram chat and exit")
    args = parser.parse_args(argv)

    setup_logging("watcher")
    log = logging.getLogger(__name__)
    settings = Settings.from_env()
    watcher_settings = WatcherSettings.from_env()

    if args.test_email or args.test_telegram:
        if not notify(watcher_settings, args.test_email, args.test_telegram, plain_message("AZTUSP watcher test", "If you can read this, this channel works.")):
            raise SystemExit(1)
        return

    store = UserStore(settings.database_url, settings.secret_key)
    watcher = Watcher(settings, watcher_settings, store)
    if args.once:
        watcher.check_all()
        return

    if watcher_settings.telegram_bot_token:
        linker = TelegramLinker(watcher_settings.telegram_bot_token, store)
        threading.Thread(target=linker.run_forever, name="telegram-links", daemon=True).start()
        log.info("Listening for Telegram link messages")

    interval = timedelta(seconds=watcher_settings.interval_seconds)
    quiet = watcher_settings.quiet
    log.info("Checking every %s minutes, not from %02d:00 until %02d:00 (%s)", interval // timedelta(minutes=1), quiet.start, quiet.end, quiet.tz)
    planned = first_run(datetime.now(timezone.utc), quiet)
    while True:
        wait = (planned - datetime.now(timezone.utc)).total_seconds()
        if wait > 0:
            log.info("Next check at %s", planned.astimezone(quiet.tz).strftime("%Y-%m-%d %H:%M"))
            time.sleep(wait)
        try:
            watcher.check_all()
        except Exception:
            # Keep running through database and portal trouble; the next run tries again.
            log.exception("Check run failed, trying again at the next start")
        planned = next_run(planned, datetime.now(timezone.utc), interval, quiet)


if __name__ == "__main__":
    main()
