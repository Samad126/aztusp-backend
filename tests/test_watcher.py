"""Watcher tests: result changes and absence marks. The database tests need TEST_DATABASE_URL, otherwise they are skipped."""

import os
import ssl
from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.config import ConfigError, Settings
from app.db import Notifications, Subscription, UserStore
from app.schemas import NotificationsIn, NotificationsOut
from app.scraping.client import BadCredentials, SiteScraper
from app.scraping.targets import TARGETS_BY_NAME
from app.watcher import attendance, checker
from app.watcher import notify as notify_module
from app.watcher.attendance import AttendanceChange, find_attendance_changes, format_attendance_message, take_attendance_snapshot
from app.watcher.checker import Watcher
from app.watcher.config import SmtpSettings, WatcherSettings, watched_fields
from app.watcher.links import CourseLink
from app.watcher.notify import Message, NotifyError, format_message, send_email, send_telegram
from app.watcher.results import Change, find_changes, take_snapshot
from app.watcher.tabs import ScoreChange, find_score_changes, format_score_message, take_score_snapshot

FIELDS = ("final_score", "grade")
SEMESTER = "2026 Tədris ili payiz Semestr"
SETTINGS = Settings("k", "db", "example.com", "https://login.example.com/", "https://d.example.com/app/", 5.0)
SMTP = SmtpSettings(host="smtp-relay.brevo.com", port=587, username="login@example.com", password="smtp-key", sender="sender@example.com")
FRONTEND = "https://app.example.com"
WATCH = WatcherSettings(interval_seconds=1800, smtp=SMTP, telegram_bot_token="123:ABC", frontend_url=FRONTEND)
SCORES_PAGE = "https://d.example.com/telebe/score_view.php"


def tab_url(page, idx):
    """The university's address for a course tab, as the course readers return it."""
    return f"https://d.example.com/studies/{page}.php?lec_open_idx={idx}"

SCORES_HTML = f"""
<div class="card"><div class="card-body"><h5 class="text-primary">{SEMESTER}</h5>
<table><thead><tr><th>Fənn növü</th><th>Fənnlər</th><th>Kredit</th><th></th><th></th><th>Yekun bal</th><th>Dərəcə</th><th>Təkrar dərs</th></tr></thead>
<tbody>
<tr><td>məcburi</td><td>Algorithms</td><td>5</td><td>x</td><td>y</td><td>78</td><td>B</td><td>N</td></tr>
<tr><td>seçmə</td><td>Databases</td><td>4</td><td>x</td><td>y</td><td></td><td></td><td>N</td></tr>
</tbody></table></div></div>
"""


def scores_page(*rows):
    return {"sections": {"semester_courses": [{"title": SEMESTER, "rows": list(rows)}]}}


def row(course, final_score="", grade="", **extra):
    return {"course": course, "course_type": "məcburi", "credits": "5", "final_score": final_score, "grade": grade, "retake": "N", **extra}


class HtmlScraper(SiteScraper):
    def fetch(self, url, headers=None):
        return BeautifulSoup(SCORES_HTML, "html.parser")


def test_real_scores_html_becomes_a_snapshot():
    scores = HtmlScraper(SETTINGS, "M1").scrape(TARGETS_BY_NAME["scores"])

    assert take_snapshot(scores, FIELDS) == [
        {"semester": SEMESTER, "course": "Algorithms", "values": {"final_score": "78", "grade": "B"}},
        {"semester": SEMESTER, "course": "Databases", "values": {"final_score": None, "grade": None}},
    ]


def test_take_snapshot_skips_rows_without_a_course():
    snapshot = take_snapshot(scores_page(row("Algorithms", "78", "B"), {"final_score": "1"}), FIELDS)

    assert [entry["course"] for entry in snapshot] == ["Algorithms"]


def test_find_changes_reports_new_and_updated_results():
    before = take_snapshot(scores_page(row("Algorithms", "70", "C"), row("Databases")), FIELDS)
    after = take_snapshot(scores_page(row("Algorithms", "78", "C"), row("Databases", "85", "A")), FIELDS)

    assert find_changes(before, after, FIELDS) == [
        Change(SEMESTER, "Algorithms", "final_score", "70", "78"),
        Change(SEMESTER, "Databases", "final_score", None, "85"),
        Change(SEMESTER, "Databases", "grade", None, "A"),
    ]


def test_find_changes_only_looks_at_watched_fields():
    before = take_snapshot(scores_page(row("Algorithms", "70", "C")), ("grade",))
    after = take_snapshot(scores_page(row("Algorithms", "78", "C")), ("grade",))

    assert find_changes(before, after, ("grade",)) == []


def test_find_changes_ignores_unchanged_and_cleared_results():
    before = take_snapshot(scores_page(row("Algorithms", "78", "B")), FIELDS)

    assert find_changes(before, take_snapshot(scores_page(row("Algorithms", "78", "B")), FIELDS), FIELDS) == []
    assert find_changes(before, take_snapshot(scores_page(row("Algorithms", "", "")), FIELDS), FIELDS) == []


def test_format_message_names_the_course_and_highlights_the_new_result():
    message = format_message([Change(SEMESTER, "Algorithms", "final_score", "70", "78"), Change(SEMESTER, "Algorithms", "grade", None, "B")])

    assert message.subject == "Result updated · Algorithms"
    assert message.html == (
        f"<b>Result updated</b>\nAlgorithms ({SEMESTER})\nFinal score: <b><code>78</code></b>\nGrade: <b><code>B</code></b>"
    )
    assert message.text == f"Result updated\nAlgorithms ({SEMESTER})\nFinal score: 78\nGrade: B"


def test_format_message_counts_courses_in_the_subject():
    message = format_message([Change(SEMESTER, "Algorithms", "grade", None, "B"), Change(SEMESTER, "Databases", "grade", None, "A")])

    assert message.subject == "Results updated · 2 courses"
    assert "Algorithms" in message.body and "Databases" in message.body
    assert "http" not in message.body


def test_site_text_is_escaped_so_telegram_does_not_read_it_as_markup():
    message = format_message([Change(None, "C++ <Advanced> & more", "grade", None, "A")])

    assert message.body == "C++ &lt;Advanced&gt; &amp; more\nGrade: <b><code>A</code></b>"
    assert message.text == "Result updated\nC++ <Advanced> & more\nGrade: A"


class FakeResponse:
    def __init__(self, status_code, text="{}"):
        self.status_code = status_code
        self.text = text

    @property
    def ok(self):
        return self.status_code < 400


def test_send_telegram_posts_the_text(monkeypatch):
    calls = []
    monkeypatch.setattr(notify_module.requests, "post", lambda url, json, timeout: calls.append((url, json)) or FakeResponse(200))

    send_telegram("123:ABC", "42", "hello")

    assert calls == [("https://api.telegram.org/bot123:ABC/sendMessage", {"chat_id": "42", "text": "hello"})]


def test_send_telegram_asks_for_html_parsing_when_the_text_has_highlights(monkeypatch):
    calls = []
    monkeypatch.setattr(notify_module.requests, "post", lambda url, json, timeout: calls.append(json) or FakeResponse(200))

    send_telegram("123:ABC", "42", "<b>hi</b>", html=True)

    assert calls == [{"chat_id": "42", "text": "<b>hi</b>", "parse_mode": "HTML"}]


def test_send_telegram_errors_do_not_leak_the_token(monkeypatch):
    def unreachable(url, json, timeout):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr(notify_module.requests, "post", unreachable)

    with pytest.raises(NotifyError) as exc:
        send_telegram("123:SECRET", "42", "x")
    assert "SECRET" not in str(exc.value)


def test_send_telegram_reports_the_rejection_reason(monkeypatch):
    monkeypatch.setattr(
        notify_module.requests, "post", lambda url, json, timeout: FakeResponse(400, '{"ok":false,"description":"Bad Request: chat not found"}')
    )

    with pytest.raises(NotifyError, match="chat not found"):
        send_telegram("123:ABC", "42", "x")


sent_messages = []


def smtp_class(calls):
    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append(("connect", host, port, context))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            calls.append(("starttls", context))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, message):
            calls.append(("send", message["To"], message["Subject"]))
            sent_messages.append(message)

    return FakeSMTP


def test_send_email_uses_starttls_with_certificate_checks(monkeypatch):
    calls = []
    monkeypatch.setattr(notify_module.smtplib, "SMTP", smtp_class(calls))

    send_email(SMTP, "student@example.com", Message("subject", "Title", "body"))

    assert [c[0] for c in calls] == ["connect", "starttls", "login", "send"]
    assert calls[1][1].verify_mode == ssl.CERT_REQUIRED
    assert calls[2:] == [("login", "login@example.com", "smtp-key"), ("send", "student@example.com", "subject")]


def test_an_email_has_a_plain_part_and_a_highlighted_html_part(monkeypatch):
    sent_messages.clear()
    monkeypatch.setattr(notify_module.smtplib, "SMTP", smtp_class([]))

    send_email(SMTP, "student@example.com", format_message([Change(None, "Math & Logic", "grade", None, "A")]))

    email = sent_messages[0]
    assert email.get_body(("plain",)).get_content().strip() == "Result updated\nMath & Logic\nGrade: A"
    html_part = email.get_body(("html",)).get_content()
    assert "<b><code>A</code></b>" in html_part and "Math &amp; Logic" in html_part


def test_send_email_on_port_465_connects_with_ssl(monkeypatch):
    calls = []
    monkeypatch.setattr(notify_module.smtplib, "SMTP_SSL", smtp_class(calls))

    send_email(replace(SMTP, port=465), "student@example.com", Message("subject", "Title", "body"))

    assert [c[0] for c in calls] == ["connect", "login", "send"]


def test_notify_sends_to_the_channels_the_student_chose(monkeypatch):
    sent = []
    monkeypatch.setattr(notify_module, "send_email", lambda smtp, to, message: sent.append(("email", to)))
    monkeypatch.setattr(notify_module, "send_telegram", lambda token, chat, text, html: sent.append(("telegram", chat)))

    assert notify_module.notify(WATCH, "student@example.com", "42", Message("s", "t", "b")) is True
    assert sent == [("email", "student@example.com"), ("telegram", "42")]


def test_notify_reports_a_channel_that_is_not_configured(caplog):
    settings = WatcherSettings(interval_seconds=1800, smtp=None, telegram_bot_token="123:ABC")

    assert notify_module.notify(settings, "student@example.com", None, Message("s", "t", "b")) is False
    assert "SMTP is not configured" in caplog.text


@pytest.fixture
def clean_env(monkeypatch):
    for key in ("WATCH_INTERVAL_MINUTES", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "MAIL_FROM", "TELEGRAM_BOT_TOKEN", "FRONTEND_URL"):
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_defaults_check_every_30_minutes_with_telegram_only(clean_env):
    clean_env.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")

    settings = WatcherSettings.from_env()

    assert settings.interval_seconds == 1800
    assert settings.smtp is None
    assert settings.telegram_bot_token == "123:ABC"


def test_links_open_aztusp_at_its_default_address_or_the_one_given(clean_env):
    clean_env.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    assert WatcherSettings.from_env().frontend_url == "https://aztu.alakbaroff.com"

    clean_env.setenv("FRONTEND_URL", "https://example.com/aztusp/")
    assert WatcherSettings.from_env().frontend_url == "https://example.com/aztusp"


def test_smtp_sender_defaults_to_the_login(clean_env):
    clean_env.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    clean_env.setenv("SMTP_USERNAME", "login@example.com")
    clean_env.setenv("SMTP_PASSWORD", "smtp-key")

    settings = WatcherSettings.from_env()

    assert settings.smtp.sender == "login@example.com"
    assert settings.smtp.port == 587


def test_at_least_one_channel_is_required(clean_env):
    with pytest.raises(ConfigError, match="No delivery channel"):
        WatcherSettings.from_env()


def test_partly_configured_email_is_an_error(clean_env):
    clean_env.setenv("SMTP_HOST", "smtp-relay.brevo.com")

    with pytest.raises(ConfigError, match="missing: SMTP_USERNAME, SMTP_PASSWORD"):
        WatcherSettings.from_env()


class FakeStore:
    def __init__(self, subscriptions):
        self.subscriptions = subscriptions
        self.snapshots = {}
        self.course_snapshots = {}
        self.statuses = {}

    def subscribers(self):
        # Like the database: the status recorded by the last check is what the next pass sees.
        return [
            replace(s, notifications=replace(s.notifications, status=self.statuses.get(s.user_id, s.notifications.status)))
            for s in self.subscriptions
        ]

    def load_snapshot(self, user_id):
        return self.snapshots.get(user_id)

    def save_snapshot(self, user_id, data):
        self.snapshots[user_id] = data

    def load_course_snapshot(self, user_id, watch):
        return self.course_snapshots.get((user_id, watch))

    def save_course_snapshot(self, user_id, watch, data):
        self.course_snapshots[(user_id, watch)] = data

    def record_check(self, user_id, status):
        self.statuses[user_id] = status


def subscription(
    user_id,
    username="M1",
    password="pw",
    fields=FIELDS,
    status="ok",
    email="student@example.com",
    chat="42",
    attendance=False,
    absent=False,
    present=False,
    assessments=False,
    course_scores=False,
):
    notifications = Notifications(
        email,
        list(fields),
        status,
        telegram_linked=chat is not None,
        absent=absent or attendance,
        present=present or attendance,
        assessments=assessments,
        course_scores=course_scores,
    )
    return Subscription(user_id, username, password, notifications, chat)


@pytest.fixture
def portal(monkeypatch):
    """A fake university portal. Pages are served per site username, one per check; an exception in the list is raised instead.
    Passwords in `rejected` fail to sign in."""
    pages, rejected, logins = {}, set(), []

    class FakeSiteScraper:
        def __init__(self, settings, username, cookies=None, on_save=None):
            self.username = username

        def login(self, password):
            logins.append((self.username, password))
            if password in rejected:
                raise BadCredentials("Incorrect username or password")

        def scrape(self, target):
            page = pages[self.username].pop(0)
            if isinstance(page, Exception):
                raise page
            return page

    monkeypatch.setattr(checker, "SiteScraper", FakeSiteScraper)
    return SimpleNamespace(pages=pages, rejected=rejected, logins=logins)


@pytest.fixture
def sent(monkeypatch):
    messages = []
    # Kept as (email, chat, subject, plain text), the way the student reads it.
    monkeypatch.setattr(checker, "notify", lambda settings, email, chat, message: messages.append((email, chat, message.subject, message.text)) or True)
    return messages


def test_first_check_saves_a_baseline_without_notifying(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C"))]
    store = FakeStore([subscription(1)])

    Watcher(SETTINGS, WATCH, store).check_all()

    assert sent == []
    assert store.snapshots[1] == {"fields": list(FIELDS), "courses": take_snapshot(scores_page(row("Algorithms", "70", "C")), FIELDS)}
    assert store.statuses[1] == "ok"


def test_a_changed_result_goes_to_that_students_channels(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C")), scores_page(row("Algorithms", "78", "B"))]
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1)]))

    watcher.check_all()
    watcher.check_all()

    assert sent == [
        (
            "student@example.com",
            "42",
            "Result updated · Algorithms",
            f"Result updated\nAlgorithms ({SEMESTER})\nFinal score: 78\nGrade: B",
        )
    ]


def test_every_check_signs_in_again(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "78", "B")), scores_page(row("Algorithms", "78", "B"))]
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1)]))

    watcher.check_all()
    watcher.check_all()

    assert portal.logins == [("M1", "pw"), ("M1", "pw")]
    assert sent == []


def test_each_student_is_read_with_their_own_account(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C")), scores_page(row("Algorithms", "70", "C"))]
    portal.pages["M2"] = [scores_page(row("Databases", "60", "D")), scores_page(row("Databases", "65", "D"))]
    store = FakeStore([subscription(1, "M1", "pw1", email="one@example.com", chat=None), subscription(2, "M2", "pw2", email="two@example.com", chat=None)])
    watcher = Watcher(SETTINGS, WATCH, store)

    watcher.check_all()
    watcher.check_all()

    assert portal.logins == [("M1", "pw1"), ("M2", "pw2"), ("M1", "pw1"), ("M2", "pw2")]
    assert [(email, subject) for email, _, subject, _ in sent] == [("two@example.com", "Result updated · Databases")]


def test_a_rejected_password_pauses_the_student(portal, sent):
    portal.rejected.add("pw")
    portal.pages["M1"] = [scores_page(row("Algorithms", "78", "B"))]
    store = FakeStore([subscription(1)])
    watcher = Watcher(SETTINGS, WATCH, store)

    watcher.check_all()
    watcher.check_all()

    assert store.statuses[1] == "wrong_password"
    assert portal.logins == [("M1", "pw")]  # no second attempt with the same password
    assert store.snapshots == {} and sent == []


def test_a_student_already_marked_wrong_password_is_not_checked(portal):
    store = FakeStore([subscription(1, status="wrong_password")])

    Watcher(SETTINGS, WATCH, store).check_all()

    assert portal.logins == []


def test_a_failed_check_is_recorded_and_the_others_still_run(portal, sent):
    portal.pages["M1"] = [RuntimeError("portal went away")]
    portal.pages["M2"] = [scores_page(row("Databases", "60", "D"))]
    store = FakeStore([subscription(1, "M1"), subscription(2, "M2")])

    Watcher(SETTINGS, WATCH, store).check_all()

    assert store.statuses == {1: "error", 2: "ok"}
    assert 2 in store.snapshots


def test_empty_scores_page_keeps_the_previous_snapshot(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C")), scores_page()]
    store = FakeStore([subscription(1)])
    watcher = Watcher(SETTINGS, WATCH, store)

    watcher.check_all()
    before = store.snapshots[1]
    watcher.check_all()

    assert sent == []
    assert store.snapshots[1] is before


def test_a_newly_watched_field_is_baselined_not_announced(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "78", "C"))]
    store = FakeStore([subscription(1)])
    store.snapshots[1] = {"fields": ["grade"], "courses": take_snapshot(scores_page(row("Algorithms", "", "C")), ("grade",))}

    Watcher(SETTINGS, WATCH, store).check_all()

    assert sent == []
    assert store.snapshots[1]["fields"] == list(FIELDS)


def test_a_telegram_only_student_is_messaged_on_telegram(portal, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C")), scores_page(row("Algorithms", "78", "B"))]
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, email=None, chat="42")]))

    watcher.check_all()
    watcher.check_all()

    assert [(email, chat) for email, chat, _, _ in sent] == [(None, "42")]


def test_a_run_says_how_many_students_it_checked(portal, sent, caplog):
    caplog.set_level("INFO")
    Watcher(SETTINGS, WATCH, FakeStore([])).check_all()

    assert "Checking 0 student(s)" in caplog.text


DASHBOARD = [
    {"lec_open_idx": "7", "sem_code": "S1", "name": "Math [M1]", "path": "/a"},
    {"lec_open_idx": "8", "sem_code": "S1", "name": "Physics [M1]", "path": "/b"},
]


def journal(course, *meetings, student="M1", others=()):
    """A course's attendance page: the student's row with one (date, mark) per class meeting, and rows of other students."""
    sessions = [{"number": str(n), "date": date, "journal_date": None} for n, (date, _) in enumerate(meetings, 1)]
    marks = [{"session": str(n), "status": None, "mark": mark} for n, (_, mark) in enumerate(meetings, 1)]
    own = {"number": "1", "student_id": student, "name": "Me", "marks": marks, "score": "0", "percent": "100"}
    others_rows = [
        {"number": str(n), "student_id": other, "name": "Other", "marks": [], "score": "0", "percent": "0"}
        for n, other in enumerate(others, 2)
    ]
    return {"course": course, "sessions": sessions, "students": [own, *others_rows]}


@pytest.fixture
def campus(monkeypatch):
    """Fake attendance pages: one dashboard for everyone, and each student's journal per course: `campus[username][lec_open_idx]`.
    An exception in place of a page is raised when that page is read."""
    journals = {}

    def read(scraper, lec_open_idx, listing=None):
        page = journals[scraper.username][lec_open_idx]
        if isinstance(page, Exception):
            raise page
        return {"url": tab_url("lecture_attend", lec_open_idx), **page}

    monkeypatch.setattr(attendance.courses, "list_courses", lambda scraper: DASHBOARD)
    monkeypatch.setattr(attendance.courses, "course_attendance", read)
    return journals


def test_marks_that_become_absent_or_present_are_the_changes():
    previous = [
        {
            "lec_open_idx": "7",
            "course": "Math",
            "sessions": [
                {"number": "1", "date": "15.09", "mark": "present"},
                {"number": "2", "date": "22.09", "mark": "absent"},
                {"number": "3", "date": "29.09", "mark": "not_entered"},
                {"number": "4", "date": "06.10", "mark": None},
                {"number": "7", "date": "27.10", "mark": "present"},
            ],
        }
    ]
    current = [
        {
            "lec_open_idx": "7",
            "course": "Math",
            "sessions": [
                {"number": "1", "date": "15.09", "mark": "absent"},  # present -> absent
                {"number": "2", "date": "22.09", "mark": "present"},  # absent -> present, a correction
                {"number": "3", "date": "29.09", "mark": "absent"},  # not entered -> absent
                {"number": "4", "date": "06.10", "mark": "present"},  # blank -> present
                {"number": "5", "date": "13.10", "mark": "absent"},  # a new meeting, absent
                {"number": "6", "date": "20.10", "mark": "present"},  # a new meeting, present
                {"number": "7", "date": "27.10", "mark": "present"},  # present stays present: not reported
            ],
        }
    ]

    changes = find_attendance_changes(previous, current)

    assert [(c.session, c.old, c.new) for c in changes] == [
        ("1", "present", "absent"),
        ("2", "absent", "present"),
        ("3", "not_entered", "absent"),
        ("4", None, "present"),
        ("5", None, "absent"),
        ("6", None, "present"),
    ]
    assert find_attendance_changes(current, current) == []


MATH = CourseLink("7", tab_url("lecture_attend", "7"))


def test_absence_message_names_the_course_and_highlights_each_new_mark():
    changes = [AttendanceChange("Math", "2", "22.09", None, "absent", MATH), AttendanceChange("Math", "1", None, "absent", "present", MATH)]

    message = format_attendance_message(changes)

    assert message.subject == "Attendance updated · Math"
    assert message.body == "Math\nSession 2, 22.09: <b><code>absent</code></b>\nSession 1: <b><code>present</code></b>"
    assert message.text == "Attendance updated\nMath\nSession 2, 22.09: absent\nSession 1: present"


def test_absence_message_counts_courses_in_the_subject():
    physics = CourseLink("8", tab_url("lecture_attend", "8"))
    changes = [AttendanceChange("Math", "2", None, None, "absent", MATH), AttendanceChange("Physics", "1", None, None, "absent", physics)]

    message = format_attendance_message(changes)

    assert message.subject == "Attendance updated · 2 courses"
    assert "Math" in message.body and "Physics" in message.body and "http" not in message.body


def test_own_marks_are_read_for_each_course_and_other_students_are_ignored(campus):
    campus["M1"] = {
        "7": journal("Math", ("15.09", "present"), ("22.09", "absent"), ("29.09", None), others=("S2",)),
        "8": journal("Physics", ("16.09", "absent"), student="m1"),
    }

    snapshot = take_attendance_snapshot(SimpleNamespace(username="M1"), [])

    assert snapshot == [
        {
            "lec_open_idx": "7",
            "course": "Math",
            "site_url": tab_url("lecture_attend", "7"),
            "sessions": [
                {"number": "1", "date": "15.09", "mark": "present"},
                {"number": "2", "date": "22.09", "mark": "absent"},
                {"number": "3", "date": "29.09", "mark": None},
            ],
        },
        {
            "lec_open_idx": "8",
            "course": "Physics",
            "site_url": tab_url("lecture_attend", "8"),
            "sessions": [{"number": "1", "date": "16.09", "mark": "absent"}],
        },
    ]


def test_a_course_that_cannot_be_read_keeps_its_last_marks(campus):
    last = [
        {"lec_open_idx": "7", "course": "Math", "sessions": [{"number": "1", "date": "15.09", "mark": "present"}]},
        {"lec_open_idx": "8", "course": "Physics", "sessions": [{"number": "1", "date": "16.09", "mark": "absent"}]},
        {"lec_open_idx": "9", "course": "Old course", "sessions": []},  # no longer on the dashboard: dropped
    ]
    campus["M1"] = {"7": requests.ConnectionError("portal slow"), "8": journal("Physics", ("16.09", "present"), student="S9")}

    assert take_attendance_snapshot(SimpleNamespace(username="M1"), last) == last[:2]


def test_first_absence_check_saves_the_marks_without_notifying(portal, campus, sent):
    campus["M1"] = {"7": journal("Math", ("15.09", "absent")), "8": journal("Physics", ("16.09", "present"))}
    store = FakeStore([subscription(1, fields=(), attendance=True)])

    Watcher(SETTINGS, WATCH, store).check_all()

    assert sent == []
    assert store.course_snapshots[(1, "attendance")]["courses"][0]["sessions"] == [{"number": "1", "date": "15.09", "mark": "absent"}]
    assert store.statuses[1] == "ok"


def test_a_new_absence_goes_to_that_students_channels(portal, campus, sent):
    campus["M1"] = {"7": journal("Math", ("15.09", "present")), "8": journal("Physics", ("16.09", "present"))}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), attendance=True)]))
    watcher.check_all()

    campus["M1"]["7"] = journal("Math", ("15.09", "present"), ("22.09", "absent"))
    watcher.check_all()

    assert sent == [("student@example.com", "42", "Attendance updated · Math", "Attendance updated\nMath\nSession 2, 22.09: absent")]


def test_a_meeting_marked_present_goes_to_that_students_channels(portal, campus, sent):
    campus["M1"] = {"7": journal("Math", ("15.09", "present")), "8": journal("Physics", ("16.09", "present"))}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), attendance=True)]))
    watcher.check_all()

    campus["M1"]["7"] = journal("Math", ("15.09", "present"), ("22.09", "present"))
    watcher.check_all()

    assert sent == [("student@example.com", "42", "Attendance updated · Math", "Attendance updated\nMath\nSession 2, 22.09: present")]


def test_an_attendance_only_student_is_not_read_for_grades(portal, campus, sent):
    # The portal fixture has no scores pages for this student, so reading them would fail the check.
    campus["M1"] = {"7": journal("Math", ("15.09", "present")), "8": journal("Physics", ("16.09", "present"))}
    store = FakeStore([subscription(1, fields=(), attendance=True)])

    Watcher(SETTINGS, WATCH, store).check_all()

    assert store.statuses[1] == "ok"
    assert sent == []


def test_grade_and_absence_changes_are_sent_as_separate_messages(portal, campus, sent):
    portal.pages["M1"] = [scores_page(row("Algorithms", "70", "C")), scores_page(row("Algorithms", "78", "B"))]
    campus["M1"] = {"7": journal("Math", ("15.09", "present")), "8": journal("Physics", ("16.09", "present"))}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, attendance=True)]))
    watcher.check_all()

    campus["M1"]["8"] = journal("Physics", ("16.09", "absent"))
    watcher.check_all()

    assert [subject for _, _, subject, _ in sent] == ["Result updated · Algorithms", "Attendance updated · Physics"]


def test_an_unreadable_course_is_not_reported_as_its_attendance_going_or_coming_back(portal, campus, sent):
    campus["M1"] = {"7": journal("Math", ("15.09", "absent")), "8": journal("Physics", ("16.09", "present"))}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), attendance=True)]))
    watcher.check_all()

    campus["M1"]["7"] = requests.ConnectionError("portal slow")
    watcher.check_all()
    campus["M1"]["7"] = journal("Math", ("15.09", "absent"))
    watcher.check_all()

    assert sent == []


def test_attendance_watch_can_be_on_without_grades():
    assert NotificationsIn(grades=False, absent=True).grades is False


def test_the_old_absences_name_still_turns_the_attendance_watch_on():
    # A client that still sends the old name must not switch the watch off when it saves its other settings.
    assert NotificationsIn(grades=False, absences=True).absent is True
    assert NotificationsIn(grades=False, absences=True).present is True
    assert NotificationsIn(grades=True, absences=False).absent is False
    with pytest.raises(ValidationError, match="choose something to watch"):
        NotificationsIn(grades=False)


def test_saved_watches_read_back_as_one_grades_choice():
    stored = {"email": None, "telegram_linked": True, "status": "ok"}

    assert NotificationsOut(**stored, fields=["final_score", "grade"]).grades is True
    assert NotificationsOut(**stored, fields=[], assessments=True).grades is True
    assert NotificationsOut(**stored, fields=[], course_scores=True).grades is True
    assert NotificationsOut(**stored, fields=[], absent=True).grades is False


def work(task_type="Sərbəst iş", end="27.10.2026", id="5", number="1", **extra):
    """An individual work as the Qiymətləndirmə tab reads it. Without an id, the row is identified by its content."""
    row = {"number": number, "task_type": task_type, "evaluation": "10", "subject": "Lecture 3", "start_date": "20.10.2026", "end_date": end, **extra}
    return {**row, "id": id} if id else row


def component(name, maximum, score):
    return {"name": name, "max": maximum, "score": score}


@pytest.fixture
def course_tabs(monkeypatch):
    """Fake individual work and score pages, per site username and course: `course_tabs.work["M1"]["7"]` and
    `course_tabs.scores["M1"]["7"]`. A course without a page has an empty tab; an exception in place of a page is raised."""
    pages = SimpleNamespace(work={}, scores={}, points={})

    def read(page, tab, idx):
        if isinstance(page, Exception):
            raise page
        return {"url": tab_url(tab, idx), **page}

    def items(scraper, idx, name, listing=None):
        return read(pages.work.get(scraper.username, {}).get(idx, {"course": None, "items": []}), "lecture_task", idx)

    def scores(scraper, idx, listing=None):
        return read(pages.scores.get(scraper.username, {}).get(idx, {"course": None, "components": [], "total": None}), "lecture_score", idx)

    monkeypatch.setattr(attendance.courses, "list_courses", lambda scraper: DASHBOARD)
    monkeypatch.setattr(attendance.courses, "course_items", items)
    monkeypatch.setattr(attendance.courses, "course_scores", scores)
    monkeypatch.setattr(attendance.courses, "task_scores", lambda scraper, idx, ids: {i: pages.points.get(scraper.username, {}).get(idx, {}).get(i) for i in ids})
    return pages


def test_watched_fields_keep_the_pair_together_and_drop_retired_names():
    assert watched_fields(("course_type", "credits", "retake")) == []
    assert watched_fields(("grade",)) == ["final_score", "grade"]
    assert watched_fields(("retake", "credits", "final_score")) == ["final_score", "grade"]


def test_a_course_seen_for_the_first_time_is_recorded_not_announced():
    assert find_score_changes([], [{"lec_open_idx": "7", "course": "Math", "components": [component("a", "10", "5")], "total": "5"}]) == []
    assert find_attendance_changes([], [{"lec_open_idx": "7", "course": "Math", "sessions": [{"number": "1", "date": None, "mark": "absent"}]}]) == []


def test_score_snapshot_keeps_each_component_and_the_total(course_tabs):
    course_tabs.scores["M1"] = {"7": {"course": "Math", "components": [component("sərbəst iş", "10", "5")], "total": "5"}}

    assert take_score_snapshot(SimpleNamespace(username="M1"), []) == [
        {
            "lec_open_idx": "7",
            "course": "Math",
            "components": [component("sərbəst iş", "10", "5")],
            "total": "5",
            "site_url": tab_url("lecture_score", "7"),
            "assessments": [],
        },
        {
            "lec_open_idx": "8",
            "course": "Physics [M1]",
            "components": [],
            "total": None,
            "site_url": tab_url("lecture_score", "8"),
            "assessments": [],
        },
    ]


def test_changed_scores_are_reported_by_name_with_the_total_out_of_50():
    previous = [{"lec_open_idx": "7", "course": "Math", "components": [component("sərbəst iş", "10", "5")], "total": "7"}]
    current = [
        {
            "lec_open_idx": "7",
            "course": "Math",
            "components": [component("sərbəst iş", "10", "7"), component("Məşğələ", "40", "12")],
            "total": "9",
        }
    ]

    changes = find_score_changes(previous, current)

    # No assessments in the snapshot, so the Məşğələ sum stands in for them.
    assert [(c.name, c.maximum, c.old, c.new) for c in changes] == [
        ("Individual work", "10", "5", "7"),
        ("Məşğələ", "40", None, "12"),
        ("Total", "50", "7", "9"),
    ]


def test_a_graded_midterm_is_named_and_the_sum_of_assessments_is_left_out():
    def entry(midterm, total, mesgele):
        return [
            {
                "lec_open_idx": "7",
                "course": "Math",
                "components": [component("Məşğələ", "40", mesgele)],
                "total": total,
                "assessments": [{"id": "1", "name": "Quiz 1", "score": "10"}, {"id": "2", "name": "Midterm", "score": midterm}],
            }
        ]

    changes = find_score_changes(entry(None, "10", "10"), entry("17", "27", "27"))

    assert [(c.name, c.maximum, c.old, c.new) for c in changes] == [("Midterm", "20", None, "17"), ("Total", "50", "10", "27")]
    assert format_score_message(changes).text == "Course scores updated\nMath\nMidterm: 17/20\nTotal: 27/50"


def test_assessments_missing_from_the_old_snapshot_are_a_baseline_not_news():
    old = [{"lec_open_idx": "7", "course": "Math", "components": [], "total": None}]
    new = [{"lec_open_idx": "7", "course": "Math", "components": [], "total": None, "assessments": [{"id": "1", "name": "Quiz 1", "score": "9"}]}]

    assert find_score_changes(old, new) == []


def test_an_extra_assessment_is_reported_by_the_teachers_title():
    def entry(*assessments):
        items = [{"id": id, "name": name, "score": score} for id, name, score in assessments]
        return [{"lec_open_idx": "7", "course": "Math", "components": [], "total": None, "assessments": items}]

    old = entry(("1", "Qiymətləndirmə", "9"), ("2", "Qiymətləndirmə", None))
    new = entry(("1", "Qiymətləndirmə 1", "9"), ("2", "Qiymətləndirmə", "8"), ("3", "Qiymətləndirmə 3", "10"))

    assert format_score_message(find_score_changes(old, new)).text == "Course scores updated\nMath\nQiymətləndirmə: 8\nQiymətləndirmə 3: 10"


def test_a_score_that_was_empty_and_now_shows_zero_is_reported():
    link = CourseLink("7", tab_url("lecture_score", "7"))
    empty = [{"lec_open_idx": "7", "course": "Math", "components": [component("sərbəst iş", "10", None)], "total": None, "site_url": link.site_url}]
    zero = [{"lec_open_idx": "7", "course": "Math", "components": [component("sərbəst iş", "10", "0")], "total": None, "site_url": link.site_url}]

    assert find_score_changes(empty, zero) == [ScoreChange("Math", "Individual work", "10", None, "0", link)]
    assert format_score_message(find_score_changes(empty, zero)).text == "Course scores updated\nMath\nIndividual work: 0/10"
    assert find_score_changes(empty, empty) == []


def test_a_score_message_names_the_course_once_and_each_score_that_changed():
    link = CourseLink("7", tab_url("lecture_score", "7"))
    changes = [
        ScoreChange("Math", "Quiz 2", "10", "5", "9", link),
        ScoreChange("Math", "Individual work", "10", None, "8", link),
        ScoreChange("Math", "Total", "50", "7", "44", link),
        ScoreChange("Physics", "Midterm", "20", None, "17", link),
    ]

    message = format_score_message(changes)

    assert message.subject == "Course scores updated"
    assert message.body == (
        "Math\nQuiz 2: <b><code>9</code></b>/10\nIndividual work: <b><code>8</code></b>/10\nTotal: <b><code>44</code></b>/50"
        "\n\nPhysics\nMidterm: <b><code>17</code></b>/20"
    )


def test_a_seminar_added_by_the_teacher_is_not_announced(portal, course_tabs, sent):
    # Only results are announced; the tasks tab is not even read, so no sign-in is needed for it.
    course_tabs.work["M1"] = {"7": {"course": "Math", "items": [work("Məşğələ")]}}
    Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), assessments=True)])).check_all()

    assert portal.logins == []
    assert sent == []


def test_a_changed_course_score_goes_to_that_students_channels(portal, course_tabs, sent):
    course_tabs.scores["M1"] = {"7": {"course": "Math", "components": [component("sərbəst iş", "10", "5")], "total": "5"}, "8": {"course": "Physics", "components": [], "total": None}}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), course_scores=True)]))
    watcher.check_all()

    course_tabs.scores["M1"]["7"] = {"course": "Math", "components": [component("sərbəst iş", "10", "7")], "total": "7"}
    watcher.check_all()

    assert [(subject, body) for _, _, subject, body in sent] == [
        (
            "Course scores updated",
            "Course scores updated\nMath\nIndividual work: 7/10\nTotal: 7/50",
        )
    ]


def test_a_graded_midterm_reaches_the_student_by_name(portal, course_tabs, sent):
    course_tabs.work["M1"] = {"7": {"course": "Math", "items": [work("Məşğələ", id="31", subject="Midterm")]}}
    course_tabs.scores["M1"] = {"7": {"course": "Math", "components": [component("Məşğələ", "40", None)], "total": None}}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), course_scores=True)]))
    watcher.check_all()

    course_tabs.points["M1"] = {"7": {"31": "17"}}
    course_tabs.scores["M1"]["7"] = {"course": "Math", "components": [component("Məşğələ", "40", "17")], "total": "17"}
    watcher.check_all()

    assert [(subject, body) for _, _, subject, body in sent] == [
        ("Course scores updated", "Course scores updated\nMath\nMidterm: 17/20\nTotal: 17/50")
    ]


def test_a_student_with_nothing_left_to_watch_is_not_signed_in(portal, sent):
    Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=("course_type", "credits"))])).check_all()

    assert portal.logins == []
    assert sent == []


DATABASE_URL = os.getenv("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def store():
    store = UserStore(DATABASE_URL, Fernet.generate_key().decode())
    with store._connect() as db:
        db.execute("TRUNCATE users CASCADE")
    yield store
    store.close()


def as_before_migrations(store):
    """The database as an earlier version left it: no record of which migrations ran, so the next start runs them all."""
    with store._connect() as db:
        db.execute("DROP TABLE schema_migrations")


def signed_in(store, username, cookies, password):
    login = store.upsert_login(username, cookies, password)
    return store.get_by_session(login.user_id, login.session_id)


@needs_database
def test_notification_settings_round_trip_and_the_password_is_encrypted(store):
    user = signed_in(store, "M1", "{}", "site-pass")

    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))

    saved = store.get_notifications(user.id)
    assert (saved.email, saved.fields, saved.status, saved.telegram_linked) == ("student@example.com", ["grade"], "ok", False)
    [subscription] = store.subscribers()
    assert (subscription.user_id, subscription.site_username, subscription.password, subscription.telegram_chat_id) == (
        user.id,
        "M1",
        "site-pass",
        None,
    )
    with store._connect() as db:
        stored = db.execute("SELECT password_enc FROM users").fetchone()[0]
    assert b"site-pass" not in stored


@needs_database
def test_a_connected_telegram_chat_is_used_for_notifications(store):
    user = signed_in(store, "M1", "{}", "site-pass")
    store.set_notifications(user.id, Notifications(None, ["grade"]))

    store.set_telegram_chat(user.id, "42")

    assert store.get_notifications(user.id).telegram_linked is True
    [subscription] = store.subscribers()
    assert subscription.telegram_chat_id == "42"


@needs_database
def test_link_codes_work_once_and_expire(store):
    user = signed_in(store, "M1", "{}", "site-pass")

    code, _ = store.create_link_code(user.id)
    assert store.redeem_link_code(code) == user.id
    assert store.redeem_link_code(code) is None

    code, _ = store.create_link_code(user.id)
    with store._connect() as db:
        db.execute("UPDATE telegram_link_codes SET expires_at = now() - interval '1 minute' WHERE code = %s", (code,))
    assert store.redeem_link_code(code) is None


@needs_database
def test_a_chat_belongs_to_one_account_at_a_time(store):
    first = signed_in(store, "M1", "{}", "site-pass")
    second = signed_in(store, "M2", "{}", "site-pass")

    store.set_telegram_chat(first.id, "42")
    store.set_telegram_chat(second.id, "42")

    assert store.get_telegram_chat(first.id) is None
    assert store.get_telegram_chat(second.id) == "42"


@needs_database
def test_a_wrong_password_status_clears_when_settings_are_saved_again(store):
    user = signed_in(store, "M1", "{}", "old-pass")
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))

    store.record_check(user.id, "wrong_password")
    assert store.get_notifications(user.id).status == "wrong_password"

    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))
    assert store.get_notifications(user.id).status == "ok"


@needs_database
def test_logging_in_with_a_new_password_clears_a_wrong_password_status(store):
    user = signed_in(store, "M1", "{}", "old-pass")
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))
    store.record_check(user.id, "wrong_password")

    store.upsert_login("M1", "{}", "new-pass")  # the student logs in again with the password the site accepts now

    assert store.get_notifications(user.id).status == "ok"
    assert store.saved_password(user.id) == "new-pass"
    assert [subscription.password for subscription in store.subscribers()] == ["new-pass"]


@needs_database
def test_turning_notifications_off_keeps_the_password_and_deletes_the_results(store):
    user = signed_in(store, "M1", "{}", "site-pass")
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))
    store.save_snapshot(user.id, {"fields": ["grade"], "courses": []})

    store.delete_notifications(user.id)

    assert store.get_notifications(user.id) is None
    assert store.load_snapshot(user.id) is None
    assert store.subscribers() == []
    assert store.saved_password(user.id) == "site-pass"


@needs_database
@needs_database
def test_course_watches_are_saved_and_turning_one_off_forgets_only_its_results(store):
    user = signed_in(store, "M1", "{}", "site-pass")
    everything = Notifications("student@example.com", ["grade"], absent=True, present=True, assessments=True, course_scores=True)
    store.set_notifications(user.id, everything)
    for watch in ("attendance", "work", "scores"):
        store.save_course_snapshot(user.id, watch, {"courses": []})
    store.save_snapshot(user.id, {"fields": ["final_score", "grade"], "courses": []})

    [subscription] = store.subscribers()
    flags = (subscription.notifications.attendance, subscription.notifications.assessments, subscription.notifications.course_scores)
    assert flags == (True, True, True)
    saved = store.get_notifications(user.id)
    assert (saved.attendance, saved.assessments, saved.course_scores) == (True, True, True)

    store.set_notifications(user.id, Notifications("student@example.com", ["grade"], absent=True, present=True))

    assert store.get_notifications(user.id).assessments is False
    assert store.load_course_snapshot(user.id, "attendance") == {"courses": []}
    assert store.load_course_snapshot(user.id, "work") is None
    assert store.load_course_snapshot(user.id, "scores") is None
    assert store.load_snapshot(user.id) is not None  # the grades are still watched

    store.delete_notifications(user.id)
    assert store.load_course_snapshot(user.id, "attendance") is None


@needs_database
def test_absence_snapshots_from_the_old_table_move_to_course_snapshots(store):
    user = signed_in(store, "M1", "{}", "site-pass")
    with store._connect() as db:
        # The table the previous version kept absence marks in.
        db.execute("CREATE TABLE absence_snapshots (user_id BIGINT PRIMARY KEY, data JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        db.execute("INSERT INTO absence_snapshots (user_id, data) VALUES (%s, %s)", (user.id, Jsonb({"courses": [{"lec_open_idx": "7"}]})))

    as_before_migrations(store)
    UserStore(DATABASE_URL, Fernet.generate_key().decode()).close()  # starts up on the old database, as the API does

    assert store.load_course_snapshot(user.id, "attendance") == {"courses": [{"lec_open_idx": "7"}]}
    with store._connect() as db:
        assert db.execute("SELECT to_regclass('absence_snapshots')").fetchone()[0] is None


@needs_database
def test_the_absences_setting_and_snapshots_keep_their_values_under_the_attendance_name(store):
    user = signed_in(store, "M1", "{}", "site-pass")
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"], absent=True, present=True))
    store.save_course_snapshot(user.id, "attendance", {"courses": [{"lec_open_idx": "7"}]})
    with store._connect() as db:
        # What the previous version stored under the old names.
        db.execute("ALTER TABLE notification_settings RENAME COLUMN attendance TO absences")
        db.execute("UPDATE course_snapshots SET watch = 'absences'")

    as_before_migrations(store)
    store._create_schema()  # starts up on the old database, as the API does

    assert store.get_notifications(user.id).attendance is True
    assert store.load_course_snapshot(user.id, "attendance") == {"courses": [{"lec_open_idx": "7"}]}
    with store._connect() as db:
        assert db.execute("SELECT count(*) FROM course_snapshots WHERE watch = 'absences'").fetchone()[0] == 0
        assert db.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'notification_settings' AND column_name = 'absences'"
        ).fetchone()[0] == 0


@needs_database
def test_an_old_notification_password_moves_to_the_user_on_start(store):
    """Databases from before the login password was stored kept the password per notification setting."""
    user = signed_in(store, "M1", "{}", "unused")
    with store._connect() as db:
        db.execute("ALTER TABLE notification_settings ADD COLUMN password_enc BYTEA")
        db.execute("UPDATE users SET password_enc = NULL")
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))
    with store._connect() as db:
        db.execute("UPDATE notification_settings SET password_enc = %s", (store.fernet.encrypt(b"old-pass"),))

    as_before_migrations(store)
    store._create_schema()

    assert store.saved_password(user.id) == "old-pass"
    with store._connect() as db:
        column = db.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'notification_settings' AND column_name = 'password_enc'"
        ).fetchone()
    assert column is None


@needs_database
def test_an_expired_token_leaves_the_saved_password_for_the_watcher(store):
    login = store.upsert_login("M1", "{}", "site-pass")
    user = store.get_by_session(login.user_id, login.session_id)
    store.set_notifications(user.id, Notifications("student@example.com", ["grade"]))
    with store._connect() as db:
        db.execute("UPDATE sessions SET expires_at = now() - interval '1 minute'")

    assert store.get_by_session(login.user_id, login.session_id) is None
    assert store.rotate_refresh(login.refresh_token) is None
    [subscription] = store.subscribers()
    assert subscription.password == "site-pass"


def _check_after(campus, sent, mark_before, mark_now, **flags):
    other = journal("Physics", ("16.09", "present"))
    campus["M1"] = {"7": journal("Math", ("15.09", mark_before)), "8": other}
    watcher = Watcher(SETTINGS, WATCH, FakeStore([subscription(1, fields=(), **flags)]))
    watcher.check_all()  # baseline
    campus["M1"]["7"] = journal("Math", ("15.09", mark_now))
    watcher.check_all()


def test_absent_only_sends_new_absences_not_presences(portal, campus, sent):
    _check_after(campus, sent, "not_entered", "absent", absent=True)
    assert len(sent) == 1
    _check_after(campus, sent[:0], "absent", "present", absent=True)
    assert len(sent) == 1


def test_present_only_sends_new_presences_not_absences(portal, campus, sent):
    _check_after(campus, sent, "not_entered", "absent", present=True)
    assert sent == []
    _check_after(campus, sent, "absent", "present", present=True)
    assert len(sent) == 1
