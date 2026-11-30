"""The course tab the watcher reads besides attendance: course scores (Cari müvəffəqiyyət).

Each tab is read for every course on the dashboard, the same way as the attendance marks (see attendance.py). A course seen
for the first time is recorded without announcing what it already holds, so turning a watch on starts from a baseline.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

import requests

from ..scraping import courses
from ..scraping.client import SiteScraper
from .links import CourseLink
from .notify import Message, esc, hl, subject_for

log = logging.getLogger(__name__)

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
    """The score of each component and the total, for each course."""
    return take_course_snapshot(scraper, previous, _read_scores)


def _read_scores(scraper: SiteScraper, course: dict, listing: list[dict]) -> dict | None:
    idx = course["lec_open_idx"]
    try:
        page = courses.course_scores(scraper, idx, listing=listing)
    except UNREADABLE as exc:
        log.warning("Course %s: course scores not read (%s)", idx, type(exc).__name__)
        return None
    return {
        "lec_open_idx": idx,
        "course": page["course"] or course["name"],
        "components": page["components"],
        "total": page["total"],
        "site_url": page["url"],
    }


@dataclass(frozen=True)
class ScoreChange:
    course: str
    name: str  # the component's name, or "Total"
    maximum: str | None
    old: str | None  # None when the score was not shown at the last check
    new: str
    link: CourseLink


def find_score_changes(previous: list[dict], current: list[dict]) -> list[ScoreChange]:
    """Scores that are shown now and differ from the last check, for each component and the total.

    A score that disappears is not reported. A course seen for the first time is skipped.
    """
    before = {entry["lec_open_idx"]: entry for entry in previous}
    changes = []
    for entry in current:
        known = before.get(entry["lec_open_idx"])
        if known is None:
            continue
        link = CourseLink(entry["lec_open_idx"], entry.get("site_url"))
        old_scores = {component["name"]: component["score"] for component in known["components"]}
        for component in entry["components"]:
            old, new = old_scores.get(component["name"]), component["score"]
            if new is not None and new != old:
                changes.append(ScoreChange(entry["course"], component["name"], component["max"], old, new, link))
        if entry["total"] is not None and entry["total"] != known["total"]:
            changes.append(ScoreChange(entry["course"], "Total", None, known["total"], entry["total"], link))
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
    return Message(subject_for(title, list(by_course)), title, "\n\n".join(blocks))
