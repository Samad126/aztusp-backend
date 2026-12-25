import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from requests import ConnectionError as RequestsConnectionError, RequestException, Timeout

from ..schemas import Detail
from ..scraping.client import LoginError
from ..scraping.courses import CourseNotFound
from ..scraping.materials import MaterialNotFound
from ..scraping.notices import FileNotFound, NoticeNotFound
from ..scraping.tasks import SubmissionUnconfirmed, TaskClosed, TaskNotFound
from ..timetable.channel import TimetableSourceError

UNAUTHORIZED = {
    401: {"model": Detail, "description": "Missing, invalid or expired access token (`WWW-Authenticate: Bearer error=\"invalid_token\"`: call `POST /auth/refresh`), or the site session expired (log in again)."}
}
log = logging.getLogger(__name__)

SITE_DOWN = {
    502: {"model": Detail, "description": "The university site could not be reached or failed."},
    504: {"model": Detail, "description": "The university site did not answer in time."},
}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI repeats each submitted value under "input", so a wrong login or password change would send the
        # password back. The location and message are enough to fix the request.
        errors = [{key: value for key, value in error.items() if key != "input"} for error in exc.errors()]
        return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)

    @app.exception_handler(LoginError)
    async def login_error(request: Request, exc: LoginError):
        return JSONResponse({"detail": str(exc)}, status_code=401)

    @app.exception_handler(RequestException)
    async def request_error(request: Request, exc: RequestException):
        # The client only sees "site request failed"; the log (file and Sentry) keeps which page and why.
        log.error("%s %s: university site request failed: %s", request.method, request.url.path, exc, exc_info=exc)
        if isinstance(exc, Timeout):
            return JSONResponse({"detail": "Site request timed out", "code": "portal_timeout"}, status_code=504)
        if isinstance(exc, RequestsConnectionError):
            return JSONResponse({"detail": "Site request failed", "code": "portal_unreachable"}, status_code=502)
        return JSONResponse({"detail": "Site request failed", "code": "portal_error"}, status_code=502)

    @app.exception_handler(CourseNotFound)
    async def course_not_found(request: Request, exc: CourseNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(NoticeNotFound)
    async def notice_not_found(request: Request, exc: NoticeNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(MaterialNotFound)
    async def material_not_found(request: Request, exc: MaterialNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(TaskNotFound)
    async def task_not_found(request: Request, exc: TaskNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(TaskClosed)
    async def task_closed(request: Request, exc: TaskClosed):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(SubmissionUnconfirmed)
    async def submission_unconfirmed(request: Request, exc: SubmissionUnconfirmed):
        log.error("%s %s: upload not confirmed: %s", request.method, request.url.path, exc.__cause__ or "files not listed", exc_info=exc)
        return JSONResponse({"detail": str(exc), "code": "submission_unconfirmed"}, status_code=502)

    @app.exception_handler(TimetableSourceError)
    async def timetable_unavailable(request: Request, exc: TimetableSourceError):
        log.error("%s %s: timetable channel not read: %s", request.method, request.url.path, exc.__cause__, exc_info=exc)
        return JSONResponse({"detail": str(exc), "code": "timetable_unavailable"}, status_code=503)

    @app.exception_handler(FileNotFound)
    async def file_not_found(request: Request, exc: FileNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # Logged here so the reason lands in the log file too; Sentry also captures it through its FastAPI integration.
        log.exception("%s %s: unhandled error", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    @app.exception_handler(psycopg.OperationalError)
    async def database_unavailable(request: Request, exc: psycopg.OperationalError):
        log.error("%s %s: database unavailable: %s", request.method, request.url.path, exc, exc_info=exc)
        return JSONResponse({"detail": "Database unavailable, try again shortly"}, status_code=503)
