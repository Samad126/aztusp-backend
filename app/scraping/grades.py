"""The grades table: each course's assessments, individual work and final exam, put together from the course pages."""

import logging
import re

import requests

from . import courses
from .client import SiteScraper
from .targets import TARGETS_BY_NAME

log = logging.getLogger(__name__)

UNREADABLE = (requests.RequestException, courses.CourseNotFound)

# Points before the exam (attendance no longer gives any): 10 + 20 + 10 + 10. The final exam is another 50.
MAX_POINTS = {"quiz1": "10", "midterm": "20", "quiz2": "10", "individual_work": "10"}
SEMESTER_MAX = "50"
# The seminar tasks of the tasks tab, and the `Qiymətləndirmə` value of a task that gives no points.
SEMINAR = re.compile(r"məşğələ|seminar", re.I)
NOT_GRADED = re.compile(r"\s*xeyr", re.I)
EXAM_SLOTS = ("quiz1", "midterm", "quiz2")
INDIVIDUAL_WORK = re.compile(r"sərbəst|serbest|müstəqil", re.I)

QUIZ = re.compile(r"quiz\s*[-_#№]?\s*(\d)|kviz\s*[-_#№]?\s*(\d)", re.I)
MIDTERM = re.compile(r"midterm|mid-term|koll[oe]kvium|aralıq|araliq", re.I)


def _number(value: str | None) -> float | None:
    try:
        return float((value or "").replace(",", ".").strip())
    except ValueError:
        return None


def _fmt(value: float | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}".rstrip("0").rstrip(".")


def classify(subject: str, quizzes_seen: int) -> str | None:
    """`quiz1`, `quiz2` or `midterm` from a seminar task's topic; a quiz with no number takes the next free quiz slot."""
    if match := QUIZ.search(subject):
        number = match.group(1) or match.group(2)
        return "quiz1" if number == "1" else "quiz2" if number == "2" else None
    if MIDTERM.search(subject):
        return "midterm"
    if re.search(r"quiz|kviz", subject, re.I):
        return "quiz1" if quizzes_seen == 0 else "quiz2"
    return None


def _final_scores(scraper: SiteScraper) -> dict[str, str]:
    """Course name (lower case) -> final score, from the scores page; the later semester wins."""
    page = scraper.scrape(TARGETS_BY_NAME["scores"])
    finals: dict[str, str] = {}
    for block in page["sections"].get("semester_courses", []):
        for row in block["rows"]:
            if row.get("final_score"):
                finals[row["course"].strip().lower()] = row["final_score"]
    return finals


def course_assessments(scraper: SiteScraper, idx: str, listing: list[dict]) -> list[dict]:
    """Every graded seminar task of the tasks tab, in the portal's order: `id`, `name` (the teacher's own title) and `score`
    (`None` until graded).

    Teachers name and split the 40 seminar points as they like (`Quiz 1`, two colloquiums, `Qiymətləndirmə 3`, ...), so the list
    has as many entries as the teacher posted, and none is dropped for not fitting a fixed plan."""
    listed = [
        item
        for item in courses.course_items(scraper, idx, "tasks", listing=listing)["items"]
        if item.get("id")
        and SEMINAR.search(item.get("task_type") or "")
        and not NOT_GRADED.match(item.get("evaluation") or "")
    ]
    points = courses.task_scores(scraper, idx, [item["id"] for item in listed])
    result = []
    for item in listed:
        score = points.get(item["id"])
        result.append({"id": item["id"], "name": item.get("subject") or item["task_type"], "score": None if score in (None, "") else str(score)})
    return result


def seminar_points(assessments: list[dict]) -> float | None:
    """The points of all graded assessments, at most the 40 a course can give; `None` while nothing is graded."""
    graded = [n for n in (_number(a["score"]) for a in assessments) if n is not None]
    return min(sum(graded), float(courses.MESGELE_MAX)) if graded else None


def assessment_max(name: str, score: str) -> str | None:
    """The maximum of one assessment, only where it is certain: the portal gives no per-task maximum (its detail page prints
    the whole seminar's, `0/30`), and a midterm of 10 or less may be one of two halves."""
    points = _number(score)
    if points is None:
        return None
    if re.search(r"quiz|kviz", name, re.I) and points <= 10:
        return MAX_POINTS["quiz1"]
    if MIDTERM.search(name) and 10 < points <= 20:
        return MAX_POINTS["midterm"]
    return None


def slot_scores(assessments: list[dict]) -> dict[str, str | None]:
    """The assessments fitted into quiz 1, midterm and quiz 2, for API clients older than `assessments`. Ones beyond that are left out."""
    slots: dict[str, str | None] = {slot: None for slot in EXAM_SLOTS}
    quizzes_seen = 0
    unnamed = []
    midterm_parts: list[str | None] = []
    for item in assessments:
        slot = classify(item["name"], quizzes_seen)
        # Some teachers split the 20-point midterm into two 10-point colloquiums (`Kollokvium`, `Kollokvium1`):
        # both are the midterm, so they add up instead of the second one taking a quiz slot.
        if slot == "midterm":
            midterm_parts.append(item["score"])
            graded = [n for n in map(_number, midterm_parts) if n is not None]
            slots["midterm"] = _fmt(sum(graded)) if graded else None
            continue
        if slot is None or slots[slot] is not None:
            unnamed.append(item)
            continue
        quizzes_seen += slot.startswith("quiz")
        slots[slot] = item["score"]
    # Titles like `Məşğələ 1` or `Qiymətləndirmə 2` don't say which part they are: they take the free slots in the
    # order the university grades them.
    free = (slot for slot in EXAM_SLOTS if slots[slot] is None)
    for item, slot in zip(unnamed, free):
        slots[slot] = item["score"]
    return slots


def course_scores_from_tasks(scraper: SiteScraper, idx: str) -> dict:
    """`courses.course_scores` plus the `assessments`, with the `Məşğələ` component (and the total) rebuilt from them.

    The portal's own `Məşğələ` figure misses a midterm split into two colloquiums, so the seminar tasks (the source the
    grades page uses) win whenever they have a score."""
    listing = courses.list_courses(scraper)
    result = {**courses.course_scores(scraper, idx, listing=listing), "assessments": []}
    try:
        result["assessments"] = course_assessments(scraper, idx, listing)
    except UNREADABLE as exc:
        log.warning("Course %s: tasks not read for scores (%s)", idx, type(exc).__name__)
        return result
    mesgele = next((c for c in result["components"] if courses.MESGELE.search(c["name"])), None)
    fixed = seminar_points(result["assessments"])
    if mesgele is None or fixed is None:
        return result
    mesgele["score"] = _fmt(fixed)
    # The portal scales `Məşğələ` to its own maximum (37 of 40 shows as 27.75 of 30) and rounds its total, so neither is the
    # points the grades page adds up: the total is every component's score, with the seminars as the tasks give them.
    others = [_number(c["score"]) for c in result["components"] if c is not mesgele]
    if result["total"] is not None:
        result["total"] = _fmt(fixed + sum(o for o in others if o is not None))
    seminars = f"{mesgele['name']}({mesgele['max']})"
    for row in result["table"]:
        # Rebuilt in place of the old keys so the columns keep the portal's order.
        rebuilt = {}
        for label, value in row.items():
            if courses.MESGELE.search(label):
                rebuilt[seminars] = _fmt(fixed)
            elif label.lower().startswith("toplam") and result["total"] is not None:
                rebuilt[label] = result["total"]
            else:
                rebuilt[label] = value
        row.clear()
        row.update(rebuilt)
    return result


def _course_row(scraper: SiteScraper, course: dict, listing: list[dict], finals: dict[str, str]) -> dict:
    idx = course["lec_open_idx"]
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", course["name"]).strip()
    row: dict = {"lec_open_idx": idx, "code": "", "course": name, "assessments": [], "seminar": None, "individual_work": None}
    row.update({**{slot: None for slot in EXAM_SLOTS}, "max": {**MAX_POINTS, "seminar": courses.MESGELE_MAX}})

    try:
        scores = courses.course_scores(scraper, idx, listing=listing)
        row["code"] = scores["params"].get("lecture_code", "")
        row["course"] = scores["course"] or name
        for component in scores["components"]:
            if INDIVIDUAL_WORK.search(component["name"]):
                row["individual_work"] = component["score"]
                row["max"]["individual_work"] = component["max"] or MAX_POINTS["individual_work"]
            elif courses.MESGELE.search(component["name"]):
                row["seminar"] = component["score"]  # stands in when the tasks tab has no scores
    except UNREADABLE as exc:
        log.warning("Course %s: scores not read for grades (%s)", idx, type(exc).__name__)

    try:
        row["assessments"] = course_assessments(scraper, idx, listing)
        row.update(slot_scores(row["assessments"]))
        row["seminar"] = _fmt(seminar_points(row["assessments"])) or row["seminar"]
    except UNREADABLE as exc:
        log.warning("Course %s: tasks not read for grades (%s)", idx, type(exc).__name__)

    row["final"] = finals.get(row["course"].strip().lower()) or finals.get(name.lower())
    parts = [_number(row[key]) for key in ("seminar", "individual_work", "final")]
    row["average"] = _fmt(sum(p for p in parts if p is not None)) if any(p is not None for p in parts) else None
    return row


def current_grades(scraper: SiteScraper) -> dict:
    listing = courses.list_courses(scraper)
    try:
        finals = _final_scores(scraper)
    except UNREADABLE:
        finals = {}
    rows = [_course_row(scraper, course, listing, finals) for course in listing]
    return {"courses": rows}
