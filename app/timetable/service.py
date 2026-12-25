"""What `GET /me/schedule` returns: the student's timetable, read from the schedule channel's PDFs.

The answer is a `SchedulePage`. The timetable is one block per group in `sections`, with both weeks in it and one row
per session; the app lays it out as a list or a grid. `url` is the channel post the timetable came from. When no
timetable is found, the list is empty and `url` is empty. When the channel cannot be read, TimetableSourceError is raised instead.
"""

import logging

from ..scraping import courses
from ..scraping.client import SiteScraper
from . import channel
from .config import TimetableSource

log = logging.getLogger(__name__)

def read_timetable(scraper: SiteScraper, source: TimetableSource | None) -> dict:
    if source is None:
        return _empty()

    groups = courses.student_groups(scraper)
    if not groups:
        log.warning("No group code found in the course names, so the timetable is empty")
        return _empty()

    try:
        found = channel.search(source, groups)
    except Exception as exc:
        # Not an empty timetable: the web app would save that over the good copy it keeps for exactly this case.
        raise channel.TimetableSourceError("The timetable channel could not be read, try again shortly") from exc
    if not found:
        log.warning("None of the groups %s is in the newest %s timetable PDFs", groups, source.search_limit)
        return _empty()

    return {
        "name": "schedule",
        "url": source.post_url(found[0].post_id),
        "tables": {},
        "pairs": {},
        "totals": {},
        "sections": {"semesters": _blocks(found)},
        "fields": {},
    }


def _empty() -> dict:
    return {
        "name": "schedule",
        "url": "",
        "tables": {},
        "pairs": {},
        "totals": {},
        "sections": {"semesters": []},
        "fields": {},
    }


def _blocks(found: list[channel.FoundGroup]) -> list[dict]:
    """One block per group, with both weeks in its rows; each row says which week it is in."""
    return [{"title": f"{hit.group} Dərs cədvəli", "rows": hit.lessons.sessions} for hit in found]
