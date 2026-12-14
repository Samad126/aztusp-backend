# AZTUSP Backend

FastAPI service that signs in to the AzTU student portal as the user and returns scraped pages as JSON
(profile, scores, grades, timetable, notices, courses). See [README.md](README.md) for the full API table.

## Layout
- `app/api/routers/` – HTTP routes (`me`, `courses`, `auth`, `notifications`, `telegram`, `system`).
- `app/scraping/` – portal scrapers. `targets.py` (table targets + `FIELD_MAP` label -> key), `courses.py` (course tabs),
  `tasks.py`, `materials.py`, `notices.py`, `grades.py` (current-semester grades table), `client.py` (`SiteScraper`).
- `app/db/` – the Postgres store (`UserStore`, one mixin per area) and `app/db/migrations.py` – the numbered schema steps.
- `app/schemas/` – every response model, by area (`common`, `auth`, `notifications`, `me`, `courses`; all importable from `app.schemas`). Add a model here for every new endpoint.
- `app/watcher/` – background change notifications (email/Telegram). `app/timetable/` – timetable from Telegram PDFs.
- `tests/` – pytest; scrapers are tested against small HTML fixtures, never the live portal.

## Commands
- Tests: `.venv/bin/python -m pytest -q`
- Run: `.venv/bin/uvicorn app.main:app --reload`
- Scripts that import `app` need `PYTHONPATH=.`

## Conventions
- Output keys are English snake_case; the portal's Azerbaijani labels are mapped in `FIELD_MAP` / `TAB_COLUMN_MAP`.
- A portal failure must not crash a whole page: catch `requests.RequestException` / `CourseNotFound`, log, carry on.
- Keep scrapers pure on `BeautifulSoup`; network calls go through `SiteScraper` (`fetch`, `post_page`, `_request`).
- Comments explain *why* (portal quirks), not what.
- `tests/test_structure.py` keeps the layers (`db`, `scraping`, `schemas`, `timetable` and `watcher` import only the areas listed there; only `main` imports `api`)
  and caps a file at 420 lines. A failure means split or re-layer the change, not raise the limit.
- Schema changes are a new numbered step at the end of `MIGRATIONS` in `app/db/migrations.py` (never edit a released step). Each step runs once, in one
  transaction under a database lock; `tests/test_migrations.py` shows how to test one.

## Portal facts learned the hard way
- Per-task scores are NOT in the task detail (`30/30` there is the task's maximum). The tasks tab loads the student's
  scores with `GET /studies/lecture_task_ajax2.php?lec_open_idx=..&t_idx_arr[]=..` -> `{"rows":[{"t_idx","score"}]}`.
- The course score table (`Cari müvəffəqiyyət`) only has totals: `sərbəst iş`, `Məşğələ` (quizzes + midterm), `Davamiyyət`.
- Grading order: Quiz 1 -> Midterm -> Quiz 2 -> Individual work -> Final (50 pts before the exam: 10 + 20 + 10 + 10, attendance gives none; 50 for the exam).
- Some courses split the 20-point midterm into two 10-point colloquiums (e.g. Tədqiqat metodları: `Kollokvium` +
  `Kollokvium1`); `grades.task_slot_scores` adds every midterm-named task into the midterm slot.
- Letter scale (AzTU rules): <51 F, 51-60 E, 61-70 D, 71-80 C, 81-90 B, 91-100 A.

## Versioning
- The API version is `version=` in `app/main.py`. Every push that changes code bumps it, in the same commit as the change (never a
  separate bump commit): patch for fixes, minor for new features, major for breaking API changes; then update the API version `Frontend/README.md` names.
  The PreToolUse hook `.claude/hooks/require_version_bump.py` refuses a `git push` without it (docs/.claude-only pushes are exempt).

## Secrets and safety
- `.env`, `cookies.txt` and `*.db` hold real credentials and sessions. Never print, commit or paste them.
  Use `UNI_USER` / `UNI_PASS` from `.env` only for read-only probes, and keep probe output free of secrets.
- Probe scripts and saved portal HTML go in the scratchpad or `samples/` (git-ignored), never in the repo tree.
