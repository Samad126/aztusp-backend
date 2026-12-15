"""Hardening checks: link schemes, error text, config validation, CORS origins, email and credential limits. No database needed."""

import importlib

import pytest
import requests
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.ratelimit import SlidingWindow
from app.config import ConfigError, Settings
from app.main import app
from app.schemas import Credentials, NotificationSettings
from app.scraping import courses, tasks
from app.scraping.parsing import safe_url


@pytest.mark.parametrize("url", ["javascript:alert(1)", "JavaScript:alert(1)", " java\tscript:alert(1)", "data:text/html,x", "vbscript:x", "\x00javascript:x"])
def test_safe_url_drops_script_schemes(url):
    assert safe_url(url) is None


def test_safe_url_keeps_http_links():
    assert safe_url("https://example.com/a?b=1") == "https://example.com/a?b=1"
    assert safe_url("HTTP://example.com") == "HTTP://example.com"


def test_table_record_links_skip_script_and_anchor_hrefs():
    html = (
        "<table><thead><tr><th>Movzu</th></tr></thead><tbody><tr><td>"
        '<a href="JavaScript:alert(1)">x</a><a href="#top">y</a><a href="/studies/file.php?id=1">z</a>'
        "</td></tr></tbody></table>"
    )
    table = BeautifulSoup(html, "html.parser").find("table")

    [record] = courses._table_records(table, "https://dash.example.com/studies/index.php")

    assert record["link"] == "https://dash.example.com/studies/file.php?id=1"


def test_table_record_without_a_safe_link_has_none():
    html = '<table><thead><tr><th>Movzu</th></tr></thead><tbody><tr><td><a href="javascript:void(0)">x</a></td></tr></tbody></table>'
    table = BeautifulSoup(html, "html.parser").find("table")

    [record] = courses._table_records(table, "https://dash.example.com/studies/index.php")

    assert "link" not in record


def test_task_text_links_drop_script_schemes():
    script = (
        "<script>var json = '[{\"insert\":\"a\",\"attributes\":{\"link\":\"javascript:alert(1)\"}},"
        '{"insert":"b","attributes":{"link":"https://example.com/x"}},'
        "{\"insert\":\"c\",\"attributes\":{\"link\":\"JaVaScRiPt:1\"}}]';</script>"
    )

    assert tasks._links(BeautifulSoup(script, "html.parser")) == ["https://example.com/x"]


def test_a_site_request_error_does_not_reach_the_client(monkeypatch):
    from app.api import deps

    def boom():
        raise requests.ConnectionError("HTTPSConnectionPool(host='internal.example.com', port=443): refused")

    app.dependency_overrides[deps.current_scraper] = boom
    try:
        response = TestClient(app, raise_server_exceptions=False).get("/api/v1/me/profile")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 502
    assert response.json() == {"detail": "Site request failed", "code": "portal_unreachable"}


@pytest.mark.parametrize(
    "error, status, code",
    [
        (requests.ReadTimeout("read timed out"), 504, "portal_timeout"),
        (requests.ConnectTimeout("connect timed out"), 504, "portal_timeout"),
        (requests.HTTPError("500 Server Error"), 502, "portal_error"),
    ],
)
def test_site_request_errors_say_what_kind_of_failure_it_was(error, status, code):
    from app.api import deps

    def boom():
        raise error

    app.dependency_overrides[deps.current_scraper] = boom
    try:
        response = TestClient(app, raise_server_exceptions=False).get("/api/v1/me/profile")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == status
    assert response.json()["code"] == code


@pytest.fixture
def env(monkeypatch):
    values = {
        "APP_SECRET_KEY": "k",
        "DATABASE_URL": "postgresql://x",
        "BASE_DOMAIN": "example.com",
        "LOGIN_URL": "https://login.example.com/",
        "DASHBOARD_URL": "https://dash.example.com/",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("REQUEST_TIMEOUT", raising=False)
    return monkeypatch


def test_settings_accept_a_valid_environment(env):
    assert Settings.from_env().timeout == 45.0


@pytest.mark.parametrize("name", ["LOGIN_URL", "DASHBOARD_URL"])
def test_settings_require_https_urls(env, name):
    env.setenv(name, "http://login.example.com/")

    with pytest.raises(ConfigError, match="https"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["abc", "0", "-5"])
def test_settings_reject_a_bad_timeout(env, value):
    env.setenv("REQUEST_TIMEOUT", value)

    with pytest.raises(ConfigError, match="REQUEST_TIMEOUT"):
        Settings.from_env()


def test_cors_defaults_to_the_production_origin_only(monkeypatch):
    import app.main as main

    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    reloaded = importlib.reload(main)
    assert reloaded.CORS_ORIGINS == ["https://aztu.alakbaroff.com"]


def test_cors_rejects_a_wildcard(monkeypatch):
    import app.main as main

    monkeypatch.setenv("CORS_ORIGINS", "*")
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        importlib.reload(main)
    monkeypatch.delenv("CORS_ORIGINS")
    importlib.reload(main)


def test_an_overlong_email_is_rejected():
    with pytest.raises(ValidationError):
        NotificationSettings(email="a" * 250 + "@b.co")
    assert NotificationSettings(email="a@b.co").email == "a@b.co"


def test_credentials_have_length_limits():
    with pytest.raises(ValidationError):
        Credentials(username="u" * 129, password="p")
    with pytest.raises(ValidationError):
        Credentials(username="u", password="p" * 257)


def test_a_sliding_window_allows_the_limit_then_waits(monkeypatch):
    import app.api.ratelimit as ratelimit

    clock = [100.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    window = SlidingWindow(limit=2, seconds=10)

    window.hit("a")
    assert window.wait("a") == 0
    clock[0] += 3
    window.hit("a")
    assert 1 <= window.wait("a") <= 8
    assert window.wait("b") == 0

    clock[0] += 8  # the first hit is now older than the window
    assert window.wait("a") == 0


def test_a_sliding_window_does_not_grow_without_end(monkeypatch):
    import app.api.ratelimit as ratelimit

    monkeypatch.setattr(ratelimit, "MAX_KEYS", 50)
    window = SlidingWindow(limit=1, seconds=1000)
    for number in range(500):
        window.hit(str(number))

    assert len(window._events) <= 50


def test_sentry_starts_with_the_options_we_pass(monkeypatch):
    """Starts the real client (no network at start) so an option this sentry-sdk does not know fails here, not in production."""
    import sentry_sdk

    from app import observability

    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.sentry.io/1")
    try:
        observability._init_sentry("test")
        collection = sentry_sdk.get_client().options["data_collection"]
        assert collection["stack_frame_variables"] is False
        assert collection["user_info"] is False
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.init()


def test_student_ids_are_masked_for_the_logs():
    from app.scraping.client import masked

    assert masked("M1234567890") == "M1***90"
    assert "234567" not in masked("M1234567890")
    assert masked("abc") == "***"


def test_a_download_is_marked_nosniff_and_keeps_its_length_only_when_it_was_not_compressed():
    from app.api.files import file_response

    class Upstream:
        def __init__(self, headers):
            self.headers = headers

        def iter_content(self, chunk_size):
            return iter([b"x"])

        def close(self):
            pass

    plain = file_response(Upstream({"Content-Length": "5", "Content-Type": "application/pdf"}), "a.pdf")
    packed = file_response(Upstream({"Content-Length": "5", "Content-Encoding": "gzip"}), "a.pdf")

    assert plain.headers["x-content-type-options"] == "nosniff" and plain.headers["content-length"] == "5"
    assert packed.headers["x-content-type-options"] == "nosniff" and "5" != packed.headers.get("content-length")


def test_notification_columns_match_the_fields_in_order():
    from dataclasses import fields

    from app.db import NOTIFICATION_COLUMNS, Notifications

    assert list(NOTIFICATION_COLUMNS) == [f.name for f in fields(Notifications)]


# Requests stay on the portal's domain.


class _Answer:
    def __init__(self, status=200, location=None, url="https://l.example.com/"):
        self.status_code = status
        self.headers = {"Location": location} if location else {}
        self.url = url


def _scraper(monkeypatch, answers):
    from app.scraping import client
    from app.scraping.client import SiteScraper

    settings = Settings("k", "db", "example.com", "https://l.example.com/", "https://d.example.com/", 5.0)
    scraper = SiteScraper(settings, "u1")
    asked = []

    def fake_request(method, url, **kwargs):
        asked.append(url)
        return answers.pop(0)

    monkeypatch.setattr(scraper.session, "request", fake_request)
    monkeypatch.setattr(client, "share_cookies_across_subdomains", lambda *args: None)
    return scraper, asked


def test_the_scraper_follows_redirects_between_portal_hosts(monkeypatch):
    scraper, asked = _scraper(monkeypatch, [_Answer(302, "https://d.example.com/home"), _Answer(200, url="https://d.example.com/home")])

    scraper._request("GET", "https://l.example.com/")

    assert asked == ["https://l.example.com/", "https://d.example.com/home"]


@pytest.mark.parametrize(
    "url",
    ["http://d.example.com/", "https://evil.test/", "https://example.com.evil.test/", "https://169.254.169.254/latest/", "https://notexample.com/", "file:///etc/passwd"],
)
def test_the_scraper_refuses_addresses_outside_the_portal(monkeypatch, url):
    from app.scraping.client import OffSiteRequest

    scraper, asked = _scraper(monkeypatch, [])

    with pytest.raises(OffSiteRequest):
        scraper._request("GET", url)
    assert asked == []


def test_the_scraper_refuses_a_redirect_that_leaves_the_portal(monkeypatch):
    from app.scraping.client import OffSiteRequest

    scraper, asked = _scraper(monkeypatch, [_Answer(302, "https://evil.test/steal")])

    with pytest.raises(OffSiteRequest):
        scraper._request("GET", "https://l.example.com/")
    assert asked == ["https://l.example.com/"]


# An upload is refused before its body is read when the caller has no valid token.


def test_an_anonymous_upload_is_refused_before_the_body_is_parsed():
    from app.api import deps

    app.dependency_overrides[deps.get_settings] = lambda: Settings("k", "db", "example.com", "https://l.example.com/", "https://d.example.com/", 5.0)
    try:
        client = TestClient(app, raise_server_exceptions=False)
        # Not a valid multipart body: if it were parsed first, the answer would be a 400 or 422, not a 401.
        garbage = {"Content-Type": "multipart/form-data; boundary=zzz"}
        no_token = client.post("/api/v1/courses/1/tasks/2/submission", content=b"not multipart", headers=garbage)
        bad_token = client.post("/api/v1/courses/1/tasks/2/submission", content=b"not multipart", headers={**garbage, "Authorization": "Bearer nonsense"})
    finally:
        app.dependency_overrides.clear()

    assert no_token.status_code == 401 and bad_token.status_code == 401
    assert 'error="invalid_token"' in no_token.headers["www-authenticate"]


def test_download_links_are_added_only_to_attachments_with_a_file_number():
    from app.api.files import add_download_links

    class Request:
        class app:
            @staticmethod
            def url_path_for(route, **params):
                return f"/{route}/" + "/".join(f"{key}={value}" for key, value in sorted(params.items()))

    attachments = [{"file_no": "2", "download": ""}, {"file_no": "", "download": ""}]

    add_download_links(Request, attachments, "download_x", notice_id="9")

    assert attachments == [{"file_no": "2", "download": "/download_x/file_no=2/notice_id=9"}, {"file_no": "", "download": ""}]
