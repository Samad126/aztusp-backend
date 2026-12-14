"""Route classes."""

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute

from . import deps
from .tokens import decode_access


class SignedInFirstRoute(APIRoute):
    """Refuses a request without a valid access token before its body is read.

    FastAPI reads and parses the body (a multipart upload is written to a temporary file) before it runs the
    dependencies that check the sign-in, so an anonymous caller could make the server store large uploads.
    This checks the token's signature and expiry first; whether the device session still exists is still checked by
    `current_user` afterwards. The answer is the same 401 `current_user` gives.
    """

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def checked(request: Request):
            header = request.headers.get("authorization", "")
            scheme, _, token = header.partition(" ")
            # The settings dependency may be replaced (tests), so ask the app for the one it uses.
            settings = request.app.dependency_overrides.get(deps.get_settings, deps.get_settings)()
            if scheme.lower() != "bearer" or not token or decode_access(settings, token.strip()) is None:
                raise HTTPException(status_code=401, detail="Missing, invalid or expired access token", headers=deps.INVALID_TOKEN)
            return await handler(request)

        return checked
