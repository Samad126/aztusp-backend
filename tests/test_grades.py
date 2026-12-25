import pytest

from app.scraping import courses, grades


def _seminars(monkeypatch, tasks: list[tuple[str, str | None]]) -> dict[str, str | None]:
    """slot_scores over seminar tasks given as (subject, score)."""
    items = [{"id": str(n), "task_type": "Məşğələ", "subject": subject} for n, (subject, _) in enumerate(tasks)]
    scores = {str(n): score for n, (_, score) in enumerate(tasks)}
    monkeypatch.setattr(courses, "course_items", lambda scraper, idx, name, listing=None: {"items": items})
    monkeypatch.setattr(courses, "task_scores", lambda scraper, idx, ids: {i: scores[i] for i in ids})
    return grades.slot_scores(grades.course_assessments(None, "1", []))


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
    graded = [{"id": "1", "name": "Quiz 1", "score": "10"}, {"id": "2", "name": "Midterm", "score": "27"}, {"id": "3", "name": "Quiz 2", "score": None}]
    monkeypatch.setattr(grades, "course_assessments", lambda *a, **k: graded)
    result = grades.course_scores_from_tasks(None, "1")
    assert result["total"] == "47"
    assert result["components"][1]["score"] == "37"
    assert result["table"] == [{"sərbəst iş(10)": "10", "Məşğələ(40)": "37", "Toplam": "47"}]
    assert result["assessments"] == graded


@pytest.fixture
def four_assessments(monkeypatch):
    """A real course: four seminar tasks of 10 points (one spelled `Kollekvium`), and the individual work."""
    titles = [("Məşğələ", "Qiymətləndirmə", 9), ("Məşğələ", "Kollekvium", "7"), ("sərbəst iş", "Sərbəst İş", "10"),
              ("Məşğələ", "Qiymətləndirmə 2", "10"), ("Məşğələ", "Qiymətləndirmə 3", "10")]
    items = [{"id": str(n), "task_type": kind, "evaluation": "Bəli", "subject": title} for n, (kind, title, _) in enumerate(titles, 1)]
    items.append({"id": "6", "task_type": "Məşğələ", "evaluation": "Xeyr", "subject": "Practice"})
    points = {str(n): score for n, (_, _, score) in enumerate(titles, 1)}
    page = {
        "params": {"lecture_code": "M666aS"}, "course": "Software", "table": [], "total": "37", "notes": [],
        "components": [{"name": "sərbəst iş", "max": "10", "score": "10"}, {"name": "Məşğələ", "max": "40", "score": "27"}],
    }
    monkeypatch.setattr(courses, "list_courses", lambda scraper: [{"lec_open_idx": "1", "name": "Software [1]"}])
    monkeypatch.setattr(courses, "course_items", lambda *a, **k: {"items": items})
    monkeypatch.setattr(courses, "task_scores", lambda scraper, idx, ids: {i: points.get(i) for i in ids})
    monkeypatch.setattr(courses, "course_scores", lambda *a, **k: page)
    monkeypatch.setattr(grades, "_final_scores", lambda scraper: {"software": "40"})
    return points


def test_every_assessment_the_teacher_posted_is_listed_and_counted(four_assessments):
    [row] = grades.current_grades(None)["courses"]
    assert [(a["name"], a["score"]) for a in row["assessments"]] == [
        ("Qiymətləndirmə", "9"), ("Kollekvium", "7"), ("Qiymətləndirmə 2", "10"), ("Qiymətləndirmə 3", "10")
    ]
    assert (row["seminar"], row["individual_work"], row["final"], row["average"]) == ("36", "10", "40", "86")
    assert row["midterm"] == "7"

    scores = grades.course_scores_from_tasks(None, "1")
    assert scores["assessments"] == row["assessments"]
    assert scores["total"] == "46"


def test_the_portals_seminar_score_stands_in_until_the_tasks_have_scores(four_assessments):
    four_assessments.clear()
    [row] = grades.current_grades(None)["courses"]
    assert row["seminar"] == "27" and all(a["score"] is None for a in row["assessments"])


def test_the_assessments_give_at_most_40_points():
    assert grades.seminar_points([{"score": "20"}, {"score": "15.25"}, {"score": None}]) == 35.25
    assert grades.seminar_points([{"score": "20"}] * 3) == 40
    assert grades.seminar_points([{"score": None}]) is None


@pytest.mark.parametrize(("name", "score", "maximum"), [("Quiz 3", "9", "10"), ("Midterm", "17", "20"), ("Kollokvium", "7", None), ("Qiymətləndirmə 3", "10", None)])
def test_an_assessment_has_a_maximum_only_when_it_is_certain(name, score, maximum):
    assert grades.assessment_max(name, score) == maximum
