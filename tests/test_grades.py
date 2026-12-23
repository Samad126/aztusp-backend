import pytest

from app.scraping import courses, grades


def _seminars(monkeypatch, tasks: list[tuple[str, str | None]]) -> dict[str, str | None]:
    """task_slot_scores over seminar tasks given as (subject, score)."""
    items = [{"id": str(n), "task_type": "Məşğələ", "subject": subject} for n, (subject, _) in enumerate(tasks)]
    scores = {str(n): score for n, (_, score) in enumerate(tasks)}
    monkeypatch.setattr(courses, "course_items", lambda scraper, idx, name, listing=None: {"items": items})
    monkeypatch.setattr(courses, "task_scores", lambda scraper, idx, ids: {i: scores[i] for i in ids})
    return grades.task_slot_scores(None, "1", [])


def test_a_midterm_split_into_two_colloquiums_adds_up_and_leaves_quiz_2_free(monkeypatch):
    slots = _seminars(monkeypatch, [("Qiymətləndirmə 1", "9"), ("Kollokvium", "9"), ("Kollokvium1", "10"), ("Qiymətləndirmə 2", None)])
    assert slots == {"quiz1": "9", "midterm": "19", "quiz2": None}


@pytest.mark.parametrize(("second", "midterm"), [(None, "9"), ("8.5", "17.5")])
def test_the_split_midterm_counts_the_parts_graded_so_far(monkeypatch, second, midterm):
    slots = _seminars(monkeypatch, [("Kollokvium 1", "9"), ("Kollokvium 2", second)])
    assert slots["midterm"] == midterm and slots["quiz1"] is None and slots["quiz2"] is None


def test_a_single_midterm_is_unchanged(monkeypatch):
    slots = _seminars(monkeypatch, [("Quiz 1", "8"), ("Midterm", "18"), ("Quiz 2", "7")])
    assert slots == {"quiz1": "8", "midterm": "18", "quiz2": "7"}


def test_course_scores_use_task_points_and_exact_total(monkeypatch):
    # The portal shows 37 of 40 as 27.75 of 30 and a rounded total of 38; the tasks give 10 + 18 + 9 = 37.
    raw = {
        "table": [{"sərbəst iş(10)": "10", "Məşğələ(30)": "27.75", "Toplam": "38"}],
        "components": [{"name": "sərbəst iş", "max": "10", "score": "10"}, {"name": "Məşğələ", "max": "40", "score": "27.75"}],
        "total": "38",
    }
    monkeypatch.setattr(grades.courses, "course_scores", lambda *a, **k: raw)
    monkeypatch.setattr(grades.courses, "list_courses", lambda *a, **k: [])
    monkeypatch.setattr(grades, "task_slot_scores", lambda *a, **k: {"quiz1": "10", "midterm": "27", "quiz2": None})
    result = grades.course_scores_from_tasks(None, "1")
    assert result["total"] == "47"
    assert result["components"][1]["score"] == "37"
    assert result["table"] == [{"sərbəst iş(10)": "10", "Məşğələ(40)": "37", "Toplam": "47"}]
