"""Courses and what is inside them: plans, lists, scores, attendance, materials and tasks."""

from typing import Literal

from pydantic import BaseModel, Field

from .common import Assessment, Attachment


class Course(BaseModel):
    lec_open_idx: str = Field(description="Course id; use it with `/courses/{lec_open_idx}/plan`.")
    sem_code: str | None = Field(description="Semester code the course belongs to.")
    name: str = Field(description="Course name.")
    path: str = Field(description="Dashboard path of the course page.")


class PlanBlock(BaseModel):
    title: str = Field(description="Block heading, e.g. `Mövzular`.")
    rows: list[dict[str, str]] | None = Field(default=None, description="Present when the block is a table.")
    text: str | None = Field(default=None, description="Present when the block is plain text.")


class CourseItems(BaseModel):
    params: dict[str, str] = Field(description="Ids that identify the course on the site.")
    course: str | None = Field(description="Course heading as shown on the site.")
    items: list[dict[str, str]] = Field(
        description="Rows of the list. Empty if nothing was posted. `id` (when present) identifies the entry on the site; `link` is its first link. A `tasks` row also has `score`, the student's points (empty until graded)."
    )


class ScoreComponent(BaseModel):
    name: str = Field(description="Column title without the maximum, e.g. `Məşğələ`.")
    max: str | None = Field(
        description="Maximum points, taken from the column title, e.g. `Məşğələ(40)`. `Məşğələ` adds up the course's "
        "`assessments` (usually 2 quizzes of 10 and a midterm of 20, but the teacher decides). Before the exam a course gives at most 50 points: "
        "40 for the assessments and 10 for individual work."
    )
    score: str | None = Field(description="Points earned; `null` if not graded yet.")


class CourseScores(BaseModel):
    """Scores before the final exam. The final score is only on the scores page (`GET /me/scores`), never here."""

    params: dict[str, str] = Field(description="Ids that identify the course on the site.")
    course: str | None = Field(description="Course heading as shown on the site.")
    table: list[dict[str, str]] = Field(description="The score table as shown: column title -> value, empty cells kept as `\"\"`.")
    components: list[ScoreComponent] = Field(description="The same data split into name, maximum and score per column, without the total.")
    assessments: list[Assessment] = Field([], description="Every graded seminar task the teacher posted, in the portal's order; `Məşğələ` is their sum.")
    total: str | None = Field(
        description="Total (`Toplam`) as shown on the site. It leaves out the final exam. Take the final score from the scores page."
    )
    notes: list[str] = Field(description="Remarks printed under the table.")


class AttendanceSession(BaseModel):
    number: str = Field(description="Class meeting number, starting at 1.")
    date: str | None = Field(description="Date of the class (`Dərsin tarixi`); `null` until it has been held.")
    journal_date: str | None = Field(description="Date the teacher filled in the journal (`Jurnalın yazılma tarixi`).")


class AttendanceMark(BaseModel):
    session: str = Field(description="Class meeting number.")
    status: str | None = Field(description="Mark text as shown on the site; `null` if empty.")
    mark: Literal["present", "absent", "not_entered"] | None = Field(description="Mark classified by its colour class on the site.")


class AttendanceStudent(BaseModel):
    number: str = Field(description="Row number.")
    student_id: str = Field(description="Student id.")
    name: str = Field(description="Student name.")
    marks: list[AttendanceMark] = Field(description="One entry per class meeting, in order.")
    score: str | None = Field(description="Points for attendance (`Bal`).")
    percent: str | None = Field(description="Attendance percentage (`Davamiyyət faizi`).")


class CourseAttendance(BaseModel):
    params: dict[str, str] = Field(description="Ids that identify the course on the site.")
    course: str | None = Field(description="Course heading as shown on the site.")
    info: dict[str, str] = Field(description="Course summary: course, total_hours, weekly_hours, credits, group, teacher, period.")
    legend: dict[str, str] = Field(description="Mark codes explained on the page, e.g. `Davamiyyət`: `i/e`, `Mühazirə`: `M`.")
    header: dict[str, str | None] = Field(description="Values printed in the table header under `Bal` and `Davamiyyət faizi`: `score`, `percent`.")
    sessions: list[AttendanceSession] = Field(description="One entry per class meeting (column of the journal), in order.")
    students: list[AttendanceStudent] = Field(description="Every student row on the page, in page order.")


class CourseAttendanceEntry(BaseModel):
    course: Course = Field(description="The course, as listed by `GET /courses`.")
    attendance: CourseAttendance | None = Field(description="Its attendance journal; `null` when `error` is set.")
    error: str | None = Field(description="Why the journal could not be read; `null` when it was.")


class AttendanceOverview(BaseModel):
    courses: list[CourseAttendanceEntry] = Field(description="Every current course in dashboard order, each with its attendance journal.")


class LecturePlan(BaseModel):
    params: dict[str, str] = Field(description="Ids that identify the course on the site.")
    course: str | None = Field(description="Course heading as shown on the site.")
    semester: str | None = Field(description="Semester the plan belongs to.")
    info: dict[str, str] | None = Field(description="Professor, department, credits, hours and weeks.")
    blocks: list[PlanBlock] = Field(description="Sections of the plan, in page order.")


class MaterialDetail(BaseModel):
    id: str = Field(description="Material id: the `id` of a row in a course's `materials` list.")
    subject: str = Field(description="`Movzu`.")
    author: str = Field("", description="`Müəllif`, when the site shows it.")
    date: str = Field("", description="`Tarix`, e.g. `2026-10-13 00:36:40`.")
    views: str = Field("", description="`Müraciətlərin sayı`. Opening the material counts as a view, as it does on the site.")
    attachments: list[Attachment] = Field([], description="Files attached to the material (`Qoşma`).")
    body: str = Field("", description="Text of the material, with line breaks kept.")


class TaskDetail(BaseModel):
    id: str = Field(description="Task id: the `id` of a row in a course's `tasks` list.")
    subject: str = Field(description="`Movzu`.")
    task_type: str = Field("", description="`Sərbəst işin növü`, e.g. `Məşğələ`.")
    start_date: str = Field("", description="Start of the period (`Başlanğıc`), e.g. `20261026`.")
    end_date: str = Field("", description="End of the period, e.g. `20261030`.")
    submission_method: str = Field("", description="`Verilmə əlaməti`: how the work is handed in, e.g. `qebul olunmur`.")
    score: str | None = Field(None, description="`İşin verilmə vəziyyəti` works like a score: the points so far, the `0` of `0/30`.")
    max_score: str | None = Field(None, description="The maximum of that score, the `30` of `0/30`.")
    evaluation: str = Field("", description="`Qiymətləndirmə`: `Bəli` if the task is graded.")
    body: str = Field("", description="Text of the task, with line breaks kept.")
    links: list[str] = Field([], description="Links in the text, which `body` leaves out.")
    attachments: list[Attachment] = Field([], description="Files attached by the teacher (`Qoşma1`, `Qoşma2`).")
    submission_files: list[Attachment] = Field(
        [], description="The student's own files already handed in (`İşin verilmə`), at most two. `download` is their API path; delete one with `DELETE` on the same path."
    )
    can_submit: bool = Field(description="Whether the task takes work now: the site shows the upload form and its deadline has not passed.")
