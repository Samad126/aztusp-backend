"""Where a changed course lives: kept with each change and in the saved snapshots."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CourseLink:
    course_id: str  # the course's lec_open_idx, which its page in AZTUSP is keyed by
    site_url: str | None  # the same tab on the university site; None for a snapshot saved before the links were kept
