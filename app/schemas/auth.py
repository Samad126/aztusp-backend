"""Sign-in and preferences."""

from typing import Literal

from pydantic import BaseModel, Field


class Credentials(BaseModel):
    username: str = Field(max_length=128, description="Site username (the same one used on the student portal).", examples=["M0000000000"])
    password: str = Field(max_length=256, description="Site password. Used to sign in; this endpoint does not store it.")


class TokenResponse(BaseModel):
    access_token: str = Field(
        description="Access token (a signed JWT). Send it as `Authorization: Bearer <access_token>`. It lasts `expires_in` "
        "seconds; then `POST /auth/refresh` gives a new one. The refresh token is set as an httpOnly cookie, never in this body."
    )
    token_type: Literal["bearer"] = Field("bearer", description="Always `bearer`.")
    expires_in: int = Field(description="Seconds until the access token expires.", examples=[900])


class Preferences(BaseModel):
    start_page: Literal["home", "courses", "schedule", "grades", "attendance", "notices"] = Field(
        default="home", description="The page the app opens on at the start of a visit and after signing in."
    )
    stay_signed_in: bool = Field(
        default=False,
        description="Open the site session again with the saved password when it runs out, so the student does not type it again. Every device stays signed in 30 days after its last use either way.",
    )
