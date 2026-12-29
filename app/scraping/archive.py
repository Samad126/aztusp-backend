"""All the files of a course's materials as one zip, written while it is being sent.

The zip is streamed so that bytes keep flowing while the site is read, file by file: a list of materials takes longer
than the proxy in front of the API waits for a silent answer.
"""

import io
import logging
import re
import tempfile
import time
import zipfile
from collections.abc import Iterator

import requests

from . import materials
from .client import LoginError, SiteScraper
from .notices import FileNotFound

log = logging.getLogger(__name__)

# A file is fetched whole before it goes into the zip, so one that breaks off leaves no half entry. Larger ones go to disk.
SPOOL_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 65536
MAX_NAME = 100
UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')
NOTE_NAME = "_not included.txt"


def safe_name(name: str, fallback: str) -> str:
    """A portal subject or file name made safe for a zip entry on any system. A long name keeps its extension."""
    clean = UNSAFE.sub("_", name).strip(" \t.")
    if not clean:
        return fallback
    if len(clean) <= MAX_NAME:
        return clean
    extension = _extension(clean)
    return clean[: MAX_NAME - len(extension)].rstrip() + extension


def _extension(name: str) -> str:
    match = re.search(r"(?<=.)\.[^.]{1,8}$", name)
    return match.group(0) if match else ""


def unused(name: str, taken: set[str]) -> str:
    """`name`, or `name (2)`... if taken. Case is ignored, as Windows and macOS do when unpacking."""
    extension = _extension(name)
    stem = name[: len(name) - len(extension)]
    candidate, number = name, 2
    while candidate.casefold() in taken:
        candidate, number = f"{stem} ({number}){extension}", number + 1
    taken.add(candidate.casefold())
    return candidate


class _Outbox(io.RawIOBase):
    """What `zipfile` writes into, emptied into the response. It cannot seek, so sizes follow each entry's data."""

    def __init__(self):
        self.chunks: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self.chunks.append(bytes(data))
        return len(data)

    def take(self) -> bytes:
        data, self.chunks = b"".join(self.chunks), []
        return data


def _fetch(scraper: SiteScraper, material_id: str, file_no: str):
    """One file of a material, whole. Returns (spooled file, filename)."""
    upstream, filename = materials.open_material_file(scraper, material_id, file_no)
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES)
    try:
        for chunk in upstream.iter_content(chunk_size=CHUNK_BYTES):
            spool.write(chunk)
    except BaseException:
        spool.close()
        raise
    finally:
        upstream.close()
    spool.seek(0)
    return spool, filename


def _entry(name: str) -> zipfile.ZipInfo:
    # Stored, not compressed: documents are mostly packed already.
    return zipfile.ZipInfo(name, date_time=time.localtime()[:6])


def stream_archive(scraper: SiteScraper, rows: list[dict]) -> Iterator[bytes]:
    """The zip of every file of the materials in `rows` (rows of the materials list, each with an `id`).

    A material with several files gets its own folder. The response has started by the time a file fails, so what is
    missing is named in a text file inside the zip instead of an error status.
    """
    outbox = _Outbox()
    top: set[str] = set()
    missing: list[str] = []
    with zipfile.ZipFile(outbox, "w") as archive:
        for index, row in enumerate(rows):
            title = row.get("subject") or row.get("title") or row["id"]
            try:
                detail = materials.material_detail(scraper, row["id"])
                files = [a for a in detail["attachments"] if a["file_no"].isdigit()]
                if not files:
                    missing.append(f"{title}: no files attached")
                    continue
                folder = unused(safe_name(detail["subject"], "material"), top) if len(files) > 1 else None
                inside: set[str] = set()
                for attachment in files:
                    try:
                        spool, filename = _fetch(scraper, row["id"], attachment["file_no"])
                    except (requests.RequestException, FileNotFound) as exc:
                        log.warning("Material %s: file %s not read (%s)", row["id"], attachment["file_no"], type(exc).__name__)
                        missing.append(f"{title} / {attachment['name']}: could not be downloaded")
                        continue
                    name = safe_name(filename, "file")
                    path = f"{folder}/{unused(name, inside)}" if folder else unused(name, top)
                    with spool, archive.open(_entry(path), "w") as entry:
                        while chunk := spool.read(CHUNK_BYTES):
                            entry.write(chunk)
                            yield outbox.take()
            except LoginError:
                # Every later request would fail the same way.
                missing.extend(f"{r.get('subject') or r['id']}: the university session ended" for r in rows[index:])
                break
            except (requests.RequestException, materials.MaterialNotFound) as exc:
                log.warning("Material %s not read (%s)", row["id"], type(exc).__name__)
                missing.append(f"{title}: could not be opened")
        if missing:
            archive.writestr(_entry(unused(NOTE_NAME, top)), "\n".join(missing) + "\n")
    yield outbox.take()
