"""API tests. Need a Postgres: set TEST_DATABASE_URL, otherwise they are skipped."""

import os
from datetime import datetime, timedelta, timezone
from dataclasses import replace

import psycopg
import pytest
import requests
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api import deps
from app.api.tokens import decode_access
from app.config import Settings
from app.db import UserStore
from app.main import app
from app.photos import MAX_PHOTO_BYTES
from app.scraping import attendance as attendance_scraping, courses, grades, materials
from app.scraping.client import BadCredentials, LoginError, SiteScraper
from app.scraping.materials import MaterialNotFound
from app.scraping.notices import FileNotFound

DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL not set")

SETTINGS = Settings("k", "db", "example.com", "https://l.example.com/", "https://d.example.com/", 5.0)


@pytest.fixture
def store():
    store = UserStore(DATABASE_URL, Fernet.generate_key().decode())
    with store._connect() as db:
        db.execute("TRUNCATE users CASCADE")
    yield store
    store.close()


@pytest.fixture
def client(store, monkeypatch):
    app.dependency_overrides[deps.get_settings] = lambda: SETTINGS
    app.dependency_overrides[deps.get_store] = lambda: store
    app.dependency_overrides[deps.get_timetable_source] = lambda: None

    def fake_login(self, password):
        if password != "good":
            raise LoginError("bad password")

    monkeypatch.setattr(SiteScraper, "login", fake_login)
    monkeypatch.setattr(SiteScraper, "log_out", lambda self: None)
    monkeypatch.setattr(
        SiteScraper,
        "scrape",
        lambda self, target: {"name": target.name, "url": "u", "tables": {}, "pairs": {}, "totals": {}, "sections": {}, "fields": {}},
    )
    monkeypatch.setattr(courses, "list_courses", lambda scraper: [{"lec_open_idx": "7", "sem_code": None, "name": "Math", "path": "/p"}])
    monkeypatch.setattr(
        courses,
        "lecture_plan",
        lambda scraper, idx: {"params": {"lec_open_idx": idx}, "course": "Math", "semester": None, "info": None, "blocks": [{"title": "T", "text": "x"}]},
    )
    base = {"params": {"lec_open_idx": "7"}, "course": "Math ( M1 )"}
    monkeypatch.setattr(courses, "course_items", lambda scraper, idx, name, listing=None: {**base, "items": [{"subject": name}]})
    monkeypatch.setattr(courses, "task_scores", lambda scraper, idx, ids: {})
    monkeypatch.setattr(
        courses, "course_scores", lambda scraper, idx, listing=None: {**base, "table": [{"Quiz(10)": "0"}], "components": [{"name": "Quiz", "max": "10", "score": "0"}], "total": "0", "notes": []}
    )
    monkeypatch.setattr(
        courses,
        "course_attendance",
        lambda scraper, idx: {
            **base,
            "info": {},
            "legend": {},
            "header": {"score": "0", "percent": "100%"},
            "sessions": [{"number": "1", "date": None, "journal_date": None}],
            "students": [
                {"number": "1", "student_id": "u1", "name": "N", "marks": [{"session": "1", "status": "i", "mark": "present"}], "score": "0", "percent": "100"}
            ],
        },
    )
    # HTTPS, so the Secure refresh token cookie is kept and sent back like a browser does.
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.clear()


def login(client) -> dict:
    token = client.post("/api/v1/auth/login", json={"username": "u1", "password": "good"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_login_rejects_bad_password(client):
    assert client.post("/api/v1/auth/login", json={"username": "u1", "password": "bad"}).status_code == 401


@pytest.mark.parametrize(
    ("path", "name"),
    [("profile", "student"), ("scores", "scores"), ("notices", "notices")],
)
def test_me_pages_scrape_on_request(client, path, name):
    response = client.get(f"/api/v1/me/{path}", headers=login(client))
    assert response.status_code == 200
    assert response.json()["name"] == name


def test_each_request_scrapes_again(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        SiteScraper,
        "scrape",
        lambda self, target: calls.append(target.name) or {"name": target.name, "url": "u", "tables": {}, "pairs": {}, "totals": {}, "sections": {}, "fields": {}},
    )
    headers = login(client)
    client.get("/api/v1/me/notices", headers=headers)
    client.get("/api/v1/me/notices", headers=headers)
    assert calls == ["notices", "notices"]


def test_courses(client):
    headers = login(client)
    assert client.get("/api/v1/courses", headers=headers).json()[0]["lec_open_idx"] == "7"
    assert client.get("/api/v1/courses/7/plan", headers=headers).json()["blocks"] == [{"title": "T", "text": "x"}]


@pytest.mark.parametrize("name", ["notices", "board", "materials", "tasks"])
def test_course_list_tabs(client, name):
    response = client.get(f"/api/v1/courses/7/{name}", headers=login(client))
    assert response.status_code == 200
    # The tasks tab adds each row's score, empty until graded.
    assert response.json()["items"] == [{"subject": name, **({"score": ""} if name == "tasks" else {})}]


def test_course_scores_and_attendance(client):
    headers = login(client)
    scores = client.get("/api/v1/courses/7/scores", headers=headers).json()
    assert scores["table"] == [{"Quiz(10)": "0"}] and scores["components"][0]["score"] == "0"
    attendance = client.get("/api/v1/courses/7/attendance", headers=headers).json()
    assert attendance["students"][0]["marks"][0]["mark"] == "present" and attendance["header"]["percent"] == "100%"


class UpstreamFile:
    headers = {"Content-Type": "application/pdf", "Content-Length": "5"}

    def iter_content(self, chunk_size):
        yield b"%PDF-"

    def close(self):
        self.closed = True


def test_course_material_and_its_file(client, monkeypatch):
    seen = []

    def material_detail(scraper, material_id):
        seen.append(material_id)
        return {
            "id": material_id,
            "subject": "Week 5",
            "author": "",
            "date": "2026-10-13 00:36:40",
            "views": "4",
            "attachments": [
                {"name": "Slides.pdf", "url": "https://d.example.com/s", "file_no": "1"},
                {"name": "Link", "url": "https://d.example.com/l", "file_no": ""},
            ],
            "body": "Read it.",
        }

    monkeypatch.setattr(materials, "material_detail", material_detail)
    monkeypatch.setattr(materials, "open_material_file", lambda scraper, material_id, file_no: (UpstreamFile(), "Slides.pdf"))
    headers = login(client)

    material = client.get("/api/v1/courses/materials/99287", headers=headers)
    assert material.status_code == 200 and seen == ["99287"]
    first, link = material.json()["attachments"]
    assert first["download"] == "/api/v1/courses/materials/99287/files/1"
    assert link["download"] == ""

    file = client.get(first["download"], headers=headers)
    assert file.status_code == 200 and file.content == b"%PDF-"
    assert file.headers["content-type"] == "application/pdf" and 'filename="Slides.pdf"' in file.headers["content-disposition"]


def test_course_materials_archive(client, monkeypatch):
    rows = [{"id": "1", "subject": "Week 1"}, {"id": "2", "subject": "Week 2"}]
    monkeypatch.setattr(courses, "course_items", lambda scraper, lec_open_idx, name, listing=None: {"course": "Şəbəkə", "items": rows})
    seen = []

    def material_detail(scraper, material_id):
        seen.append(material_id)
        return {"subject": f"Week {material_id}", "attachments": [{"name": "Slides.pdf", "file_no": "1"}]}

    monkeypatch.setattr(materials, "material_detail", material_detail)
    monkeypatch.setattr(materials, "open_material_file", lambda scraper, material_id, file_no: (UpstreamFile(), "Slides.pdf"))
    headers = login(client)

    everything = client.get("/api/v1/courses/7/materials/archive", headers=headers)
    assert everything.status_code == 200 and everything.headers["content-type"] == "application/zip"
    assert "filename*=UTF-8''%C5%9E" in everything.headers["content-disposition"] and seen == ["1", "2"]

    seen.clear()
    assert client.get("/api/v1/courses/7/materials/archive?id=2&id=99", headers=headers).status_code == 200 and seen == ["2"]
    assert client.get("/api/v1/courses/7/materials/archive?id=99", headers=headers).status_code == 404
    assert client.get("/api/v1/courses/7/materials/archive").status_code == 401


def test_course_material_errors(client, monkeypatch):
    def missing(scraper, material_id):
        raise MaterialNotFound(f"No material with id {material_id}")

    def no_file(scraper, material_id, file_no):
        raise FileNotFound(f"No file {file_no} for {material_id}")

    headers = login(client)
    monkeypatch.setattr(materials, "material_detail", missing)
    monkeypatch.setattr(materials, "open_material_file", no_file)
    assert client.get("/api/v1/courses/materials/99287", headers=headers).status_code == 404
    assert client.get("/api/v1/courses/materials/99287/files/9", headers=headers).status_code == 404
    assert client.get("/api/v1/courses/materials/abc", headers=headers).status_code == 422


def test_expired_site_session_is_401(client, monkeypatch):
    headers = login(client)
    monkeypatch.setattr(SiteScraper, "scrape", lambda self, target: (_ for _ in ()).throw(LoginError("Site session expired")))
    assert client.get("/api/v1/me/scores", headers=headers).status_code == 401


def test_logout_invalidates_token(client):
    headers = login(client)
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/v1/me/scores", headers=headers).status_code == 401


def test_logout_also_logs_out_of_the_university_site(client, monkeypatch):
    headers = login(client)
    logged_out = []
    monkeypatch.setattr(SiteScraper, "log_out", lambda self: logged_out.append(self.username))

    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert logged_out == ["u1"]


def test_logout_ends_the_session_when_the_university_site_is_down(client, monkeypatch):
    headers = login(client)

    def site_down(self):
        raise requests.ConnectionError("site down")

    monkeypatch.setattr(SiteScraper, "log_out", site_down)

    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/v1/me/scores", headers=headers).status_code == 401


@pytest.mark.parametrize("path", ["/api/v1/me/scores", "/api/v1/courses", "/api/v1/courses/1/plan", "/api/v1/courses/materials/1"])
def test_protected_routes_require_token(client, path):
    assert client.get(path).status_code == 401


def test_docs_expose_only_new_names(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    assert {"/health", "/api/v1/auth/login", "/api/v1/me/scores", "/api/v1/courses"} <= paths
    assert not any(not p.startswith("/api/v1/") and p != "/health" for p in paths)
    assert not any("sync" in p for p in paths)



NOTIFICATIONS = {"email": "student@example.com", "grades": True}


def password_changed_on_the_site(store, user_id, password="bad"):
    """Only the saved copy differs from the site's password, as when a student changes it on the portal itself."""
    with store._connect() as db:
        db.execute("UPDATE users SET password_enc = %s WHERE id = %s", (store.fernet.encrypt(password.encode()), user_id))


def user_of(store, headers):
    return store.get_by_session(*decode_access(SETTINGS, headers["Authorization"].removeprefix("Bearer ")))


def test_notifications_are_off_until_turned_on(client):
    assert client.get("/api/v1/me/notifications", headers=login(client)).status_code == 404


def test_turning_notifications_on_never_returns_the_password(client):
    headers = login(client)

    response = client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["email"] == "student@example.com" and body["grades"] is True and body["absent"] is False and body["present"] is False
    assert body["status"] == "ok" and body["last_checked_at"] is None and body["telegram_linked"] is False
    assert "password" not in body and "good" not in response.text
    assert client.get("/api/v1/me/notifications", headers=headers).json() == body


def test_the_time_of_the_last_check_is_read_back_and_cleared_by_saving_again(client, store):
    headers = login(client)
    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    store.record_check(user_of(store, headers).id, "ok")
    body = client.get("/api/v1/me/notifications", headers=headers).json()
    assert body["status"] == "ok" and body["last_checked_at"] is not None

    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)  # new settings, so a new first check
    assert client.get("/api/v1/me/notifications", headers=headers).json()["last_checked_at"] is None


def test_a_saved_password_the_site_rejects_blocks_notifications(client, store):
    headers = login(client)
    password_changed_on_the_site(store, user_of(store, headers).id)

    assert client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers).status_code == 401
    assert client.get("/api/v1/me/notifications", headers=headers).status_code == 404


def test_an_email_or_a_connected_telegram_is_required(client, store):
    headers = login(client)
    without_email = {**NOTIFICATIONS, "email": None}

    assert client.put("/api/v1/me/notifications", json=without_email, headers=headers).status_code == 422

    store.set_telegram_chat(user_of(store, headers).id, "42")
    response = client.put("/api/v1/me/notifications", json=without_email, headers=headers)
    assert response.status_code == 200 and response.json()["telegram_linked"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"grades": False},
        {"email": "not-an-address"},
    ],
)
def test_invalid_notification_settings_are_rejected(client, change):
    response = client.put("/api/v1/me/notifications", json={**NOTIFICATIONS, **change}, headers=login(client))

    assert response.status_code == 422


def test_attendance_can_be_watched_without_grades(client):
    headers = login(client)

    response = client.put("/api/v1/me/notifications", json={**NOTIFICATIONS, "grades": False, "absent": True}, headers=headers)

    assert response.status_code == 200
    assert response.json()["absent"] is True and response.json()["present"] is False and response.json()["grades"] is False
    assert client.get("/api/v1/me/notifications", headers=headers).json()["absent"] is True


def test_the_old_attendance_setting_turns_on_both_marks(client):
    headers = login(client)

    response = client.put("/api/v1/me/notifications", json={**NOTIFICATIONS, "grades": False, "attendance": True}, headers=headers)

    assert response.json()["absent"] is True and response.json()["present"] is True


def test_grades_turn_on_the_result_and_both_course_watches(client, store):
    headers = login(client)

    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    saved = store.get_notifications(user_of(store, headers).id)
    assert saved.fields == ["final_score", "grade"] and saved.assessments and saved.course_scores and not saved.attendance and not saved.absent and not saved.present


def test_turning_notifications_off(client):
    headers = login(client)
    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    assert client.delete("/api/v1/me/notifications", headers=headers).json() == {"ok": True}
    assert client.get("/api/v1/me/notifications", headers=headers).status_code == 404


def test_link_gives_a_one_time_telegram_url(client):
    app.dependency_overrides[deps.get_settings] = lambda: replace(SETTINGS, telegram_bot_username="AztuGradeBot")

    response = client.post("/api/v1/me/telegram/link", headers=login(client))

    assert response.status_code == 200
    assert response.json()["url"].startswith("https://t.me/AztuGradeBot?start=")


def test_link_needs_the_bot_username_on_the_server(client):
    assert client.post("/api/v1/me/telegram/link", headers=login(client)).status_code == 503


def test_telegram_status_and_disconnect(client, store):
    headers = login(client)
    assert client.get("/api/v1/me/telegram", headers=headers).json() == {"linked": False}

    store.set_telegram_chat(user_of(store, headers).id, "42")
    assert client.get("/api/v1/me/telegram", headers=headers).json() == {"linked": True}

    assert client.delete("/api/v1/me/telegram", headers=headers).json() == {"ok": True}
    assert client.get("/api/v1/me/telegram", headers=headers).json() == {"linked": False}


def test_disconnecting_telegram_needs_an_email_when_notifications_are_on(client, store):
    headers = login(client)
    store.set_telegram_chat(user_of(store, headers).id, "42")
    client.put("/api/v1/me/notifications", json={**NOTIFICATIONS, "email": None}, headers=headers)

    assert client.delete("/api/v1/me/telegram", headers=headers).status_code == 409


def test_notification_routes_require_a_token(client):
    assert client.put("/api/v1/me/notifications", json=NOTIFICATIONS).status_code == 401
    assert client.get("/api/v1/me/notifications").status_code == 401
    assert client.get("/api/v1/me/telegram").status_code == 401
    assert client.post("/api/v1/me/telegram/link").status_code == 401


def test_logout_keeps_change_notifications_running(client, store):
    headers = login(client)
    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    client.post("/api/v1/auth/logout", headers=headers)

    assert [subscription.password for subscription in store.subscribers()] == ["good"]
    new_headers = login(client)
    assert client.get("/api/v1/me/notifications", headers=new_headers).json()["email"] == "student@example.com"


def test_logout_drops_the_site_session_cookies(client, store):
    headers = login(client)

    client.post("/api/v1/auth/logout", headers=headers)

    with store._connect() as db:
        (cookies,) = db.execute("SELECT cookies_enc FROM users").fetchone()
    assert cookies is None


def test_login_saves_the_password_encrypted(client, store):
    headers = login(client)

    assert store.saved_password(user_of(store, headers).id) == "good"
    with store._connect() as db:
        stored = db.execute("SELECT password_enc FROM users").fetchone()[0]
    assert b"good" not in stored


def test_notifications_use_the_saved_password(client, store):
    headers = login(client)

    response = client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    assert response.status_code == 200
    assert [subscription.password for subscription in store.subscribers()] == ["good"]


def test_logging_in_again_saves_the_password_the_site_now_accepts(client, store):
    headers = login(client)
    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)
    user_id = user_of(store, headers).id
    password_changed_on_the_site(store, user_id)
    assert client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers).status_code == 401

    new_headers = login(client)

    assert store.saved_password(user_id) == "good"
    assert client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=new_headers).status_code == 200


def test_notifications_need_a_saved_password(client, store):
    headers = login(client)
    with store._connect() as db:
        db.execute("UPDATE users SET password_enc = NULL")

    assert client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers).status_code == 422


def test_turning_notifications_off_keeps_the_saved_password(client, store):
    headers = login(client)
    client.put("/api/v1/me/notifications", json=NOTIFICATIONS, headers=headers)

    client.delete("/api/v1/me/notifications", headers=headers)

    assert store.saved_password(user_of(store, headers).id) == "good"


def test_a_device_stays_signed_in_thirty_days(client, store):
    login(client)

    with store._connect() as db:
        (days_left,) = db.execute("SELECT EXTRACT(EPOCH FROM (expires_at - now())) / 86400 FROM sessions").fetchone()
    assert 29.99 < float(days_left) <= 30


def test_an_access_token_stops_working_when_its_session_expires(client, store):
    headers = login(client)
    assert client.get("/api/v1/me/notifications", headers=headers).status_code == 404  # signed in; notifications are just off

    with store._connect() as db:
        db.execute("UPDATE sessions SET expires_at = now() - interval '1 minute'")

    assert client.get("/api/v1/me/notifications", headers=headers).status_code == 401


PHOTO = b"\xff\xd8\xff\xe0" + b"photo-bytes"
PNG_PHOTO = b"\x89PNG\r\n\x1a\n" + b"other-bytes"


def upload(client, headers, data: bytes, content_type: str = "image/jpeg"):
    return client.put("/api/v1/me/photo", content=data, headers={**headers, "Content-Type": content_type})


def test_no_photo_until_one_is_uploaded(client):
    assert client.get("/api/v1/me/photo", headers=login(client)).status_code == 404


def test_uploaded_photo_comes_back_as_an_image(client):
    headers = login(client)

    assert upload(client, headers, PHOTO).json() == {"ok": True}

    response = client.get("/api/v1/me/photo", headers=headers)
    assert response.status_code == 200
    assert response.content == PHOTO
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_format_comes_from_the_file_not_the_header(client):
    headers = login(client)

    upload(client, headers, PNG_PHOTO, content_type="image/jpeg")

    assert client.get("/api/v1/me/photo", headers=headers).headers["content-type"] == "image/png"


def test_a_new_upload_replaces_the_photo(client):
    headers = login(client)
    upload(client, headers, PHOTO)

    upload(client, headers, PNG_PHOTO, content_type="image/png")

    assert client.get("/api/v1/me/photo", headers=headers).content == PNG_PHOTO


def test_deleting_the_photo(client):
    headers = login(client)
    upload(client, headers, PHOTO)

    assert client.delete("/api/v1/me/photo", headers=headers).json() == {"ok": True}
    assert client.get("/api/v1/me/photo", headers=headers).status_code == 404
    assert client.delete("/api/v1/me/photo", headers=headers).status_code == 200  # nothing left, still fine


def test_a_file_that_is_not_an_image_is_refused_and_the_old_photo_stays(client):
    headers = login(client)
    upload(client, headers, PHOTO)

    response = upload(client, headers, b"<html>not a photo</html>", content_type="image/png")

    assert response.status_code == 415
    assert client.get("/api/v1/me/photo", headers=headers).content == PHOTO


def test_a_photo_over_the_limit_is_refused(client):
    headers = login(client)
    too_big = b"\xff\xd8\xff" + b"0" * (MAX_PHOTO_BYTES - 2)

    assert upload(client, headers, too_big).status_code == 413
    assert client.get("/api/v1/me/photo", headers=headers).status_code == 404


def test_a_photo_at_the_limit_is_kept(client):
    headers = login(client)
    at_limit = b"\xff\xd8\xff" + b"0" * (MAX_PHOTO_BYTES - 3)

    assert upload(client, headers, at_limit).status_code == 200
    assert len(client.get("/api/v1/me/photo", headers=headers).content) == MAX_PHOTO_BYTES


def test_logout_keeps_the_photo(client):
    headers = login(client)
    upload(client, headers, PHOTO)

    client.post("/api/v1/auth/logout", headers=headers)

    assert client.get("/api/v1/me/photo", headers=login(client)).content == PHOTO


def test_photo_routes_require_a_token(client):
    assert client.put("/api/v1/me/photo", content=PHOTO).status_code == 401
    assert client.get("/api/v1/me/photo").status_code == 401
    assert client.delete("/api/v1/me/photo").status_code == 401


def test_photo_upload_documents_the_image_body(client):
    operation = client.get("/openapi.json").json()["paths"]["/api/v1/me/photo"]["put"]

    assert set(operation["requestBody"]["content"]) == {"image/jpeg", "image/png", "image/webp"}


def test_preferences_default_to_home_and_not_staying_signed_in(client):
    headers = login(client)
    body = client.get("/api/v1/me/preferences", headers=headers).json()
    assert body == {"start_page": "home", "stay_signed_in": False}


def test_preferences_are_saved_and_read_back(client):
    headers = login(client)
    put = client.put("/api/v1/me/preferences", json={"start_page": "grades", "stay_signed_in": True}, headers=headers)
    assert put.status_code == 200
    assert client.get("/api/v1/me/preferences", headers=headers).json() == {"start_page": "grades", "stay_signed_in": True}


def test_an_unknown_start_page_is_refused(client):
    headers = login(client)
    assert client.put("/api/v1/me/preferences", json={"start_page": "nope", "stay_signed_in": False}, headers=headers).status_code == 422


def test_preferences_need_a_token(client):
    assert client.get("/api/v1/me/preferences").status_code == 401


def test_the_stay_signed_in_switch_does_not_change_how_long_devices_stay_signed_in(client, store):
    headers = login(client)
    days = "SELECT EXTRACT(EPOCH FROM (expires_at - now())) / 86400 FROM sessions"

    client.put("/api/v1/me/preferences", json={"start_page": "home", "stay_signed_in": True}, headers=headers)
    with store._connect() as db:
        assert 29.9 < float(db.execute(days).fetchone()[0]) <= 30

    client.put("/api/v1/me/preferences", json={"start_page": "home", "stay_signed_in": False}, headers=headers)
    with store._connect() as db:
        assert 29.9 < float(db.execute(days).fetchone()[0]) <= 30


def test_logging_in_on_another_device_keeps_the_first_one_signed_in(client):
    desktop = login(client)
    web = login(client)
    assert desktop != web
    assert client.get("/api/v1/me/preferences", headers=desktop).status_code == 200
    assert client.get("/api/v1/me/preferences", headers=web).status_code == 200


def test_logging_out_ends_only_that_device(client, monkeypatch):
    desktop = login(client)
    web = login(client)
    logged_out = []
    monkeypatch.setattr(SiteScraper, "log_out", lambda self: logged_out.append(1))

    assert client.post("/api/v1/auth/logout", headers=desktop).status_code == 200

    assert client.get("/api/v1/me/preferences", headers=desktop).status_code == 401
    assert client.get("/api/v1/me/preferences", headers=web).status_code == 200
    assert logged_out == []  # the other device still uses the site session


def test_the_last_device_to_log_out_also_logs_out_of_the_site_and_drops_the_cookies(client, store, monkeypatch):
    desktop = login(client)
    web = login(client)
    logged_out = []
    monkeypatch.setattr(SiteScraper, "log_out", lambda self: logged_out.append(1))

    client.post("/api/v1/auth/logout", headers=desktop)
    client.post("/api/v1/auth/logout", headers=web)

    assert logged_out == [1]
    with store._connect() as db:
        assert db.execute("SELECT cookies_enc FROM users").fetchone()[0] is None


def test_the_oldest_devices_beyond_the_limit_are_signed_out(client):
    from app.db import MAX_SESSIONS

    tokens = [login(client) for _ in range(MAX_SESSIONS + 1)]
    assert client.get("/api/v1/me/preferences", headers=tokens[0]).status_code == 401
    assert client.get("/api/v1/me/preferences", headers=tokens[-1]).status_code == 200


# Access tokens (JWT) and the rotating refresh token cookie.

REFRESH = {"X-Requested-With": "aztusp"}


def refresh_cookie_of(response) -> str:
    return response.cookies.get("aztusp_refresh")


def test_login_returns_a_short_access_token_and_sets_an_httponly_refresh_cookie(client):
    response = client.post("/api/v1/auth/login", json={"username": "u1", "password": "good"})
    body = response.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 15 * 60
    assert "refresh" not in str(body).lower()  # the refresh token is never readable by page scripts
    cookie = response.headers["set-cookie"].lower()
    assert "aztusp_refresh=" in cookie
    for part in ("httponly", "secure", "samesite=strict", "path=/api/v1/auth", f"max-age={30 * 24 * 3600}"):
        assert part in cookie
    assert response.headers["cache-control"] == "no-store"


def test_refresh_swaps_the_cookie_and_returns_a_working_access_token(client):
    first = client.post("/api/v1/auth/login", json={"username": "u1", "password": "good"})
    response = client.post("/api/v1/auth/refresh", headers=REFRESH)
    assert response.status_code == 200
    assert refresh_cookie_of(response) not in (None, refresh_cookie_of(first))
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    assert client.get("/api/v1/me/preferences", headers=headers).status_code == 200


def test_refresh_restarts_the_thirty_days(client, store):
    login(client)
    with store._connect() as db:
        db.execute("UPDATE sessions SET expires_at = now() + interval '2 days'")
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 200
    with store._connect() as db:
        (days_left,) = db.execute("SELECT EXTRACT(EPOCH FROM (expires_at - now())) / 86400 FROM sessions").fetchone()
    assert float(days_left) > 29.9


def test_refresh_needs_the_header_and_the_cookie(client):
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 401
    login(client)
    assert client.post("/api/v1/auth/refresh").status_code == 403


def test_an_expired_refresh_token_is_refused_and_the_cookie_cleared(client, store):
    login(client)
    with store._connect() as db:
        db.execute("UPDATE sessions SET expires_at = now() - interval '1 minute'")
    response = client.post("/api/v1/auth/refresh", headers=REFRESH)
    assert response.status_code == 401
    assert 'aztusp_refresh=""' in response.headers["set-cookie"] or "max-age=0" in response.headers["set-cookie"].lower()


def post_refresh_with(client, token):
    client.cookies.clear()
    return client.post("/api/v1/auth/refresh", headers={**REFRESH, "Cookie": f"aztusp_refresh={token}"})


def test_a_replaced_refresh_token_still_works_right_after_for_a_second_tab(client):
    old = refresh_cookie_of(client.post("/api/v1/auth/login", json={"username": "u1", "password": "good"}))
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 200
    assert post_refresh_with(client, old).status_code == 200


def test_a_replaced_refresh_token_used_later_ends_the_device_session(client, store):
    response = client.post("/api/v1/auth/login", json={"username": "u1", "password": "good"})
    old = refresh_cookie_of(response)
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    current = refresh_cookie_of(client.post("/api/v1/auth/refresh", headers=REFRESH))
    with store._connect() as db:
        db.execute("UPDATE sessions SET rotated_at = now() - interval '5 minutes'")

    assert post_refresh_with(client, old).status_code == 401
    # Both the thief and the student are signed out: the stolen copy cannot be told apart from the real one.
    assert post_refresh_with(client, current).status_code == 401
    assert client.get("/api/v1/me/preferences", headers=headers).status_code == 401


def forged(claims_change: dict, key: bytes | None = None, algorithm: str = "HS256", session=None) -> dict:
    import jwt

    from app.api import tokens

    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(session[0]),
        "sid": str(session[1]),
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "iss": tokens.ISSUER,
        "aud": tokens.AUDIENCE,
        "typ": "access",
        **claims_change,
    }
    token = jwt.encode(claims, key if key is not None else SETTINGS.jwt_key, algorithm=algorithm)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    ("change", "key", "algorithm"),
    [
        ({"exp": datetime.now(timezone.utc) - timedelta(minutes=5)}, None, "HS256"),
        ({}, b"another-key-another-key-another-key", "HS256"),
        ({}, "", "none"),
        ({"aud": "someone-else"}, None, "HS256"),
        ({"iss": "someone-else"}, None, "HS256"),
        ({"typ": "refresh"}, None, "HS256"),
    ],
    ids=["expired", "wrong-key", "alg-none", "wrong-audience", "wrong-issuer", "wrong-type"],
)
def test_bad_access_tokens_are_refused_with_invalid_token(client, change, key, algorithm):
    headers = login(client)
    session = decode_access(SETTINGS, headers["Authorization"].removeprefix("Bearer "))
    assert client.get("/api/v1/me/preferences", headers=forged({}, session=session)).status_code == 200

    response = client.get("/api/v1/me/preferences", headers=forged(change, key, algorithm, session=session))
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_a_tampered_access_token_is_refused(client):
    token = login(client)["Authorization"].removeprefix("Bearer ")
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{signature[:-2]}{'AA' if signature[-2:] != 'AA' else 'BB'}"
    assert client.get("/api/v1/me/preferences", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401


def test_an_expired_site_session_is_a_401_without_invalid_token(client, monkeypatch):
    headers = login(client)

    def site_session_expired(self, target):
        raise LoginError("site session expired")

    monkeypatch.setattr(SiteScraper, "scrape", site_session_expired)
    response = client.get("/api/v1/me/profile", headers=headers)
    assert response.status_code == 401
    assert "www-authenticate" not in response.headers


def test_logout_ends_the_access_token_at_once_and_clears_the_refresh_cookie(client):
    headers = login(client)
    response = client.post("/api/v1/auth/logout", headers=headers)
    assert response.status_code == 200
    assert "aztusp_refresh=" in response.headers["set-cookie"]

    assert client.get("/api/v1/me/preferences", headers=headers).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 401


def test_cors_lets_the_site_send_the_refresh_cookie(client):
    response = client.options(
        "/api/v1/auth/refresh",
        headers={
            "Origin": "https://aztu.alakbaroff.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-requested-with",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["access-control-allow-origin"] == "https://aztu.alakbaroff.com"


# Rate limits, and the longest a device session lives.


@pytest.fixture
def rejecting_site(monkeypatch):
    """The site answers a wrong password the way the real scraper reports it."""

    def fake_login(self, password):
        if password != "good":
            raise BadCredentials("bad password")

    monkeypatch.setattr(SiteScraper, "login", fake_login)


def attempt(client, username="u1", password="bad", ip="1.1.1.1"):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password}, headers={"X-Real-IP": ip})


def test_an_account_is_locked_after_five_wrong_passwords_even_for_the_right_one(client, rejecting_site):
    assert [attempt(client).status_code for _ in range(5)] == [401] * 5

    response = attempt(client, password="good")

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert attempt(client, username="u2", password="good").status_code == 200


def test_the_lock_ignores_letter_case_of_the_username(client, rejecting_site):
    for name in ("U1", "u1", "U1", "u1", " u1 "):
        attempt(client, username=name)

    assert attempt(client, username="u1", password="good").status_code == 429


def test_a_right_password_clears_the_wrong_ones(client, rejecting_site):
    for _ in range(4):
        attempt(client)
    assert attempt(client, password="good").status_code == 200

    assert [attempt(client).status_code for _ in range(4)] == [401] * 4


def test_one_address_is_stopped_after_thirty_wrong_passwords_across_accounts(client, rejecting_site):
    for number in range(30):
        attempt(client, username=f"user{number}")

    assert attempt(client, username="fresh", password="good").status_code == 429
    assert attempt(client, username="fresh", password="good", ip="2.2.2.2").status_code == 200


def test_the_endpoint_returns_the_overview_for_a_signed_in_student(client, monkeypatch):
    monkeypatch.setattr(attendance_scraping, "all_attendance", lambda scraper: {"courses": [{"course": {"lec_open_idx": "1", "sem_code": "S", "name": "Math", "path": "/a"}, "attendance": None, "error": "x"}]})
    headers = login(client)

    response = client.get("/api/v1/me/attendance", headers=headers)

    assert response.status_code == 200 and response.json()["courses"][0]["error"] == "x"
    assert client.get("/api/v1/me/attendance").status_code == 401


def test_the_slow_endpoints_are_limited_per_user(client, monkeypatch):
    monkeypatch.setattr(grades, "current_grades", lambda scraper: {"courses": [], "semester": None})
    headers = login(client)
    other = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": "u2", "password": "good"}).json()["access_token"]}

    codes = [client.get("/api/v1/me/grades", headers=headers).status_code for _ in range(13)]

    assert codes[:12] == [200] * 12 and codes[12] == 429
    assert client.get("/api/v1/me/grades", headers=other).status_code == 200


def test_a_session_older_than_ninety_days_is_over_however_it_is_used(client, store):
    headers = login(client)
    with store._connect() as db:
        db.execute("UPDATE sessions SET created_at = now() - interval '91 days'")

    assert client.get("/api/v1/me/preferences", headers=headers).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 401


def test_a_session_inside_ninety_days_keeps_working(client, store):
    headers = login(client)
    with store._connect() as db:
        db.execute("UPDATE sessions SET created_at = now() - interval '89 days'")

    assert client.get("/api/v1/me/preferences", headers=headers).status_code == 200
    assert client.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 200


def test_two_accounts_linking_the_same_telegram_chat_at_once_do_not_clash(store):
    from concurrent.futures import ThreadPoolExecutor

    first = store.upsert_login("u1", "{}", "pw").user_id
    second = store.upsert_login("u2", "{}", "pw").user_id

    for round_ in range(20):
        chat = f"chat-{round_}"
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(store.set_telegram_chat, user, chat) for user in (first, second)]
            for result in results:
                result.result()  # raises the database error if one of the two hit the unique constraint
        owners = [user for user in (first, second) if store.get_telegram_chat(user) == chat]
        assert len(owners) == 1


# The connection pool.


def test_calls_reuse_a_few_connections_instead_of_opening_one_each(store):
    pids = set()
    for _ in range(40):
        with store._connect() as db:
            pids.add(db.execute("SELECT pg_backend_pid()").fetchone()[0])

    assert len(pids) <= 2


def test_many_threads_share_a_small_pool_without_errors():
    from concurrent.futures import ThreadPoolExecutor

    small = UserStore(DATABASE_URL, Fernet.generate_key().decode(), pool_size=3)
    try:
        def work(number):
            with small._connect() as db:
                return db.execute("SELECT %s::int", (number,)).fetchone()[0]

        with ThreadPoolExecutor(20) as pool:
            assert sorted(pool.map(work, range(100))) == list(range(100))
    finally:
        small.close()


def test_a_connection_the_database_closed_is_replaced(store):
    with store._connect() as db:
        db.execute("SELECT 1")
    # As after a database restart: the server ends every pooled connection.
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND datname = current_database()")

    with store._connect() as db:
        assert db.execute("SELECT 1").fetchone() == (1,)


def test_a_failed_transaction_does_not_leak_into_the_next_call(store):
    with pytest.raises(RuntimeError):
        with store._connect() as db:
            db.execute("CREATE TEMP TABLE leak (x int)")
            raise RuntimeError("boom")

    with store._connect() as db:
        assert db.execute("SELECT to_regclass('pg_temp.leak')").fetchone()[0] is None
