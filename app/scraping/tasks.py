"""Course tasks (Qiymətləndirmə): the detail that opens from a row of a tasks list, its files, and handing in work."""

import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .client import LoginError, SiteScraper
from .courses import course_params
from .materials import delta_ops
from .notices import FileNotFound, attachments_in, cell_text, labelled_values, open_attachment
from .parsing import safe_url

DETAIL_PAGE = "/studies/lecture_task_view.php"
SUBMIT_PAGE = "/studies/lecture_task_present_proc.php"
TASK_TABLE = "t_lecture_task"
SUBMISSION_TABLE = "t_lecture_task_present"  # the student's own hand-in, not the teacher's files
# The upload form's two file inputs, in order.
UPLOAD_FIELDS = ("o_file1", "o_file2")

# The site keeps the upload form on a closed task and only refuses it in the browser, with this alert.
DEADLINE_PASSED = "Müddət başa çatdığından"
UNCONFIRMED = "The university site did not confirm the upload. Open the task again and check your files"
FILE_LINK = re.compile(r"wr_fno=(\d+)")

LABELS = {
    "Movzu": "subject",
    "Başlanğıc": "period",
    "Verilmə əlaməti": "submission_method",
    "Sərbəst işin növü": "task_type",
    "İşin verilmə vəziyyəti": "score",
    "Qiymətləndirmə": "evaluation",
    "Qoşma1": "file1",
    "Qoşma2": "file2",
}


class TaskNotFound(LookupError):
    pass


def open_task_file(scraper: SiteScraper, task_id: str, file_no: str):
    """Stream a file of a task. Returns (response, filename); raises FileNotFound if there is no such file."""
    return open_attachment(scraper, TASK_TABLE, task_id, file_no)


def _task_page(scraper: SiteScraper, lec_open_idx: str, task_id: str, params: dict[str, str] | None = None) -> tuple[BeautifulSoup, str]:
    """The task's modal and its url. The site only serves it to the POST its own script sends (the list's filters, which the page ignores)."""
    params = params or course_params(scraper, lec_open_idx)
    url = urljoin(scraper.settings.dashboard_url, f"{DETAIL_PAGE}?t_idx={task_id}")
    soup = scraper.post_page(url, {**params, "page_num": "1", "page_list": "30", "field": "s_date", "sort": "ASC", "search_item": "subject", "search_word": ""})
    return soup, url


def _submission(soup: BeautifulSoup) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """The upload form's own hidden fields (`idx` of the hand-in, `mode`, ...) and the files already handed in, by number.

    Each file has its shown `name` and the `stored` name the site wants back to delete it (the `Sil` checkbox's value).
    """
    form = _upload_form(soup)
    if form is None:
        return {}, {}
    hidden = {i["name"]: i.get("value", "") for i in form.find_all("input", attrs={"type": "hidden"}) if i.get("name")}
    files = {}
    for box in form.find_all("input", attrs={"type": "checkbox", "name": re.compile(r"^file_del\d+$")}):
        number = box["name"].removeprefix("file_del")
        link = form.find("a", href=re.compile(rf"wr_fno={number}\b"))
        shown = link.previous_sibling.strip() if link is not None and isinstance(link.previous_sibling, str) else ""
        files[number] = {"name": shown or box["value"], "stored": box["value"]}
    return hidden, files


def task_detail(scraper: SiteScraper, lec_open_idx: str, task_id: str, params: dict[str, str] | None = None) -> dict:
    """One task as the site shows it when its `Movzu` is clicked in the tasks list."""
    soup, url = _task_page(scraper, lec_open_idx, task_id, params)

    values = labelled_values(soup, LABELS)
    subject = cell_text(values, "subject")
    if not subject:
        raise TaskNotFound(f"No task with id {task_id}")

    start, _, end = cell_text(values, "period").partition("~")
    score, _, maximum = (part.strip() for part in cell_text(values, "score").partition("/"))
    attachments = [a for key in ("file1", "file2") if key in values for a in attachments_in(values[key], url) if a["name"]]
    hidden, handed_in = _submission(soup)
    return {
        "id": task_id,
        "subject": subject,
        "task_type": cell_text(values, "task_type"),
        "start_date": start.strip(),
        "end_date": end.strip(),
        "submission_method": cell_text(values, "submission_method"),
        "score": score or None,
        "max_score": maximum or None,
        "evaluation": cell_text(values, "evaluation"),
        "body": "".join(op["insert"] for op in delta_ops(soup) if isinstance(op.get("insert"), str)).strip(),
        "links": _links(soup),
        "attachments": attachments,
        "submission_files": [
            {"name": file["name"], "file_no": number, "url": urljoin(url, f"file_down.php?table={SUBMISSION_TABLE}&wr_idx={hidden.get('idx', '')}&wr_fno={number}")}
            for number, file in sorted(handed_in.items())
        ],
        "can_submit": _upload_form(soup) is not None and DEADLINE_PASSED not in str(soup),
    }


def _links(soup: BeautifulSoup) -> list[str]:
    """The links of the task's text, in order and without repeats."""
    links: list[str] = []
    for op in delta_ops(soup):
        link = (op.get("attributes") or {}).get("link")
        link = safe_url(link, ("", "http", "https", "mailto")) if isinstance(link, str) else None
        if link and link not in links:
            links.append(link)
    return links


def _upload_form(soup: BeautifulSoup):
    return next((form for form in soup.find_all("form") if form.find("input", attrs={"type": "file"})), None)


def submit_task(scraper: SiteScraper, lec_open_idx: str, task_id: str, files: list[tuple[str, bytes, str]]) -> dict:
    """Hand in work: up to two files `(filename, content, content type)`, as the `Əlavə et` button of the modal does.

    The form is sent with its own hidden fields, as the browser does. New files take the free slots, so a file already
    handed in is kept; when there are not enough free slots, one has to be deleted first. The task is read first, so a
    closed or unknown task is refused before anything is sent. Returns the task as it reads afterwards.

    The site answers a refused upload with an ordinary page, so the files only count as handed in once the task lists
    them: otherwise SubmissionUnconfirmed is raised, since a student who believes it worked can miss the deadline.
    """
    if not 1 <= len(files) <= len(UPLOAD_FIELDS):
        raise ValueError(f"Send one or two files, not {len(files)}")
    params = course_params(scraper, lec_open_idx)
    soup, _ = _task_page(scraper, lec_open_idx, task_id, params)
    if _upload_form(soup) is None or DEADLINE_PASSED in str(soup):
        raise TaskClosed(f"Task {task_id} does not take work")

    hidden, handed_in = _submission(soup)
    free = [field for number, field in enumerate(UPLOAD_FIELDS, 1) if str(number) not in handed_in]
    if len(files) > len(free):
        raise SubmissionFull("Both file slots are used: delete a file first")
    form = {"idx": "", "t_idx": task_id, "mode": "add", "sem_code": params["sem_code"], "lec_open_idx": lec_open_idx, **hidden}
    try:
        response = scraper.post_form(urljoin(scraper.settings.dashboard_url, SUBMIT_PAGE), form, files=dict(zip(free, files)))
        response.raise_for_status()
        task = task_detail(scraper, lec_open_idx, task_id, params)
    except (requests.RequestException, LoginError, TaskNotFound) as exc:
        # The files may have arrived before this failed, so it is not reported as a plain failure either.
        raise SubmissionUnconfirmed(UNCONFIRMED) from exc
    if len(task["submission_files"]) < len(handed_in) + len(files):
        raise SubmissionUnconfirmed(UNCONFIRMED)
    return task


def open_submission_file(scraper: SiteScraper, lec_open_idx: str, task_id: str, file_no: str):
    """Stream a file the student handed in. Returns (response, filename); raises FileNotFound if there is no such file."""
    soup, _ = _task_page(scraper, lec_open_idx, task_id)
    hidden, handed_in = _submission(soup)
    if file_no not in handed_in or not hidden.get("idx"):
        raise FileNotFound(f"No file {file_no} handed in for task {task_id}")
    return open_attachment(scraper, SUBMISSION_TABLE, hidden["idx"], file_no)


def delete_submission_file(scraper: SiteScraper, lec_open_idx: str, task_id: str, file_no: str) -> dict:
    """Delete one handed-in file, as ticking `Sil` and pressing `Əlavə et` does. Returns the task as it reads afterwards."""
    soup, _ = _task_page(scraper, lec_open_idx, task_id)
    if _upload_form(soup) is None or DEADLINE_PASSED in str(soup):
        raise TaskClosed(f"Task {task_id} does not take work")
    hidden, handed_in = _submission(soup)
    if file_no not in handed_in:
        raise FileNotFound(f"No file {file_no} handed in for task {task_id}")
    response = scraper.post_form(urljoin(scraper.settings.dashboard_url, SUBMIT_PAGE), {**hidden, f"file_del{file_no}": handed_in[file_no]["stored"]})
    response.raise_for_status()
    return task_detail(scraper, lec_open_idx, task_id)


class TaskClosed(RuntimeError):
    pass


class SubmissionUnconfirmed(RuntimeError):
    """The upload was sent, but the site does not list every file afterwards (or could not be asked)."""


class SubmissionFull(TaskClosed):
    """Both file slots are taken (answered like a closed task: 409)."""
