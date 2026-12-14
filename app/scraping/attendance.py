"""The attendance journal of every current course in one pass, with the dashboard read once."""

import logging

import requests

from . import courses
from .client import SiteScraper

log = logging.getLogger(__name__)

UNREADABLE = (requests.RequestException, courses.CourseNotFound)


def all_attendance(scraper: SiteScraper) -> dict:
    """Each dashboard course with its attendance journal. A course whose page cannot be read carries `error` instead, so one
    failing page does not hide the others. The dashboard is fetched once and shared by every course."""
    listing = list({c["lec_open_idx"]: c for c in courses.list_courses(scraper)}.values())
    entries = []
    for course in listing:
        entry = {"course": course, "attendance": None, "error": None}
        try:
            entry["attendance"] = courses.course_attendance(scraper, course["lec_open_idx"], listing=listing)
        except UNREADABLE as exc:
            log.warning("Course %s: attendance not read (%s)", course["lec_open_idx"], type(exc).__name__)
            entry["error"] = "The attendance page could not be read."
        entries.append(entry)
    return {"courses": entries}
