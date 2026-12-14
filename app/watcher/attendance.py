"""Read the student's own marks in the attendance journals, and find the marks that became absent or present since the last check."""

import logging
from dataclasses import dataclass

from ..scraping import courses
from ..scraping.client import SiteScraper, masked
from .links import CourseLink
from .notify import Message, esc, hl, subject_for
from .tabs import UNREADABLE, take_course_snapshot

log = logging.getLogger(__name__)

PRESENT, ABSENT, NOT_ENTERED = "present", "absent", "not_entered"
MARK_LABELS = {PRESENT: "present", ABSENT: "absent", NOT_ENTERED: "not entered"}


@dataclass(frozen=True)
class AttendanceChange:
    course: str
    session: str  # class meeting number
    date: str | None
    old: str | None  # the mark at the last check; None when that check had no mark for the meeting
    new: str
    link: CourseLink


def take_attendance_snapshot(scraper: SiteScraper, previous: list[dict]) -> list[dict]:
    """The student's mark for every class meeting, in each course on the dashboard.

    A course that cannot be read this time keeps its marks from `previous` (see take_course_snapshot).
    """
    return take_course_snapshot(scraper, previous, _own_marks)


def _own_marks(scraper: SiteScraper, course: dict, listing: list[dict]) -> dict | None:
    """This student's marks in one course, or None when the page could not be read or has no row for them."""
    idx = course["lec_open_idx"]
    try:
        page = courses.course_attendance(scraper, idx, listing=listing)
    except UNREADABLE as exc:
        log.warning("Course %s: attendance not read (%s)", idx, type(exc).__name__)
        return None

    own = next((s for s in page["students"] if s["student_id"].strip().lower() == scraper.username.strip().lower()), None)
    if own is None:
        log.warning("Course %s: no journal row for %s among %d students", idx, masked(scraper.username), len(page["students"]))
        return None

    dates = {session["number"]: session["date"] for session in page["sessions"]}
    return {
        "lec_open_idx": idx,
        "course": page["course"] or course["name"],
        "site_url": page["url"],
        "sessions": [{"number": m["session"], "date": dates.get(m["session"]), "mark": m["mark"]} for m in own["marks"]],
    }


def find_attendance_changes(previous: list[dict], current: list[dict]) -> list[AttendanceChange]:
    """Meetings now marked absent or present that were marked otherwise before: a new absence or presence, a blank or
    not entered meeting now marked, or an absence the site has changed to present.

    A mark that stays the same is not reported, and neither is a meeting that goes back to blank or not entered. A course
    seen for the first time is skipped: its marks are recorded, not announced.
    """
    before = {entry["lec_open_idx"]: {s["number"]: s["mark"] for s in entry["sessions"]} for entry in previous}
    changes = []
    for entry in current:
        if entry["lec_open_idx"] not in before:
            continue
        old_marks = before[entry["lec_open_idx"]]
        link = CourseLink(entry["lec_open_idx"], entry.get("site_url"))
        for session in entry["sessions"]:
            old, new = old_marks.get(session["number"]), session["mark"]
            if new in (ABSENT, PRESENT) and new != old:
                changes.append(AttendanceChange(entry["course"], session["number"], session["date"], old, new, link))
    return changes


def format_attendance_message(changes: list[AttendanceChange]) -> Message:
    """Each course and the meetings whose mark changed, with the new mark."""
    by_course: dict[str, list[AttendanceChange]] = {}
    for change in changes:
        by_course.setdefault(change.course, []).append(change)

    blocks = []
    for course, items in by_course.items():
        lines = [esc(course)]
        for change in items:
            when = f"Session {esc(change.session)}" + (f", {esc(change.date)}" if change.date else "")
            lines.append(f"{when}: {hl(MARK_LABELS[change.new])}")
        blocks.append("\n".join(lines))
    title = "Attendance updated"
    return Message(subject_for(title, list(by_course)), title, "\n\n".join(blocks))
