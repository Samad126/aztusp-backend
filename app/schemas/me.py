"""The student's own pages: profile, scores, grades, schedule and notices."""

from pydantic import BaseModel, Field

from .common import Attachment, PageEnvelope, Section


# These keep the scrape envelope (name, url, tables, pairs, totals, sections, fields) but type what
# is inside it. Unused parts of the envelope are always empty. Cells the site leaves blank are `""`.
Cell = str

Empty = dict[str, str]


class StudentInfo(BaseModel):
    student_id: Cell = Field("", description="Student id (İdentifikator).")
    exam_password: Cell = Field("", description="Exam password (İmtahan parolu); the site often shows a placeholder.")
    last_name: Cell = ""
    first_name: Cell = ""
    father_name: Cell = ""
    id_card_number: Cell = ""
    gender: Cell = ""
    education_type: Cell = ""
    english_name: Cell = ""
    phone: Cell = ""
    address: Cell = ""
    mobile_phone: Cell = ""
    study_form: Cell = ""
    language_track: Cell = ""
    faculty: Cell = ""
    department: Cell = ""
    major: Cell = ""
    specialization: Cell = ""
    birth_date: Cell = ""
    year_of_study: Cell = ""
    status: Cell = ""
    high_school: Cell = ""
    high_school_graduation_date: Cell = ""
    admission_date: Cell = ""
    graduation_date: Cell = ""


class ProfilePairs(BaseModel):
    info: StudentInfo = Field(default_factory=StudentInfo)


class ProfilePage(PageEnvelope):
    tables: dict[str, list[dict[str, str]]] = Field(description="Always empty.")
    pairs: ProfilePairs = Field(default_factory=ProfilePairs)
    totals: dict[str, dict[str, str] | None] = Field(description="Always empty.")
    sections: dict[str, list[Section]] = Field(description="Always empty.")
    fields: dict[str, str | None] = Field(description="Always empty.")


class ScoresStudentRow(BaseModel):
    faculty_department: Cell = ""
    student_id: Cell = ""
    first_name: Cell = ""
    status: Cell = ""


class SemesterSummary(BaseModel):
    semester: Cell = Field("", description="e.g. `2026/payiz`.")
    total_courses: Cell = ""
    attended_courses: Cell = ""
    total_credits: Cell = ""
    earned_credits: Cell = ""
    final_average: Cell = ""


class ScoresTables(BaseModel):
    student: list[ScoresStudentRow] = []
    semesters: list[SemesterSummary] = Field([], description="One row per semester, without the total row.")


class ScoresTotals(BaseModel):
    semesters: SemesterSummary | None = Field(None, description="The `Toplam` row of the semesters table; `null` if absent.")


class CourseResult(BaseModel):
    course_type: Cell = Field("", description="e.g. `məcburi` (compulsory).")
    course: Cell = ""
    credits: Cell = ""
    column_4: Cell = Field("", description="Column with no title on the site (right after credits).")
    column_5: Cell = Field("", description="Column with no title on the site.")
    final_score: Cell = Field("", description="`Yekun bal`.")
    grade: Cell = Field("", description="`Dərəcə`, e.g. `F`.")
    retake: Cell = Field("", description="`Təkrar dərs`: `Y` or `N`.")


class SemesterCourses(BaseModel):
    title: str | None = Field(description="Semester heading, e.g. `2026 Tədris ili payiz Semestr`.")
    rows: list[CourseResult]


class ScoresSections(BaseModel):
    semester_courses: list[SemesterCourses] = Field([], description="One block per semester, in page order.")


class ScoresPage(PageEnvelope):
    tables: ScoresTables = Field(default_factory=ScoresTables)
    pairs: dict[str, dict[str, str]] = Field(description="Always empty.")
    totals: ScoresTotals = Field(default_factory=ScoresTotals)
    sections: ScoresSections = Field(default_factory=ScoresSections)
    fields: dict[str, str | None] = Field(description="Always empty.")


class CourseGrades(BaseModel):
    lec_open_idx: str
    code: str = Field("", description="Course code, e.g. `IT437`.")
    course: str
    quiz1: str | None = Field(None, description="Points for Quiz 1; `null` until graded.")
    midterm: str | None = Field(None, description="Points for the midterm.")
    quiz2: str | None = Field(None, description="Points for Quiz 2.")
    individual_work: str | None = Field(None, description="Points for individual work (`Sərbəst iş`).")
    final: str | None = Field(None, description="Final exam points, from the scores page.")
    average: str | None = Field(None, description="Sum of the points above that are graded so far.")
    max: dict[str, str | None] = Field({}, description="Maximum points per column where the site shows it.")


class GradesPage(BaseModel):
    courses: list[CourseGrades] = Field(description="Current semester courses, in dashboard order, in the grading order Quiz 1, Midterm, Quiz 2, Individual Work, Final.")


class ScheduleSections(BaseModel):
    semesters: list[Section] = Field(
        [],
        description=(
            "One block per group of the student, with both weeks in it. `title` is the heading (e.g. `M2 Dərs cədvəli`). "
            "Each row is one session, with `day` (`monday` to `friday`), `time`, `week` (`upper`, `lower` or `both`), `course`, "
            "`type` (`lecture` or `lab`), `room` and `teacher`. The app lays these rows out as a list or a grid. "
            "Empty when no timetable is found. `rows` is empty when no lessons are scheduled."
        ),
    )


class SchedulePage(PageEnvelope):
    url: str = Field(description="The channel post the timetable came from; empty when no timetable is found.")
    tables: dict[str, list[dict[str, str]]] = Field(description="Always empty.")
    pairs: dict[str, dict[str, str]] = Field(description="Always empty.")
    totals: dict[str, dict[str, str] | None] = Field(description="Always empty.")
    sections: ScheduleSections = Field(default_factory=ScheduleSections)
    fields: dict[str, str | None] = Field(description="Always empty.")


class NoticeRow(BaseModel):
    id: Cell = Field("", description="Notice id; use it with `/me/notices/{notice_id}`. Empty if the row has no detail view.")
    number: Cell = ""
    section: Cell = ""
    subject: Cell = ""
    author: Cell = ""
    created_at: Cell = ""
    views: Cell = Field("", description="`Müraciətlərin sayı`.")


class NoticesTables(BaseModel):
    notices: list[NoticeRow] = []


class NoticesPage(PageEnvelope):
    tables: NoticesTables = Field(default_factory=NoticesTables)
    pairs: dict[str, dict[str, str]] = Field(description="Always empty.")
    totals: dict[str, dict[str, str] | None] = Field(description="Always empty.")
    sections: dict[str, list[Section]] = Field(description="Always empty.")
    fields: dict[str, str | None] = Field(description="Always empty.")


class NoticeDetail(BaseModel):
    id: str
    url: str = Field(description="Page that was scraped.")
    subject: str
    author: str = ""
    created_at: str = Field("", description="e.g. `2020-12-13 22:15:12`.")
    views: str = Field("", description="`Müraciətlərin sayı`.")
    attachments: list[Attachment] = Field([], description="Files attached to the notice (`Qoşma fayl`).")
    body: str = Field("", description="Message text, with line breaks kept.")
