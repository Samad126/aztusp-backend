import json
import logging
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag

from .client import PJAX_HEADERS, SiteScraper
from .course_parsing import (
    ATTENDANCE_COLUMN,
    MESGELE,
    MESGELE_MAX,
    PLAN_TABLE_MAP,
    SCORE_LABEL,
    _attendance_info,
    _cell_texts,
    _clean,
    _find_score_table,
    _grid,
    _grid_records,
    _mark,
    _plan_info,
    _score_grid,
    _student_rows,
    _table_records,
    _text,
    _visible_tables,
)


log = logging.getLogger(__name__)


class CourseNotFound(LookupError):
    pass


def list_courses(scraper: SiteScraper) -> list[dict]:
    """Courses linked from the dashboard home page, with the ids the course pages need."""
    soup = scraper.fetch(scraper.settings.dashboard_url)
    courses = _course_links(soup)
    if not courses and scraper.sign_in_again():
        # No course at all may be a dead site session that did not redirect; one more try with a new session.
        courses = _course_links(scraper.fetch(scraper.settings.dashboard_url))
    return courses


def _course_links(soup: BeautifulSoup) -> list[dict]:
    courses = []
    for anchor in soup.find_all("a", href=True):
        if "/studies/index.php" not in anchor["href"]:
            continue
        query = parse_qs(urlparse(anchor["href"]).query)
        if "lec_open_idx" not in query:
            continue
        courses.append(
            {
                "lec_open_idx": query["lec_open_idx"][0],
                "sem_code": query.get("sem_cd", [None])[0],
                "name": query.get("lecture_name", [anchor.get_text(" ", strip=True)])[0],
                "path": anchor["href"],
            }
        )
    return courses


GROUP_SUFFIX = re.compile(r"\[([^\[\]]+)\]\s*$")


def groups_in(listing: list[dict]) -> bool:
    return any(GROUP_SUFFIX.search(course["name"]) for course in listing)


def student_groups(scraper: SiteScraper) -> list[str]:
    """Group codes from the dashboard's course names (`Math [M1]` gives `M1`), in order and without repeats."""
    groups: list[str] = []
    listing = list_courses(scraper)
    if not groups_in(listing):
        # Say what the dashboard gave, so an empty timetable can be told apart: no courses at all, or courses without a group.
        log.warning("Dashboard listed %d courses, names: %s", len(listing), [c["name"] for c in listing][:5])
    for course in listing:
        match = GROUP_SUFFIX.search(course["name"])
        if match and (group := match.group(1).strip()) not in groups:
            groups.append(group)
    return groups


def course_params(scraper: SiteScraper, lec_open_idx: str) -> dict[str, str]:
    """Query params shared by every course tab (lec_open_idx, lecture_code, sem_code)."""
    return _course_context(scraper, lec_open_idx)[0]


def _course_context(scraper: SiteScraper, lec_open_idx: str, listing: list[dict] | None = None) -> tuple[dict[str, str], str]:
    """The shared tab params plus the course's display name (the dashboard link text, without the `[group]` suffix).

    `listing` is an earlier `list_courses` result, so callers reading many courses fetch the dashboard once.
    """
    dashboard = list_courses(scraper) if listing is None else listing
    course = next((c for c in dashboard if c["lec_open_idx"] == lec_open_idx), None)
    if course is None:
        raise CourseNotFound(f"No course with lec_open_idx={lec_open_idx}")

    page_url = urljoin(scraper.settings.dashboard_url, course["path"])
    soup = scraper.fetch(page_url, headers=PJAX_HEADERS)
    for anchor in soup.find_all("a", href=True):
        query = parse_qs(urlparse(anchor["href"]).query)
        if "lecture_code" in query:
            params = {
                "lec_open_idx": lec_open_idx,
                "lecture_code": query["lecture_code"][0],
                "sem_code": query.get("sem_code", [course["sem_code"]])[0],
            }
            return params, re.sub(r"\s*\[[^\]]*\]\s*$", "", course["name"]).strip()
    raise CourseNotFound(f"No lecture_code found on {page_url}")


# API name -> page file under /studies/ for the other course tabs.
COURSE_PAGES = {
    "notices": "lecture_notice",
    "board": "lecture_board",
    "materials": "lecture_data",
    "tasks": "lecture_task",
    "scores": "lecture_score",
    "attendance": "lecture_attend",
}


def _tab_url(scraper: SiteScraper, page: str, params: dict[str, str]) -> str:
    return urljoin(scraper.settings.dashboard_url, f"/studies/{page}.php") + "?" + urlencode(params)


def _fetch_tab(
    scraper: SiteScraper, lec_open_idx: str, name: str, listing: list[dict] | None = None
) -> tuple[dict[str, str], Tag | BeautifulSoup, str | None, str]:
    """Fetch one course tab: (ids, the tab's content, course heading, page url)."""
    params, course = _course_context(scraper, lec_open_idx, listing)
    url = _tab_url(scraper, COURSE_PAGES[name], params)
    soup = scraper.fetch(url, headers=PJAX_HEADERS)
    heading = soup.select_one("h6.page-title")
    course = _clean(heading.get_text(" ", strip=True)) if heading else course
    # The tab normally sits inside #secondary_content; if that box is empty or missing, use the whole page.
    box = soup.select_one("#secondary_content")
    return params, box if box is not None and box.find("table") else soup, course, url


def task_scores(scraper: SiteScraper, lec_open_idx: str, task_ids: list[str]) -> dict[str, str | None]:
    """The student's own score for each task (task id -> points, `None` until graded), the way the tasks tab loads them."""
    if not task_ids:
        return {}
    url = urljoin(scraper.settings.dashboard_url, "/studies/lecture_task_ajax2.php")
    response = scraper.request("GET", url, params={"lec_open_idx": lec_open_idx, "t_idx_arr[]": task_ids}, headers={"X-Requested-With": "XMLHttpRequest"})
    response.raise_for_status()
    try:
        rows = json.loads(response.text.strip())["rows"]
    except (ValueError, KeyError, TypeError):
        return {}
    return {str(row["t_idx"]): row.get("score") for row in rows if isinstance(row, dict) and "t_idx" in row}


def course_items(scraper: SiteScraper, lec_open_idx: str, name: str, listing: list[dict] | None = None) -> dict:
    """A list tab (notices, board, materials, tasks) as records. An empty list means nothing was posted."""
    params, content, course, url = _fetch_tab(scraper, lec_open_idx, name, listing)
    tables = _visible_tables(content)
    table = next((t for t in tables if t.find("thead")), None) or next((t for t in tables if t.get("id") == "op_list"), None)
    return {"params": params, "url": url, "course": course, "items": _table_records(table, url) if table else []}


def task_items(scraper: SiteScraper, lec_open_idx: str, listing: list[dict] | None = None) -> dict:
    """The tasks tab with each row's own `score`, as the page shows it after `Bəli`: `Bəli (10)`, or `Bəli (hələ)` until graded."""
    page = course_items(scraper, lec_open_idx, "tasks", listing=listing)
    ids = [item["id"] for item in page["items"] if item.get("id")]
    try:
        points = task_scores(scraper, lec_open_idx, ids)
    except requests.RequestException as exc:
        # The list is still worth showing without its scores.
        log.warning("Course %s: task scores not read (%s)", lec_open_idx, type(exc).__name__)
        points = {}
    for item in page["items"]:
        # Empty until graded (the page's `hələ`); the column sits next to `Qiymətləndirmə`.
        score = points.get(item.get("id", ""))
        rebuilt = {}
        for key, value in item.items():
            rebuilt[key] = value
            if key == "evaluation":
                rebuilt["score"] = "" if score is None else str(score)
        rebuilt.setdefault("score", "" if score is None else str(score))
        item.clear()
        item.update(rebuilt)
    return page


def course_scores(scraper: SiteScraper, lec_open_idx: str, listing: list[dict] | None = None) -> dict:
    """Current scores: one component per column of the score table (name, maximum, score) plus the total."""
    params, content, course, url = _fetch_tab(scraper, lec_open_idx, "scores", listing)
    result: dict = {"params": params, "url": url, "course": course, "table": [], "components": [], "total": None, "notes": []}

    table = content.select_one("table#toplam_score") or _find_score_table(content)
    grid = _score_grid(table) if table else []
    # `Davamiyyət` is a leftover column: attendance no longer gives points, so there is no such score.
    if grid:
        keep = [i for i, label in enumerate(grid[0]) if not ATTENDANCE_COLUMN.search(label)]
        grid = [[row[i] for i in keep if i < len(row)] for row in grid]
    result["table"] = [{_clean(label): value for label, value in zip(grid[0], row)} for row in grid[1:]]
    if len(grid) >= 2:
        for label, value in zip(grid[0], grid[1]):
            label = _clean(label)
            if label.lower().startswith("toplam"):
                result["total"] = value or None
                continue
            match = SCORE_LABEL.match(label)
            name, maximum = (match.group(1), match.group(2)) if match else (label, None)
            if MESGELE.search(name):
                maximum = MESGELE_MAX
            result["components"].append({"name": name, "max": maximum, "score": value or None})

    result["notes"] = [_clean(p.get_text(" ", strip=True)) for p in content.select("p.text-danger")]
    return result


def course_attendance(scraper: SiteScraper, lec_open_idx: str, listing: list[dict] | None = None) -> dict:
    """The attendance table: class meetings, every student row with a mark per meeting, and the header values."""
    params, content, course, url = _fetch_tab(scraper, lec_open_idx, "attendance", listing)
    result: dict = {"params": params, "url": url, "course": course, "info": {}, "legend": {}, "header": {}, "sessions": [], "students": []}

    tables = _visible_tables(content)
    info_table = next((t for t in tables if t.get("id") == "op_list"), None)
    if info_table is not None:
        result["info"], result["legend"] = _attendance_info(info_table)

    journal = next((t for t in tables if t.get("id") == "datatable-buttons"), None)
    if journal is None:
        return result

    head = {}
    header_rows = [r.find_all(["th", "td"], recursive=False) for r in (journal.find("thead") or journal).find_all("tr")]
    for cells in header_rows:
        if cells:
            head[_text(cells[0])] = cells
    numbers = [_text(c) for c in head.get("Nömrə", [])[3:] if _text(c).isdigit()]
    count = len(numbers)
    dates = _cell_texts(head, "Dərsin tarixi", count)
    journal_dates = _cell_texts(head, "Jurnalın yazılma tarixi", count)
    result["sessions"] = [
        {"number": number, "date": dates[i] or None, "journal_date": journal_dates[i] or None} for i, number in enumerate(numbers)
    ]
    # The row under the column titles repeats the header values: points and percentage (e.g. "0" and "100%").
    values = next((cells for cells in header_rows if cells and len(cells) == count + 2 and all(not _text(c) for c in cells[:count])), None)
    if values:
        result["header"] = {"score": _text(values[-2]) or None, "percent": _text(values[-1]) or None}

    for cells in _student_rows(journal, count):
        tail = cells[3 + count :]
        result["students"].append(
            {
                "number": _text(cells[0]),
                "student_id": _text(cells[1]),
                "name": _text(cells[2]),
                "marks": [_mark(number, cell) for number, cell in zip(numbers, cells[3 : 3 + count])],
                "score": (_text(tail[-2]) or None) if len(tail) >= 2 else None,
                "percent": (_text(tail[-1]) or None) if len(tail) >= 2 else None,
            }
        )
    return result


def lecture_plan(scraper: SiteScraper, lec_open_idx: str) -> dict:
    """Course info plus every titled block (table or text) of the lecture plan page."""
    params = course_params(scraper, lec_open_idx)
    soup = scraper.fetch(_tab_url(scraper, "lecture_plan", params), headers=PJAX_HEADERS)

    plan: dict = {"params": params, "course": None, "semester": None, "info": None, "blocks": []}

    for cell in soup.select("td.list_title1"):
        text = cell.get_text(" ", strip=True)
        if text.startswith("Dərsin adı"):
            plan["course"] = text.split(":", 1)[1].strip()
            sibling = cell.find_next_sibling("td")
            plan["semester"] = sibling.get_text(" ", strip=True) if sibling else None
            break

    plan["info"] = _plan_info(soup)

    for title in soup.select("span.main_title2"):
        table = title.find_next_sibling("table")
        if table is None:
            continue
        block: dict = {"title": title.get_text(" ", strip=True)}
        grid = _grid(table)
        if len(grid) > 1 or (grid and len(grid[0]) > 1):
            block["rows"] = _grid_records(table, PLAN_TABLE_MAP)
        else:
            block["text"] = grid[0][0] if grid and grid[0] else ""
        plan["blocks"].append(block)
    return plan
