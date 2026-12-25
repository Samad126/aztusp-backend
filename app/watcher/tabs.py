"""The course tab the watcher reads besides attendance: course scores (Cari müvəffəqiyyət).

Each tab is read for every course on the dashboard, the same way as the attendance marks (see attendance.py). A course seen
for the first time is recorded without announcing what it already holds, so turning a watch on starts from a baseline.
"""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

import requests

from ..scraping import courses, grades
from ..scraping.client import SiteScraper
from .links import CourseLink
from .notify import Message, esc, hl

log = logging.getLogger(__name__)

SUM_OF_ASSESSMENTS = re.compile(r"məşğələ|meshghele|mesgele", re.I)

UNREADABLE = (requests.RequestException, courses.CourseNotFound)

# Reads one course: its entry for the snapshot, or None when its page cannot be read.
ReadCourse = Callable[[SiteScraper, dict, list[dict]], dict | None]


def take_course_snapshot(scraper: SiteScraper, previous: list[dict], read: ReadCourse) -> list[dict]:
    """One entry per course on the dashboard that could be read, as `read` returns it.

    A course that cannot be read this time keeps its entry from `previous`, so a failing page is not reported as its
    contents going away, nor as all of them being new when it comes back.
    """
    listing = list({c["lec_open_idx"]: c for c in courses.list_courses(scraper)}.values())
    kept = {entry["lec_open_idx"]: entry for entry in previous}
    snapshot = []
    for course in listing:
        entry = read(scraper, course, listing)
        if entry is not None:
            snapshot.append(entry)
        elif course["lec_open_idx"] in kept:
            snapshot.append(kept[course["lec_open_idx"]])
    return snapshot


def _by_course(changes: list) -> dict[str, list]:
    by_course: dict[str, list] = {}
    for change in changes:
        by_course.setdefault(change.course, []).append(change)
    return by_course


# Course scores

def take_score_snapshot(scraper: SiteScraper, previous: list[dict]) -> list[dict]:
    """The score of each component, of each assessment the teacher posted, and the total, for each course."""
    before = {entry["lec_open_idx"]: entry for entry in previous}

    def read(scraper: SiteScraper, course: dict, listing: list[dict]) -> dict | None:
        return _read_scores(scraper, course, listing, before.get(course["lec_open_idx"]))

    return take_course_snapshot(scraper, previous, read)


def _read_scores(scraper: SiteScraper, course: dict, listing: list[dict], before: dict | None) -> dict | None:
    idx = course["lec_open_idx"]
    try:
        page = courses.course_scores(scraper, idx, listing=listing)
    except UNREADABLE as exc:
        log.warning("Course %s: course scores not read (%s)", idx, type(exc).__name__)
        return None
    entry = {
        "lec_open_idx": idx,
        "course": page["course"] or course["name"],
        "components": page["components"],
        "total": page["total"],
        "site_url": page["url"],
    }
    # The score table only adds the assessments into one `Məşğələ` column; the tasks tab says which was graded.
    try:
        entry["assessments"] = grades.course_assessments(scraper, idx, listing)
    except UNREADABLE as exc:
        log.warning("Course %s: assessments not read (%s)", idx, type(exc).__name__)
        # Keep what was known, so a failing tab is not reported as the scores going away and coming back.
        if before is not None and "assessments" in before:
            entry["assessments"] = before["assessments"]
    return entry


@dataclass(frozen=True)
class ScoreChange:
    course: str
    name: str  # the component's name, or "Total"
    maximum: str | None
    old: str | None  # None when the score was not shown at the last check
    new: str
    link: CourseLink


def find_score_changes(previous: list[dict], current: list[dict]) -> list[ScoreChange]:
    """Scores that are shown now and differ from the last check: each assessment, individual work and the total.

    A score that disappears is not reported. A course seen for the first time is skipped, and so are the assessments of
    a course whose last snapshot did not have them yet. The `Məşğələ` sum is only reported when no assessment score is known.
    """
    before = {entry["lec_open_idx"]: entry for entry in previous}
    changes = []
    for entry in current:
        known = before.get(entry["lec_open_idx"])
        if known is None:
            continue
        link = CourseLink(entry["lec_open_idx"], entry.get("site_url"))
        course = entry["course"]
        assessments = entry.get("assessments") or []
        named = any(item["score"] is not None for item in assessments)
        if "assessments" in known:
            # Matched by task id, so a renamed task is not news and two tasks with the same title stay apart.
            seen = {item["id"]: item["score"] for item in known["assessments"]}
            for item in assessments:
                old, new = seen.get(item["id"]), item["score"]
                if new is not None and new != old:
                    changes.append(ScoreChange(course, item["name"], grades.assessment_max(item["name"], new), old, new, link))
        old_scores = {component["name"]: component["score"] for component in known["components"]}
        for component in entry["components"]:
            name = component["name"]
            if named and SUM_OF_ASSESSMENTS.search(name):
                continue
            old, new = old_scores.get(name), component["score"]
            if new is None or new == old:
                continue
            if grades.INDIVIDUAL_WORK.search(name):
                name, maximum = "Individual work", component["max"] or grades.MAX_POINTS["individual_work"]
            else:
                maximum = component["max"]
            changes.append(ScoreChange(course, name, maximum, old, new, link))
        if entry["total"] is not None and entry["total"] != known["total"]:
            changes.append(ScoreChange(course, "Total", grades.SEMESTER_MAX, known["total"], entry["total"], link))
    return changes


def format_score_message(changes: list[ScoreChange]) -> Message:
    """Each course and the scores that changed, with the new score (out of the maximum when the table gives one)."""
    by_course = _by_course(changes)
    blocks = []
    for course, items in by_course.items():
        lines = [esc(course)]
        for change in items:
            lines.append(f"{esc(change.name)}: {hl(change.new)}" + (f"/{esc(change.maximum)}" if change.maximum else ""))
        blocks.append("\n".join(lines))
    title = "Course scores updated"
    # The subject is just the title: the email body already names the course.
    return Message(title, title, "\n\n".join(blocks))
