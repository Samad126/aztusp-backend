import pytest
import requests
from bs4 import BeautifulSoup

from app.scraping import tasks
from app.scraping.client import LoginError

# The modal the site builds for a task: label cells, the text in a script (a Quill delta), the files, and the upload form.
DETAIL = r"""<script>
var json = '[{"insert":"Read the file.\n"},{"attributes":{"bold":true},"insert":"Link: "},{"attributes":{"link":"https://drive.example.com/f"},"insert":"https://drive.example.com/f"},{"insert":"\n"}]'.replace(/\n/g, '\\n').replace(/\r/g, '\\r');
</script>
<table border="1"><form name="eeaa">
<tr><td><font class='title1'>Movzu <!-- x --></font></td><td colspan="3">&nbsp;Quiz 1</td></tr>
<tr><td><font class='title1'>Başlanğıc</font></td><td>&nbsp;20261026 ~ 20261030</td><td><font class='title1'>Verilmə əlaməti</font></td><td>&nbsp;qebul olunmur</td></tr>
<tr><td><font class='title1'>Sərbəst işin növü</font></td><td>&nbsp;Məşğələ</td><td><font class='title1'>İşin verilmə vəziyyəti</font></td><td>&nbsp;0/30</td></tr>
<tr><td><font class='title1'>Qiymətləndirmə</font></td><td colspan="3">&nbsp;Bəli</td></tr>
<tr><td><font class='title1'>Qoşma1</font></td><td colspan="3">&nbsp;<a href="file_down.php?table=t_lecture_task&wr_idx=86617&wr_fno=1">Quiz 1.pdf</a></td></tr>
<tr><td><font class='title1'>Qoşma2</font></td><td colspan="3">&nbsp;<a href="file_down.php?table=t_lecture_task&wr_idx=86617&wr_fno=2"></a></td></tr>
</form></table>
<form name="eeaa_new" method="post" action="lecture_task_present_proc.php"><table><tr><td>İşin verilmə</td><td><input type="file" name="o_file1"><input type="file" name="o_file2"></td></tr></table></form>"""

CLOSED = DETAIL[: DETAIL.index('<form name="eeaa_new"')]


class FakeScraper:
    class settings:
        dashboard_url = "https://d.example.com/app/"

    def __init__(self, html=DETAIL, after=None):
        self.html = html
        self.after = after  # the task's page once a form was sent, when it differs
        self.posts = []
        self.uploads = []

    def fetch(self, url, headers=None):
        return BeautifulSoup('<a href="/x?lecture_code=C1&sem_code=S2">tab</a>', "html.parser")

    def post_page(self, url, data):
        self.posts.append((url, data))
        return BeautifulSoup(self.html, "html.parser")

    def post_form(self, url, data, files=None):
        self.uploads.append((url, data, files))
        self.html = self.after or self.html

        class Response:
            def raise_for_status(self):
                pass

        return Response()


@pytest.fixture(autouse=True)
def course(monkeypatch):
    monkeypatch.setattr(tasks, "course_params", lambda scraper, idx: {"lec_open_idx": idx, "lecture_code": "C1", "sem_code": "S2"})


def test_task_detail():
    scraper = FakeScraper()
    assert tasks.task_detail(scraper, "23855", "86617") == {
        "id": "86617",
        "subject": "Quiz 1",
        "task_type": "Məşğələ",
        "start_date": "20261026",
        "end_date": "20261030",
        "submission_method": "qebul olunmur",
        "score": "0",
        "max_score": "30",
        "evaluation": "Bəli",
        "body": "Read the file.\nLink: https://drive.example.com/f",
        "links": ["https://drive.example.com/f"],
        "attachments": [{"name": "Quiz 1.pdf", "url": "https://d.example.com/studies/file_down.php?table=t_lecture_task&wr_idx=86617&wr_fno=1", "file_no": "1"}],
        "submission_files": [],
        "can_submit": True,
    }
    url, data = scraper.posts[0]
    assert url == "https://d.example.com/studies/lecture_task_view.php?t_idx=86617"
    assert data["lec_open_idx"] == "23855" and data["lecture_code"] == "C1" and data["sem_code"] == "S2"


def test_unknown_task_is_not_found():
    with pytest.raises(tasks.TaskNotFound):
        tasks.task_detail(FakeScraper("<script>window.close()</script>"), "23855", "1")


def test_submit_sends_the_modals_form_with_the_files():
    scraper = FakeScraper(after=BOTH_HANDED_IN)
    tasks.submit_task(scraper, "23855", "86617", [("a.pdf", b"A", "application/pdf"), ("b.txt", b"B", "text/plain")])
    url, data, files = scraper.uploads[0]
    assert url == "https://d.example.com/studies/lecture_task_present_proc.php"
    assert data == {"idx": "", "t_idx": "86617", "mode": "add", "sem_code": "S2", "lec_open_idx": "23855"}
    assert files == {"o_file1": ("a.pdf", b"A", "application/pdf"), "o_file2": ("b.txt", b"B", "text/plain")}


def test_submit_is_refused_without_an_upload_form_or_with_wrong_file_count():
    closed = FakeScraper(CLOSED)
    with pytest.raises(tasks.TaskClosed):
        tasks.submit_task(closed, "23855", "86617", [("a.pdf", b"A", "application/pdf")])
    open_ = FakeScraper()
    for files in ([], [("a", b"", "x")] * 3):
        with pytest.raises(ValueError):
            tasks.submit_task(open_, "23855", "86617", files)
    assert closed.uploads == open_.uploads == []


# The form as the site renders it once a file is handed in: it keeps the hand-in's `idx`, and each file has a `Sil` checkbox.
HANDED_IN = DETAIL[: DETAIL.index('<form name="eeaa_new"')] + """<form action="lecture_task_present_proc.php" enctype="multipart/form-data" id="form_id" method="post" name="eeaa_new">
<input name="idx" type="hidden" value="429379"/><input name="t_idx" type="hidden" value="86617"/><input name="mode" type="hidden" value="edit"/>
<input name="sem_code" type="hidden" value="S2"/><input name="lec_open_idx" type="hidden" value="23855"/>
<table><tr><td>İşin verilmə</td><td><br/> My work.pptx <a href="file_down.php?table=t_lecture_task_present&amp;wr_idx=429379&amp;wr_fno=1"><img src="x.gif"/></a> <input name="file_del1" type="checkbox" value="20261204_1.pptx"/> Sil<br/>
<input name="o_file1" type="file"/><br/><input name="o_file2" type="file"/></td></tr></table></form>"""
BOTH_HANDED_IN = HANDED_IN.replace(
    '<input name="o_file1"',
    'b.txt <a href="file_down.php?table=t_lecture_task_present&amp;wr_idx=429379&amp;wr_fno=2"></a> <input name="file_del2" type="checkbox" value="20261204_2.txt"/> Sil<br/><input name="o_file1"',
)
PASSED = HANDED_IN + "<script>alert('Müddət başa çatdığından təqdim etmək mümkün deyil.');</script>"


def test_the_files_already_handed_in_are_listed():
    detail = tasks.task_detail(FakeScraper(HANDED_IN), "23855", "86617")

    assert detail["submission_files"] == [
        {"name": "My work.pptx", "file_no": "1", "url": "https://d.example.com/studies/file_down.php?table=t_lecture_task_present&wr_idx=429379&wr_fno=1"}
    ]
    assert detail["can_submit"] is True


def test_a_task_past_its_deadline_does_not_take_work_although_the_site_still_shows_the_form():
    assert tasks.task_detail(FakeScraper(PASSED), "23855", "86617")["can_submit"] is False
    scraper = FakeScraper(PASSED)
    with pytest.raises(tasks.TaskClosed):
        tasks.submit_task(scraper, "23855", "86617", [("a.pdf", b"A", "application/pdf")])
    with pytest.raises(tasks.TaskClosed):
        tasks.delete_submission_file(scraper, "23855", "86617", "1")
    assert scraper.uploads == []


def test_a_new_file_takes_the_free_slot_and_keeps_the_one_handed_in():
    scraper = FakeScraper(HANDED_IN, after=BOTH_HANDED_IN)
    task = tasks.submit_task(scraper, "23855", "86617", [("b.txt", b"B", "text/plain")])
    assert [f["name"] for f in task["submission_files"]] == ["My work.pptx", "b.txt"]

    _, data, files = scraper.uploads[0]
    assert data["idx"] == "429379" and data["mode"] == "edit"
    assert files == {"o_file2": ("b.txt", b"B", "text/plain")}
    with pytest.raises(tasks.SubmissionFull):
        tasks.submit_task(FakeScraper(HANDED_IN), "23855", "86617", [("a", b"", "x"), ("b", b"", "x")])


FILE_A, FILE_B = ("a.pdf", b"A", "application/pdf"), ("b.txt", b"B", "text/plain")


@pytest.mark.parametrize(
    ("before", "after", "files"),
    [(DETAIL, DETAIL, [FILE_A]), (DETAIL, HANDED_IN, [FILE_A, FILE_B]), (HANDED_IN, HANDED_IN, [FILE_B])],
    ids=["nothing stored", "one of two stored", "only the earlier file"],
)
def test_an_upload_the_site_does_not_list_afterwards_is_not_a_success(before, after, files):
    scraper = FakeScraper(before, after=after)

    with pytest.raises(tasks.SubmissionUnconfirmed):
        tasks.submit_task(scraper, "23855", "86617", files)
    assert len(scraper.uploads) == 1


@pytest.mark.parametrize("error", [requests.ReadTimeout("slow"), LoginError("expired")])
def test_a_failure_after_the_upload_started_is_unconfirmed(monkeypatch, error):
    scraper = FakeScraper()

    def post_form(*args, **kwargs):
        raise error

    monkeypatch.setattr(scraper, "post_form", post_form)
    with pytest.raises(tasks.SubmissionUnconfirmed):
        tasks.submit_task(scraper, "23855", "86617", [FILE_A])


def test_a_handed_in_file_is_deleted_by_ticking_its_sil_box():
    scraper = FakeScraper(HANDED_IN)
    tasks.delete_submission_file(scraper, "23855", "86617", "1")

    url, data, files = scraper.uploads[0]
    assert url == "https://d.example.com/studies/lecture_task_present_proc.php"
    assert data == {"idx": "429379", "t_idx": "86617", "mode": "edit", "sem_code": "S2", "lec_open_idx": "23855", "file_del1": "20261204_1.pptx"}
    assert files is None
    with pytest.raises(tasks.FileNotFound):
        tasks.delete_submission_file(scraper, "23855", "86617", "2")


def test_a_handed_in_file_is_downloaded_from_the_submission_table(monkeypatch):
    seen = []
    monkeypatch.setattr(tasks, "open_attachment", lambda scraper, table, record, no: seen.append((table, record, no)) or ("response", "My work.pptx"))

    assert tasks.open_submission_file(FakeScraper(HANDED_IN), "23855", "86617", "1") == ("response", "My work.pptx")
    assert seen == [("t_lecture_task_present", "429379", "1")]
    with pytest.raises(tasks.FileNotFound):
        tasks.open_submission_file(FakeScraper(HANDED_IN), "23855", "86617", "2")


def test_a_hand_in_page_without_its_id_has_no_file_to_download():
    page = HANDED_IN.replace('<input name="idx" type="hidden" value="429379"/>', "")

    with pytest.raises(tasks.FileNotFound):
        tasks.open_submission_file(FakeScraper(page), "23855", "86617", "1")
