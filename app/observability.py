"""Logging for the API and the watcher: the console, a rotating log file, and Sentry when SENTRY_DSN is set.

The file survives a restart or crash (mount LOG_DIR as a volume), so the reason for a failure can be read afterwards.
Sentry receives every `log.error` / `log.exception` and every unhandled exception, with its stack trace.
"""

import logging
import os
import re
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5

# The bot token is part of every Telegram API URL, and those URLs show up in request breadcrumbs and error texts.
BOT_TOKEN = re.compile(r"(api\.telegram\.org/(?:file/)?bot)[^/\s\"']+")

log = logging.getLogger(__name__)


def setup(service: str) -> None:
    """Configure logging for `service` (`api`, `watcher`): console, `$LOG_DIR/<service>.log`, and Sentry."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter(FORMAT)

    if not any(getattr(h, "_aztusp", False) for h in root.handlers):
        console = logging.StreamHandler()
        console._aztusp = True
        handlers: list[logging.Handler] = [console]
        log_dir = Path(os.getenv("LOG_DIR", "logs"))
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            file = RotatingFileHandler(log_dir / f"{service}.log", maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
            file._aztusp = True
            handlers.append(file)
        except OSError as exc:
            # A read-only or missing volume must not stop the service; the console still has the logs.
            print(f"Log file not available in {log_dir}: {exc}", file=sys.stderr)
        for handler in handlers:
            handler.setFormatter(formatter)
            root.addHandler(handler)

    _log_uncaught_exceptions()
    _init_sentry(service)


def _log_uncaught_exceptions() -> None:
    """A crash is written to the log (and so the file and Sentry) before the process ends."""

    def on_crash(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.getLogger("crash").critical("Uncaught exception, the process stops", exc_info=(exc_type, exc, tb))

    def on_thread_crash(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "?"
        logging.getLogger("crash").critical("Uncaught exception in thread %s", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_crash
    threading.excepthook = on_thread_crash


def _init_sentry(service: str) -> None:
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return
    import sentry_sdk
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("SENTRY_ENVIRONMENT", "production"),
        server_name=service,
        # Every log.error / log.exception becomes an event; INFO and above are kept as the breadcrumbs around it.
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        # 0 would send no traces at all; a low rate keeps the quota safe in production.
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
        release=os.getenv("SENTRY_RELEASE") or None,
        # Frame locals would carry passwords and cookies into events, and the user's address and name are not needed;
        # the request itself is scrubbed in scrub_event. (sentry-sdk 3 replaced include_local_variables and
        # send_default_pii with data_collection.)
        data_collection={"stack_frame_variables": False, "user_info": False},
        _experiments={"agent_setup_complete": True},
        before_send=scrub_event,
        before_breadcrumb=scrub_breadcrumb,
    )
    sentry_sdk.set_tag("service", service)
    log.info("Sentry error reporting is on")


def redact(text: str) -> str:
    return BOT_TOKEN.sub(r"\1[redacted]", text)


def _redact_all(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _redact_all(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_all(item) for item in value]
    return value


def scrub_event(event: dict, hint: dict | None = None) -> dict:
    """Drop request bodies (login and password forms) and auth headers, and hide the bot token anywhere in the event."""
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("data", None)
        request.pop("cookies", None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            for name in list(headers):
                if name.lower() in ("authorization", "cookie"):
                    headers[name] = "[redacted]"
    return _redact_all(event)


def scrub_breadcrumb(crumb: dict, hint: dict | None = None) -> dict:
    return _redact_all(crumb)
