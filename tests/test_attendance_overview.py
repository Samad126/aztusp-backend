import requests

from app.scraping import attendance, courses

LISTING = [
    {"lec_open_idx": "1", "sem_code": "S", "name": "Math", "path": "/a"},
    {"lec_open_idx": "2", "sem_code": "S", "name": "Physics", "path": "/b"},
    {"lec_open_idx": "1", "sem_code": "S", "name": "Math", "path": "/a"},  # the dashboard can list a course twice
]


def test_the_dashboard_is_read_once_and_shared_by_every_course(monkeypatch):
    listed, seen = [], []
    monkeypatch.setattr(courses, "list_courses", lambda scraper: listed.append(1) or LISTING)

    def journal(scraper, idx, listing=None):
        seen.append((idx, listing))
        return {"course": f"Course {idx}"}

    monkeypatch.setattr(courses, "course_attendance", journal)

    result = attendance.all_attendance(None)

    assert len(listed) == 1
    assert [entry["course"]["lec_open_idx"] for entry in result["courses"]] == ["1", "2"]
    assert all(listing is seen[0][1] and len(listing) == 2 for _, listing in seen)
    assert result["courses"][0]["attendance"] == {"course": "Course 1"} and result["courses"][0]["error"] is None


def test_a_course_that_cannot_be_read_does_not_hide_the_others(monkeypatch):
    monkeypatch.setattr(courses, "list_courses", lambda scraper: LISTING[:2])

    def journal(scraper, idx, listing=None):
        if idx == "1":
            raise requests.ConnectionError("down")
        if idx == "2":
            return {"course": "Physics"}

    monkeypatch.setattr(courses, "course_attendance", journal)

    first, second = attendance.all_attendance(None)["courses"]

    assert first["attendance"] is None and first["error"]
    assert second["attendance"] == {"course": "Physics"} and second["error"] is None
