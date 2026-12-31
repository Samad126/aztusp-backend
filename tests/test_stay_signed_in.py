"""A student who stays signed in gets a new site session from the saved password; others are sent to the sign-in page."""

import pytest

from app.config import Settings
from app.scraping import client as site
from app.scraping.client import BadCredentials, LoginError, SiteScraper

SETTINGS = Settings("k", "db", "example.com", "https://l.example.com/", "https://d.example.com/", 5.0)


class FakeResponse:
    def __init__(self, url, text="<p>ok</p>"):
        self.url = url
        self.text = text

    def close(self):
        pass


def scraper_with(saved, responses, logins):
    scraper = SiteScraper(SETTINGS, "u", saved_password=saved)
    queue = list(responses)
    scraper._request = lambda method, url, **kw: queue.pop(0)

    def fake_login():
        logins.append(scraper._password)

    scraper._login = fake_login
    return scraper


OUT = FakeResponse("https://l.example.com/")
IN = FakeResponse("https://d.example.com/page")


def test_an_expired_session_is_replaced_with_the_saved_password():
    logins = []
    scraper = scraper_with(lambda: "secret", [OUT, IN], logins)
    assert scraper.fetch("https://d.example.com/page").text == "ok"
    assert logins == ["secret"]
    assert scraper._password is None


def test_without_a_saved_password_the_session_expiry_is_raised():
    logins = []
    scraper = scraper_with(None, [OUT], logins)
    with pytest.raises(LoginError):
        scraper.fetch("https://d.example.com/page")
    assert logins == []


def test_a_password_that_no_longer_works_asks_for_a_login():
    scraper = scraper_with(lambda: "old", [OUT], [])

    def rejected():
        raise BadCredentials("no")

    scraper._login = rejected
    with pytest.raises(LoginError):
        scraper.fetch("https://d.example.com/page")


def test_it_gives_up_when_the_new_session_is_logged_out_too():
    logins = []
    scraper = scraper_with(lambda: "secret", [OUT, OUT], logins)
    with pytest.raises(LoginError):
        scraper.fetch("https://d.example.com/page")
    assert logins == ["secret"]


STUB = FakeResponse(
    "https://d.example.com/page",
    "<script language=\"javascript\"> if (parent) { parent.window.open('', '_self'); parent.window.close(); } "
    "else { window.open('', '_self'); self.close(); } </script>",
)


def test_the_dashboards_close_window_stub_counts_as_logged_out():
    # The dashboard answers a dead session with 200 and this page instead of a redirect to the sign-in page.
    scraper = SiteScraper(SETTINGS, "u")
    assert scraper._looks_logged_out(STUB)


def test_a_long_page_that_mentions_the_script_is_not_the_stub():
    scraper = SiteScraper(SETTINGS, "u")
    page = FakeResponse("https://d.example.com/page", "<p>x</p>" * 1000 + "window.open('', '_self')")
    assert not scraper._looks_logged_out(page)


def test_the_stub_is_replaced_with_a_new_session_for_students_who_stay_signed_in():
    logins = []
    scraper = scraper_with(lambda: "secret", [STUB, IN], logins)
    assert scraper.fetch("https://d.example.com/page").text == "ok"
    assert logins == ["secret"]


def test_the_stub_asks_for_a_login_otherwise_instead_of_returning_an_empty_page():
    scraper = scraper_with(None, [STUB], [])
    with pytest.raises(LoginError):
        scraper.fetch("https://d.example.com/page")


def test_a_page_without_the_expected_content_gets_a_new_session_for_students_who_stay_signed_in():
    from app.scraping.targets import TARGETS_BY_NAME

    target = TARGETS_BY_NAME["scores"]
    empty = FakeResponse("https://d.example.com/telebe/score_view.php", "<html><title>Wait</title><p>nothing here</p></html>")
    page = FakeResponse(
        "https://d.example.com/telebe/score_view.php",
        "<table id='datatable-buttons'><tr><th>Semestr</th></tr><tr><td>1</td></tr></table>",
    )
    logins = []
    scraper = scraper_with(lambda: "secret", [empty, page], logins)

    result = scraper.scrape(target)

    assert logins == ["secret"]
    assert result["tables"]["semesters"]


def test_a_page_without_the_expected_content_is_left_as_it_is_without_a_saved_password():
    from app.scraping.targets import TARGETS_BY_NAME

    empty = FakeResponse("https://d.example.com/telebe/score_view.php", "<p>nothing here</p>")
    scraper = scraper_with(None, [empty], [])
    assert scraper.scrape(TARGETS_BY_NAME["scores"])["tables"]["semesters"] == []


def test_concurrent_relogins_for_the_same_student_reuse_fresh_cookies():
    import json
    import threading

    old_cookies = json.dumps([{"name": "sid", "value": "old", "domain": ".example.com", "path": "/", "secure": True, "expires": None}])
    new_cookies = json.dumps([{"name": "sid", "value": "new", "domain": ".example.com", "path": "/", "secure": True, "expires": None}])
    db_state = {"cookies": old_cookies}
    logins = []
    entered = threading.Event()
    proceed = threading.Event()

    def make_scraper():
        s = SiteScraper(
            SETTINGS,
            "concurrent_student",
            cookies=old_cookies,
            on_save=lambda c: db_state.__setitem__("cookies", c),
            saved_password=lambda: "secret",
            stored_cookies=lambda: db_state["cookies"],
        )
        queue = [OUT, IN]
        s._request = lambda method, url, **kw: queue.pop(0)

        def fake_login():
            logins.append(s._password)
            entered.set()
            proceed.wait(timeout=2)
            s.session.cookies.set("sid", "new", domain=".example.com", path="/")
            db_state["cookies"] = new_cookies

        s._login = fake_login
        return s

    s1, s2 = make_scraper(), make_scraper()
    results = []
    t1 = threading.Thread(target=lambda: results.append(s1.fetch("https://d.example.com/page").text))
    t2 = threading.Thread(target=lambda: results.append(s2.fetch("https://d.example.com/page").text))
    t1.start()
    assert entered.wait(timeout=2)
    t2.start()
    proceed.set()
    t1.join(timeout=2)
    t2.join(timeout=2)

    assert results == ["ok", "ok"]
    assert logins == ["secret"]
    assert s2.session.cookies.get("sid") == "new"
