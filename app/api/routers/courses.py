from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import StreamingResponse

from ...schemas import Course, CourseAttendance, CourseItems, CourseScores, Detail, LecturePlan, MaterialDetail, TaskDetail
from ...scraping import archive, courses, grades, materials, notices, tasks
from ...scraping.client import SiteScraper
from ..deps import current_scraper
from ..errors import SITE_DOWN, UNAUTHORIZED
from ..files import add_download_links, file_response
from ..ratelimit import limit_heavy
from ..routes import SignedInFirstRoute

router = APIRouter(prefix="/courses", tags=["Courses"])


@router.get(
    "",
    summary="List my courses",
    response_model=list[Course],
    responses={**UNAUTHORIZED, **SITE_DOWN},
)
def list_courses(scraper: SiteScraper = Depends(current_scraper)):
    """Courses linked from the dashboard, with the ids used by the other course endpoints."""
    return courses.list_courses(scraper)


@router.get(
    "/{lec_open_idx}/plan",
    summary="Get a course's lecture plan",
    response_model=LecturePlan,
    response_model_exclude_unset=True,
    responses={
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "No course with that `lec_open_idx`."},
        **SITE_DOWN,
    },
)
def course_plan(
    lec_open_idx: str = Path(description="Course id from `GET /courses`."),
    scraper: SiteScraper = Depends(current_scraper),
):
    """Weekly lecture plan, textbooks and course info for one course."""
    return courses.lecture_plan(scraper, lec_open_idx)


COURSE_NOT_FOUND = {404: {"model": Detail, "description": "No course with that `lec_open_idx`."}}
LEC_OPEN_IDX = Path(description="Course id from `GET /courses`.")

LIST_PAGES = {
    "notices": "Course notices (Bildiriş)",
    "board": "Course forum (Forum)",
    "materials": "Course materials (Didaktik materiallar)",
    "tasks": "Course assessments and assignments (Qiymətləndirmə)",
}


def add_list_page(name: str, summary: str) -> None:
    def read_list_page(lec_open_idx: str = LEC_OPEN_IDX, scraper: SiteScraper = Depends(current_scraper)):
        return courses.task_items(scraper, lec_open_idx) if name == "tasks" else courses.course_items(scraper, lec_open_idx, name)

    router.add_api_route(
        f"/{{lec_open_idx}}/{name}",
        read_list_page,
        methods=["GET"],
        summary=summary,
        description=f"{summary}, scraped from the university site on every request. `items` is empty when nothing was posted.",
        response_model=CourseItems,
        responses={**UNAUTHORIZED, **COURSE_NOT_FOUND, **SITE_DOWN},
        name=f"course_{name}",
    )


for _name, _summary in LIST_PAGES.items():
    add_list_page(_name, _summary)


@router.get(
    "/{lec_open_idx}/scores",
    summary="Course scores before the final exam (Cari müvəffəqiyyət)",
    response_model=CourseScores,
    responses={**UNAUTHORIZED, **COURSE_NOT_FOUND, **SITE_DOWN},
)
def course_scores(lec_open_idx: str = LEC_OPEN_IDX, scraper: SiteScraper = Depends(current_scraper)):
    """Current points per component (e.g. seminars, independent work) and the total."""
    return grades.course_scores_from_tasks(scraper, lec_open_idx)


@router.get(
    "/{lec_open_idx}/attendance",
    summary="Course attendance (Davamiyyət)",
    response_model=CourseAttendance,
    responses={**UNAUTHORIZED, **COURSE_NOT_FOUND, **SITE_DOWN},
)
def course_attendance(lec_open_idx: str = LEC_OPEN_IDX, scraper: SiteScraper = Depends(current_scraper)):
    """Attendance journal: one entry per class meeting, with the attendance score and percentage."""
    return courses.course_attendance(scraper, lec_open_idx)


MATERIAL_ID = Path(pattern=r"^\d{1,12}$", description="Material `id` from a course's `materials` list.")


@router.get(
    "/materials/{material_id}",
    summary="Read one course material (Didaktik materiallar)",
    response_model=MaterialDetail,
    responses={**UNAUTHORIZED, 404: {"model": Detail, "description": "No material with that id."}, **SITE_DOWN},
)
def read_material(request: Request, material_id: str = MATERIAL_ID, scraper: SiteScraper = Depends(current_scraper)):
    """The material as the site shows it when a row of the materials list is opened: subject, date, views, files and text."""
    material = materials.material_detail(scraper, material_id)
    add_download_links(request, material["attachments"], "download_material_file", material_id=material_id)
    return material


@router.get(
    "/materials/{material_id}/files/{file_no}",
    summary="Download a course material's file (Qoşma)",
    name="download_material_file",
    response_class=StreamingResponse,
    responses={
        200: {"description": "The file.", "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "The material has no such file."},
        **SITE_DOWN,
    },
)
def download_material_file(
    material_id: str = MATERIAL_ID,
    file_no: str = Path(pattern=r"^[1-9]\d{0,2}$", description="`file_no` from the material's `attachments`."),
    scraper: SiteScraper = Depends(current_scraper),
):
    """Streams the file through the API, so the frontend does not need the site session."""
    upstream, filename = materials.open_material_file(scraper, material_id, file_no)
    return file_response(upstream, filename)


@router.get(
    "/{lec_open_idx}/materials/archive",
    summary="Download the files of a course's materials as one zip",
    name="download_materials_archive",
    response_class=StreamingResponse,
    dependencies=[Depends(limit_heavy)],
    responses={
        200: {"description": "The zip.", "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "No course with that `lec_open_idx`, or none of the materials asked for is in it."},
        429: {"model": Detail, "description": "Too many requests; see `Retry-After`."},
        **SITE_DOWN,
    },
)
def download_materials_archive(
    lec_open_idx: str = LEC_OPEN_IDX,
    ids: list[str] | None = Query(None, alias="id", max_length=200, description="Material `id`s to include, repeated; all of the course's when left out."),
    scraper: SiteScraper = Depends(current_scraper),
):
    """Every file of the chosen materials. A material with several files gets its own folder. What could not be included
    is listed in `_not included.txt` inside the zip. Each material counts as viewed on the university site, as opening it does."""
    page = courses.course_items(scraper, lec_open_idx, "materials")
    rows = [row for row in page["items"] if row.get("id") and (ids is None or row["id"] in ids)]
    if not rows:
        raise materials.MaterialNotFound("No such materials in this course")
    filename = f"{archive.safe_name(page['course'] or 'Course', 'Course')} - materials.zip"
    return StreamingResponse(
        archive.stream_archive(scraper, rows),
        media_type="application/zip",
        # X-Accel-Buffering: nginx passes the bytes on as they come instead of collecting them.
        headers={"Content-Disposition": notices.content_disposition(filename), "X-Accel-Buffering": "no"},
    )


TASK_ID = Path(pattern=r"^\d{1,12}$", description="Task `id` from a course's `tasks` list.")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
TASK_NOT_FOUND = {404: {"model": Detail, "description": "No such course or task."}}


@router.get(
    "/{lec_open_idx}/tasks/{task_id}",
    summary="Read one course task (Qiymətləndirmə)",
    response_model=TaskDetail,
    responses={**UNAUTHORIZED, **TASK_NOT_FOUND, **SITE_DOWN},
)
def read_task(
    request: Request,
    lec_open_idx: str = LEC_OPEN_IDX,
    task_id: str = TASK_ID,
    scraper: SiteScraper = Depends(current_scraper),
):
    """The task as the site shows it when its `Movzu` is clicked in the tasks list: period, type, text, links and files."""
    return _with_task_downloads(request, lec_open_idx, tasks.task_detail(scraper, lec_open_idx, task_id))


def _with_task_downloads(request: Request, lec_open_idx: str, task: dict) -> dict:
    task_id = task["id"]
    for route, key in (("download_task_file", "attachments"), ("download_submission_file", "submission_files")):
        add_download_links(request, task[key], route, lec_open_idx=lec_open_idx, task_id=task_id)
    return task


@router.get(
    "/{lec_open_idx}/tasks/{task_id}/files/{file_no}",
    summary="Download a course task's file (Qoşma)",
    name="download_task_file",
    response_class=StreamingResponse,
    responses={
        200: {"description": "The file.", "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "The task has no such file."},
        **SITE_DOWN,
    },
)
def download_task_file(
    lec_open_idx: str = LEC_OPEN_IDX,
    task_id: str = TASK_ID,
    file_no: str = Path(pattern=r"^[1-9]\d{0,2}$", description="`file_no` from the task's `attachments`."),
    scraper: SiteScraper = Depends(current_scraper),
):
    """Streams the file through the API, so the frontend does not need the site session."""
    upstream, filename = tasks.open_task_file(scraper, task_id, file_no)
    return file_response(upstream, filename)


def submit_task(
    request: Request,
    lec_open_idx: str = LEC_OPEN_IDX,
    task_id: str = TASK_ID,
    file1: UploadFile = File(description="First file (`o_file1`)."),
    file2: UploadFile | None = File(None, description="Second file (`o_file2`), optional."),
    scraper: SiteScraper = Depends(current_scraper),
):
    """Uploads the file(s) to the university site, as the `Əlavə et` button does. This sends real work to the teacher.

    Returns the task as it reads afterwards (`submission_files` lists the files). When the site does not list every file
    afterwards, the answer is a `502` with the code `submission_unconfirmed`: read the task again before retrying.
    """
    files = []
    for upload in (file1, file2):
        if upload is None:
            continue
        content = upload.file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "A file is over 20 MB")
        files.append((upload.filename or "file", content, upload.content_type or "application/octet-stream"))
    return _with_task_downloads(request, lec_open_idx, tasks.submit_task(scraper, lec_open_idx, task_id, files))


# Registered by hand so its route class can refuse an anonymous upload before the body is parsed (see SignedInFirstRoute).
router.add_api_route(
    "/{lec_open_idx}/tasks/{task_id}/submission",
    submit_task,
    methods=["POST"],
    summary="Hand in work for a course task (İşin verilmə)",
    response_model=TaskDetail,
    responses={
        **UNAUTHORIZED,
        **TASK_NOT_FOUND,
        409: {"model": Detail, "description": "The task takes no work (`can_submit` is false), or both file slots are used: delete a file first."},
        413: {"model": Detail, "description": "A file is over 20 MB."},
        422: {"description": "Not one or two files."},
        **SITE_DOWN,
        502: {"model": Detail, "description": "The university site failed, or did not confirm the upload (`code`: `submission_unconfirmed`)."},
    },
    route_class_override=SignedInFirstRoute,
)


SUBMISSION_FILE_NO = Path(pattern=r"^[12]$", description="`file_no` from the task's `submission_files`.")


@router.get(
    "/{lec_open_idx}/tasks/{task_id}/submission/files/{file_no}",
    summary="Download a file you handed in for a course task",
    name="download_submission_file",
    response_class=StreamingResponse,
    responses={
        200: {"description": "The file.", "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "No such task, or nothing handed in under that number."},
        **SITE_DOWN,
    },
)
def download_submission_file(
    lec_open_idx: str = LEC_OPEN_IDX,
    task_id: str = TASK_ID,
    file_no: str = SUBMISSION_FILE_NO,
    scraper: SiteScraper = Depends(current_scraper),
):
    """Streams your own handed-in file through the API."""
    upstream, filename = tasks.open_submission_file(scraper, lec_open_idx, task_id, file_no)
    return file_response(upstream, filename)


@router.delete(
    "/{lec_open_idx}/tasks/{task_id}/submission/files/{file_no}",
    summary="Delete a file you handed in for a course task",
    response_model=TaskDetail,
    responses={
        **UNAUTHORIZED,
        404: {"model": Detail, "description": "No such task, or nothing handed in under that number."},
        409: {"model": Detail, "description": "The task no longer takes work (`can_submit` is false)."},
        **SITE_DOWN,
    },
)
def delete_submission_file(
    request: Request,
    lec_open_idx: str = LEC_OPEN_IDX,
    task_id: str = TASK_ID,
    file_no: str = SUBMISSION_FILE_NO,
    scraper: SiteScraper = Depends(current_scraper),
):
    """Removes the file from the university site, as ticking `Sil` does. The other file is kept. Returns the task afterwards."""
    return _with_task_downloads(request, lec_open_idx, tasks.delete_submission_file(scraper, lec_open_idx, task_id, file_no))
