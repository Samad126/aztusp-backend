"""Error reporting: the log file, and what is hidden before an event goes to Sentry."""

import logging

from app import observability
from app.observability import redact, scrub_breadcrumb, scrub_event


def test_logs_go_to_a_file_in_log_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    root = logging.getLogger()
    before = list(root.handlers)
    monkeypatch.setattr(root, "handlers", [h for h in before if not getattr(h, "_aztusp", False)])

    observability.setup("unit")
    logging.getLogger("x").error("portal down")
    for handler in root.handlers:
        handler.flush()

    assert "ERROR x: portal down" in (tmp_path / "unit.log").read_text()
    for handler in root.handlers:
        if getattr(handler, "_aztusp", False):
            handler.close()


def test_the_bot_token_is_hidden():
    assert redact("POST https://api.telegram.org/bot123:SECRET/sendMessage") == "POST https://api.telegram.org/bot[redacted]/sendMessage"
    crumb = scrub_breadcrumb({"data": {"url": "https://api.telegram.org/bot123:SECRET/getUpdates"}})
    assert "SECRET" not in str(crumb)


def test_request_bodies_and_auth_headers_are_dropped():
    event = scrub_event({"request": {"data": {"password": "pw"}, "headers": {"Authorization": "Bearer t", "Accept": "*/*"}}})

    assert "data" not in event["request"]
    assert event["request"]["headers"] == {"Authorization": "[redacted]", "Accept": "*/*"}
