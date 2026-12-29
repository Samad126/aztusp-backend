import io
import zipfile

import pytest
import requests

from app.scraping import archive, materials
from app.scraping.client import LoginError
from app.scraping.notices import FileNotFound


class Upstream:
    def __init__(self, body=b"data", error=None):
        self.body, self.error, self.closed = body, error, False

    def iter_content(self, chunk_size):
        yield self.body
        if self.error:
            raise self.error

    def close(self):
        self.closed = True


def site(monkeypatch, details, files=None):
    """`details`: id -> list of file names, or an exception. `files`: (id, file_no) -> Upstream or exception."""

    def detail(scraper, material_id):
        names = details[material_id]
        if isinstance(names, Exception):
            raise names
        return {"subject": f"Week {material_id}", "attachments": [{"name": name, "file_no": str(n)} for n, name in enumerate(names, 1)]}

    def open_file(scraper, material_id, file_no):
        upstream = (files or {}).get((material_id, file_no), Upstream())
        if isinstance(upstream, Exception):
            raise upstream
        return upstream, details[material_id][int(file_no) - 1]

    monkeypatch.setattr(materials, "material_detail", detail)
    monkeypatch.setattr(materials, "open_material_file", open_file)


def unzip(rows) -> dict[str, bytes]:
    data = b"".join(archive.stream_archive(None, [{"id": i, "subject": f"Week {i}"} for i in rows]))
    with zipfile.ZipFile(io.BytesIO(data)) as zipped:
        assert zipped.testzip() is None
        return {name: zipped.read(name) for name in zipped.namelist()}


def test_one_file_sits_at_the_top_and_several_get_a_folder(monkeypatch):
    site(monkeypatch, {"1": ["Slides.pdf"], "2": ["a.txt", "a.txt"], "3": ["slides.pdf"]})
    assert list(unzip(["1", "2", "3"])) == ["Slides.pdf", "Week 2/a.txt", "Week 2/a (2).txt", "slides (2).pdf"]


def test_what_fails_is_named_and_the_rest_is_kept(monkeypatch):
    broken = Upstream(b"half", requests.ConnectionError())
    site(
        monkeypatch,
        {"1": ["ok.pdf", "broken.pdf", "gone.pdf"], "2": [], "3": requests.HTTPError("502")},
        {("1", "2"): broken, ("1", "3"): FileNotFound("x")},
    )
    zipped = unzip(["1", "2", "3"])
    assert sorted(zipped) == ["Week 1/ok.pdf", archive.NOTE_NAME] and broken.closed
    note = zipped[archive.NOTE_NAME].decode()
    assert "Week 1 / broken.pdf" in note and "Week 1 / gone.pdf" in note
    assert "Week 2: no files attached" in note and "Week 3: could not be opened" in note


def test_an_ended_session_stops_and_names_the_rest(monkeypatch):
    site(monkeypatch, {"1": ["a.pdf"], "2": LoginError("ended"), "3": ["c.pdf"]})
    zipped = unzip(["1", "2", "3"])
    assert sorted(zipped) == [archive.NOTE_NAME, "a.pdf"]
    assert "Week 3: the university session ended" in zipped[archive.NOTE_NAME].decode()


@pytest.mark.parametrize(
    "name, expected",
    [("a/b?.pdf", "a_b_.pdf"), ("Mövzu 3. Şəbəkə", "Mövzu 3. Şəbəkə"), ("..", "file"), ("a" * 200 + ".docx", "a" * 95 + ".docx")],
)
def test_safe_name(name, expected):
    assert archive.safe_name(name, "file") == expected
