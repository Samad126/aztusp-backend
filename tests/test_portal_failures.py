"""A portal error page must come back as an error, never as empty data. No database or live site needed."""

import io

import pytest
import requests
from fastapi.testclient import TestClient

from app.api import deps
from app.config import Settings
from app.db import User
from app.main import app
from app.scraping import tasks
from app.scraping.client import SiteScraper

SETTINGS = Settings("k", "db", "example.com", "https://l.example.com/", "https://d.example.com/", 5.0)


@pytest.fixture
def client(monkeypatch):
    """The real routes and scraper; the portal answers every request with a 500 page."""

    def answer(session, method, url, **kwargs):
        response = requests.Response()
        response.status_code, response.url = 500, url
        response.raw = io.BytesIO(b"<h1>Internal Server Error</h1>")
        return response

    monkeypatch.setattr(requests.Session, "request", answer)
    app.dependency_overrides[deps.current_user] = lambda: User(id=1, site_username="u1", cookies=None)
    app.dependency_overrides[deps.current_scraper] = lambda: SiteScraper(SETTINGS, "u1")
    # Any configured source: the group lookup on the portal fails before the channel is read.
    app.dependency_overrides[deps.get_timetable_source] = lambda: object()
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "path",
    [
        "me/profile", "me/scores", "me/notices", "me/notices/5", "me/notices/5/files/1", "me/grades", "me/attendance", "me/schedule",
        "courses", "courses/7/plan", "courses/7/tasks", "courses/7/scores", "courses/7/attendance", "courses/7/tasks/5",
        "courses/materials/5", "courses/materials/5/files/1",
    ],
)
def test_a_portal_error_page_is_a_502(client, path):
    response = client.get(f"/api/v1/{path}")

    assert (response.status_code, response.json()["code"]) == (502, "portal_error")


def test_an_unconfirmed_upload_has_its_own_code(client, monkeypatch):
    def unconfirmed(*args):
        raise tasks.SubmissionUnconfirmed(tasks.UNCONFIRMED)

    monkeypatch.setattr(tasks, "submit_task", unconfirmed)
    monkeypatch.setattr("app.api.routes.decode_access", lambda settings, token: (1, 1))
    app.dependency_overrides[deps.get_settings] = lambda: SETTINGS

    response = client.post("/api/v1/courses/7/tasks/5/submission", files={"file1": ("a.pdf", b"A")}, headers={"Authorization": "Bearer x"})

    assert (response.status_code, response.json()["code"]) == (502, "submission_unconfirmed")
