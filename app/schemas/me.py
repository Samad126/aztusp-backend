"""The student's own pages: profile, scores, grades, schedule and notices."""

from pydantic import BaseModel, Field

from .common import Assessment, Attachment, PageEnvelope, Section


# These keep the scrape envelope (name, url, tables, pairs, totals, sections, fields) but type what
# is inside it. Unused parts of the envelope are always empty. Cells the site leaves blank are `""`.
Cell = str

Empty = dict[str, str]


class StudentInfo(BaseModel):
    student_id: Cell = Field("", description="Student id (İdentifikator).")
    exam_password: Cell = Field("", description="Exam password (İmtahan parolu); the site often shows a placeholder.")
    last_name: Cell = Field("", description="Surname.")
    first_name: Cell = Field("", description="First name.")
    father_name: Cell = Field("", description="Father's name.")
    id_card_number: Cell = Field("", description="National ID card number.")
    gender: Cell = Field("", description="Gender.")
    education_type: Cell = Field("", description="Education level, e.g. bachelor.")
    english_name: Cell = Field("", description="Name in Latin letters, as on the site.")
    phone: Cell = Field("", description="Home phone.")
    address: Cell = Field("", description="Home address.")
    mobile_phone: Cell = Field("", description="Mobile phone.")
    study_form: Cell = Field("", description="Study form, e.g. full-time.")
    language_track: Cell = Field("", description="Language of instruction.")
    faculty: Cell = Field("", description="Faculty.")
    department: Cell = Field("", description="Department.")
    major: Cell = Field("", description="Major (ixtisas).")
    specialization: Cell = Field("", description="Specialization within the major.")
    birth_date: Cell = Field("", description="Date of birth.")
    year_of_study: Cell = Field("", description="Current year of study.")
    status: Cell = Field("", description="Student status, e.g. active.")
    high_school: Cell = Field("", description="School finished before university.")
    high_school_graduation_date: Cell = Field("", description="When that school was finished.")
    admission_date: Cell = Field("", description="Date of admission.")
    graduation_date: Cell = Field("", description="Date of graduation; empty until set.")


class ProfilePairs(BaseModel):
    info: StudentInfo = Field(default_factory=StudentInfo)


class ProfilePage(PageEnvelope):
    tables: dict[str, list[dict[str, str]]] = Field(description="Always empty.")
    pairs: ProfilePairs = Field(default_factory=ProfilePairs)
    totals: dict[str, dict[str, str] | None] = Field(description="Always empty.")
    sections: dict[str, list[Section]] = Field(description="Always empty.")
    fields: dict[str, str | None] = Field(description="Always empty.")


class ScoresStudentRow(BaseModel):
    faculty_department: Cell = Field("", description="Faculty and department.")
    student_id: Cell = Field("", description="Student id.")
    first_name: Cell = Field("", description="First name.")
    status: Cell = Field("", description="Student status.")


class SemesterSummary(BaseModel):
    semester: Cell = Field("", description="e.g. `2026/payiz`.")
    total_courses: Cell = Field("", description="Number of courses in the semester.")
    attended_courses: Cell = Field("", description="Number of courses taken part in.")
    total_credits: Cell = Field("", description="Credits of all courses.")
    earned_credits: Cell = Field("", description="Credits earned by passing.")
    final_average: Cell = Field("", description="Average of the final scores.")


class ScoresTables(BaseModel):
    student: list[ScoresStudentRow] = Field([], description="The student's own row; one entry.")
    semesters: list[SemesterSummary] = Field([], description="One row per semester, without the total row.")


class ScoresTotals(BaseModel):
    semesters: SemesterSummary | None = Field(None, description="The `Toplam` row of the semesters table; `null` if absent.")


class CourseResult(BaseModel):
    course_type: Cell = Field("", description="e.g. `məcburi` (compulsory).")
    course: Cell = Field("", description="Course name.")
    credits: Cell = Field("", description="Credits (ECTS).")
    column_4: Cell = Field("", description="Column with no title on the site (right after credits).")
    column_5: Cell = Field("", description="Column with no title on the site.")
    final_score: Cell = Field("", description="`Yekun bal`.")
    grade: Cell = Field("", description="`Dərəcə`, e.g. `F`.")
    retake: Cell = Field("", description="`Təkrar dərs`: `Y` or `N`.")


class SemesterCourses(BaseModel):
    title: str | None = Field(description="Semester heading, e.g. `2026 Tədris ili payiz Semestr`.")
    rows: list[CourseResult] = Field(description="Courses of the semester with their results.")


class ScoresSections(BaseModel):
    semester_courses: list[SemesterCourses] = Field([], description="One block per semester, in page order.")


class ScoresPage(PageEnvelope):
    tables: ScoresTables = Field(default_factory=ScoresTables)
    pairs: dict[str, dict[str, str]] = Field(description="Always empty.")
    totals: ScoresTotals = Field(default_factory=ScoresTotals)
    sections: ScoresSections = Field(default_factory=ScoresSections)
    fields: dict[str, str | None] = Field(description="Always empty.")


class CourseGrades(BaseModel):
    lec_open_idx: str = Field(description="Course id; use it with `/courses/{lec_open_idx}/...`.")
    code: str = Field("", description="Course code, e.g. `IT437`.")
    course: str = Field(description="Course name.")
    assessments: list[Assessment] = Field([], description="Every graded seminar task the teacher posted, however many, in the portal's order.")
    seminar: str | None = Field(None, description="Sum of the graded `assessments`, at most 40; `null` until one is graded.")
    quiz1: str | None = Field(None, deprecated=True, description="Use `assessments`: this fits them into a fixed plan and leaves out any beyond it.")
    midterm: str | None = Field(None, deprecated=True, description="Use `assessments`.")
    quiz2: str | None = Field(None, deprecated=True, description="Use `assessments`.")
    individual_work: str | None = Field(None, description="Points for individual work (`Sərbəst iş`).")
    final: str | None = Field(None, description="Final exam points, from the scores page.")
    average: str | None = Field(None, description="Sum of `seminar`, `individual_work` and `final`, as far as they are graded.")
    max: dict[str, str | None] = Field({}, description="Maximum points per column where the site shows it.")


class GradesPage(BaseModel):
    courses: list[CourseGrades] = Field(description="Current semester courses, in dashboard order.")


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
    number: Cell = Field("", description="Row number in the list.")
    section: Cell = Field("", description="Category the notice is posted under.")
    subject: Cell = Field("", description="Subject line.")
    author: Cell = Field("", description="Who posted it.")
    created_at: Cell = Field("", description="When it was posted.")
    views: Cell = Field("", description="`Müraciətlərin sayı`.")


class NoticesTables(BaseModel):
    notices: list[NoticeRow] = Field([], description="Notices, newest first as the site lists them.")


class NoticesPage(PageEnvelope):
    tables: NoticesTables = Field(default_factory=NoticesTables)
    pairs: dict[str, dict[str, str]] = Field(description="Always empty.")
    totals: dict[str, dict[str, str] | None] = Field(description="Always empty.")
    sections: dict[str, list[Section]] = Field(description="Always empty.")
    fields: dict[str, str | None] = Field(description="Always empty.")


class NoticeDetail(BaseModel):
    id: str = Field(description="Notice id.")
    url: str = Field(description="Page that was scraped.")
    subject: str = Field(description="Subject line.")
    author: str = Field("", description="Who posted it.")
    created_at: str = Field("", description="e.g. `2020-12-13 22:15:12`.")
    views: str = Field("", description="`Müraciətlərin sayı`.")
    attachments: list[Attachment] = Field([], description="Files attached to the notice (`Qoşma fayl`).")
    body: str = Field("", description="Message text, with line breaks kept.")
