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
