"""Change notifications and Telegram."""

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


EMAIL_ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class NotificationSettings(BaseModel):
    email: str | None = Field(
        None,
        description="Address that result changes are mailed to. Optional when Telegram is connected.",
        examples=["student@example.com"],
    )
    grades: bool = Field(
        False,
        description="Watch everything about grades: the final score and grade, the points of each course before the final exam "
        "(Cari müvəffəqiyyət tab) and the quizzes, midterms and other assessments the teachers post (Qiymətləndirmə tab).",
    )
    absent: bool = Field(
        False,
        description="Send a message when a session in the attendance journal (Davamiyyət) becomes marked absent.",
    )
    present: bool = Field(
        False,
        description="Send a message when a session in the attendance journal (Davamiyyət) becomes marked present.",
    )

    @model_validator(mode="before")
    @classmethod
    def legacy_attendance(cls, data):
        # Clients from before absent and present were separate send one `attendance` (once `absences`): both marks.
        if isinstance(data, dict):
            legacy = data.get("attendance", data.get("absences"))
            if legacy is not None:
                data = {k: v for k, v in data.items() if k not in ("attendance", "absences")}
                data.setdefault("absent", legacy)
                data.setdefault("present", legacy)
        return data

    @field_validator("email")
    @classmethod
    def email_looks_right(cls, value: str | None) -> str | None:
        if not value:
            return None
        # 254 is the longest valid address; the cap also keeps the pattern below cheap to match.
        if len(value) > 254 or not EMAIL_ADDRESS.match(value):
            raise ValueError("must be an email address")
        return value


class NotificationsIn(NotificationSettings):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "email": "student@example.com",
                "grades": True,
                "absent": True,
                "present": False,
            }
        }
    )

    @model_validator(mode="after")
    def something_to_watch(self):
        if not (self.grades or self.absent or self.present):
            raise ValueError("choose something to watch: grades, absent or present")
        return self


class NotificationsOut(NotificationSettings):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "email": "student@example.com",
                "grades": True,
                "absent": True,
                "present": False,
                "telegram_linked": True,
                "status": "ok",
                "last_checked_at": "2026-10-10T11:30:00Z",
            }
        }
    )

    @model_validator(mode="before")
    @classmethod
    def grades_from_the_watches(cls, data):
        # Stored as the result fields plus two tab watches; all three are one choice in the API.
        if isinstance(data, dict) and "grades" not in data:
            data = {**data, "grades": bool(data.get("fields") or data.get("assessments") or data.get("course_scores"))}
        return data

    telegram_linked: bool = Field(description="Whether a Telegram chat is connected (see `/me/telegram/link`).")
    status: Literal["ok", "wrong_password", "error"] = Field(
        description="`ok`: the last check worked. `wrong_password`: the site rejected the saved password, so checks are paused "
        "until you log in again. `error`: the last check failed, usually because the site is down."
    )
    last_checked_at: datetime | None = Field(None, description="When the last check ran; `null` before the first one.")


class TelegramLink(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": {"url": "https://t.me/AztuGradeBot?start=Qk3v9xR2mLp8WbT1sYc4Zg", "expires_at": "2026-10-10T11:45:00Z"}}
    )

    url: str = Field(description="Open this on a phone or desktop. Pressing Start in Telegram connects the chat to your account.")
    expires_at: datetime = Field(description="The link works once and stops working at this time.")


class TelegramStatus(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"linked": True}})

    linked: bool = Field(description="Whether a Telegram chat is connected to your account.")
