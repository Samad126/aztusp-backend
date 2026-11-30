"""Deliver a result change: email through the SMTP relay and Telegram through the shared bot.

Messages are written as Telegram HTML: the title is bold and each new value sits in a bold code box, so it stands out.
Email sends the same text as an HTML part, with a plain-text copy for clients that show only text.
"""

import html
import logging
import re
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

import requests

from .config import SmtpSettings, WatcherSettings
from .results import Change

log = logging.getLogger(__name__)

TIMEOUT = 20
FIELD_LABELS = {
    "final_score": "Final score",
    "grade": "Grade",
}
EMAIL_STYLE = "code{background:#e8eefc;color:#0b3d91;padding:1px 6px;border-radius:4px;font-size:1.05em}"


class NotifyError(RuntimeError):
    pass


@dataclass(frozen=True)
class Message:
    subject: str  # the email subject
    title: str  # the bold first line, in both channels
    body: str  # Telegram HTML: site values escaped, new values wrapped in hl()

    @property
    def html(self) -> str:
        return f"<b>{esc(self.title)}</b>\n{self.body}"

    @property
    def text(self) -> str:
        return html.unescape(re.sub(r"<[^>]+>", "", self.html))


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def hl(value: object) -> str:
    """A highlighted value: Telegram shows it bold in a code box."""
    return f"<b><code>{esc(value)}</code></b>"


def subject_for(title: str, courses: list[str]) -> str:
    return f"{title} · {courses[0]}" if len(courses) == 1 else f"{title} · {len(courses)} courses"


def plain_message(subject: str, text: str) -> Message:
    """A message without highlights, e.g. the watcher's test message."""
    return Message(subject, subject, esc(text))


def format_message(changes: list[Change]) -> Message:
    """Each course whose final score or grade changed, with the new value."""
    courses: dict[tuple[str | None, str], list[Change]] = {}
    for change in changes:
        courses.setdefault((change.semester, change.course), []).append(change)

    blocks = []
    for (semester, course), items in courses.items():
        lines = [esc(course) + (f" ({esc(semester)})" if semester else "")]
        lines += [f"{FIELD_LABELS.get(c.field, c.field)}: {hl(c.new)}" for c in items]
        blocks.append("\n".join(lines))
    title = "Result updated" if len(courses) == 1 else "Results updated"
    return Message(subject_for(title, [course for _, course in courses]), title, "\n\n".join(blocks))


def notify(settings: WatcherSettings, email: str | None, telegram_chat_id: str | None, message: Message) -> bool:
    """Send to the given addresses over the configured channels. Failures are logged, not raised; True only if every send worked."""
    ok = True
    if email:
        if settings.smtp is None:
            log.error("Email is requested but SMTP is not configured")
            ok = False
        else:
            try:
                send_email(settings.smtp, email, message)
                log.info("Sent by email")
            except NotifyError as exc:
                log.error("%s", exc)
                ok = False
    if telegram_chat_id:
        if settings.telegram_bot_token is None:
            log.error("Telegram is requested but TELEGRAM_BOT_TOKEN is not set")
            ok = False
        else:
            try:
                send_telegram(settings.telegram_bot_token, telegram_chat_id, message.html, html=True)
                log.info("Sent by Telegram")
            except NotifyError as exc:
                log.error("%s", exc)
                ok = False
    return ok


def send_email(settings: SmtpSettings, to: str, content: Message) -> None:
    message = EmailMessage()
    message["Subject"] = content.subject
    message["From"] = settings.sender
    message["To"] = to
    message.set_content(content.text)
    message.add_alternative(
        f'<html><head><style>{EMAIL_STYLE}</style></head><body>'
        f'<div style="white-space:pre-line;font-family:sans-serif;font-size:15px">{content.html}</div></body></html>',
        subtype="html",
    )

    # smtplib's own default context skips certificate checks, and this sends the account password.
    context = ssl.create_default_context()
    try:
        if settings.port == 465:
            smtp = smtplib.SMTP_SSL(settings.host, settings.port, timeout=TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(settings.host, settings.port, timeout=TIMEOUT)
        with smtp:
            if settings.port != 465:
                smtp.starttls(context=context)
            smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise NotifyError(f"Email failed: {exc}") from None


def send_telegram(token: str, chat_id: str, text: str, html: bool = False) -> None:
    """Send `text`; with html=True it is parsed as Telegram HTML (bold, code), which Telegram turns into message entities."""
    payload = {"chat_id": chat_id, "text": text}
    if html:
        payload["parse_mode"] = "HTML"
    # The request URL holds the bot token, so errors are re-raised without the original exception text.
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json=payload,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        raise NotifyError(f"Telegram request failed: {type(exc).__name__}") from None
    if not response.ok:
        raise NotifyError(f"Telegram rejected the message: HTTP {response.status_code} {response.text[:200]}")
