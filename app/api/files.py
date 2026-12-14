"""Streams a file from the university site through the API, so the frontend never needs the site session."""

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from ..scraping import notices


def file_response(upstream, filename: str) -> StreamingResponse:
    """The site's file as a download: the name, size and type are kept, and the site connection closes afterwards."""
    # nosniff: a file the portal served as something harmless must not be treated as a page by the browser.
    headers = {"Content-Disposition": notices.content_disposition(filename), "X-Content-Type-Options": "nosniff"}
    # requests unpacks a compressed answer, so its Content-Length (the packed size) would not match the bytes sent on.
    if "Content-Length" in upstream.headers and not upstream.headers.get("Content-Encoding"):
        headers["Content-Length"] = upstream.headers["Content-Length"]
    return StreamingResponse(
        upstream.iter_content(chunk_size=65536),
        media_type=upstream.headers.get("Content-Type", "application/octet-stream"),
        headers=headers,
        background=BackgroundTask(upstream.close),
    )


def add_download_links(request: Request, attachments: list[dict], route: str, **path_params: str) -> None:
    """Gives each attachment the API path that downloads it (`download`), for the route named `route`.
    An attachment without a file number has nothing to download and keeps an empty `download`."""
    for attachment in attachments:
        if attachment["file_no"].isdigit():
            attachment["download"] = request.app.url_path_for(route, file_no=attachment["file_no"], **path_params)
